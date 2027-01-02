"""Why an answer in the meeting simulator came late: the machine, a blocked backend, or a turn that waited.

`meeting_sim.py` starts its backend through `create_app` here: the app itself, unchanged, with a watcher beside it that
writes to the backend's log. A watcher in the simulator's own process looks at the same moments. Nothing here changes a
count or a limit; the lines go under "Late moments" in the report.

- "machine": this process did not get to run at all. Seen by the simulator and the backend at once: the machine paused.
- "blocked": the backend's event loop was held by the code named (the machine was running).
- "waiting": the simulator had no answer to the owner's turn after `ANSWER_S` and asked the backend (`PATH`) where
  each part of the app was waiting.
"""

from __future__ import annotations

import asyncio
import contextlib
import sys
import threading
import time
import traceback
import urllib.request
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

MARK = "LATE MOMENT"
STEP_S = 0.1
PAUSE_S = 0.8  # this thread asked for 0.1 s of sleep and got this much more
BLOCKED_S = 0.8  # the loop has not run for this long
ANSWER_S = 2.0  # the simulator has heard nothing for this long after an owner turn
PATH = "/stall-watch"


def _short(frames: list[traceback.FrameSummary]) -> str:
    mine = [f for f in frames if "app" in Path(f.filename).parts] or frames
    return " > ".join(f"{Path(f.filename).name}:{f.lineno} {f.name}" for f in mine[-6:])


def waits(task: asyncio.Task[Any]) -> list[traceback.FrameSummary]:
    """The awaits of a task, outermost first (`Task.get_stack` gives only the first)."""
    out: list[traceback.FrameSummary] = []
    at: Any = task.get_coro()
    while at is not None:
        frame = getattr(at, "cr_frame", None) or getattr(at, "gi_frame", None) or getattr(at, "ag_frame", None)
        if frame is not None:
            out.append(traceback.FrameSummary(frame.f_code.co_filename, frame.f_lineno, frame.f_code.co_name))
        at = getattr(at, "cr_await", None) or getattr(at, "gi_yieldfrom", None) or getattr(at, "ag_await", None)
    return out


class StallWatch:
    def __init__(self, say: Callable[[str], None], who: str) -> None:
        self.say, self.who = say, who
        self.beat: float | None = None
        self.loop_thread: int | None = None
        self.unanswered: Callable[[], tuple[float, str, str] | None] = lambda: None  # (seconds, words, backend)
        self._asked = ""
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="stall-watch", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _line(self, text: str) -> None:
        self.say(f"{MARK} {datetime.now():%H:%M:%S.%f}"[:-3] + f" {self.who}: {text}")

    def _run(self) -> None:
        told = False
        last = time.perf_counter()
        while not self._stop.wait(STEP_S):
            now = time.perf_counter()
            gap, last = now - last - STEP_S, now
            if gap > PAUSE_S:
                self._line(f"machine: this process did not run for {gap:.1f} s")
                continue
            self._ask()
            last = time.perf_counter()
            held = now - self.beat if self.beat is not None else 0.0
            if held > BLOCKED_S and not told:
                told = True
                frame = sys._current_frames().get(self.loop_thread or 0)
                where = _short(list(traceback.extract_stack(frame))) if frame is not None else "unknown"
                self._line(f"blocked: the event loop has been held for {held:.1f} s at {where}")
            elif held < BLOCKED_S:
                told = False

    async def beats(self) -> None:
        """Runs on the backend's loop."""
        self.loop_thread = threading.get_ident()
        while True:
            self.beat = time.perf_counter()
            await asyncio.sleep(STEP_S)

    def _ask(self) -> None:
        late = self.unanswered()
        if late is None or late[0] < ANSWER_S or late[1] == self._asked:
            return
        self._asked = late[1]
        try:
            with urllib.request.urlopen(late[2] + PATH, timeout=5) as reply:
                where = reply.read().decode("utf-8")
        except OSError as exc:
            where = f"the backend did not say ({exc})"
        self._line(f"waiting: no answer {late[0]:.1f} s after {late[1]!r}; the backend's tasks: {where}")


def open_tasks() -> str:
    """Where each task of the app is waiting now."""
    found = [waits(t) for t in asyncio.all_tasks()]
    return " | ".join(sorted({_short(f) for f in found if any("app" in Path(x.filename).parts for x in f)}))


def create_app() -> Any:
    from fastapi.responses import PlainTextResponse

    from app.main import create_app as real

    app = real()
    inside = app.router.lifespan_context

    @contextlib.asynccontextmanager
    async def watched(of: Any) -> Any:
        watch = StallWatch(lambda line: print(line, file=sys.stderr, flush=True), "backend")
        beats = asyncio.create_task(watch.beats())
        watch.start()
        try:
            async with inside(of) as state:
                yield state
        finally:
            watch.stop()
            beats.cancel()

    app.router.lifespan_context = watched

    async def where() -> PlainTextResponse:
        return PlainTextResponse(open_tasks())

    app.add_api_route(PATH, where, methods=["GET"], include_in_schema=False)
    return app
