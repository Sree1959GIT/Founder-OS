"""B3-fix4: the founder's local test of PR #28 on 17 Dec (Ollama 0.40.21, real qwen3:8b, head e4cf268). Fake providers
only, never a real key. Each test fails on e4cf268 unless it is marked as a guard. Items in HANDOVER ("B3-fix4: Founder
feedback"). The qwen-style fake here returns the understanding step's real answers of that run (`QWEN17_INTENT`, the
same table the simulator's b3_*_qwen17 scripts use).
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.test_m7g2b import finance as finance_fixture

finance = finance_fixture
ROOT = Path(__file__).resolve().parents[2]


def _qwen17() -> dict[str, Any]:
    sys.path.insert(0, str(ROOT / "scripts"))
    import meeting_sim

    return meeting_sim.QWEN17_INTENT


async def _home_with_qwen17(finance: Any, lines: list[str], extra: dict[str, Any] | None = None) -> tuple[Any, Any]:
    """Home turns with the 17 Dec qwen-style understanding step; her offer arrives on its own, so each turn waits."""
    from app.conversation.contexts import GlobalContext
    from app.conversation.intent import IntentRouter
    from app.conversation.manager import named_in
    from app.llm.fake import FakeProvider
    from tests.test_meeting_golden import golden

    _session, _wire, manager, _ = golden(finance)
    table = {**_qwen17(), **(extra or {})}
    qwen = FakeProvider(intent_json=json.dumps({"by_turn": table}))
    manager.router = IntentRouter(lambda: qwen, 4.0, find=named_in)
    manager.converse = True
    manager.global_context = lambda: GlobalContext(latest_month="2026-11", first_month="2025-01")
    sid = None
    replies = []
    for line in lines:
        outcome = await manager.turn(sid, line)
        sid = outcome.session_id
        replies.append(outcome.reply)
        await asyncio.sleep(0.3)  # her "Want a deeper look?" comes once the plan is made
    return manager.session(sid), replies


DUBAI = ["Should we open an office in Dubai?", "Our clients there keep asking for local support",
         "We'd want it running before March"]  # fmt: skip


# --- A1: a context or timing line refines the decision on the table; never his raw words in a template ------------
def test_a1_a_timing_line_is_no_decision_of_its_own() -> None:
    """ "We'd want it running before March" was read as the decision "it running before March" by the rules too."""
    from app.conversation.agree import broken_decision, decision_in

    assert decision_in("We'd want it running before March") == ""
    assert broken_decision("it running before March") and broken_decision("whether to it running before March")
    assert not broken_decision("open an office in Dubai")  # guard
    assert decision_in("We want to hire a CFO") == "hire a CFO"  # guard: a real decision still is one


@pytest.mark.asyncio
async def test_a1_the_17_dec_qwen_answers_refine_the_dubai_decision(finance: Any) -> None:
    """17 Dec (real qwen3:8b): the decision summed up at once; the context line got "Sorry, I didn't follow that.
    Could you say it another way?"; the timing line "Sounds like the real question is whether to it running before
    March." and the thread "Go ahead with it running before". Now the context is heard as the reason (her next
    question), the timing refines the decision, and the title stays "Dubai office"."""
    from app.conversation.threads import short_title

    state, replies = await _home_with_qwen17(finance, DUBAI)
    assert replies[0] == "Sounds like the real question is whether to open an office in Dubai.", replies
    assert replies[1].endswith("?") and "follow" not in replies[1] and "not quite" not in replies[1], replies
    assert replies[2] == "Sounds like the real question is whether to open an office in Dubai before March.", replies
    pending = state.floor.pending
    assert pending is not None and pending.question == "Should we open an office in Dubai before March?", pending
    assert short_title(pending.question) == "Dubai office"


@pytest.mark.asyncio
async def test_a1_a_broken_decision_from_the_model_refines_or_is_dropped(finance: Any) -> None:
    """The model's own broken decision on a line no rule takes ("Can we have it running before March?"): it refines
    the decision on the table, never "whether to it running before March"."""
    asked = "Can we have it running before March?"
    extra = {asked: {"action": "new_decision", "decision": "it running before March", "reply": "", "confidence": 0.9}}
    state, replies = await _home_with_qwen17(finance, [DUBAI[0], asked], extra)
    assert "whether to it" not in replies[1] and "Go ahead with it" not in replies[1], replies
    assert replies[1] == "Sounds like the real question is whether to open an office in Dubai before March.", replies
    assert state.floor.pending is not None and state.floor.pending.question.endswith("in Dubai before March?")


# --- A2: the close records the open items of the run, with their owners ----------------------------------------------
def _unmodelled_result() -> Any:
    """The 17 Dec run on the broken question: nothing costed, no market data, the Librarian's "nothing on record"."""
    agent = SimpleNamespace
    return SimpleNamespace(
        agents=[
            agent(type="librarian", status="done", name="Librarian",
                  text="Nothing on record says you have decided this."),
            agent(type="financial_analyst", status="done", name="Financial Analyst",
                  text="The cost of this is not modelled yet: tell me what it costs up front and each month."),
            agent(type="market_scout", status="done", name="Market Scout",
                  text="Your vault has no market data for this decision. To find: market size and growth."),
        ],
        decision_frame=None, verification=None, assumptions_to_confirm=0, message="Should we open an office in Dubai?",
    )  # fmt: skip


