"""B1f item 3: a cloud provider's tokens-per-minute budget.

On 13 Dec Groq answered "429: Limit 8000 tokens per minute" again and again in one meeting, and each call fell over to
Gemini: the meeting changed model mid-answer and went quiet. Every cloud call now passes the budget first: the call's
tokens (estimated from the payload, then the real usage once it answers) are counted in a sliding one-minute window per
provider and model, and a call that would go over the limit waits (in order: one queue per provider) until the window
has room. The limit is the provider's own: from the settings (`LLM_TPM_LIMITS`, e.g. `{"groq": 8000}`) and learned
from a 429 that states it ("Limit 8000, Used 7210, Requested 1300. Please try again in 3.8s"). A 429 that still comes
is retried on the same model after its reset, when that is soon (`retry_wait`); only a long wait moves the call on.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any

WINDOW_S = 60.0
MAX_WAIT_S = 45.0  # a call never waits longer than this for room; then it goes out (the provider may still take it)
RETRY_WAIT_S = 30.0  # a 429 whose reset is within this long is retried on the same model
BUSY_AFTER_S = 2.0  # a wait longer than this is the cloud model being busy (said once per meeting by the manager)
OUTPUT_TOKENS = 400  # the answer's tokens, before the real usage is known
# B2 A5: the Advisor's short replies go first. Team calls keep this share of the limit free for her and wait behind
# any of her calls already waiting; her calls never queue behind the team's.
PRIORITY_RESERVE = 0.2
# B3-fix2 item 1 (15 Dec evening): a team run of 5-6 agents filled Groq's 8,000-token minute and her own turn waited
# behind it (then fell to a cold local model). Her reserve is now sized to her own calls (the largest of her last few,
# with room for a second turn in the minute), at least 35 % of the limit before her first call, at most 60 %; and a team
# call that would wait longer than `TEAM_WAIT_S` for room does not queue: it goes to the local model for its own work
# (`NearLimit`), so team calls never pile up against the limit and her turn always finds room.
ADVISOR_FIRST_SHARE = 0.35
ADVISOR_MAX_SHARE = 0.6
ADVISOR_ROOM = 1.25  # her reserve: this many times her largest recent call
TEAM_WAIT_S = 2.0
# B3-fix2 item 1 (simulator, 8,000-token minute): her own understanding calls are 2-3.5 thousand tokens each, so three
# turns in one minute fill Groq's free tier by themselves. A call of hers that would wait longer than this for room goes
# to the (kept warm, item 4) local model for that one turn, when the caller has one (`local_ok`), never 4 s of silence.
ADVISOR_WAIT_S = 1.5


class NearLimit(Exception):
    """B3-fix2 item 1: a team call would have to wait for room under the per-minute limit: the local model takes it."""


_LIMIT = re.compile(
    r"\blimit\D{0,12}(\d[\d,]*)\b[^.]{0,60}?tokens?\s+per\s+minute|tokens?\s+per\s+minute\D{0,20}limit\D{0,12}"
    r"(\d[\d,]*)|\btpm\D{0,12}limit\D{0,12}(\d[\d,]*)|\blimit\s+(\d[\d,]*)\b",
    re.I,
)
_TRY_AGAIN = re.compile(
    r"try again in\s+(?:(\d+(?:\.\d+)?)m)?\s*(?:(\d+(?:\.\d+)?)s)?\s*(?:(\d+(?:\.\d+)?)ms)?",
    re.I,
)
_PER_MINUTE = re.compile(r"per\s+minute|\btpm\b", re.I)


def estimate_tokens(messages: list[Any], tools: list[Any] | None = None) -> int:
    """About four characters a token for the payload, the tool specs, and room for the answer."""
    chars = sum(len(str(getattr(m, "content", "") or "")) for m in messages)
    chars += sum(len(str(getattr(t, "description", "") or "")) + len(str(getattr(t, "parameters", "") or ""))
                 for t in tools or [])  # fmt: skip
    return chars // 4 + OUTPUT_TOKENS


def stated_limit(detail: str) -> int | None:
    """The tokens-per-minute limit a 429 states ("Limit 8000, Used 7210, … tokens per minute (TPM)"), or None."""
    if not _PER_MINUTE.search(detail):
        return None
    match = _LIMIT.search(detail)
    if match is None:
        return None
    value = next((g for g in match.groups() if g), "")
    try:
        number = int(value.replace(",", ""))
    except ValueError:
        return None
    return number if number >= 100 else None


def stated_wait(detail: str) -> float | None:
    """The reset a 429 states ("Please try again in 3.8s", "in 1m2.5s", "in 250ms"), in seconds, or None."""
    match = _TRY_AGAIN.search(detail)
    if match is None or not any(match.groups()):
        return None
    minutes, seconds, millis = (float(g) if g else 0.0 for g in match.groups())
    return minutes * 60 + seconds + millis / 1000


class TokenBudget:
    """Per provider and model: the tokens used in the last minute, and a queue that keeps calls under the limit."""

    def __init__(
        self,
        limits: dict[str, int] | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    ) -> None:
        self.defaults = {k.lower(): int(v) for k, v in (limits or {}).items() if int(v) > 0}
        self.learned: dict[str, int] = {}
        self.used: dict[str, deque[tuple[float, int]]] = {}
        self.locks: dict[str, asyncio.Lock] = {}
        self.priority_locks: dict[str, asyncio.Lock] = {}
        self.priority_waiting: dict[str, int] = {}
        self.advisor_sizes: dict[str, deque[int]] = {}  # B3-fix2 item 1: her last calls' tokens, per provider
        self.clock = clock
        self.sleep = sleep
        self.on_busy: Callable[[str, float], None] | None = None  # (provider name, seconds waited)

    @staticmethod
    def key(provider: Any) -> str:
        return f"{getattr(provider, 'name', '')}:{getattr(provider, 'model', '')}".lower()

    def limit(self, provider: Any) -> int | None:
        key = self.key(provider)
        name = str(getattr(provider, "name", "")).lower()
        preset = str(getattr(provider, "preset", "") or "").lower()
        return self.learned.get(key) or self.defaults.get(key) or self.defaults.get(name) or self.defaults.get(preset)

    def in_window(self, key: str) -> int:
        now = self.clock()
        kept = deque(sorted(x for x in self.used.get(key, ()) if now - x[0] < WINDOW_S))
        self.used[key] = kept
        return sum(n for _t, n in kept)

    def wait_for(self, provider: Any, tokens: int, priority: bool = True) -> float:
        """Seconds until `tokens` more fit under the provider's limit (0: they fit now; no limit known: 0). A team call
        (`priority` False) fits under the limit less the Advisor's reserve (B2 A5)."""
        limit = self.limit(provider)
        if limit is None:
            return 0.0
        key = self.key(provider)
        if not priority:
            limit = max(1, limit - self.reserve(key, limit))
        total = self.in_window(key)
        if total + tokens <= limit:
            return 0.0
        now = self.clock()
        room = total + min(tokens, limit) - limit  # what must leave the window first
        for at, n in self.used.get(key, ()):
            room -= n
            if room <= 0:
                return max(0.0, WINDOW_S - (now - at))
        return WINDOW_S

    def reserve(self, key: str, limit: int) -> int:
        """B3-fix2 item 1: the tokens kept free for the Advisor's own calls (team calls never use them)."""
        sizes = self.advisor_sizes.get(key)
        need = int(max(sizes) * ADVISOR_ROOM) if sizes else int(limit * ADVISOR_FIRST_SHARE)
        return min(int(limit * ADVISOR_MAX_SHARE), max(int(limit * PRIORITY_RESERVE), need))

    async def admit(
        self,
        provider: Any,
        tokens: int,
        on_busy: Callable[[str, float], None] | None = None,
        *,
        priority: bool = False,
        local_ok: bool = False,
    ) -> float:
        """Wait (in order, one queue per provider) until the call fits; count it. Returns the seconds waited.
        `on_busy` (else `self.on_busy`) hears of a wait longer than `BUSY_AFTER_S`, before it starts. B2 A5: a
        `priority` call (the Advisor's short reply) has its own queue, ahead of the team's, and may use the reserve.
        B3-fix2 item 1: a call with a local model to go to (`local_ok`) that would wait longer than `TEAM_WAIT_S` (hers:
        `ADVISOR_WAIT_S`) raises `NearLimit` instead of waiting (nothing is counted)."""
        key = self.key(provider)
        if priority:
            sizes = self.advisor_sizes.setdefault(key, deque(maxlen=4))
            sizes.append(tokens)
        locks = self.priority_locks if priority else self.locks
        lock = locks.setdefault(key, asyncio.Lock())
        waited = 0.0
        if priority:
            self.priority_waiting[key] = self.priority_waiting.get(key, 0) + 1
        try:
            async with lock:
                return await self._admit_locked(provider, key, tokens, on_busy, priority, waited, local_ok)
        finally:
            if priority:
                self.priority_waiting[key] -= 1

    async def _admit_locked(
        self,
        provider: Any,
        key: str,
        tokens: int,
        on_busy: Callable[[str, float], None] | None,
        priority: bool,
        waited: float,
        local_ok: bool = False,
    ) -> float:
        told = False
        while True:
            wait = self.wait_for(provider, tokens, priority)
            if not priority and wait <= 0 and self.priority_waiting.get(key, 0) and waited < MAX_WAIT_S:
                wait = 0.05  # B2 A5: the Advisor's call waiting goes first
            if wait <= 0 or waited >= MAX_WAIT_S:
                break
            if local_ok and waited + wait > (ADVISOR_WAIT_S if priority else TEAM_WAIT_S):
                raise NearLimit(f"{key} needs {wait:.1f} s more for room under its per-minute limit")
            step = min(wait, MAX_WAIT_S - waited)
            if not told and (priority or not local_ok) and waited + step > BUSY_AFTER_S:
                # B3-fix2 item 1: a team call with a local model goes there instead: no "the cloud model is busy"
                told = True
                self._busy(provider, step, on_busy)
            await self.sleep(step)
            waited += step
        self.used.setdefault(key, deque()).append((self.clock(), tokens))
        return waited

    def spent(self, provider: Any, estimated: int, actual: int) -> None:
        """The call answered: its real tokens replace the estimate counted when it was admitted."""
        if actual <= 0:
            return
        used = self.used.setdefault(self.key(provider), deque())
        for i in range(len(used) - 1, -1, -1):
            if used[i][1] == estimated:
                used[i] = (used[i][0], actual)
                return
        used.append((self.clock(), actual))

    def refused(self, provider: Any, detail: str, retry_after: float | None = None) -> float | None:
        """A 429 came: learn the limit it states and fill the window (the provider counted more than we did).
        Returns the seconds to wait before the same model can take the call again, or None when unknown."""
        key = self.key(provider)
        limit = stated_limit(detail)
        if limit is not None:
            self.learned[key] = limit
        wait = stated_wait(detail)
        if wait is None:
            wait = retry_after
        known = self.limit(provider)
        if known is not None:
            gap = known - self.in_window(key)
            if gap > 0:
                # the provider counted more than we did: the window is full until its reset (about a minute if unsaid)
                frees = self.clock() + (wait if wait is not None else WINDOW_S) - WINDOW_S
                self.used.setdefault(key, deque()).append((frees, gap))
        return wait

    def _busy(self, provider: Any, seconds: float, on_busy: Callable[[str, float], None] | None = None) -> None:
        notice = on_busy or self.on_busy
        if notice is None:
            return
        try:
            notice(str(getattr(provider, "name", "")), seconds)
        except Exception:  # the notice must never break the call
            from loguru import logger

            logger.exception("The busy notice failed")
