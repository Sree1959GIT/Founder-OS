"""`/api/settings/ai-models`: M7h-lite, the member's list of AI models (Settings → AI model).

- `GET` the list: each row's provider, model, the key's last 3 characters only, its status (Ready, Cooling until
  hh:mm, Key failed: reason, Off), and Local (Qwen on our server) always last.
- `POST /add` tests the key (the same test as the M7a card: the key's model list, then one tiny request) and adds the
  row only when it passed; otherwise nothing is stored and the answer is one plain line. One row at a time; the same
  provider may be added several times.
- `PATCH /rows/{id}` switches a row on or off (on again clears a failed key or a cooling), `DELETE /rows/{id}` removes
  it, `POST /order` sets the order (Local stays last: it is never in the list), `POST /options` sets the mode
  ("fallback" or "share") and "Local only".

A key never comes back in a response and never reaches a log.
"""

from __future__ import annotations

import asyncio
import hmac
import time
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from loguru import logger
from pydantic import BaseModel, Field, SecretStr

from app.api.ai_model import _KEY_PROBLEMS, _internet_ok, _try_models
from app.api.settings import reapply, save_choices
from app.config import Settings
from app.llm.ai_model import (
    CONSERVATIVE_PRICE,
    SecretBox,
    auto_pick,
    check_base_url,
    explain_failure,
    list_models,
    pick_models,
    preset_for,
    retry_when_busy,
)
from app.llm.base import LLMError, Message
from app.llm.costs import DEFAULT_PRICES
from app.llm.model_list import ModelListStore, ModelPool, ModelRow, RowState, classify, last3
from app.llm.presets import PRESETS, detect_preset, load_key_shapes

router = APIRouter(prefix="/settings/ai-models", tags=["settings"])

# Item 1: the providers in the "Add a model" row, in this order.
PROVIDERS: list[tuple[str, str]] = [
    ("groq", "Groq"),
    ("gemini", "Gemini"),
    ("openrouter", "OpenRouter"),
    ("openai", "OpenAI"),
    ("claude", "Anthropic"),
    ("custom", "Other OpenAI-compatible"),
]
STATUS_TEXT = {"ready": "Ready", "off": "Off", "pending": "Not checked yet: provider busy, will retry"}
# F140: only a definite key problem refuses a key; these save the row, checked again in the background.
PENDING_CODES = ("busy", "free_limit", "server_error", "slow", "unreachable")


class AddRequest(BaseModel):
    preset: str = Field(..., max_length=50)
    model: str = Field("", max_length=200)  # empty: the best model the key can use
    base_url: str = Field("", max_length=500)
    api_key: SecretStr = Field(default_factory=lambda: SecretStr(""))


class RowUpdate(BaseModel):
    enabled: bool | None = None
    model: str | None = Field(None, max_length=200)  # F143: another model from the row's live list


class OrderRequest(BaseModel):
    ids: list[str]


class OptionsRequest(BaseModel):
    mode: Literal["fallback", "share"] | None = None
    local_only: bool | None = None


def _settings(request: Request) -> Settings:
    return request.app.state.base_settings  # type: ignore[no-any-return]


def _store(request: Request) -> ModelListStore:
    return ModelListStore(_settings(request).workspace_data_dir())


def _label(preset: str) -> str:
    return dict(PROVIDERS).get(preset) or (PRESETS[preset].label if preset in PRESETS else preset)


def _prices(request: Request) -> dict[str, tuple[float, float]]:
    ledger = request.app.state.orchestrator.router.ledger
    return ledger.prices if ledger is not None else dict(DEFAULT_PRICES)