def test_a2_the_close_says_what_is_open_and_whose_it_is() -> None:
    """ "The team found that nothing on record says you have decided this. Nothing major is left open." while Leo had
    no market data and George had not modelled the cost."""
    from app.voice import boardroom

    result = _unmodelled_result()
    assert boardroom.open_items(result) == [("financial_analyst", "the costs"), ("market_scout", "the market data")]
    summary = boardroom.closing_summary(result)
    spoken = " ".join(summary)
    assert boardroom.STILL_OPEN_NOTHING not in spoken, summary
    assert "Still open: the costs for George, and the market data for Leo." in summary, summary
    assert not any(ch.isdigit() for ch in summary[0]), summary  # nothing read off a card


def test_a2_nothing_open_still_says_so() -> None:
    """Guard: a run with nothing missing keeps "Nothing major is left open."."""
    from app.voice import boardroom

    agent = SimpleNamespace(type="librarian", status="done", name="Librarian", text="We decided this in May.")
    result = SimpleNamespace(agents=[agent], decision_frame=None, verification=None, assumptions_to_confirm=0)
    assert boardroom.open_items(result) == []
    assert boardroom.STILL_OPEN_NOTHING in boardroom.closing_summary(result)


@pytest.mark.asyncio
async def test_a2_the_thread_keeps_the_open_items_with_their_owners(finance: Any, tmp_path: Path) -> None:
    """Kept open: the thread's open items are the run's (the costs, the market data) and an owner question no agent
    answered, each with its owner, so the next day's opening names them."""
    from app.conversation.record import MeetingRecord
    from app.conversation.threads import MeetingRef, ThreadStore
    from tests.test_meeting_golden import golden

    _session, _wire, manager, _ = golden(finance)
    manager.threads = ThreadStore(tmp_path)
    thread = manager.threads.create("Should we open an office in Dubai?", ["financial_analyst", "market_scout"])
    thread.meetings.append(MeetingRef(run_id="run_17dec"))
    manager.threads.save(thread)
    manager.orchestrator.runs["run_17dec"] = SimpleNamespace(result=_unmodelled_result())
    record = MeetingRecord(meeting_id="run_17dec", objective="Should we open an office in Dubai?")
    record.note("founder", "Regulatory and Tax, which licence do we need?")
    state = manager.session(None)
    manager._thread_end(state, record, "kept")
    kept = ThreadStore(tmp_path).get(thread.id)
    assert kept is not None and kept.open_items[0] == "the costs", kept.open_items
    assert "the market data" in kept.open_items, kept.open_items
    assert any(i.startswith("your question to") and "licence" in i for i in kept.open_items), kept.open_items
    assert kept.owners["the costs"] == "financial_analyst" and kept.owners["the market data"] == "market_scout"


