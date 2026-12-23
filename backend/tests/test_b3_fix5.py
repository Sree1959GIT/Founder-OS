"""B3-fix5: the last B3 record bugs of the founder's live test on 17 Dec (real qwen3:8b, Local only, head 59bf965).
Fake providers only, never a real key. Each test fails on 59bf965 unless it is marked as a guard. Items in HANDOVER
("B3-fix5: Founder feedback").
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from tests.test_m7g2b import finance as finance_fixture

finance = finance_fixture

BROKEN = "Go ahead with sorry I didn't"  # the 17 Dec thread title
MIXUP = "It seems like there was a mix-up in your message. Could you say which discussion you mean?"


def _qwen_mixup(manager: Any) -> None:
    """The local model as on 17 Dec: a line it cannot place gets its own "mix-up" chat reply."""
    from app.conversation.intent import IntentRouter
    from app.conversation.manager import named_in
    from app.llm.fake import FakeProvider

    qwen = FakeProvider(intent_json=json.dumps({"action": "chat", "reply": MIXUP, "decision": "", "confidence": 0.9}))
    manager.router = IntentRouter(lambda: qwen, 4.0, find=named_in)
    manager.converse = True


async def _kept_with_title(finance: Any, folder: Path, title: str) -> str:
    """Day 1: the Dubai meeting kept open, its title then broken (as on 17 Dec), with an open item for George."""
    from app.conversation.threads import ThreadStore
    from tests.test_b3_threads import _kept_dubai

    await _kept_dubai(finance, folder)
    store = ThreadStore(folder)
    [thread] = store.all()
    thread.title = title
    thread.open_items = ["the costs"]
    thread.owners = {"the costs": "financial_analyst"}
    store.save(thread, retitle=True)
    return thread.id


# --- C2: the Home card opens a thread by its id ------------------------------------------------------------------
@pytest.mark.asyncio
async def test_c2_the_card_opens_the_thread_by_its_id_whatever_its_title(finance: Any, tmp_path: Path) -> None:
    """17 Dec: the card sent "Let's continue Go ahead with sorry I didn't" as words; the model answered "It seems like
    there was a mix-up in your message…" three times and the opening never ran. Now the card sends the thread's id:
    the opening is said, the app moves to the boardroom and "Yes, let's start there." goes to the owner."""
    from tests.test_b3_threads import _restarted
    from tests.test_fix_round11 import settled
    from tests.test_meeting_golden import says

    thread_id = await _kept_with_title(finance, tmp_path, BROKEN)
    session, wire, manager = await _restarted(finance, tmp_path)
    _qwen_mixup(manager)
    try:
        mark = len(says(wire))
        await session.control({"type": "open_thread", "id": thread_id})
        await asyncio.sleep(0.5)
        await settled(wire, session)
        said = [t for _w, t in says(wire)[mark:]]
        assert any(t.startswith("Back to ") and t.endswith("Shall we start there?") for t in said), said
        assert not any("mix-up" in t for t in said), said
        turns = [m for m in wire.of("turn")]
        assert any((m.get("outcome") or {}).get("go_to") == "boardroom" for m in turns), turns
        mark = len(says(wire))
        await session.control({"type": "text", "text": "Yes, let's start there."})
        await asyncio.sleep(0.5)
        await settled(wire, session)
        after = says(wire)[mark:]
        assert after and after[0][0] == "financial_analyst", after
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_c2_the_http_card_opens_the_thread_and_goes_to_the_boardroom(finance: Any, tmp_path: Path) -> None:
    """Voice off: `POST /api/threads/{id}/open` (manager.open_thread) gives the opening and go_to boardroom."""
    from tests.test_b3_threads import _restarted

    thread_id = await _kept_with_title(finance, tmp_path, BROKEN)
    session, _wire, manager = await _restarted(finance, tmp_path)
    _qwen_mixup(manager)
    try:
        outcome = await manager.open_thread(None, thread_id)
        assert outcome is not None and outcome.go_to == "boardroom", outcome
        assert outcome.reply.startswith("Back to ") and outcome.reply.endswith("Shall we start there?"), outcome.reply
        assert await manager.open_thread(None, "thr_0000000000") is None  # no such thread: the endpoint's 404
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_c2_continue_with_a_long_title_falls_back_to_the_most_recent_thread(finance: Any, tmp_path: Path) -> None:
    """Voice "Let's continue <a six-word title>" matched no rule (four words at most) and went to the model. Now the
    title said back is that thread, and anything else asked to be continued is the most recent open thread."""
    from tests.test_b3_threads import _restarted

    thread_id = await _kept_with_title(finance, tmp_path, BROKEN)
    session, _wire, manager = await _restarted(finance, tmp_path)
    try:
        state = manager.session(None)
        assert manager.thread_request(state, f"Let's continue {BROKEN}") == ("continue", thread_id)
        assert manager.thread_request(state, "Let's continue the warehouse lease in Leeds") == ("continue", thread_id)
        assert manager.thread_request(state, "Continue, please.") is None  # guard: no topic named
    finally:
        await session.close()


# --- C1: her own line echoed through the mic --------------------------------------------------------------------
ECHO = "Sorry, I didn't follow that."
ECHO_DECISION = {"action": "new_decision", "decision": "sorry I didn't follow that", "reply": "", "confidence": 0.9}


def _qwen_echo(manager: Any) -> None:
    """The local model as on 17 Dec: her own line, heard as his, is a new decision in its raw words."""
    from app.conversation.intent import IntentRouter
    from app.conversation.manager import named_in
    from app.llm.fake import FakeProvider

    table = {ECHO: ECHO_DECISION, "Sorry, I didn't follow that": ECHO_DECISION}
    qwen = FakeProvider(intent_json=json.dumps({"by_turn": table}))
    manager.router = IntentRouter(lambda: qwen, 4.0, find=named_in)
    manager.converse = True


async def _to_the_boardroom(finance: Any, folder: Path) -> tuple[Any, Any, Any]:
    from app.conversation.threads import ThreadStore
    from tests.test_meeting_golden import DEEPER, golden, said_after
    from tests.test_meeting_golden import say as typed

    session, wire, manager, _ = golden(finance)
    manager.threads = ThreadStore(folder)
    await session.start()
    await asyncio.sleep(0.05)
    await typed(session, "Should we open an office in Dubai?")
    await said_after(wire, 0, lambda t: t.endswith(DEEPER), 15)
    await typed(session, "Yes")
    await said_after(wire, 0, lambda t: t.endswith("Anyone else, or fewer?"), 15)
    _qwen_echo(manager)
    manager.dev_team(8.0)  # the team still works when the echo comes (on qwen3:8b it took minutes)
    await typed(session, "That's fine")
    await said_after(wire, 0, lambda t: "boardroom" in t.lower(), 15)
    return session, wire, manager


@pytest.mark.asyncio
async def test_c1_her_line_heard_back_after_she_stopped_is_dropped(finance: Any) -> None:
    """(b) 17 Dec: her "Sorry, I didn't follow that." came back through the mic a moment after she finished (so the
    old guard, which only looked at speech that began while she spoke, let it through) and was taken as his line.
    Now a line that is hers, said in the last few seconds, is dropped: no turn, no bubble of his."""
    from tests.test_voice import make, stream, wav_bytes
    from tests.test_voice_round2 import wait_for

    session, wire, _stt, _tts, _manager = make(finance, [ECHO, "What is our runway?"], mode="duplex")
    await session.start()
    try:
        await asyncio.sleep(0.1)
        session._own_words.append((session.clock() - 4, "Sorry, I didn't follow that. Could you say it another way?"))
        session.speaking_until = session.clock() - 3  # her audio ended 3 s ago: nothing overlaps
        session._audio_end = session.clock() - 3
        await stream(session, wav_bytes("dubai"))
        await wait_for(lambda: bool(wire.of("echo")), 10)
        assert not wire.of("turn"), wire.of("turn")
        await stream(session, wav_bytes("runway"))  # guard: his own words after it are his turn
        await wait_for(lambda: bool(wire.of("turn")), 10)
        assert wire.of("turn")[0]["text"] == "What is our runway?"
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_c1_an_apology_never_starts_a_decision(finance: Any, tmp_path: Path) -> None:
    """(c) Not an echo (nothing of hers to match): "Sorry, I didn't follow that." from him still never starts a new
    decision; the meeting's thread keeps its title."""
    from app.conversation.threads import ThreadStore
    from tests.test_fix_round11 import settled

    session, wire, manager = await _to_the_boardroom(finance, tmp_path)
    try:
        await session.control({"type": "text", "text": ECHO})
        await asyncio.sleep(1.0)
        await settled(wire, session)
        titles = [t.title for t in ThreadStore(tmp_path).all()]
        assert all("sorry" not in t.lower() for t in titles), titles
        runs = [r.message for r in manager.orchestrator.runs.values()]
        assert not any("sorry" in m.lower() for m in runs), runs
        replies = [(m.get("outcome") or {}).get("reply", "") for m in wire.of("turn") if m.get("text") == ECHO]
        assert replies and not any("new question" in r for r in replies), replies
    finally:
        await session.close()


