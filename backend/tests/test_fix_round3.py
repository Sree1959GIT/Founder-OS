"""Fix round 3 for M7g-2b (founder test on 8bf629b, 8 Dec; Groq hit its limit mid-meeting, local fallback;
MEETING_SPEC §11.46). Each test failed on 8bf629b."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from app.agents.specialists import MemoDraft, with_required_fields
from app.voice import boardroom
from app.voice.cast import HOST
from tests.test_meeting_golden import DUBAI, golden, said_after, say, says, texts
from tests.test_meeting_golden import finance as finance_fixture
from tests.test_voice_round2 import wait_for

finance = finance_fixture
POLICIES = ["always", "cloud_only"]


async def to_findings(session: Any, wire: Any) -> None:
    await say(session, DUBAI)
    await said_after(wire, 0, lambda t: t.endswith("Want a deeper look? I can have the team work on it."), 15)
    await say(session, "Yes")
    await said_after(wire, 0, lambda t: t.endswith("Anyone else, or fewer?"), 15)
    await say(session, "That's fine")
    await said_after(wire, 0, lambda t: t.endswith("what do we know?"), 60)


NOTICES = ("Just so you know", "usage limit", "available again", "Shall I switch back")


@pytest.mark.parametrize("policy", POLICIES)
async def test_f131_f132_a_definition_mid_findings_after_the_switch_is_answered_then_the_agenda_resumes(
    finance: Any, policy: str
) -> None:
    """8 Dec on 8bf629b: Groq hit its limit mid-findings and understanding fell back. "Hang on. What does runway mean?"
    got only model notices, and the held agenda never resumed. Now: her answer first (from the glossary), any notice
    after it, no "Shall I switch back?", and the agenda goes on to "Do you agree with the findings…?"."""
    from app.conversation.manager import LIMIT_BACK

    session, wire, manager, _voices = golden(finance, policy)
    session.tts.ms_per_word = 150.0  # the agenda is still being heard when the owner speaks
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await to_findings(session, wire)
        await asyncio.sleep(0.2)
        manager.orchestrator.router.cloud_allowed = True
        manager._usage_limit("groq")  # the limit hits mid-findings: the team moves to the local model
        manager.limit_clear_s = 0.0  # …and Groq is back at once
        manager.session(session.session_id).limited_said = False  # understanding is limited from now on
        mark = len(texts(wire))
        runs = len(manager.orchestrator.runs)
        await say(session, "Hang on. What does runway mean?")
        await wait_for(lambda: boardroom.CONCUR_ASK in texts(wire)[mark:], 60)
        after = says(wire)[mark:]
        first = next(t for who, t in after if who == HOST and not t.startswith(NOTICES))
        assert first.startswith("Runway is how many months our cash lasts"), after[:4]
        reply = next(i for i, (_, t) in enumerate(after) if t.startswith("Runway is"))
        assert not any(t.startswith(NOTICES) for _, t in after[:reply]), after[: reply + 1]  # never a notice first
        assert LIMIT_BACK.format(provider="Groq") not in texts(wire)  # switched back silently
        assert len(manager.orchestrator.runs) == runs  # answered by her: no agent run for a definition
    finally:
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
async def test_f131_a_question_during_the_findings_is_not_the_answer_to_do_you_agree(finance: Any, policy: str) -> None:
    """Found by the f131 simulator script: the agenda goes out ahead of its audio, so "Do you agree with the
    findings…?" was already sent (not yet heard) when the owner asked about runway mid-findings. The floor took the
    turn as the answer to it and said the options over the rest of the round. Now the turn is answered as itself, the
    round goes on, and the options come only after the question has been asked again."""
    session, wire, _manager, _voices = golden(finance, policy)
    session.tts.ms_per_word = 150.0  # the agenda is still being heard when the owner speaks
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await to_findings(session, wire)
        await said_after(wire, 0, lambda t: t == boardroom.CONCUR_ASK, 60)  # sent ahead…
        assert session.speaking_until > session.clock() + 2  # …and not heard yet
        mark = len(texts(wire))
        await say(session, "Hang on. What does runway mean?")
        await wait_for(lambda: boardroom.CONCUR_ASK in texts(wire)[mark:], 60)  # asked again, after the round
        after = texts(wire)[mark:]
        concur = after.index(boardroom.CONCUR_ASK)
        assert after[0].startswith("Runway is how many months"), after[:3]
        assert not any(t.startswith("The options.") for t in after[:concur]), after[: concur + 1]
        assert boardroom.DECIDE_ASK not in after[:concur]
    finally:
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
async def test_f131_a_held_agenda_resumes_when_the_turn_produces_no_reply(finance: Any, policy: str) -> None:
    """Nothing waits for ever: an owner turn mid-findings that produces no reply at all (a run that never answers)
    lets the held agenda resume after 8 s."""
    from app.conversation.manager import TurnOutcome

    session, wire, manager, _voices = golden(finance, policy)
    session.tts.ms_per_word = 150.0
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await to_findings(session, wire)
        await asyncio.sleep(0.2)
        original = manager.turn

        async def no_reply(session_id: str, text: str, spoken: bool = False) -> Any:
            if "rival" not in text:
                return await original(session_id, text, spoken=spoken)
            s = manager.session(session_id)
            s.floor.talk_to("market_scout", handed=False)  # handed to an agent whose run never answers
            return TurnOutcome(session_id=session_id, kind="answerable_now", classified_by="rules", reply="",
                               talking_to="market_scout")  # fmt: skip

        manager.turn = no_reply
        mark = len(texts(wire))
        await say(session, "What about the rival firms?")
        await wait_for(lambda: boardroom.CONCUR_ASK in texts(wire)[mark:], 30)
    finally:
        await session.close()


# --- F133: one source of truth for the leading option ---------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
async def test_f133_the_leading_option_is_the_same_everywhere(finance: Any, policy: str) -> None:
    """8 Dec: the recommendation and the close summary said Travel-led pilot; the memo (written by the local model at
    the close) chose Free-zone desk, and the options panel and the decision frame followed the memo's run. Now the
    recommendation, the close summary, the meeting record, the memo and the frame every screen reads agree."""
    from tests.test_meeting_golden import meeting

    session, wire, manager, _voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        await say(session, "Close the meeting")
        await said_after(wire, 0, lambda t: t.endswith(boardroom.CLOSE_ASK), 20)
        await say(session, "Write the memo")
        await said_after(wire, 0, lambda t: t.endswith(boardroom.THANKS), 30)
        await asyncio.sleep(0.5)
        memo_run = next(
            r for r in reversed(list(manager.orchestrator.runs.values()))
            if r.plan is not None and any(i.type == "memo_writer" for i in r.plan.team)
        )  # fmt: skip
        spoken = " ".join(texts(wire))
        recommended = spoken.split("My recommendation is ", 1)[1].split(",", 1)[0]
        summed = (
            spoken.split("The leading option is ", 1)[1].split(".", 1)[0].split(":", 1)[0]
        )  # B3-fix item 8: then its figures
        frame = memo_run.plan.frame  # the frame the memo is written from
        assert frame is not None
        # The Memo Writer (the local model) picks another option of its own: the memo still proposes the meeting's.
        draft = MemoDraft(title="Dubai office", chosen="Free-zone desk", why_chosen="Free-zone desk is best.")
        memo = with_required_fields(draft, memo_run.message, frame).chosen
        written = SimpleNamespace(memo=SimpleNamespace(chosen=memo))
        marked, _ = manager.orchestrator._follow_proposal(memo_run, frame, [written])
        record = manager.meeting_record(session.session_id)
        leading = record.leading if record is not None else recommended
        # what the options panel, the decision frame and the answer card mark: the memo run's frame
        assert recommended == summed == marked.default_option == memo == leading, (
            recommended,
            summed,
            marked.default_option,
            memo,
            leading,
        )
    finally:
        await session.close()


# --- F134: only the Advisor and the agreed team are seated ------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
async def test_f134_every_outcome_in_the_meeting_carries_the_agreed_seats(finance: Any, policy: str) -> None:
    """8 Dec: the table showed all 11 seats for a team of 5. An outcome with no seats (a face tapped, an offer
    answered, a recovery) reset the table to the full roster. Every outcome sent in the meeting names the seats."""
    from tests.test_meeting_golden import meeting

    session, wire, manager, _voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        agreed = manager.session(session.session_id).floor.seats()
        assert agreed and len(agreed) < 11
        mark = len(wire.of("turn"))
        await session.control({"type": "talk_to", "agent": "market_scout"})  # a face tapped
        await wait_for(lambda: len(wire.of("turn")) > mark, 10)
        manager.turn = _failing  # a turn that fails inside: the recovery outcome
        await say(session, "What about rent?")
        await wait_for(lambda: len(wire.of("turn")) > mark + 1, 10)
        sent = [m["outcome"].get("seats") for m in wire.of("turn")[mark:]]
        assert all(s == agreed for s in sent), (agreed, sent)
    finally:
        await session.close()


async def _failing(session_id: str, text: str, spoken: bool = False) -> Any:
    from app.conversation.manager import TurnOutcome

    return TurnOutcome(session_id=session_id, kind="answerable_now", classified_by="rules", reply="Sorry.")


# --- At "decide, ask more, or park it?": a plain agreement decides on the leading option --------------------------
@pytest.mark.parametrize("agreement", ["I agree", "I agree with that", "Yes, go with it"])
async def test_i_agree_at_the_decide_question_decides_on_the_leading_option(finance: Any, agreement: str) -> None:
    """Founder (8 Dec): at "Would you like to decide, ask more, or park it?" "I agree" got "Sorry, I missed that.".
    It is the decision on the leading option: she says so, the record keeps it, and the closing follows (§4 step 7)."""
    from app.conversation.manager import DECIDED, SAY_AGAIN
    from tests.test_meeting_golden import meeting

    session, wire, manager, _voices = golden(finance, "always")
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        run = manager.orchestrator.runs[manager.session(session.session_id).floor.meeting]
        leading = boardroom.leading_option(run.result).name
        mark = len(texts(wire))
        await say(session, agreement)
        await said_after(wire, mark, lambda t: t.endswith(boardroom.CLOSE_ASK), 20)
        after = texts(wire)[mark:]
        assert SAY_AGAIN not in after and not any(t.startswith("Sorry, I missed that") for t in after), after
        assert any(t.startswith(DECIDED.format(option=leading)) for t in after), after
        record = manager.session(session.session_id).record or manager.records[run.run_id]
        assert record.decision == leading
    finally:
        await session.close()


# --- MEETING_SPEC §11.46: drop an open decision ----------------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
async def test_11_46_drop_it_by_voice_asks_then_drops_the_open_decision(finance: Any, policy: str) -> None:
    from app.conversation.manager import DROP_ASK, DROPPED
    from tests.test_meeting_golden import meeting

    session, wire, manager, _voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        await say(session, "Close the meeting")
        await said_after(wire, 0, lambda t: t.endswith(boardroom.CLOSE_ASK), 20)
        await say(session, "Keep it open")
        await said_after(wire, 0, lambda t: t.endswith(boardroom.THANKS), 20)
        s = manager.session(session.session_id)
        offered = manager.offered_decision(s)
        assert offered is not None
        mark = len(texts(wire))
        await say(session, "No, forget that one")
        ask = DROP_ASK.format(topic="Dubai office")
        assert ask == "Drop the Dubai office decision? You can still find it in Decisions."
        await said_after(wire, mark, lambda t: t == ask, 10)
        await say(session, "Yes")
        await said_after(wire, mark, lambda t: t == DROPPED, 10)
        assert manager.offered_decision(s) is None  # no longer offered
        assert offered.run_id in manager.dropped  # kept, marked dropped
        outcomes = [m["outcome"] for m in wire.of("turn")]
        assert any(o.get("dropped") == offered.run_id for o in outcomes)
        assert manager.kept_meeting is None  # "Continue the meeting" is no longer offered either
    finally:
        await session.close()


def test_11_46_the_card_drops_the_decision_through_the_api(make_client: Any) -> None:
    client = make_client([])
    response = client.post("/api/conversation/ses_x/drop/run_abc")
    assert response.status_code == 200
    assert response.json()["dropped"] is True
    assert "run_abc" in client.app.state.conversation.dropped
