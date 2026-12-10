"""F117/F118 (founder test 7 Dec on becb5a3): the boardroom went silent after the team finished.

Meeting records store their options as plain strings (`MeetingRecord.options: list[str]`), but the memory layer read
them as dicts (`o.get("label")`), so `AdvisorBrain.layers` raised inside `_route` and every owner turn died with no
reply. These tests replay that on a workspace that already holds records written by the current code.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from app.conversation.record import MeetingRecord
from app.knowledge.layers import AdvisorBrain
from app.knowledge.memory import MeetingMemory
from app.knowledge.retrieval import FakeRetriever, Snippet
from app.voice import boardroom
from tests.test_m7g2b import finance as finance_fixture
from tests.test_meeting_golden import golden, said_after, say, texts
from tests.test_spec12_golden import JOURNEY, to_the_boardroom, with_router
from tests.test_voice_round2 import wait_for

finance = finance_fixture


def written_record(folder: Path, objective: str, day: int) -> Path:
    """A record exactly as the current code writes it: options are strings, talk is a list of dicts."""
    record = MeetingRecord(
        meeting_id=f"run-{day}",
        objective=objective,
        started=datetime(2026, 12, day, 9, 0, tzinfo=UTC),
        folder=folder,
    )
    record.options = ["Open in Dubai now (cost 1.2m)", "A travel-led pilot", "Wait a quarter"]
    record.leading = "A travel-led pilot"
    record.note("founder", "I'd rather not hire before we have a client there.")
    record.note("finance_analyst", "Shall I model a smaller team?")
    record.save()
    paths = record.paths()
    assert paths is not None
    return paths[0]


def test_memory_reads_records_whose_options_are_strings(tmp_path: Path) -> None:
    written_record(tmp_path, "Should we open an office in Dubai?", 6)
    snippets = MeetingMemory(tmp_path).recall("open an office in Dubai")
    assert snippets
    assert "Options: Open in Dubai now (cost 1.2m); A travel-led pilot; Wait a quarter." in snippets[0].text
    assert "I'd rather not hire" in snippets[0].text


def test_memory_reads_both_option_shapes_and_odd_talk(tmp_path: Path) -> None:
    import json

    rec = {
        "objective": "Dubai office",
        "options": [{"label": "Pilot"}, {"name": "Wait"}, "Open now", None, 7],
        "talk": ["a stray line", {"speaker": "founder", "text": "I prefer a pilot."}, None],
    }
    (tmp_path / "2026-12-06-dubai-office.json").write_text(json.dumps(rec), encoding="utf-8")
    (tmp_path / "2026-12-05-broken.json").write_text("[1, 2]", encoding="utf-8")  # not an object: skipped
    text = MeetingMemory(tmp_path).recall("Dubai office")[0].text
    assert "Options: Pilot; Wait; Open now." in text
    assert "I prefer a pilot." in text


class _Broken:
    def search(self, query: str, k: int = 3) -> list[Snippet]:
        raise RuntimeError("index gone")

    def recall(self, query: str, k: int = 2) -> list[Snippet]:
        raise AttributeError("'str' object has no attribute 'get'")


def test_layers_never_raise_a_broken_layer_is_left_out(tmp_path: Path) -> None:
    memo = Snippet(text="Dubai pilot.", source="decisions/d.md", title="Dubai memo", date="2026-12-06")
    layers = AdvisorBrain(FakeRetriever([memo]), _Broken(), tmp_path).layers("Dubai")  # type: ignore[arg-type]
    assert layers.knowledge and not layers.memory
    layers = AdvisorBrain(_Broken(), MeetingMemory(tmp_path), tmp_path).layers("Dubai")  # type: ignore[arg-type]
    assert not layers.knowledge


async def test_a_crash_inside_a_turn_still_gets_a_spoken_line(finance: Any) -> None:
    session, wire, manager, _voices = golden(finance, "always")

    async def boom(*args: Any, **kwargs: Any) -> Any:
        raise AttributeError("'str' object has no attribute 'get'")

    manager._turn = boom  # type: ignore[method-assign]
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, "What did we decide?")
        await said_after(wire, 0, lambda t: t == manager.RECOVERY, 10)
    finally:
        await session.close()


@pytest.mark.parametrize("policy", ["always", "cloud_only"])
async def test_f118_meeting_on_a_workspace_with_records_presents_and_answers(
    finance: Any, policy: str, tmp_path: Path
) -> None:
    """The founder's 7 Dec run: earlier records on disk, the team runs, the findings round starts, and the owner's
    turns after it are answered (the record written during this meeting is read back by the memory too)."""
    folder = tmp_path / "meetings"
    written_record(folder, "Should we open an office in Dubai?", 6)
    session, wire, manager, _voices = golden(finance, policy)
    manager.meetings_dir = folder
    manager.brain = AdvisorBrain(None, MeetingMemory(folder), tmp_path)
    with_router(manager, {**JOURNEY, "I agree": {"action": "agree_team"}})
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await to_the_boardroom(session, wire, manager)
        await said_after(wire, 0, lambda t: t == boardroom.CONCUR_ASK, 60)  # the agenda started
        assert len(list(folder.glob("*.json"))) == 2  # this meeting's record is on disk beside the earlier one
        mark = len(texts(wire))
        await say(session, "I agree")
        await said_after(wire, mark, lambda t: t.endswith(boardroom.DECIDE_ASK), 30)
        mark = len(texts(wire))
        await say(session, "What did the Finance Analyst find?")
        await wait_for(lambda: len(texts(wire)) > mark, 15)
        assert manager.RECOVERY not in texts(wire)
    finally:
        await session.close()


async def test_a_crash_in_the_voice_turn_still_gets_a_spoken_line(finance: Any) -> None:
    session, wire, manager, _voices = golden(finance, "always")

    async def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("voice bug")

    session._spec11_outcome = boom  # type: ignore[method-assign]
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, "What did we decide?")
        await said_after(wire, 0, lambda t: t == manager.RECOVERY, 10)
    finally:
        await session.close()
