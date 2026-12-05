"""M7g-2b founder re-test (4 Dec): F55-F58, each in the founder's exact sequence, with team approval ON.

F55 overlapping requests: the newest request wins; a talk request pauses a pending decision; the team never runs
without the founder's agreement. F56 one-to-one: the agent answers every question itself. F57 meeting commands go to
the Advisor. F58 closing: one summary, repeated presses ignored, one reminder, Voice off silences her.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.conversation.agree import place_in, restate
from app.conversation.manager import ConversationManager
from app.voice import boardroom
from tests.test_m7g1 import said
from tests.test_m7g2a import lines, proposed
from tests.test_m7g2b import DUBAI, decided, lane, voiced
from tests.test_m7g2b import finance as finance_fixture
from tests.test_voice_round2 import finished, wait_for

finance = finance_fixture  # the same fixture, under the name the tests ask for

APPROVAL_ON = ["always", "cloud_only"]  # cloud_only is the founder's setting; always holds every team
TYPED = "Can we open dubai office?"  # the founder's own words, typed in lower case


def spawned(manager: ConversationManager, run_id: str) -> list[str]:
    return [e.agent_id or "" for e in manager.bus.history(run_id) if e.type == "agent.spawned"]


def agree_lines(manager: ConversationManager) -> list[str]:
    return [str(line.get("text", "")) for line in lines(manager, "s", "agree")]


# --- F55: overlapping requests --------------------------------------------------------------------------------------
def test_f55_a_typed_lower_case_decision_names_its_place() -> None:
    assert place_in(TYPED) == "Dubai"
    assert restate(TYPED).question == "Should we open an office in Dubai?"
    assert place_in("Could we open a new pune office?") == "Pune"
    assert place_in("Can we open a small office?") == ""


@pytest.mark.parametrize("policy", APPROVAL_ON)
async def test_f55_the_typed_decision_waits_for_agreement_whatever_the_intent_model_says(
    finance: Any, policy: str
) -> None:
    # The fake intent model calls "Can we open dubai office?" a finance question: before the fix the team skipped
    # the agreement (and with cloud_only and a local team, ran at once).
    manager = lane(finance, policy=policy)
    decide = await manager.turn("s", TYPED)
    proposal = await proposed(manager, "s")
    assert proposal["text"].endswith("Anyone else, or fewer?")
    assert "Market Scout" in proposal["text"]  # a place brings Market Scout
    run = manager.orchestrator.runs[decide.run_id]
    assert run.plan is not None and run.plan.intent == "decision"
    await asyncio.sleep(0.3)
    assert not spawned(manager, decide.run_id)  # nothing ran without a yes


@pytest.mark.parametrize("policy", APPROVAL_ON)
@pytest.mark.parametrize("while_speaking", [True, False])
async def test_f55_a_talk_request_pauses_the_decision_and_the_team_never_runs(
    finance: Any, policy: str, while_speaking: bool
) -> None:
    """The founder's sequence: typed the decision; while the Advisor answered, asked for Market Scout; Market Scout
    answered; then more turns. Before the fix the proposal stayed open, a later "okay" agreed it, she took the
    founder to the boardroom and the whole team ran."""
    manager = lane(finance, policy=policy)
    decide = await manager.turn("s", TYPED)
    if not while_speaking:
        await proposed(manager, "s")  # the proposal was said; else the request comes while it is still planned
    talk = await manager.turn("s", "Can I speak to Market Scout?")
    assert talk.talking_to == "market_scout" and talk.go_to is None
    assert talk.reply.endswith(boardroom.PAUSED)
    session = manager.session("s")
    pending = session.floor.pending
    assert session.asked is None and pending is not None and pending.paused
    assert pending.question == "Should we open an office in Dubai?"
    answer = await manager.turn("s", "What's the situation in Dubai?")
    solo = manager.orchestrator.runs[answer.run_id]
    assert solo.solo == "market_scout" and answer.reply == ""  # Market Scout answers, not the Advisor
    await finished(manager, answer.run_id)
    for word in ("Okay", "Yes", "Go ahead", "That's fine"):
        outcome = await manager.turn("s", word)
        assert outcome.go_to is None, word  # never the boardroom: nothing to agree is open
    await asyncio.sleep(0.3)
    decision = manager.orchestrator.runs[decide.run_id]
    assert decision.approved is False and not spawned(manager, decide.run_id)  # the team never ran
    assert not lines(manager, "s", "held")  # paused without "I held the team back"
    # Back with the Advisor, the paused decision is proposed again, and again waits for a yes.
    back = await manager.turn("s", "Back to the Advisor, please")
    assert back.talking_to == "advisor" and back.started_run
    await wait_for(lambda: len(agree_lines(manager)) >= (2 if not while_speaking else 1), 10)
    again = manager.orchestrator.runs[back.run_id]
    await wait_for(lambda: manager.session("s").asked is not None, 10)  # "Anyone else, or fewer?" is open again
    await asyncio.sleep(0.3)
    assert not spawned(manager, again.run_id)


@pytest.mark.parametrize("policy", APPROVAL_ON)
async def test_f55_the_newest_decision_replaces_a_pending_one(finance: Any, policy: str) -> None:
    manager = lane(finance, policy=policy)
    first = await manager.turn("s", TYPED)
    await proposed(manager, "s")
    second = await manager.turn("s", "Should we hire a sales lead in Pune?")
    assert second.started_run and second.run_id != first.run_id
    await wait_for(lambda: len(agree_lines(manager)) >= 2, 10)
    assert "sales lead" in agree_lines(manager)[-1]
    assert manager.orchestrator.runs[first.run_id].approved is False
    agreed = await manager.turn("s", "Go ahead")
    assert agreed.go_to == "boardroom" and agreed.run_id == second.run_id
    await finished(manager, second.run_id)
    assert not spawned(manager, first.run_id)


@pytest.mark.parametrize("policy", APPROVAL_ON)
async def test_f55_rapid_overlapping_requests_still_never_run_the_team(finance: Any, policy: str) -> None:
    """Double input: the talk request said twice at once, then two quick questions on top."""
    manager = lane(finance, policy=policy)
    decide = await manager.turn("s", TYPED)
    talks = await asyncio.gather(
        manager.turn("s", "Can I speak to Market Scout?"), manager.turn("s", "Can I speak to Market Scout?")
    )
    assert all(t.talking_to == "market_scout" for t in talks)
    asks = await asyncio.gather(manager.turn("s", "What's the situation in Dubai?"), manager.turn("s", "Okay"))
    assert all(a.go_to is None for a in asks)
    await asyncio.sleep(0.5)
    assert not spawned(manager, decide.run_id)
    assert manager.orchestrator.runs[decide.run_id].approved is False


# --- F56: a one-to-one stays one-to-one -----------------------------------------------------------------------------
@pytest.mark.parametrize("policy", APPROVAL_ON)
async def test_f56_the_agent_answers_every_question_itself(finance: Any, policy: str) -> None:
    manager = lane(finance, policy=policy)
    await manager.turn("s", "Can I speak to Market Scout?")
    for question in ("What's the situation in Dubai?", "Who are our rivals there?", "What is our runway?"):
        outcome = await manager.turn("s", question)
        run = manager.orchestrator.runs[outcome.run_id]
        assert run.solo == "market_scout" and run.lookup, question  # its own lookup, in its own voice
        assert outcome.reply == "", question  # the Advisor says nothing
        await finished(manager, outcome.run_id)
    # The Advisor speaks for a decision (she chairs it) ...
    decision = await manager.turn("s", "Should we open an office in Dubai?")
    assert decision.talking_to == "advisor" and manager.orchestrator.runs[decision.run_id].solo is None


async def test_f56_a_question_over_the_agents_answer_replaces_it(finance: Any) -> None:
    """Overlapping speech: the second question comes while the agent still answers the first; the newest wins and
    the Advisor never steps in ("I'll keep that for when this run finishes")."""
    manager = lane(finance)
    await manager.turn("s", "Can I speak to Market Scout?")
    first = await manager.turn("s", "What's the situation in Dubai?")
    second = await manager.turn("s", "Who are our rivals there?")
    assert second.run_id != first.run_id and second.reply == ""
    assert manager.orchestrator.runs[second.run_id].solo == "market_scout"
    result = await finished(manager, second.run_id)
    assert result.status == "done"
    earlier = manager.orchestrator.runs[first.run_id]
    assert earlier.cancel_requested or (earlier.task is not None and earlier.task.cancelled())


async def test_f56_addressing_the_advisor_by_name_goes_to_her(finance: Any) -> None:
    manager = lane(finance)
    await manager.turn("s", "Can I speak to Market Scout?")
    outcome = await manager.turn("s", "Advisor, what is our runway?")
    assert outcome.talking_to in (None, "advisor") and manager.session("s").talking_to is None
    run = manager.orchestrator.runs[outcome.run_id]
    assert run.solo is None


# --- F57: meeting commands are the Advisor's ------------------------------------------------------------------------
async def talking_to_the_devils_advocate(manager: ConversationManager) -> str:
    run_id, _ = await decided(manager)
    talk = await manager.turn("s", "Can I speak to Devil's Advocate?")
    assert talk.talking_to == "devils_advocate"
    asked = await manager.turn("s", "What worries you most?")
    await finished(manager, asked.run_id)
    return run_id


@pytest.mark.parametrize("policy", APPROVAL_ON)
@pytest.mark.parametrize("words", ["Can you create the memo?", "Create the memo", "Please write up the memo."])
async def test_f57_the_memo_goes_to_the_advisor(finance: Any, policy: str, words: str) -> None:
    manager = lane(finance, policy=policy)
    await talking_to_the_devils_advocate(manager)
    memo = await manager.turn("s", words)
    assert memo.started_run and memo.reply.startswith("Writing the memo")
    assert memo.talking_to == "advisor" and manager.session("s").talking_to is None
    await finished(manager, memo.run_id)
    run = manager.orchestrator.runs[memo.run_id]
    assert run.solo is None and run.plan is not None and any(i.type == "memo_writer" for i in run.plan.team)


async def test_f57_close_and_keep_open_go_to_the_advisor(finance: Any) -> None:
    manager = lane(finance)
    await talking_to_the_devils_advocate(manager)
    close = await manager.turn("s", "Close the meeting.")
    assert close.reply.endswith(boardroom.CLOSE_ASK) and close.talking_to == "advisor"
    keep = await manager.turn("s", "Keep it open")
    assert keep.meeting == "closed"
    # "Keep it open" said straight to an agent, with no closing question asked, is hers too.
    manager2 = lane(finance)
    await talking_to_the_devils_advocate(manager2)
    kept = await manager2.turn("s", "Let's keep it open for later")
    assert kept.meeting == "closed" and kept.reply.startswith(boardroom.KEPT_OPEN) and kept.talking_to == "advisor"


async def test_f57_stop_goes_to_the_advisor_not_the_agent(finance: Any) -> None:
    manager = lane(finance)
    await manager.turn("s", "Can I speak to Market Scout?")
    asked = await manager.turn("s", "What's the situation in Dubai?")
    stop = await manager.turn("s", "Stop")  # typed: stops at once
    assert stop.reply == "Stopping the team." and stop.run_id == asked.run_id


async def test_f57_no_memo_before_a_decision(finance: Any) -> None:
    manager = lane(finance)
    await manager.turn("s", "Can I speak to Devil's Advocate?")
    memo = await manager.turn("s", "Create the memo")
    assert memo.reply == boardroom.NO_MEMO_YET and not memo.started_run


# --- F58: closing never loops ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("policy", APPROVAL_ON)
async def test_f58_close_pressed_many_times_gives_one_summary(finance: Any, policy: str) -> None:
    manager = lane(finance, policy=policy)
    await decided(manager)
    presses = await asyncio.gather(*(manager.turn("s", "Close the meeting.") for _ in range(5)))  # rapid clicks
    summaries = [p for p in presses if p.reply.endswith(boardroom.CLOSE_ASK)]
    assert len(summaries) == 1 and all(p.reply == "" for p in presses if p not in summaries)
    for words in ("Close the meeting.", "Let's end the discussion", "Wrap up"):  # said again while she waits
        assert (await manager.turn("s", words)).reply == ""
    assert manager.session("s").asked is not None and manager.session("s").asked.kind == "close_next"
    # A turn that is not an answer ("hmm") leaves the question open; it is never asked again by the lane.
    assert (await manager.turn("s", "Hmm")).reply == "" or manager.session("s").asked is not None
    keep = await manager.turn("s", "Keep it open")
    assert keep.meeting == "closed"
    after = await manager.turn("s", "Close the meeting.")  # pressed after it closed: nothing
    assert after.reply == ""


async def stop_now(session: Any, wire: Any) -> None:
    """§5: pressed while an agent's line is still heard, she asks "finish the point, or stop now?" first."""
    asks = "finish the point, or stop now?"
    await wait_for(lambda: any(t.endswith((boardroom.CLOSE_ASK, asks)) for t in said(wire)), 10)
    if not any(t.endswith(boardroom.CLOSE_ASK) for t in said(wire)):
        await session.control({"type": "text", "text": "Stop now"})
    await wait_for(lambda: any(t.endswith(boardroom.CLOSE_ASK) for t in said(wire)), 10)


