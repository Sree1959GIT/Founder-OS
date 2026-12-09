"""M7h-lite (founder, 8 Dec): the member's list of AI models, tried in order, with Local (Qwen) always last.

- `ModelRow` is one validated model: a preset (Groq, Gemini, OpenRouter, OpenAI, Claude, Custom), a model, and the key
  Fernet-encrypted under the server secret. Only the last 3 characters are kept in clear, for the table.
- `ModelListStore` keeps the list per workspace in `<data>/<ws>/ai_models.json`. The first time it is read in a
  workspace that only has the M7a card (`ai_model.json`), that saved key becomes row 1 (item 4).
- `ModelPool` is the list at run time: the providers built from the rows, and each row's state (ready, cooling until
  its reset, key failed, off). `chain()` gives the cloud rows to try, in order ("In order (fallback)") or rotating
  rows of the same provider+model first ("Share the load"). The router puts Local after them (item 3).
- `LocalGate` lets an owner turn go first on the local model while agents use it (item 9): an owner call starts at
  once, and an agent call waits while one is pending.

Nothing here logs or returns a key. Tests use fake providers only.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import re
import time
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from loguru import logger
from pydantic import BaseModel, Field

from app.llm.base import LLMError, LLMProvider

FILE_NAME = "ai_models.json"
MIGRATED_ID = "m7a-key"  # row 1 when it came from the M7a card
COOL_S = 60.0  # item 4: a row with no reset time from the provider cools for about a minute
MAX_COOL_S = 3600.0
TRIAL_S = 60.0  # F151: a "not checked yet" row is tried in a meeting at most once a minute
Mode = Literal["fallback", "share"]


class ModelRow(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:10])
    preset: str
    model: str
    base_url: str = ""
    key_token: str  # Fernet token of the API key: never the key in clear
    key_last3: str = ""
    enabled: bool = True
    verified_at: datetime | None = None
    added_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    # F140 (8 Dec): the provider was busy (or limited, slow, 5xx) when the key was added: saved, not used until a
    # background re-check gets an answer ("Not checked yet: provider busy, will retry").
    pending: bool = False
    # F143 (9 Dec): the provider's live list of chat models for this key (the row's dropdown), and a quiet note when
    # the model was re-picked because the provider retired the old one.
    models: list[str] = Field(default_factory=list)
    note: str = ""
    # F144 (9 Dec): a keyed hash of the API key (HMAC under the server secret), to refuse the same key twice.
    key_hash: str = ""
    # F151 (9 Dec, fix round 7): when a "not checked yet" row was last tried, and the provider's own reason; a key the
    # provider truly refused ("Key failed: <reason>"), kept across a restart (cleared by switching the row off and on).
    last_tried: datetime | None = None
    last_reason: str = ""
    key_failed: str = ""

    @property
    def group(self) -> tuple[str, str, str]:
        """Rows that "Share the load" rotates between: the same provider and model (and address)."""
        return (self.preset, self.model, self.base_url)


class ModelListData(BaseModel):
    version: int = 1
    rows: list[ModelRow] = Field(default_factory=list)  # top = tried first; Local is never stored (always last)
    mode: Mode = "fallback"
    local_only: bool = False


def last3(key: str) -> str:
    key = key.strip()
    return f"•••{key[-3:]}" if len(key) >= 12 else "•••"


class ModelListStore:
    """One workspace's list. A damaged file reads as an empty list (Local only), never a crash."""

    def __init__(self, workspace_dir: Path) -> None:
        self.dir = workspace_dir
        self.path = workspace_dir / FILE_NAME

    def load(self) -> ModelListData:
        if self.path.is_file():
            try:
                return ModelListData.model_validate_json(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                logger.warning("Ignoring {}: {}", self.path.name, type(exc).__name__)
                return ModelListData()
        return self._migrate()

    def _migrate(self) -> ModelListData:
        """Item 4: the M7a card's single saved key is row 1 (its encrypted token carried over as it is). It is read
        from `ai_model.json` until the list is first saved, so the old card's own changes still count until then."""
        from app.llm.ai_model import AIModelStore

        old = AIModelStore(self.dir).load()
        if old is None or not old.has_key:
            return ModelListData()
        row = ModelRow(
            id=MIGRATED_ID,
            preset=old.preset,
            model=old.model,
            base_url=old.base_url,
            key_token=old.key_token,
            key_last3=("•••" + old.key_last4[-3:]) if len(old.key_last4) >= 3 else "•••",
            verified_at=old.verified_at,
            added_at=old.saved_at,
            # F142 (8 Dec): a key the old card had parked on Qwen comes in switched off on its row, where it shows,
            # never as "Local only" the member did not tick.
            enabled=old.active,
        )
        return ModelListData(rows=[row], local_only=False)

    def save(self, data: ModelListData) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(data.model_dump(mode="json"), indent=2), encoding="utf-8")
        temporary.replace(self.path)


