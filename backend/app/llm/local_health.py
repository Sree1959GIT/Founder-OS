"""B4a (design section 4.2): is the local model off, loading, warming up, ready or slow?

Strata calibrates after each load and is slow until it has finished, so "it answers" is not "it is ready". A fixed
prompt is sent again and again, one word out: when its repeat comes back quickly the cache works and the model is
ready. READY can be lost: two slow owner turns in a row mean that Strata probably loaded the model again.

    OFF --/v1/models answers--> LOADING --model listed--> WARMING UP --two good probes--> READY
     ^                                                        |                             |
     |                                                        +--3 min, still slow--> SLOW  |
     +---------------- no answer ------------------ any state <--two slow live turns--------+

`LocalModelHealth` is the state machine: it makes no call itself and takes its clock, so tests need no real time.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from enum import StrEnum
from typing import Any, Protocol

from loguru import logger

from app.llm.base import LLMError

PROBE_SENTENCE = "The team reviews cash, costs, hiring, customers and open risks before it decides anything. "
NOT_CHECKED = "not checked yet"
PROBE_WORDS = 1500  # about 2,000 tokens


class LocalState(StrEnum):
    OFF = "off"
    LOADING = "loading"
    WARMING_UP = "warming_up"
    READY = "ready"
    SLOW = "slow"


class Probed(Protocol):
    model: str
    base_url: str

    async def models(self) -> list[str]: ...

    async def probe(self, prompt: str) -> float | None: ...


class LocalModelHealth:
    def __init__(
        self,
        *,
        good_s: float = 0.4,
        good_share: float = 0.5,
        slow_after_s: float = 180.0,
        slow_turn_s: float = 2.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    ) -> None:
        self.good_s, self.good_share = good_s, good_share
        self.slow_after_s, self.slow_turn_s = slow_after_s, slow_turn_s
        self.clock, self.sleep = clock, sleep
        self.state = LocalState.OFF
        self.detail = NOT_CHECKED
        self.cold_s: float | None = None  # the first word of this warm-up's first (cold) probe
        self.last_probe_s: float | None = None
        self.owner_waiting: Callable[[], bool] = lambda: False  # no probe while an owner turn waits
        self.on_ready: Callable[[], None] = lambda: None  # B4b: "My full model is back."
        self._good = 0
        self._slow_turns = 0
        self._misses = 0
        self._since = 0.0
        self._prompt = ""
        self._changed = asyncio.Event()

    # --------------------------------------------------------------------------------------------- what is said
    def badge_word(self, label: str) -> str:
        return {
            LocalState.OFF: "model off",
            LocalState.LOADING: "loading",
            LocalState.WARMING_UP: "warming up",
            LocalState.READY: label,
            LocalState.SLOW: f"{label} · slow",
        }[self.state]

    @property
    def usable(self) -> bool:
        return self.state in (LocalState.WARMING_UP, LocalState.READY, LocalState.SLOW)

    # --------------------------------------------------------------------------------------------- the changes
    def _to(self, state: LocalState, detail: str) -> None:
        self.detail = detail
        if state is self.state:
            return
        logger.info("Local model: {} -> {} ({})", self.state.value, state.value, detail)
        self.state = state
        self._changed.set()
        self._changed = asyncio.Event()
        if state is LocalState.READY:
            try:
                self.on_ready()
            except Exception as exc:  # what is said about the model never stops the watch
                logger.opt(exception=exc).warning("Saying that the local model is ready failed: {}", exc)

    def gone(self) -> bool:
        """Checked, and off or not loaded: no chat model (a watch that has not looked yet knows nothing)."""
        return self.state in (LocalState.OFF, LocalState.LOADING) and self.detail != NOT_CHECKED

    def _warm_up(self, detail: str) -> None:
        self._good, self._slow_turns, self.cold_s = 0, 0, None
        self._since = self.clock()
        # new first words each time: the first probe of a warm-up is always cold, also when the app was restarted and
        # the server still remembers the last one
        self._prompt = f"[{uuid.uuid4().hex[:8]}] " + PROBE_SENTENCE * (PROBE_WORDS // len(PROBE_SENTENCE.split()))
        self._to(LocalState.WARMING_UP, detail)

    def no_answer(self, detail: str = "it does not answer") -> None:
        self._to(LocalState.OFF, detail)

    def listed(self, model: str, models: list[str]) -> None:
        """What `/v1/models` said."""
        self._misses = 0
        if model not in models:
            have = ", ".join(models) or "nothing yet"
            self._to(LocalState.LOADING, f"{model} is not loaded; the server lists: {have}")
        elif self.state in (LocalState.OFF, LocalState.LOADING):
            self._warm_up(f"{model} is loaded and calibrating")

    def probed(self, first_word_s: float) -> None:
        """One probe's first word. Good: at most `good_s`, and at most `good_share` of the cold one (so the cache
        works). A PC whose cold probe is already within `good_s` has nothing left to wait for."""
        if self.state not in (LocalState.WARMING_UP, LocalState.SLOW):
            return
        self.last_probe_s = first_word_s
        if self.cold_s is None:
            self.cold_s = first_word_s
            return
        cached = first_word_s <= self.good_share * self.cold_s or self.cold_s <= self.good_s
        self._good = self._good + 1 if first_word_s <= self.good_s and cached else 0
        if self._good >= 2:
            self._to(LocalState.READY, f"first word {self.cold_s:.2f} s cold, {first_word_s:.2f} s cached")
        elif self.state is LocalState.WARMING_UP and self.clock() - self._since >= self.slow_after_s:
            self._to(LocalState.SLOW, f"still {first_word_s:.1f} s to the first word after {self.slow_after_s:.0f} s")

    def live_turn(self, first_word_s: float) -> None:
        """An owner turn's first word, when no other call shared the GPU."""
        if self.state is not LocalState.READY:
            return
        self._slow_turns = self._slow_turns + 1 if first_word_s > self.slow_turn_s else 0
        if self._slow_turns >= 2:
            self._warm_up("two slow turns in a row: the model was probably loaded again")

    async def wait_warm(self) -> None:
        """Background work waits here while the model warms up (it ends in READY, SLOW or OFF, never for ever)."""
        while self.state is LocalState.WARMING_UP:
            await self._changed.wait()

    # --------------------------------------------------------------------------------------------- the watch
    async def step(self, server: Probed) -> float:
        """One look at the server. Returns the seconds until the next one."""
        try:
            self.listed(server.model, await server.models())
        except LLMError as exc:
            self._misses += 1
            timed_out = "in time" in str(exc)  # busy with an answer, perhaps: one more look before it counts as off
            if not timed_out or self._misses >= 2:
                self.no_answer(str(exc))
            return 3.0
        if self.state in (LocalState.OFF, LocalState.LOADING):
            return 3.0
        if self.state is LocalState.READY:
            return 15.0
        if self.owner_waiting():
            return 0.5
        try:
            first = await server.probe(self._prompt)
        except LLMError as exc:
            self.detail = f"the probe failed: {exc}"
            if self.state is LocalState.WARMING_UP and self.clock() - self._since >= self.slow_after_s:
                self._to(LocalState.SLOW, self.detail)
            return 3.0
        if first is not None:
            self.probed(first)
        return 30.0 if self.state is LocalState.SLOW and not self._good else 1.0

    async def run(self, server: Probed) -> None:
        while True:
            wait = 5.0
            try:
                wait = await self.step(server)
            except Exception as exc:  # the watch must never stop (PRD R3)
                logger.warning("Local model check failed: {}", exc)
            await self.sleep(wait)