def test_c1_c_a_short_or_apology_line_starts_no_decision() -> None:
    from app.conversation.agree import decision_in, starts_no_decision

    assert starts_no_decision("Sorry, I didn't follow that.")
    assert starts_no_decision("sorry I didn't follow that")
    assert starts_no_decision("I didn't follow that")
    assert starts_no_decision("Sorry?")
    assert decision_in("Sorry, I didn't follow that.") == ""
    assert not starts_no_decision("Should we open an office in Dubai?")  # guard
    assert not starts_no_decision("Sorry, should we hire a CFO before June?")  # guard: a real question after sorry


@pytest.mark.parametrize(
    "line", ["What were we discussing?", "Sorry, where were we?", "What about two people?", "What if rent is higher?"]
)
def test_c1_a_line_after_what_or_sorry_is_not_an_apology(line: str) -> None:
    """Guard (CI on a92ba34): the apology rule takes only the apology itself ("Sorry?", "What?", "sorry I didn't");
    a question after "what" or "sorry" is a line of its own (its rule, or the model)."""
    from app.conversation.agree import apology

    assert not apology(line)
    assert apology("What?") and apology("sorry I didn't") and apology("Pardon me.")


def test_c1_a_a_thread_title_is_set_once(tmp_path: Path) -> None:
    """(a) The title is the decision as first framed; a later save with another title keeps the first."""
    from app.conversation.threads import ThreadStore

    store = ThreadStore(tmp_path)
    thread = store.create("Should we open an office in Dubai?")
    thread.title = BROKEN
    store.save(thread)
    assert ThreadStore(tmp_path).get(thread.id).title == "Dubai office"  # type: ignore[union-attr]
    assert store.get(thread.id).title == "Dubai office"  # type: ignore[union-attr]


