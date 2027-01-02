"""B4-fix7: the founder's re-test of 2 January on his own model (F50, F52, F53, F28, D1). F51 is in
`test_meeting_replay.py` (his sentences in his order) and `test_replay_script.py` (the replay tool, a slow planner)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.test_meeting_replay import CFO
from tests.test_meeting_replay import finance as finance_fixture
from tests.test_meeting_replay import replay as replay_fixture

finance, replay = finance_fixture, replay_fixture


# --- F52: one discussion, one place on Home ---------------------------------------------------------------------------
def _store(folder: Path | None, *threads: tuple[str, str, str]) -> Any:
    """`threads`: (title, status, the day it was last changed)."""
    from app.conversation.threads import MeetingRef, ThreadStore

    store = ThreadStore(folder)
    for i, (title, status, day) in enumerate(threads):
        thread = store.create(f"{title}?", ["financial_analyst"])
        thread.title, thread.status = title, status
        thread.updated = thread.created = f"{day}T09:00:00+00:00"
        thread.meetings = [MeetingRef(run_id=f"run_{i}", ended="kept")]
        thread.of("financial_analyst").add("found", f"Finding {i}", day)
        store.save(thread, touch=False, retitle=True)
    return store


def test_f52_his_home_of_2_january_shows_each_discussion_once(tmp_path: Path) -> None:
    from app.conversation.threads import ThreadStore

    _store(
        tmp_path,
        ("Hire a part-time CFO", "kept", "2026-12-31"),
        ("Hire a part time CFO", "kept", "2027-01-01"),
        ("Hire a CFO (2)", "kept", "2026-12-30"),
        ("Dubai office (3)", "open", "2026-12-29"),
        ("Raise prices by 10%", "decided", "2026-12-28"),
    )
    store = ThreadStore(tmp_path)  # the app starts again
    store.merge_twins()
    titles = ["Hire a part time CFO", "Hire a CFO", "Dubai office", "Raise prices by 10%"]
    assert [t.title for t in store.all()] == titles
    cfo = store.all()[0]
    assert [m.run_id for m in cfo.meetings] == ["run_0", "run_1"]  # nothing of the older one is lost
    assert [e.text for e in cfo.of("financial_analyst").found] == ["Finding 0", "Finding 1"]
    assert cfo.updated.startswith("2027-01-01") and cfo.created.startswith("2026-12-31")
    assert len(list((tmp_path / "merged").glob("thr_*.json"))) == 1  # set aside, never deleted
    again = ThreadStore(tmp_path)
    assert again.merge_twins() == [] and [t.title for t in again.all()] == titles


def test_f52_two_decisions_stay_two() -> None:
    store = _store(
        None,
        ("Hire a CFO", "kept", "2026-12-31"),
        ("Hire a part-time CFO", "kept", "2026-12-30"),
        ("Dubai office", "kept", "2026-12-29"),
        ("Dubai office (before March)", "kept", "2026-12-28"),
        ("Move from London to Dubai", "kept", "2026-12-27"),
        ("Move from Dubai to London", "kept", "2026-12-26"),
    )
    assert store.merge_twins() == [] and len(store.all()) == 6


@pytest.mark.parametrize(
    "question",
    [
        "Should we hire a part time CFO?",
        "Should we hire a part-time CFO?",
        "Hiring a part-time CFO?",
        "Should we hire a parttime CFO?",
        "Should we hire part-time CFOs?",
    ],
)
@pytest.mark.parametrize("status", ["open", "kept", "proposed", "dropped"])
def test_f52_a_near_identical_title_is_the_same_discussion(question: str, status: str) -> None:
    store = _store(None, ("Hire a part-time CFO", status, "2026-12-31"))
    twin = store.open_twin(question)
    assert twin is not None and twin.title == "Hire a part-time CFO"


@pytest.mark.asyncio
async def test_f52_keep_open_and_continue_come_back_to_the_same_discussion(replay: Any) -> None:
    """Kept with the team's findings, continued in other words, kept again, asked again: one discussion all along."""
    await replay.say(*CFO)
    cfo = await replay.opened()
    await replay.say("Close the meeting", "Keep it open for later")
    for words in ("Continue the part time CFO discussion", "Let's continue hiring a part-time CFO"):
        lines = await replay.say(words)
        assert lines[0][1].startswith(("Back to Hire a part-time CFO", "Welcome back.")), (words, lines)
        assert replay.meeting == cfo, (words, lines)
        await replay.say("Close the meeting", "Keep it open for later")
        assert sorted(replay.titles()) == ["Dubai office (3)", "Hire a part-time CFO"], words


@pytest.mark.asyncio
async def test_f52_one_kept_before_any_team_is_picked_up_by_name(replay: Any) -> None:
    from app.conversation.threads import MeetingRef

    thread = replay.manager.threads.create("Should we hire a part-time CFO?")
    thread.status, thread.later = "kept", True
    replay.manager.threads.save(thread)
    lines = await replay.say("Continue the part-time CFO discussion")
    said = " ".join(t for _w, t in lines)
    assert "Back to Hire a part-time CFO: nothing is decided yet." in said and "So the question" not in said, lines
    await replay.say("Yes", "That's fine")
    run = await replay.opened()
    assert replay.state.thread_id == thread.id and thread.meetings == [MeetingRef(run_id=run, on=thread.meetings[0].on)]
    assert sorted(replay.titles()) == ["Dubai office (3)", "Hire a part-time CFO"]
