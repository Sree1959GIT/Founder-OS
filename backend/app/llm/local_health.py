"""B4a (design section 4.2), B4-fix1 F6: is the local model off, loading, warming up, ready or slow?

    OFF --/v1/models answers--> LOADING --model listed--> WARMING UP --its first answer--> READY <--> SLOW
     ^                                                                                       |
     +------------------------------ no answer: any state <----------------------------------+

**The watch never disturbs the server** (founder, 27 Dec: with test prompts every 30 s Strata never reached its fast
state, 3.5 s to the first word against 0.5 s). After a load it sends one fixed, very short prompt, once; when that (or
any real call) has answered it sends nothing more: it only looks whether the port is still open. Speed is judged from
the owner's own turns: two slow ones in a row, with nothing else on the GPU, are SLOW; a quick one is READY again. A
slow turn is never "warming up".

`LocalModelHealth` is the state machine: it makes no call itself and takes its clock, so tests need no real time.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from enum import StrEnum
from typing import Any, Protocol

from loguru import logger

from app.llm.base import LLMError

NOT_CHECKED = "not checked yet"
PROBE = "Reply with OK."  # fixed and short: it is read in an instant and pushes no meeting out of the cache
WAIT_S = 180.0  # the longest an agent's call waits for the first answer after a load
LOOK_S = 15.0  # once it answers: how often the watch looks whether the port is still open


class LocalState(StrEnum):
    OFF = "off"
    LOADING = "loading"
    WARMING_UP = "warming_up"
    READY = "ready"
    SLOW = "slow"


ANSWERING = (LocalState.READY, LocalState.SLOW)


class Probed(Protocol):
    model: str
    base_url: str

    async def models(self) -> list[str]: ...

    async def probe(self, prompt: str) -> float | None: ...

    async def listening(self) -> bool: ...


class LocalModelHealth:
    def __init__(self, *, slow_turn_s: float = 2.5, sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep) -> None:
        self.slow_turn_s = slow_turn_s
        self.sleep = sleep
        self.state = LocalState.OFF
        self.detail = NOT_CHECKED
        self.owner_waiting: Callable[[], bool] = lambda: False  # no probe while an owner turn waits
        self.on_answering: Callable[[], None] = lambda: None  # B4b, F10: "My full model is back.", ready or slow
        # F3: were the voice models loaded when it came up? (it takes the GPU memory that is free when it loads)
        self.voice_loaded: Callable[[], bool] = lambda: True
        # B4-fix7 F50 (2 Jan: the warning came with no model loaded in Strata): the model itself, never the window alone
        self.before_voice = False
        self._refused = False  # it is listed, but said at once that it cannot answer: it is not loaded yet
        self._slow_turns = 0
        self._misses = 0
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
        return self.state in (LocalState.WARMING_UP, *ANSWERING)

    # --------------------------------------------------------------------------------------------- the changes
    def _to(self, state: LocalState, detail: str) -> None:
        self.detail = detail
        if state is self.state:
            return
        logger.info("Local model: {} -> {} ({})", self.state.value, state.value, detail)
        was, self.state = self.state, state
        self._changed.set()
        self._changed = asyncio.Event()
        if state in ANSWERING and was not in ANSWERING:
            self._slow_turns = 0
            try:
                self.on_answering()
            except Exception as exc:  # what is said about the model never stops the watch
                logger.opt(exception=exc).warning("Saying that the local model is back failed: {}", exc)

    def gone(self) -> bool:
        """Checked, and off or not loaded: no chat model (a watch that has not looked yet knows nothing)."""
        return self.state in (LocalState.OFF, LocalState.LOADING) and self.detail != NOT_CHECKED

    def no_answer(self, detail: str = "it does not answer") -> None:
        self.before_voice = self._refused = False
        self._to(LocalState.OFF, detail)

    def listed(self, model: str, models: list[str]) -> None:
        """What `/v1/models` said."""
        self._misses = 0
        if model not in models:
            self.before_voice = False
            have = ", ".join(models) or "nothing yet"
            self._to(LocalState.LOADING, f"{model} is not loaded; the server lists: {have}")
        elif self.state in (LocalState.OFF, LocalState.LOADING):
            self.before_voice = not self.voice_loaded()
            self._to(LocalState.WARMING_UP, f"{model} is loaded; waiting for its first answer")

    def answered(self, first_word_s: float | None = None) -> None:
        """Any answer, the probe's or a real call's: it is warm."""
        if self.state not in ANSWERING:
            took = "" if first_word_s is None else f" (first word {first_word_s:.1f} s)"
            self._to(LocalState.READY, f"it answers{took}")

    def live_turn(self, first_word_s: float) -> None:
        """An owner turn's first word, when no other call shared the GPU (a model busy with the team is not slow)."""
        self.answered(first_word_s)
        if first_word_s <= self.slow_turn_s:
            self._slow_turns = 0
            self._to(LocalState.READY, f"first word {first_word_s:.1f} s in the last turn")
            return
        self._slow_turns += 1
        if self._slow_turns >= 2:
            self._to(LocalState.SLOW, f"{first_word_s:.1f} s to the first word in the last turn")

    async def wait_warm(self) -> None:
        """Background work waits here until the model has given its first answer, `WAIT_S` at most."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(WAIT_S):
                while self.state is LocalState.WARMING_UP:
                    await self._changed.wait()

    # --------------------------------------------------------------------------------------------- the watch
    async def step(self, server: Probed) -> float:
        """One look at the server. Returns the seconds until the next one."""
        if self.state in ANSWERING:  # no request at all: a bare connection, closed again
            if await server.listening():
                self._misses = 0
                return LOOK_S
            self._misses += 1
            if self._misses >= 2:  # one more look first: a full machine can miss one
                self.no_answer()
            return 2.0
        try:
            self.listed(server.model, await server.models())
        except LLMError as exc:
            self._misses += 1
            timed_out = "in time" in str(exc)  # busy, perhaps: one more look before it counts as off
            if not timed_out or self._misses >= 2:
                self.no_answer(str(exc))
            return 2.0
        if self.state is not LocalState.WARMING_UP:
            return 2.0
        if self.owner_waiting():
            return 0.5  # his own turn is the first answer
        early = not self.voice_loaded()
        try:
            first = await server.probe(PROBE)
        except LLMError as exc:
            self.detail = f"it does not answer yet: {exc}"
            if "in time" not in str(exc):
                self._refused, self.before_voice = True, False
            return 5.0
        if first is not None:  # None: a real call took its place
            if self._refused:  # loaded since the last look
                self._refused, self.before_voice = False, early
            self.answered(first)
        return 1.0

    async def run(self, server: Probed) -> None:
        while True:
            wait = 5.0
            try:
                wait = await self.step(server)
            except Exception as exc:  # the watch must never stop (PRD R3)
                logger.warning("Local model check failed: {}", exc)
            answering = self.state in ANSWERING
            while wait > 0 and (self.state in ANSWERING) is answering:  # a failed call wakes it early
                await self.sleep(min(wait, 1.0))
                wait -= 1.0