def test_c1_d_startup_repairs_a_title_made_from_an_echo(tmp_path: Path) -> None:
    """(d) On the founder's PC: "Dubai office" kept, then a thread made from her echo, "Go ahead with sorry I didn't".
    At startup it gets the decision it interrupted back; a clean title is left as it is."""
    from app.conversation.threads import ThreadStore, TopicThread

    store = ThreadStore(tmp_path)
    dubai = store.create("Should we open an office in Dubai?")
    dubai.updated = "2026-12-17T09:00:00+00:00"
    store.save(dubai, touch=False)
    echo = TopicThread(title=BROKEN, question="Should we go ahead with sorry I didn't follow that?",
                       created="2026-12-17T09:01:00+00:00")  # fmt: skip
    (tmp_path / f"{echo.id}.json").write_text(echo.model_dump_json(), encoding="utf-8")  # as saved on 17 Dec
    fresh = ThreadStore(tmp_path)
    repaired = fresh.repair_titles()
    assert [r[0] for r in repaired] == [echo.id], repaired
    again = ThreadStore(tmp_path)
    assert again.get(echo.id).title.startswith("Dubai office"), again.get(echo.id)  # type: ignore[union-attr]
    assert again.get(dubai.id).title == "Dubai office"  # type: ignore[union-attr]
    assert ThreadStore(tmp_path).repair_titles() == []  # once: nothing left to repair


# --- C5: one log line per owner turn, and one when a thread is made or retitled ------------------------------------
@pytest.mark.asyncio
async def test_c5_each_owner_turn_and_each_thread_change_is_logged(finance: Any, tmp_path: Path) -> None:
    from loguru import logger

    from tests.test_b3_threads import _restarted
    from tests.test_fix_round11 import settled

    lines: list[str] = []
    sink = logger.add(lambda m: lines.append(str(m)), level="INFO", format="{message}")
    try:
        thread_id = await _kept_with_title(finance, tmp_path, "Dubai office (kept)")
        session, wire, _manager = await _restarted(finance, tmp_path)
        try:
            await session.control({"type": "open_thread", "id": thread_id})
            await asyncio.sleep(0.5)
            await settled(wire, session)
            await session.control({"type": "text", "text": "Yes, let's start there."})
            await asyncio.sleep(0.5)
            await settled(wire, session)
        finally:
            await session.close()
    finally:
        logger.remove(sink)
    turns = [x for x in lines if x.startswith("Owner turn | ")]
    button = next(x for x in turns if "source=button" in x)
    assert "echo dropped=no" in button and "routed=rule thread" in button and f"thread={thread_id}" in button, button
    typed = next(x for x in turns if "Yes, let's start there." in x)
    assert "source=typed" in typed and "routed=rule " in typed and thread_id in typed, typed
    assert any(x.startswith("Thread thr_") and " created: " in x for x in lines), lines
    assert any(x.startswith(f"Thread {thread_id} title changed: ") for x in lines), lines  # the test's own retitle