# --- A3 / B2: Continue with nothing open, then "Yes, let's start there." -------------------------------------------
@pytest.mark.asyncio
async def test_a3_with_nothing_open_a_vague_yes_gets_the_points_to_choose_from(finance: Any, tmp_path: Path) -> None:
    """17 Dec: "Back to …: on 17 Dec the team gave its findings. Where would you like to start?", then "Yes, let's
    start there." got "Sorry, I didn't catch that. Say it again?" (and on Home an unrelated memory line). Now: "We
    could start with the costs, the market or … Which one?", by rule."""
    from app.conversation.threads import ThreadStore
    from tests.test_b3_threads import _kept_dubai, _restarted, _turn
    from tests.test_meeting_golden import says

    await _kept_dubai(finance, tmp_path)
    store = ThreadStore(tmp_path)
    [thread] = store.all()
    thread.open_items = []
    store.save(thread)
    session, wire, manager = await _restarted(finance, tmp_path)
    try:
        back = await _turn(session, wire, "Continue a discussion")
        assert any(t.endswith("Where would you like to start?") for t in back), back
        state = manager.session(session.session_id)
        rule = manager.turn_step.rule(state, "Yes, let's start there.")
        assert rule is not None and rule.name == "start_there", rule  # no model call
        mark = len(says(wire))
        await _turn(session, wire, "Yes, let's start there.")
        said = says(wire)[mark:]
        assert said and said[0][0] == "advisor", said
        assert said[0][1].startswith("We could start with the costs, ") and said[0][1].endswith("Which one?"), said
        assert not any("catch that" in t or "say it again" in t.lower() for _w, t in said), said
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_a3_the_opening_names_what_the_close_left_open(finance: Any, tmp_path: Path) -> None:
    """The close recorded "the costs" (George) and "the market data" (Leo); the next day's opening named only the
    first. Now it names both, the second with its owner, and the yes still goes to the first item's owner."""
    from app.conversation.threads import ThreadStore
    from tests.test_b3_threads import _kept_dubai, _restarted, _turn
    from tests.test_meeting_golden import says

    await _kept_dubai(finance, tmp_path)
    store = ThreadStore(tmp_path)
    [thread] = store.all()
    thread.open_items = ["the costs", "the market data"]
    thread.owners = {"the costs": "financial_analyst", "the market data": "market_scout"}
    store.save(thread)
    session, wire, _manager = await _restarted(finance, tmp_path)
    try:
        back = await _turn(session, wire, "Continue a discussion")
        line = "Still open: the costs, and the market data for Leo. Shall we start there?"
        assert any(t.endswith(line) for t in back), back
        mark = len(says(wire))
        await _turn(session, wire, "Yes, let's start there.")
        said = says(wire)[mark:]
        assert said and said[0][0] == "financial_analyst", said
    finally:
        await session.close()


# --- B3: opening a thread keeps its date; B4: a second thread on the same topic has its own title ------------------
@pytest.mark.asyncio
async def test_b3_continue_keeps_the_threads_date(finance: Any, tmp_path: Path) -> None:
    """ "Open on 16 Dec" became "Open on 17 Dec" just by opening the thread."""
    from app.conversation.threads import ThreadStore
    from tests.test_b3_threads import _kept_dubai, _restarted, _turn

    await _kept_dubai(finance, tmp_path)
    store = ThreadStore(tmp_path)
    [thread] = store.all()
    thread.updated = "2026-12-16T09:00:00+00:00"
    path = tmp_path / "threads" / f"{thread.id}.json"
    if not path.exists():
        path = next(tmp_path.rglob(f"{thread.id}.json"))
    path.write_text(thread.model_dump_json(), encoding="utf-8")  # as it was saved on 16 Dec
    session, wire, _manager = await _restarted(finance, tmp_path)
    try:
        back = await _turn(session, wire, "Continue a discussion")
        assert any("on 16 Dec" in t for t in back), back
        again = ThreadStore(tmp_path).get(thread.id)
        assert again is not None and again.updated.startswith("2026-12-16"), again.updated
        assert "16 Dec" in again.status_line(), again.status_line()
    finally:
        await session.close()


def test_b4_a_second_thread_on_the_same_topic_has_a_title_of_its_own(tmp_path: Path) -> None:
    from app.conversation.threads import ThreadStore

    store = ThreadStore(tmp_path)
    first = store.create("Should we open an office in Dubai?")
    second = store.create("Should we open an office in Dubai before March?")
    third = store.create("Should we open a new office in Dubai?")
    assert first.title == "Dubai office"
    assert second.title == "Dubai office (before March)", second.title
    assert third.title not in (first.title, second.title), third.title