def view(request: Request) -> dict[str, Any]:
    settings = _settings(request)
    data = _store(request).load()
    pool: ModelPool | None = request.app.state.orchestrator.router.pool
    states = pool.states if pool is not None else {}
    live = ModelPool(data, pool.providers if pool is not None else {}, states=states)
    prices = _prices(request)
    rows = []
    for row in data.rows:
        state = states.get(row.id, RowState())
        status = (
            live.status(row)
            if pool is not None
            else "off"
            if not row.enabled or data.local_only
            else "pending"
            if row.pending
            else "ready"
        )
        text = STATUS_TEXT.get(status, "")
        if status == "failed":
            text = state.failed or "Key failed: it can no longer be read (enter it again)"
        elif status == "cooling":
            text = "Cooling until " + datetime.fromtimestamp(state.cooling_until).strftime("%H:%M")
        tried = _local_hhmm(row.last_tried) if row.last_tried is not None else ""
        if status == "pending" and tried:
            text = f"{text} · last tried {tried}"  # F151: the member sees the re-checks happen
        # F154 (fix round 8): the status tells the truth. A 429 is a rate limit with a time it ends, never "busy".
        limited = (
            status in ("cooling", "pending")
            and state.reason in ("rate_limit", "quota")
            and state.cooling_until > time.time()
        )
        back_at = state.cooling_until if limited else None
        free = limited and state.reason == "quota"
        reset_known = state.reset_known
        if not limited and status == "pending" and row.last_tried is not None and _limit_reason(row.last_reason):
            # a re-check saw a 429 or a used-up free tier before a restart: the next re-check is when it is tried again
            limited, back_at = True, row.last_tried.timestamp() + settings.ai_model_recheck_s
            free = _limit_reason(row.last_reason) == "quota"
            reset_known = not free
        if limited and back_at is not None:
            text = limit_text("quota" if free else "rate_limit", back_at, reset_known)
        if free and not reset_known:
            back_at = None  # F154 (fix round 9): no made-up reset time
        tip = ""
        if status == "pending":
            tip = row.last_reason or "The provider has not answered yet."  # F151: the provider's actual reason
        elif status == "failed":
            tip = text
        price = prices.get(row.model)
        rows.append(
            {
                "id": row.id,
                "preset": row.preset,
                "provider": _label(row.preset),
                "model": row.model,
                # F143: the provider's live list for the row's dropdown, and a quiet note after a re-pick
                "models": list(dict.fromkeys([m for m in [row.model, *row.models] if m])),
                "note": row.note,
                "key": row.key_last3,
                "enabled": row.enabled,
                "status": status,
                "status_text": text,
                "status_tip": tip,
                "last_tried": tried or None,
                "cooling_until": state.cooling_until if status == "cooling" else None,
                "limited": limited,
                "back_at": back_at,
                # F154: the result of the row's "Test" button, shown in the row
                "test": getattr(request.app.state, "model_tests", {}).get(row.id),
                "price_known": price is not None and price != CONSERVATIVE_PRICE,
            }
        )
    box = SecretBox.from_settings(settings)
    models_of = {p: [r.model for r in data.rows if r.preset == p] for p, _ in PROVIDERS}
    return {
        "rows": rows,
        "local": {
            "provider": "Local",
            "model": settings.ollama_chat_model,
            "title": "Qwen on our server",
            "status": "ready",
            "status_text": "Ready",
        },
        "mode": data.mode,
        "local_only": data.local_only or not data.rows,
        "secret_ready": box.ready,
        "secret_problem": box.problem,
        # F139: the provider from the key's prefix (gsk_ Groq, AIza/AQ. Gemini, sk-or- OpenRouter, sk-ant- Anthropic,
        # sk- OpenAI), most specific first, as the M7a card had it
        "key_shapes": [
            {"prefix": s.prefix, "preset": s.preset} for s in load_key_shapes(settings) if s.preset in dict(PROVIDERS)
        ],
        "providers": [
            {
                "id": preset_id,
                "label": label,
                "custom_base_url": PRESETS[preset_id].custom_base_url,
                "key_hint": PRESETS[preset_id].key_hint,
                # F143: never a configured name; only models a provider listed live for a key in this list. Empty means
                # "the best current model the key can use", picked on Add from the provider's live list.
                "models": list(dict.fromkeys(m for m in models_of[preset_id] if m)),
            }
            for preset_id, label in PROVIDERS
        ],
    }


