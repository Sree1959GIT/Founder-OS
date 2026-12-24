"""scripts/stall_watch.py: the meeting simulator says why a line came late (Windows CI, 24 Dec: 3.5 s, once)."""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from stall_watch import MARK, StallWatch, open_tasks


async def _watched(work) -> list[str]:  # type: ignore[no-untyped-def]
    lines: list[str] = []
    watch = StallWatch(lines.append, "test")
    beats = asyncio.create_task(watch.beats())
    watch.start()
    try:
        await asyncio.sleep(0.2)
        await work()
        await asyncio.sleep(0.2)
    finally:
        watch.stop()
        beats.cancel()
    assert all(line.startswith(MARK) for line in lines)
    return lines


@pytest.mark.asyncio
async def test_a_blocked_loop_is_named_with_its_place() -> None:
    async def holds_the_loop() -> None:
        time.sleep(1.6)

    lines = await _watched(holds_the_loop)
    assert any("blocked:" in x and "holds_the_loop" in x for x in lines), lines


@pytest.mark.asyncio
async def test_the_open_tasks_say_where_they_wait() -> None:
    from app.voice import session as app_module

    code = "import asyncio\nasync def slow_model():\n    await asyncio.sleep(5)\n"
    code += "async def turn():\n    await slow_model()\n"
    space: dict[str, object] = {}
    exec(compile(code, app_module.__file__, "exec"), space)  # as if it were the app's own code
    task = asyncio.create_task(space["turn"]())  # type: ignore[operator]
    await asyncio.sleep(0.05)
    try:
        assert "turn > session.py:3 slow_model" in open_tasks()
    finally:
        task.cancel()


@pytest.mark.asyncio
async def test_a_late_answer_is_asked_about_once() -> None:
    lines: list[str] = []
    watch = StallWatch(lines.append, "test")
    watch.unanswered = lambda: (2.5, "meeting 1 turn 2: Hello", "http://127.0.0.1:9")  # nothing listens there
    watch._ask()
    watch._ask()
    assert len(lines) == 1 and "no answer 2.5 s after 'meeting 1 turn 2: Hello'" in lines[0], lines
