"""Who goes first on the local model (M7h-lite item 9; B4-fix1, the live-turn-first rule in its small form).

Strata answers one request at a time. Three ranks share it:

- LIVE: the owner has just spoken and waits (`OWNER_TURN`: the understanding step, her words for the reply);
- ASKED: work he waits for in the room (`ASKED`: a one-to-one answer, a look-up, the plan of a team);
- WORK: the team in the background.

A better rank never waits for a worse one: on a model that frees itself when a request is cut (Strata, about 0.5 s
measured), running calls of a worse rank are cut and start again when the better ones are done; new ones wait. Where a
cut frees nothing for sure (Ollama), a running call finishes, as before: only new agent calls wait for the owner's.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from enum import IntEnum
from typing import Any, TypeVar

from loguru import logger

from app.llm.base import Message, StreamChunk

OWNER_TURN: contextvars.ContextVar[bool] = contextvars.ContextVar("owner_turn", default=False)
ASKED: contextvars.ContextVar[bool] = contextvars.ContextVar("asked", default=False)
LINGER_S = 0.4  # an owner turn often makes two calls: cut work does not start again in the gap between them
GO_ON = (
    "You were cut off after the words above. Go on with the next sentence, in the same style. "
    "Do not repeat anything and do not mention the interruption."
)
T = TypeVar("T")


class Rank(IntEnum):
    LIVE = 0
    ASKED = 1
    WORK = 2


def rank_now() -> Rank:
    return Rank.LIVE if OWNER_TURN.get() else Rank.ASKED if ASKED.get() else Rank.WORK


@dataclass(eq=False)
class _Call:
    rank: Rank
    task: asyncio.Task[Any]
    cut: bool = False


HOLD = 240  # characters held back at most: a list or a table without full stops is passed on at a word


def _whole_sentences(text: str) -> int:
    """How much of `text` is finished sentences: only that is passed on, so a cut never leaves half a sentence."""
    ends = [i + 1 for i, c in enumerate(text[:-1]) if c in ".!?\n" and (c == "\n" or text[i + 1].isspace())]
    if ends:
        return ends[-1]
    return text.rfind(" ") + 1 if len(text) > HOLD else 0


class LocalGate:
    def __init__(self) -> None:
        self._want = dict.fromkeys(Rank, 0)  # calls of each rank waiting or running
        self._running: list[_Call] = []
        self._changed = asyncio.Event()
        self._free_at = 0.0  # when the last LIVE call ended, plus `LINGER_S`
        self.cuts = 0

    @property
    def owner(self) -> int:
        """Owner turns waiting for the local model, or being answered by it."""
        return self._want[Rank.LIVE]

    @property
    def working(self) -> bool:
        """The team, or an agent he asked, needs the model now."""
        return bool(self._want[Rank.ASKED] or self._want[Rank.WORK])

    def _wake(self) -> None:
        self._changed.set()
        self._changed = asyncio.Event()

    @contextlib.asynccontextmanager
    async def _in_line(self, rank: Rank) -> AsyncIterator[None]:
        self._want[rank] += 1
        try:
            yield
        finally:
            self._want[rank] -= 1
            if rank is Rank.LIVE:
                self._free_at = time.perf_counter() + LINGER_S
            self._wake()

    async def _turn(self, rank: Rank, cuttable: bool) -> None:
        """Wait until nothing better waits or runs."""
        while True:
            changed = self._changed
            better = [r for r in Rank if r < rank and (cuttable or r is Rank.LIVE)]
            if any(self._want[r] for r in better):
                await changed.wait()
                continue
            pause = self._free_at - time.perf_counter() if cuttable and rank is not Rank.LIVE else 0.0
            if pause <= 0:
                return
            await asyncio.sleep(pause)

    def _cut_worse(self, rank: Rank) -> None:
        for call in self._running:
            if call.rank > rank and not call.cut:
                call.cut = True
                call.task.cancel()
                self.cuts += 1
                logger.debug("Local model: a {} call is cut for a {} one", call.rank.name, rank.name)

    async def run(self, call: Callable[[], Awaitable[T]], *, cuttable: bool, rank: Rank | None = None) -> T:
        """`call()` when it is its turn. Cut for a better one, it is made again afterwards; the caller only waits."""
        rank = rank_now() if rank is None else rank
        async with self._in_line(rank):
            if cuttable:
                self._cut_worse(rank)
            while True:
                await self._turn(rank, cuttable)
                running = _Call(rank, asyncio.ensure_future(call()))
                if cuttable:
                    self._running.append(running)
                try:
                    return await running.task
                except asyncio.CancelledError:
                    current = asyncio.current_task()
                    if running.cut and running.task.cancelled() and not (current and current.cancelling()):
                        continue
                    raise
                finally:
                    if cuttable:
                        self._running.remove(running)
                    if not running.task.done():  # the caller itself was cancelled: the request ends with it
                        running.task.cancel()
                        with contextlib.suppress(asyncio.CancelledError, Exception):
                            await running.task

    async def stream(
        self,
        open_stream: Callable[[list[Message]], Awaitable[AsyncIterator[StreamChunk]]],
        messages: list[Message],
        *,
        rank: Rank | None = None,
    ) -> AsyncIterator[StreamChunk]:
        """A streamed answer on a model that can be cut, passed on in whole sentences. After a cut it goes on with the
        next sentence: what has been passed on (and perhaps said aloud) stands."""
        given = ""

        async def read(queue: asyncio.Queue[StreamChunk], payload: list[Message]) -> None:
            chunks = await open_stream(payload)
            try:
                async for chunk in chunks:
                    queue.put_nowait(chunk)
            finally:
                close = getattr(chunks, "aclose", None)
                if close is not None:
                    await close()

        rank = rank_now() if rank is None else rank
        async with self._in_line(rank):
            self._cut_worse(rank)
            while True:
                await self._turn(rank, True)
                payload = [*messages, Message.assistant(given.strip()), Message.user(GO_ON)] if given else messages
                queue: asyncio.Queue[StreamChunk] = asyncio.Queue()
                running = _Call(rank, asyncio.ensure_future(read(queue, payload)))
                self._running.append(running)
                held, joint = "", " " if given and not given[-1].isspace() else ""
                try:
                    while True:
                        if queue.empty() and not running.task.done():
                            getter = asyncio.ensure_future(queue.get())
                            await asyncio.wait({getter, running.task}, return_when=asyncio.FIRST_COMPLETED)
                            if not getter.done():
                                getter.cancel()
                                continue
                            chunk = getter.result()
                        elif not queue.empty():
                            chunk = queue.get_nowait()
                        else:
                            break
                        if running.cut:
                            break
                        if chunk.done:
                            rest = joint + held + chunk.delta if held or chunk.delta else ""
                            given += rest
                            done = chunk.completion
                            if done is not None and payload is not messages:
                                done = done.model_copy(update={"text": given.strip()})
                            yield chunk.model_copy(update={"delta": rest, "completion": done})
                            return
                        held += chunk.delta
                        # the owner's own answer is never cut, so nothing of it is held back
                        ready = len(held) if rank is Rank.LIVE else _whole_sentences(held)
                        if ready:
                            piece, held = joint + held[:ready], held[ready:]
                            joint = ""
                            given += piece
                            yield StreamChunk(delta=piece)
                    if not running.cut:
                        await running.task  # its error, if it had one
                        return
                finally:
                    self._running.remove(running)
                    if not running.task.done():
                        running.task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await running.task