async def test_f58_voice_one_summary_one_reminder_then_silence(finance: Any) -> None:
    session, wire, *_ = voiced(finance, close_remind_s=0.3)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await session.control({"type": "text", "text": DUBAI})
        await wait_for(lambda: any(t.endswith("Anyone else, or fewer?") for t in said(wire)), 15)
        await session.control({"type": "text", "text": "Go ahead"})
        await wait_for(lambda: boardroom.DECIDE_ASK in said(wire), 20)
        for _ in range(4):  # the button pressed four times in a row
            await session.control({"type": "text", "text": "Close the meeting."})
        await stop_now(session, wire)
        await wait_for(lambda: boardroom.CLOSE_REMIND in said(wire), 10)
        await asyncio.sleep(1.5)
        assert sum(t.endswith(boardroom.CLOSE_ASK) for t in said(wire)) == 1  # one summary
        assert said(wire).count(boardroom.CLOSE_REMIND) == 1  # one reminder, then silence
    finally:
        await session.close()


async def test_f58_voice_off_silences_her(finance: Any) -> None:
    session, wire, *_ = voiced(finance, close_remind_s=0.3)
    await session.start()
    await asyncio.sleep(0.05)
    await session.control({"type": "text", "text": DUBAI})
    await wait_for(lambda: any(t.endswith("Anyone else, or fewer?") for t in said(wire)), 15)
    await session.control({"type": "text", "text": "Go ahead"})
    await wait_for(lambda: boardroom.DECIDE_ASK in said(wire), 20)
    await session.control({"type": "text", "text": "Close the meeting."})
    await stop_now(session, wire)
    await session.close()  # Voice off: the socket closes
    count = len(said(wire))
    await asyncio.sleep(1.0)
    assert len(said(wire)) == count and boardroom.CLOSE_REMIND not in said(wire)


async def test_f57_addressed_by_name_a_command_is_still_hers(finance: Any) -> None:
    manager = lane(finance)
    await talking_to_the_devils_advocate(manager)
    close = await manager.turn("s", "Advisor, close the meeting.")
    assert close.reply.endswith(boardroom.CLOSE_ASK) and close.talking_to == "advisor"
    assert manager.session("s").talking_to is None