# --- C4: "It's new." on a kept topic -------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_c4_its_new_is_answered_at_once_and_gets_its_own_thread(finance: Any, tmp_path: Path) -> None:
    """17 Dec (qwen3:8b): "Should we open an office in Dubai before March?" → "Pick that up, or is this new?" →
    "It's new." got no line of its own (the simulator: "owner turn with no reply"); her offer waited for the plan, slow
    on the local model, and came after he had moved on. Now she names the new discussion at once, by its distinct
    title, the offer follows, and the meeting that opens is a new thread with that title."""
    from app.conversation.threads import ThreadStore
    from tests.test_b3_threads import _kept_dubai
    from tests.test_meeting_golden import DEEPER, golden, said_after, texts
    from tests.test_meeting_golden import say as typed

    await _kept_dubai(finance, tmp_path)
    session, wire, manager, _ = golden(finance)
    manager.threads = ThreadStore(tmp_path)
    manager.orchestrator.dev_plan_s = 1.5  # the plan is slow, as on the local model
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await typed(session, "Should we open an office in Dubai before March?")
        await said_after(wire, 0, lambda t: "Pick that up, or is this new?" in t, 20)
        mark = len(texts(wire))
        await typed(session, "It's new.")
        await said_after(wire, mark, lambda t: t.startswith("Okay, a new discussion"), 1.0)  # before the plan
        assert "Okay, a new discussion: Dubai office (before March)." in texts(wire)[mark:], texts(wire)[mark:]
        await said_after(wire, mark, lambda t: t.endswith(DEEPER) or DEEPER in t, 20)
        await typed(session, "Yes")
        await said_after(wire, mark, lambda t: t.endswith("Anyone else, or fewer?"), 20)
        await typed(session, "That's fine")
        await said_after(wire, mark, lambda t: "boardroom" in t.lower(), 20)
        await asyncio.sleep(1.0)
        titles = sorted(t.title for t in ThreadStore(tmp_path).all())
        assert titles == ["Dubai office", "Dubai office (before March)"], titles
        thread = manager.thread_of(manager.session(session.session_id))
        assert thread is not None and thread.title == "Dubai office (before March)", thread
    finally:
        await session.close()


# --- C3: the Home greeting names the open thread -------------------------------------------------------------------
@pytest.mark.asyncio
async def test_c3_the_home_greeting_names_the_open_thread_and_a_yes_picks_it_up(finance: Any, tmp_path: Path) -> None:
    """17 Dec: a thread was kept open with items, yet the greeting said "Would you like to meet the team, or shall
    we get started on a decision?". Now it names the thread and its first open item, and a yes picks it up."""
    from tests.test_b3_threads import _restarted, _turn
    from tests.test_meeting_golden import said_after, texts

    await _kept_with_title(finance, tmp_path, "Dubai office (kept)")
    session, wire, manager = await _restarted(finance, tmp_path)
    try:
        await session.control({"type": "greet", "hour": 9, "place": "home"})
        await said_after(wire, 0, lambda t: "Shall we pick it up?" in t, 10)
        said = " ".join(texts(wire))
        assert "Still open on Dubai office (kept): the costs. Shall we pick it up?" in said, said
        assert "meet the team" not in said, said
        back = await _turn(session, wire, "Yes")
        assert any(t.startswith("Back to Dubai office (kept):") for t in back), back
        assert manager.session(session.session_id).floor.in_meeting
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_c3_with_nothing_open_the_greeting_is_as_before(finance: Any) -> None:
    """Guard: no thread open, the first-time words stay."""
    from tests.test_meeting_golden import golden, said_after, texts

    session, wire, _manager, _ = golden(finance)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await session.control({"type": "greet", "hour": 9, "place": "home"})
        await said_after(wire, 0, lambda t: "meet the team" in t, 10)
        assert not any("pick it up" in t for t in texts(wire))
    finally:
        await session.close()