def rate_limited_text(until: float) -> str:
    """F154: "Rate limited · back at hh:mm" (the PC's own clock)."""
    return "Rate limited · back at " + datetime.fromtimestamp(until).strftime("%H:%M")


def _limit_reason(last_reason: str) -> str:
    """What a pending row's saved reason says: "quota" (its free or usage limit is reached), "rate_limit" (a 429), or
    ""."""
    low = (last_reason or "").lower()
    if "free limit" in low or "usage limit" in low:  # FREE_LIMIT_LINES; a busy minute may say "check quota"
        return "quota"
    return "rate_limit" if "error 429" in low else ""


FREE_LIMIT_UNKNOWN = "Free-tier limit reached · until the provider resets it"


def free_limit_text(until: float | None) -> str:
    """F154 (fix round 9): a used-up free tier is said as such, never "busy": "Free-tier limit reached · back at
    hh:mm" when the provider said when it resets, else "… until the provider resets it"."""
    if until is None:
        return FREE_LIMIT_UNKNOWN
    return "Free-tier limit reached · back at " + datetime.fromtimestamp(until).strftime("%H:%M")


def limit_text(reason: str, until: float | None, reset_known: bool = True) -> str:
    """The row's words for a limit: a free-tier quota or a rate limit, each with when it ends where that is known."""
    if reason == "quota" or reason == "free_limit":
        return free_limit_text(until if reset_known else None)
    return rate_limited_text(until) if until is not None else "Rate limited · back soon"


def _changed(request: Request) -> dict[str, Any]:
    reapply(request.app)
    return view(request)


@router.get("")
async def get_models(request: Request) -> dict[str, Any]:
    if any(r.pending for r in _store(request).load().rows):
        start_rechecks(request.app)  # F151: a "not checked yet" row always has its once-a-minute re-check running
    return view(request)


def _local_hhmm(when: datetime) -> str:
    """hh:mm in the PC's own clock."""
    stamp = when if when.tzinfo is not None else when.replace(tzinfo=UTC)
    return stamp.astimezone().strftime("%H:%M")


SAME_ACCOUNT = "Keys from the same account share one rate limit."


def _fail(request: Request, code: str, message: str | None, note: str = "") -> dict[str, Any]:
    text = f"{note}. {message}" if note and message else message
    return {"ok": False, "code": code, "message": text, "switched": note or None, "view": view(request)}


def switched_to(key: str, chosen: str, settings: Settings) -> str | None:
    """F139: the provider a key's prefix says it belongs to, when it is not the chosen one (Other OpenAI-compatible
    is never switched: such servers often take "sk-" keys)."""
    if chosen == "custom":
        return None
    found = detect_preset(key, load_key_shapes(settings))
    return found if found in dict(PROVIDERS) and found != chosen else None