# --- run time ---------------------------------------------------------------------------------------------------------
class RowState(BaseModel):
    cooling_until: float = 0.0  # wall clock (time.time()); 0 when not cooling
    failed: str = ""  # "Key failed: <reason>" in plain words; cleared when the row is turned off and on again
    reason: str = ""  # why it is cooling: rate_limit, quota, timeout, busy, error
    reset_known: bool = True  # F154 (fix round 9): False when the provider gave no reset time (a free-tier limit)


Status = Literal["ready", "cooling", "failed", "off", "pending"]

_DURATION = re.compile(r"(?:(\d+(?:\.\d+)?)h)?(?:(\d+(?:\.\d+)?)m(?!s))?(?:(\d+(?:\.\d+)?)s)?(?:(\d+(?:\.\d+)?)ms)?$")


def reset_seconds(value: str) -> float | None:
    """A provider's reset hint in seconds: "12", "7.66s", "2m59.56s", "1h2m", "250ms". None when unreadable."""
    value = value.strip().lower()
    if not value:
        return None
    try:
        return max(float(value), 0.0)
    except ValueError:
        pass
    match = _DURATION.match(value)
    if match is None or not any(match.groups()):
        return None
    hours, minutes, seconds, millis = (float(g) if g else 0.0 for g in match.groups())
    return hours * 3600 + minutes * 60 + seconds + millis / 1000


KEY_FAILED = {401: "the key was refused", 403: "the key was refused", 402: "no credit on the account"}
NO_CREDIT = ("insufficient_quota", "credit balance", "no credit", "insufficient balance", "payment required")
QUOTA = ("resource_exhausted", "free_tier", "free tier", "exceeded your current quota", "quota exceeded", "quota")


def classify(exc: BaseException) -> tuple[str, str]:
    """(kind, plain reason) for a failed call on a row: kind is "key" (the row stops until it is switched on again) or
    a cooling kind (rate_limit, quota, timeout, busy, error)."""
    from app.llm.ai_model import model_gone

    if isinstance(exc, TimeoutError):
        return "timeout", "it did not answer in time"
    if model_gone(exc):  # F143: the model was retired; the key is fine, and a current model is picked
        return "model", "the provider no longer has this model"
    if not isinstance(exc, LLMError):
        return "error", "it did not answer properly"
    detail = (exc.detail or str(exc)).lower()
    if exc.status in (401, 403):
        return "key", KEY_FAILED[exc.status]
    if exc.status == 402 or (exc.status != 429 and any(w in detail for w in NO_CREDIT)):
        return "key", KEY_FAILED[402]
    if exc.status == 429:
        return ("quota", "its quota is used up") if any(w in detail for w in QUOTA) else ("rate_limit", "rate limit")
    if exc.network:
        return ("timeout", "it did not answer in time") if "timeout" in detail else ("busy", "it could not be reached")
    if exc.status in (408, 502, 503, 504):
        return "busy", "it was busy"
    return "error", "it did not answer properly"


