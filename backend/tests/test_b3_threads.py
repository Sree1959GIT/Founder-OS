"""B3 Part A: threads (design part 4, MEETING_SPEC §11.47, 11.48). Fake providers only, never a real key.

A thread is one topic over days, saved in data/<ws>/threads/<id>.json. Home offers "Continue a discussion"; a new topic
is matched against the open and kept threads and she asks once; a restart keeps it all.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.conversation.threads import ThreadStore, TopicThread, match, short_title
from app.main import create_app
from app.voice import boardroom
from tests.test_fix_round11 import settled
from tests.test_m7g2b import finance as finance_fixture
from tests.test_meeting_golden import DEEPER, golden, meeting, said_after, texts
from tests.test_meeting_golden import say as typed

finance = finance_fixture
ASKS = "We've been discussing Dubai office and you kept it open. Pick that up, or is this new?"


# --- the store ------------------------------------------------------------------------------------------------------
def test_a1_a_thread_is_saved_as_its_own_file_and_read_back(tmp_path: Path) -> None:
    store = ThreadStore(tmp_path)
    thread = store.create("Should we open an office in Dubai?", ["financial_analyst"])
    thread.of("financial_analyst").add("found", "The remote rep costs $11,923.62 a month.")
    thread.status = "kept"
    store.save(thread)
    saved = json.loads((tmp_path / f"{thread.id}.json").read_text(encoding="utf-8"))
    assert saved["title"] == "Dubai office" and saved["status"] == "kept"
    again = ThreadStore(tmp_path).get(thread.id)  # a fresh store: as after a restart
    assert again is not None and again.memory["financial_analyst"].found[0].text.startswith("The remote rep")
    assert not list(tmp_path.glob("*.tmp"))  # written atomically


def test_a1_threads_are_listed_newest_first(tmp_path: Path) -> None:
    store = ThreadStore(tmp_path)
    old = store.create("Should we open an office in Dubai?")
    old.updated = "2026-12-01T10:00:00+00:00"
    (tmp_path / f"{old.id}.json").write_text(old.model_dump_json(), encoding="utf-8")  # as saved on 1 Dec
    new = store.create("Should we hire a CFO?")
    assert [t.id for t in ThreadStore(tmp_path).all()][:1] == [new.id]


@pytest.mark.parametrize(
    ("question", "same"),
    [
        ("Should we open a sales office in Dubai?", True),
        ("What about a Dubai pilot before March?", True),
        ("Should we hire a CFO?", False),  # the founder's checklist: never merged into Dubai
        ("What's our runway?", False),
    ],
)
def test_a3_a_new_topic_is_matched_against_the_open_and_kept_threads(question: str, same: bool) -> None:
    dubai = TopicThread(title="Dubai office", question="Should we open an office in Dubai?", status="kept")
    assert (match([dubai], question) is dubai) is same


def test_a3_a_decided_or_dropped_thread_is_never_matched() -> None:
    for status in ("decided", "dropped"):
        thread = TopicThread(title="Dubai office", question="Should we open an office in Dubai?", status=status)
        assert match([thread], "Should we open a sales office in Dubai?") is None


def test_a1_short_titles() -> None:
    assert short_title("Should we open an office in Dubai?") == "Dubai office"
    assert short_title("Should we hire a CFO?") == "Hire a CFO"  # B3-fix item 15: no asking words


# --- the journey ----------------------------------------------------------------------------------------------------
async def _kept_dubai(finance: Any, folder: Path) -> None:
    """Day 1: the Dubai meeting, parked (kept open), then the app closes."""
    session, wire, manager, _ = golden(finance)
    manager.threads = ThreadStore(folder)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        await typed(session, "Let's park it")
        await said_after(wire, 0, lambda t: t.endswith(boardroom.THANKS), 15)
        await settled(wire, session)
    finally:
        await session.close()


async def _restarted(finance: Any, folder: Path) -> tuple[Any, Any, Any]:
    session, wire, manager, _ = golden(finance)
    manager.threads = ThreadStore(folder)  # a new server process reads the same folder
    await session.start()
    await asyncio.sleep(0.05)
    return session, wire, manager


async def _turn(session: Any, wire: Any, text: str) -> list[str]:
    mark = len(texts(wire))
    await typed(session, text)
    await asyncio.sleep(0.5)
    await settled(wire, session)
    return texts(wire)[mark:]


@pytest.mark.asyncio
async def test_a1_a_kept_meeting_leaves_a_thread_with_where_it_stands(finance: Any, tmp_path: Path) -> None:
    await _kept_dubai(finance, tmp_path)
    [thread] = ThreadStore(tmp_path).all()
    assert thread.status == "kept" and thread.meetings[-1].ended == "kept"
    assert thread.stands.startswith("the team leaned towards Travel-led pilot")
    assert {"financial_analyst", "market_scout", "devils_advocate"} <= set(thread.team)
    assert thread.introduced == [] or set(thread.introduced) <= set(thread.team)
    assert thread.memory["financial_analyst"].found  # B1: each agent's own findings
    assert thread.result is not None and thread.plan is not None  # to continue after a restart


@pytest.mark.asyncio
async def test_a2_continue_a_discussion_after_a_restart(finance: Any, tmp_path: Path) -> None:
    """The next day (a new server process): Home offers the thread; Continue re-seats the team with no introductions,
    says in one sentence where it stands and starts from the open items."""
    await _kept_dubai(finance, tmp_path)
    session, wire, manager = await _restarted(finance, tmp_path)
    try:
        assert manager.home_offer().startswith("Continue a discussion, or start something new? We kept Dubai office")
        mark = len(wire.of("say"))
        said = await _turn(session, wire, "Continue a discussion")
        line = next(t for t in said if t.startswith("Back to Dubai office:"))
        assert "the team leaned towards Travel-led pilot" in line and line.endswith("Shall we start there?"), line
        assert "Still open:" in line
        assert not any(m.get("intro") for m in wire.of("say")[mark:])  # no introductions
        turn = next(m for m in wire.of("turn") if m["text"] == "Continue a discussion")
        assert turn["outcome"]["go_to"] == "boardroom" and turn["outcome"]["meeting"] == "open"
        state = manager.session(session.session_id)
        assert state.floor.in_meeting and set(state.floor.seats() or []) >= {"financial_analyst", "market_scout"}
        # "Shall we start there?": a yes gives the open item (the costs) to the agent it belongs to, never "Sorry, I
        # missed that" (simulator b3_next_day, 19:1x UTC)
        mark = len(wire.of("say"))
        said = await _turn(session, wire, "Yes, let's start there.")
        george = [m["text"] for m in wire.of("say")[mark:] if m.get("speaker") == "financial_analyst"]
        assert george and not any("missed that" in t for t in said), said
        assert george[0].startswith("On ") and " I said " in george[0], george  # from his memory, with the date
        said = await _turn(session, wire, "What did we decide last time about Dubai?")
        assert any(t.startswith("We haven't decided yet: on ") for t in said), said  # the chair answers at the table
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_a2_continue_names_the_thread(finance: Any, tmp_path: Path) -> None:
    await _kept_dubai(finance, tmp_path)
    session, wire, _manager = await _restarted(finance, tmp_path)
    try:
        said = await _turn(session, wire, "Let's continue the Dubai office")
        assert any(t.startswith("Back to Dubai office:") for t in said), said
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_a3_she_asks_once_and_a_new_topic_stays_new(finance: Any, tmp_path: Path) -> None:
    await _kept_dubai(finance, tmp_path)
    session, wire, manager = await _restarted(finance, tmp_path)
    try:
        said = await _turn(session, wire, "Should we open a sales office in Dubai?")
        assert said == [ASKS], said
        said = await _turn(session, wire, "It's new.")
        assert any(t.endswith(DEEPER) for t in said), said  # its own journey, never merged
        assert ASKS not in said
        assert manager.session(session.session_id).thread_id is None  # a new thread when its meeting opens
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_a3_pick_that_up_continues_the_thread(finance: Any, tmp_path: Path) -> None:
    await _kept_dubai(finance, tmp_path)
    session, wire, _manager = await _restarted(finance, tmp_path)
    try:
        assert await _turn(session, wire, "Should we run a Dubai pilot before March?") == [ASKS]
        said = await _turn(session, wire, "Pick that up.")
        assert any(t.startswith("Back to Dubai office:") for t in said), said
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_a3_an_unrelated_topic_is_not_asked_about(finance: Any, tmp_path: Path) -> None:
    await _kept_dubai(finance, tmp_path)
    session, wire, _manager = await _restarted(finance, tmp_path)
    try:
        said = await _turn(session, wire, "Should we hire a CFO?")
        assert not any("We've been discussing" in t for t in said), said
    finally:
        await session.close()


# --- the API --------------------------------------------------------------------------------------------------------
@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings)) as c:
        yield c


def test_a4_the_threads_api(client: TestClient) -> None:
    manager = client.app.state.conversation  # type: ignore[attr-defined]
    thread = manager.threads.create("Should we open an office in Dubai?", ["financial_analyst"])
    thread.status, thread.stands = "decided", "the team leaned towards Travel-led pilot"
    thread.decision, thread.memos = "Go with Travel-led pilot.", ["decisions/2026-12-14-dubai.md"]
    manager.threads.save(thread)
    body = client.get("/api/threads").json()
    [row] = body["threads"]
    assert row["title"] == "Dubai office" and row["status"] == "decided"
    assert row["line"].startswith("Decided on ") and row["line"].endswith("Go with Travel-led pilot.")
    assert row["memos"] == ["decisions/2026-12-14-dubai.md"]
    assert body["offer"] == ""  # a decided thread is not offered on Home


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["Yes", "It's new."])
async def test_a3_on_home_her_thread_question_follows_the_sum_up_and_is_asked_once(
    finance: Any, tmp_path: Path, answer: str
) -> None:
    """Simulator b3_thread_match (19:0x UTC): on Home the sum-up hid her thread question, so a later "Yes" picked the
    Dubai thread up unasked (a silent merge). Now the question is said with the sum-up. B4-fix3 F18 ("ask once at most",
    31 Dec): a plain yes to it picks the thread up, aloud ("Back to …"), and is never asked again; "It's new." offers
    the deeper look without restating the question."""
    await _kept_dubai(finance, tmp_path)
    session, wire, manager, _ = golden(finance)
    manager.threads = ThreadStore(tmp_path)
    manager.converse = True
    await session.start()
    try:
        first = await _turn(session, wire, "Should we open an office in Dubai?")
        assert any("We looked at Dubai office on" in t for t in first), first  # C1: the workspace fact
        await _turn(session, wire, "Our clients there keep asking for local support")
        said = await _turn(session, wire, "We'd want it running before March")
        assert said == [f"Sounds like the real question is whether to open an office in Dubai before March. {ASKS}"]
        said = await _turn(session, wire, answer)
        if answer == "Yes":
            assert said[0].startswith("Back to Dubai office"), said
            assert manager.session(session.session_id).floor.in_meeting
            return
        # B3-fix5 C4: she names the new discussion at once (its own title), then the offer; never the question again
        assert said[0] == "Okay, a new discussion: Dubai office (before March).", said
        assert said[-1] == "Want a deeper look? I can have the team work on it.", said
        assert not any(t.startswith("Sounds like") for t in said), said
    finally:
        await session.close()