@router.post("/add")
async def add_model(body: AddRequest, request: Request) -> dict[str, Any]:
    """Item 1: the key is tested first; only a key that answered is added (else one plain reason, nothing kept)."""
    settings = _settings(request)
    if body.preset not in dict(PROVIDERS):
        raise HTTPException(422, f"Unknown provider {body.preset!r}.")
    preset = preset_for(body.preset)
    key = body.api_key.get_secret_value().strip()
    if not key:
        return _fail(request, "missing", "Paste the API key first.")
    if len(key) > 500 or any(ch.isspace() for ch in key):
        return _fail(request, "wrong_key", "That does not look like an API key: copy it again.")
    box = SecretBox.from_settings(settings)
    if not box.ready:
        return _fail(request, "no_secret", box.problem)
    duplicate = duplicate_row(_store(request).load(), box, key)
    if duplicate:  # F144: compared by a keyed hash; the key is never shown or logged
        logger.info("AI models: a key already in the list (row {}) was not added again", duplicate)
        return _fail(request, "duplicate", f"This key is already in your list (row {duplicate}).")
    explicit, note = body.model.strip(), ""
    other = switched_to(key, preset.id, settings)
    if other is not None:  # F139: the key's prefix says which provider issued it; never "wrong key" for that
        note = f"This looks like a {_label(other)} key, so I've switched to {_label(other)}"
        preset, explicit = preset_for(other), ""  # the model chosen for the other provider does not apply
    base_url = ""
    if preset.custom_base_url:
        try:
            base_url = await check_base_url(body.base_url, allow_private=settings.ai_model_allow_private_urls)
        except ValueError as exc:
            return _fail(request, "bad_url", str(exc))
    model, failure, models = await _check(settings, preset, key, base_url, explicit)
    pending = False
    if failure is not None:
        code, message = failure
        if code not in PENDING_CODES:
            logger.info("AI models: adding {} failed: {}", preset.id, code)  # the reason only, never the key
            return _fail(request, code, message, note)
        pending = True  # F140: busy, limited, slow or 5xx is not a wrong key: saved, and checked again later
        logger.info("AI models: {} was {} while adding a key: saved as not checked yet", preset.id, code)
    store = _store(request)
    data = store.load()
    same_provider = any(r.preset == preset.id for r in data.rows)
    data.rows.append(
        ModelRow(
            preset=preset.id,
            model=model,
            base_url=base_url,
            key_token=box.encrypt(key),
            key_last3=last3(key),
            verified_at=None if pending else datetime.now(UTC),
            pending=pending,
            models=models,
            key_hash=box.fingerprint(key),
            last_tried=datetime.now(UTC) if pending else None,
            last_reason=failure[1] if pending and failure is not None else "",
        )
    )
    if len(data.rows) == 1:
        data.local_only = False  # the first key is the member's choice to use it
    store.save(data)
    save_choices(request.app, {"cloud_allowed": True})
    logger.info("AI models: added {} {} as row {}", preset.id, model, len(data.rows))
    label = _label(preset.id)
    shown = model or "best current model"
    message = (
        f"{label} · {shown} · saved. {label} is busy right now, so the key is not checked yet: I'll try again in the "
        "background and use it once it answers."
        if pending
        else f"{label} · {model} · key verified"
    )
    if pending:
        start_rechecks(request.app)
    return {
        "ok": True,
        "code": "pending" if pending else "ok",
        "message": f"{note}. {message}" if note else message,
        "switched": note or None,
        # F151: a quiet note when this provider is already in the list (one account's keys share one rate limit)
        "hint": SAME_ACCOUNT if same_provider else None,
        "view": view(request),
    }


def duplicate_row(data: Any, box: SecretBox, key: str) -> int:
    """F144 (9 Dec): the row number (1 = top) that already holds this key, else 0. Compared by a keyed hash; rows saved
    before the hash existed are compared through their decrypted key, never shown or logged."""
    wanted = box.fingerprint(key)
    for number, row in enumerate(data.rows, start=1):
        if row.key_hash:
            if hmac.compare_digest(row.key_hash, wanted):
                return number
            continue
        stored = box.decrypt(row.key_token)
        if stored is not None and hmac.compare_digest(box.fingerprint(stored), wanted):
            return number
    return 0


async def _check(
    settings: Settings, preset: Any, key: str, base_url: str, explicit: str, *, avoid: str = ""
) -> tuple[str, tuple[str, str] | None, list[str]]:
    """The key test (as the M7a card): the key's live model list, then one tiny request. (model, None, live list) when
    it answered, else (the model it would use, (code, plain line), live list). F143: the model is picked by rule from
    the provider's live list (`auto_pick`), never a configured name; `avoid` is a model the provider just refused."""
    timeout = settings.ai_model_test_timeout_s
    deadline = asyncio.get_running_loop().time() + timeout
    retries = settings.ai_model_busy_retries
    key_ok = False
    try:

        async def listing(left: float) -> Any:
            return await asyncio.wait_for(list_models(preset, key, base_url=base_url, timeout_s=left), timeout=left)

        listed, created = await retry_when_busy(listing, deadline, retries)
        key_ok = True
    except (LLMError, TimeoutError) as exc:
        code, message = explain_failure(
            exc, _label(preset.id), explicit, timeout, internet_ok=await _internet_ok(exc, preset)
        )
        if isinstance(exc, TimeoutError) or getattr(exc, "network", False) or code in _KEY_PROBLEMS:
            return explicit, (code, message), []
        listed, created = [], {}
    preferences = settings.ai_model_preferences.get(preset.id, [])
    ranked = [m.id for m in pick_models(listed, preferences, created)]
    picks = [m for m in auto_pick(listed, preferences, created) if m != avoid] or [m for m in ranked if m != avoid]
    candidates = [explicit] if explicit else picks[:3]
    if not candidates:
        return "", ("missing", "This server did not list its models: choose or type the model name."), ranked
    model, failure = await _try_models(preset, key, base_url, candidates, deadline, timeout, retries, key_ok=key_ok)
    return model or candidates[0], (failure[0], failure[1]) if failure is not None else None, ranked