class ModelPool:
    """The list at run time. `providers[row.id]` is built from the row (None when its key cannot be read)."""

    def __init__(
        self,
        data: ModelListData,
        providers: dict[str, LLMProvider | None],
        *,
        states: dict[str, RowState] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.rows = list(data.rows)
        self.mode: Mode = data.mode
        self.local_only = data.local_only
        self.providers = providers
        self.states = states if states is not None else {}
        self.clock = clock
        self._turn: dict[tuple[str, str, str], int] = {}  # "Share the load": where each group's rotation is
        # F143: told when a row's model is gone (retired), so a current model is picked from the live list
        self.on_model_gone: Callable[[ModelRow], None] | None = None
        # F151: a "not checked yet" row is tried once, quietly, when the rows above fail (before Local); when it
        # answers it becomes Ready and `on_row_changed` saves that. `trial_after`: no new try before then.
        self.trial_after: dict[str, float] = {}
        self.on_row_changed: Callable[[ModelRow], None] | None = None

    def state(self, row_id: str) -> RowState:
        return self.states.setdefault(row_id, RowState())

    def status(self, row: ModelRow) -> Status:
        state = self.state(row.id)
        if not row.enabled or self.local_only:
            return "off"
        if state.failed or self.providers.get(row.id) is None:
            return "failed"
        if row.pending:
            return "pending"
        if state.cooling_until > self.clock():
            return "cooling"
        return "ready"

    def ready(self) -> list[ModelRow]:
        return [row for row in self.rows if self.status(row) == "ready"]

    def chain(self) -> list[LLMProvider]:
        """The cloud providers to try now, in order (Local is added by the router)."""
        ready = self.ready()
        if self.mode == "share":
            ordered: list[ModelRow] = []
            for row in ready:
                if row in ordered:
                    continue
                group = [r for r in ready if r.group == row.group]
                start = self._turn.get(row.group, 0) % len(group)
                ordered += group[start:] + group[:start]
                self._turn[row.group] = start + 1
            ready = ordered
        return [p for p in (self.providers.get(row.id) for row in ready) if p is not None]

    def trials(self) -> list[LLMProvider]:
        """F151: the "not checked yet" rows to try once, quietly, after the ready rows and before Local."""
        if self.local_only:
            return []
        now = self.clock()
        rows = [
            row
            for row in self.rows
            if row.pending and row.enabled and row.model and not self.state(row.id).failed
            and self.trial_after.get(row.id, 0.0) <= now
        ]  # fmt: skip
        return [p for p in (self.providers.get(row.id) for row in rows) if p is not None]

    def is_trial(self, provider: LLMProvider) -> bool:
        row = self.row_of(provider)
        return row is not None and row.pending

    def trying(self, provider: LLMProvider) -> None:
        """F151: once per round: a pending row that was just tried waits for the next re-check before another try."""
        row = self.row_of(provider)
        if row is not None and row.pending:
            self.trial_after[row.id] = self.clock() + TRIAL_S

    def answered(self, provider: LLMProvider) -> None:
        """F151: a pending row answered a real call: it is Ready from now on (saved by `on_row_changed`)."""
        row = self.row_of(provider)
        if row is None or not row.pending:
            return
        row.pending, row.last_reason = False, ""
        logger.info("AI models: {} {} answered in a meeting: Ready now", row.preset, row.model)
        self._changed(row)

    def _changed(self, row: ModelRow) -> None:
        if self.on_row_changed is not None:
            try:
                self.on_row_changed(row)
            except Exception:  # saving it must never break the call
                logger.exception("AI models: the row could not be saved")

    def row_of(self, provider: LLMProvider) -> ModelRow | None:
        row_id = getattr(provider, "row_id", None)
        return next((row for row in self.rows if row.id == row_id), None)

    @staticmethod
    def _cool_for(exc: BaseException) -> float:
        """Seconds to rest a row: the provider's reset hint, else about a minute."""
        wait = getattr(exc, "retry_after", None)
        return min(max(float(wait), 1.0), MAX_COOL_S) if isinstance(wait, int | float) and wait else COOL_S

    def failed(self, provider: LLMProvider, exc: BaseException) -> str:
        """A call on this row failed: it cools until its reset (or about a minute), or, for a refused key, it stops
        until the member switches it on again. Returns the kind."""
        row = self.row_of(provider)
        kind, reason = classify(exc)
        if row is None:
            return kind
        state = self.state(row.id)
        if row.pending and kind != "key":
            row.last_reason = reason  # F151: still not checked; the next re-check tries it again
            if kind in ("rate_limit", "quota"):  # F154: Settings says "Rate limited · back at hh:mm", never "busy"
                state.cooling_until, state.reason = self.clock() + self._cool_for(exc), kind
                state.reset_known = bool(getattr(exc, "retry_after", None))
            return kind
        if kind == "key":
            state.failed = f"Key failed: {reason}"
            if row.pending:  # F151: a pending row whose key is truly refused: "Key failed", kept after a restart
                row.pending, row.key_failed = False, state.failed
                self._changed(row)
            logger.warning("AI models: {} {} stopped ({})", row.preset, row.model, reason)
            return kind
        if kind == "model":  # F143: never "Key failed"; skipped for a moment while a current model is picked
            state.cooling_until, state.reason = self.clock() + COOL_S, kind
            logger.info("AI models: {} no longer has {}: picking a current model", row.preset, row.model)
            if self.on_model_gone is not None:
                try:
                    self.on_model_gone(row)
                except Exception:  # the re-pick must never break the call that is falling back
                    logger.exception("AI models: the re-pick could not start")
            return kind
        seconds = self._cool_for(exc)
        state.cooling_until, state.reason = self.clock() + seconds, kind
        logger.info("AI models: {} {} cools for {:.0f} s ({})", row.preset, row.model, seconds, reason)
        return kind


# --- item 9: the owner's turn goes first on the local model ----------------------------------------------------------
OWNER_TURN: contextvars.ContextVar[bool] = contextvars.ContextVar("owner_turn", default=False)


class LocalGate:
    """An owner-turn call (understanding, her spoken line) starts at once; an agent call waits while one is pending,
    so the local model takes the owner's turn before the next agent call."""

    def __init__(self) -> None:
        self.owner = 0
        self._waiters: list[asyncio.Future[None]] = []

    @asynccontextmanager
    async def slot(self) -> AsyncIterator[None]:
        if OWNER_TURN.get():
            self.owner += 1
            try:
                yield
            finally:
                self.owner -= 1
                if not self.owner:
                    waiters, self._waiters = self._waiters, []
                    for waiter in waiters:
                        if not waiter.done():
                            waiter.set_result(None)
            return
        while self.owner:
            waiter = asyncio.get_running_loop().create_future()
            self._waiters.append(waiter)
            await waiter
        yield


def build_pool(
    workspace_dir: Path,
    secret: str | None,
    *,
    timeout_s: float = 120.0,
    states: dict[str, RowState] | None = None,
) -> ModelPool | None:
    """The workspace's list as providers, or None when it has no cloud rows (Local only: the router runs as before).
    A row whose key can no longer be read (the server secret changed) shows "Key failed" and is skipped."""
    from app.llm.ai_model import SecretBox, build_provider, preset_for

    data = ModelListStore(workspace_dir).load()
    if not data.rows:
        return None
    box = SecretBox(secret)
    providers: dict[str, LLMProvider | None] = {}
    states = states if states is not None else {}
    for row in data.rows:
        key = box.decrypt(row.key_token)
        provider: LLMProvider | None = None
        if row.key_failed:  # F151: a key the provider refused stays "Key failed" after a restart
            states.setdefault(row.id, RowState()).failed = row.key_failed
        if key is None:
            states.setdefault(row.id, RowState()).failed = "Key failed: it can no longer be read (enter it again)"
        else:
            try:
                provider = build_provider(
                    preset_for(row.preset), row.model, key, base_url=row.base_url, timeout_s=timeout_s
                )
                provider.row_id = row.id  # type: ignore[attr-defined]
            except ValueError as exc:
                logger.warning("AI models: ignoring a row ({})", exc)
        providers[row.id] = provider
    return ModelPool(data, providers, states=states)