async def recheck_pending(app: Any) -> int:
    """F140/F151: test each "not checked yet" row again. One that answers is used from now on; one whose key is refused
    shows "Key failed: <reason>" (kept after a restart); one still busy waits for the next round, with when it was last
    tried and the provider's own reason. Returns how many rows are now in use."""
    settings: Settings = app.state.base_settings
    store = ModelListStore(settings.workspace_data_dir())
    box = SecretBox.from_settings(settings)
    promoted, refused = 0, {}
    limited: dict[str, str] = {}
    results: dict[str, tuple[str, tuple[str, str] | None, list[str]]] = {}
    for row in [r for r in store.load().rows if r.pending]:
        key = box.decrypt(row.key_token)
        if key is None:
            continue
        results[row.id] = await _check(settings, preset_for(row.preset), key, row.base_url, row.model)
    if not results:
        return 0
    data = store.load()  # the list may have changed while the providers answered
    now = datetime.now(UTC)
    for row in data.rows:
        if row.id not in results or not row.pending:
            continue
        model, failure, models = results[row.id]
        row.last_tried = now
        if failure is None:
            row.pending, row.verified_at, row.model, row.last_reason = False, now, model, ""
            row.models = models or row.models
            promoted += 1
            logger.info("AI models: {} {} answered on a re-check: in use now", row.preset, row.model)
        elif failure[0] not in PENDING_CODES:
            row.pending, row.last_reason = False, failure[1]
            row.key_failed = refused[row.id] = f"Key failed: {failure[1]}"
            logger.info("AI models: {} {} refused on a re-check: {}", row.preset, row.model, failure[0])
        else:
            row.last_reason = failure[1]
            if failure[0] == "free_limit" or "error 429" in failure[1]:
                limited[row.id] = failure[0]  # F154: a 429 is a rate limit, shown as such with when it ends
                # F154 (fix round 9): the log says what it is, never "busy"
                logger.info("AI models: {} {} on a re-check", row.preset,
                            FREE_LIMIT_UNKNOWN if failure[0] == "free_limit" else "rate limited")  # fmt: skip
            else:
                logger.info("AI models: {} not answering yet on a re-check ({})", row.preset, failure[0])
    store.save(data)
    pool = app.state.orchestrator.router.pool
    for row_id, code in limited.items():
        if pool is not None:
            state = pool.state(row_id)
            state.cooling_until = time.time() + settings.ai_model_recheck_s
            state.reason = "quota" if code == "free_limit" else "rate_limit"
            state.reset_known = code != "free_limit"  # the re-check time is ours, not the provider's reset
    if promoted or refused:
        reapply(app)
        pool = app.state.orchestrator.router.pool
        for row_id, reason in refused.items():
            if pool is not None:
                pool.state(row_id).failed = reason
    return promoted


def save_row(app: Any, changed: ModelRow) -> None:
    """F151: a "not checked yet" row answered in a meeting (Ready now) or its key was refused: saved, so Settings shows
    it and it stays that way after a restart."""
    settings: Settings = app.state.base_settings
    store = ModelListStore(settings.workspace_data_dir())
    data = store.load()
    for row in data.rows:
        if row.id == changed.id:
            row.pending, row.key_failed, row.last_reason = changed.pending, changed.key_failed, changed.last_reason
            if not changed.pending and not changed.key_failed:
                row.verified_at = datetime.now(UTC)
            store.save(data)
            return


async def _recheck_loop(app: Any) -> None:
    settings: Settings = app.state.base_settings
    while any(r.pending for r in ModelListStore(settings.workspace_data_dir()).load().rows):
        await asyncio.sleep(settings.ai_model_recheck_s)
        try:
            await recheck_pending(app)
        except Exception as exc:  # a re-check never stops the app
            logger.opt(exception=exc).warning("AI models: the re-check failed: {}", exc)


def start_rechecks(app: Any) -> None:
    """F140: one background re-check loop per app while any row is not checked yet."""
    task = getattr(app.state, "model_recheck", None)
    if task is None or task.done():
        app.state.model_recheck = asyncio.create_task(_recheck_loop(app))


async def repick(app: Any, row_id: str) -> str:
    """F143 (9 Dec): the provider answered "model not found" for a stored row (a retired model): pick a current general
    chat model from its live list, save it with a quiet note, and use it. The key is never marked failed for this.
    Returns the new model, or "" when none could be picked now (the row just cools and is tried again later)."""
    settings: Settings = app.state.base_settings
    store = ModelListStore(settings.workspace_data_dir())
    data = store.load()
    row = next((r for r in data.rows if r.id == row_id), None)
    box = SecretBox.from_settings(settings)
    key = box.decrypt(row.key_token) if row is not None else None
    if row is None or key is None:
        return ""
    old = row.model
    model, failure, models = await _check(settings, preset_for(row.preset), key, row.base_url, "", avoid=old)
    if failure is not None or not model or model == old:
        reason = failure[0] if failure else "no other model listed"
        logger.info("AI models: no current {} model could be picked now ({})", row.preset, reason)
        return ""
    data = store.load()  # the list may have changed while the provider answered
    row = next((r for r in data.rows if r.id == row_id), None)
    if row is None or row.model != old:
        return ""
    label = _label(row.preset)
    row.model, row.models = model, models or row.models
    row.note = f"{label} no longer offers {old}, so this row now uses {model}."
    store.save(data)
    pool = app.state.orchestrator.router.pool
    if pool is not None:
        pool.states.pop(row_id, None)
    reapply(app)
    logger.info("AI models: {} retired {}: row now uses {}", row.preset, old, model)
    return model


def start_repick(app: Any, row: ModelRow) -> None:
    """F143: one background re-pick per row at a time (called from the pool when a call meets "model not found")."""
    tasks: dict[str, asyncio.Task[str]] | None = getattr(app.state, "model_repicks", None)
    if tasks is None:
        tasks = app.state.model_repicks = {}
    task = tasks.get(row.id)
    if task is not None and not task.done():
        return
    try:
        tasks[row.id] = asyncio.get_running_loop().create_task(repick(app, row.id))
    except RuntimeError:  # no running loop (a sync caller): the row cools and is re-picked on the next call
        return


def _row(data: Any, row_id: str) -> ModelRow:
    row = next((r for r in data.rows if r.id == row_id), None)
    if row is None:
        raise HTTPException(404, "No such model in the list (Local cannot be changed).")
    return row  # type: ignore[no-any-return]


@router.patch("/rows/{row_id}")
async def update_row(row_id: str, body: RowUpdate, request: Request) -> dict[str, Any]:
    store = _store(request)
    data = store.load()
    row = _row(data, row_id)
    if body.model is not None and body.model != row.model:
        if body.model not in row.models:  # F143: only a model the provider listed live for this key
            raise HTTPException(422, "Pick a model from this row's list.")
        row.model, row.note = body.model, ""
    if body.enabled is not None:
        row.enabled = body.enabled
        if body.enabled:
            row.key_failed = ""  # F151: switched on again, a refused key is tried afresh
    store.save(data)
    pool = request.app.state.orchestrator.router.pool
    if (body.enabled or body.model is not None) and pool is not None:
        pool.states.pop(row_id, None)  # switched on again: a failed key or a cooling is tried afresh
    return _changed(request)


TEST_PROMPT = "Reply with the word OK."


@router.post("/rows/{row_id}/test")
async def test_row(row_id: str, request: Request) -> dict[str, Any]:
    """F154 (fix round 8): the row's "Test" button: one tiny request on this row's key now, and the result in the row.
    A 429 is "Rate limited · back at hh:mm" (the row rests until then), a refused key "Key failed: <reason>", an
    answer "Works · tested hh:mm" (a "not checked yet" row is Ready from now on). Never "provider busy" for a limit."""
    store = _store(request)
    data = store.load()
    row = _row(data, row_id)
    pool: ModelPool | None = request.app.state.orchestrator.router.pool
    provider = pool.providers.get(row_id) if pool is not None else None
    at = datetime.now().strftime("%H:%M")
    tests: dict[str, dict[str, Any]] | None = getattr(request.app.state, "model_tests", None)
    if tests is None:
        tests = request.app.state.model_tests = {}
    if pool is None or provider is None:
        tests[row_id] = {"ok": False, "text": "Key failed: it can no longer be read (enter it again)", "at": at}
        return view(request)
    timeout = _settings(request).ai_model_test_timeout_s
    try:
        await asyncio.wait_for(provider.complete([Message.user(TEST_PROMPT)]), timeout=timeout)
    except (LLMError, TimeoutError) as exc:
        kind, reason = classify(exc)
        pool.failed(provider, exc)  # the row rests (a limit) or stops (a refused key), as in a meeting
        state = pool.state(row_id)
        if kind in ("rate_limit", "quota"):
            state.cooling_until = state.cooling_until or time.time() + 60
            state.reason = kind
            state.reset_known = bool(getattr(exc, "retry_after", None)) or kind == "rate_limit"
            text = limit_text(kind, state.cooling_until, state.reset_known)
        elif kind == "key":
            text = state.failed or f"Key failed: {reason}"
        else:
            text = f"No answer: {reason} · tested {at}"
        logger.info("AI models: Test on {} {}: {}", row.preset, row.model, kind)
        tests[row_id] = {"ok": False, "text": text, "at": at}
        return view(request)
    pool.states.pop(row_id, None)  # it answered: no cooling, no failure
    if row.pending or row.key_failed:
        row.pending, row.key_failed, row.last_reason = False, "", ""
        row.verified_at = datetime.now(UTC)
        store.save(data)
        reapply(request.app)
    logger.info("AI models: Test on {} {}: answered", row.preset, row.model)
    tests[row_id] = {"ok": True, "text": f"Works · tested {at}", "at": at}
    return view(request)


@router.delete("/rows/{row_id}")
async def delete_row(row_id: str, request: Request) -> dict[str, Any]:
    store = _store(request)
    data = store.load()
    data.rows.remove(_row(data, row_id))
    store.save(data)
    logger.info("AI models: a row was removed ({} left)", len(data.rows))
    if not data.rows:
        # As the M7a card's Remove key (founder F4b): no key left, so cloud is off (saved) and Local answers.
        save_choices(request.app, {"cloud_allowed": False})
        return view(request)
    return _changed(request)


@router.post("/order")
async def set_order(body: OrderRequest, request: Request) -> dict[str, Any]:
    store = _store(request)
    data = store.load()
    if sorted(body.ids) != sorted(r.id for r in data.rows):
        raise HTTPException(422, "The order must list every model once (Local always stays last).")
    by_id = {r.id: r for r in data.rows}
    data.rows = [by_id[i] for i in body.ids]
    store.save(data)
    return _changed(request)


@router.post("/options")
async def set_options(body: OptionsRequest, request: Request) -> dict[str, Any]:
    store = _store(request)
    data = store.load()
    if body.mode is not None:
        data.mode = body.mode
    if body.local_only is not None:
        data.local_only = body.local_only
    store.save(data)
    return _changed(request)
