"""Golden conversations G13-G21 (MEETING_SPEC §11, founder re-test 5 Dec), with team approval ON, fakes only.

Each test drives the real voice session against the real conversation manager and orchestrator, under both approval
policies, and ends with the G12 check (no line twice in a row, every line in its speaker's own voice).
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.conversation import agree as meet
from app.conversation.floor import FloorState
from app.conversation.manager import DEEPER
from app.llm.costs import CostLedger
from app.llm.fake import FakeProvider
from app.voice import boardroom
from app.voice.cast import HOST
from app.voice.session import MODEL_LOCAL, PROVIDER_LABELS, SILENCE_ASK
from tests.test_m7g2b import FINDINGS
from tests.test_m7g2b import finance as finance_fixture
from tests.test_meeting_golden import (
    DUBAI,
    golden,
    meeting,
    no_loops,
    responder,
    said_after,
    say,
    says,
    texts,
)
from tests.test_voice_round2 import wait_for

finance = finance_fixture
POLICIES = ["always", "cloud_only"]


def slow(manager: Any, who: str, seconds: float) -> None:
    """`who`'s model takes `seconds` to answer (a real model on the PC can take that long)."""
    provider = manager.orchestrator.router.local
    complete = provider._complete

    async def held(*args: Any, **kwargs: Any) -> Any:
        system = str(args[0][0].content) if args and args[0] else ""
        if f"You are the {who}" in system:
            await asyncio.sleep(seconds)
        return await complete(*args, **kwargs)

    provider._complete = held  # type: ignore[method-assign]


async def agreed(session: Any, wire: Any) -> None:
    """Decision, "Want a deeper look?", yes, the team, agreed: the boardroom opens."""
    await say(session, DUBAI)
    await said_after(wire, 0, lambda t: t.endswith(DEEPER), 15)
    await say(session, "Yes")
    await said_after(wire, 0, lambda t: t.endswith("Anyone else, or fewer?"), 15)
    await say(session, "That's fine")


# --- G13 instant acknowledgement and the model notice -----------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
async def test_g13_instant_acknowledgement_and_one_model_notice(finance: Any, policy: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    slow(manager, "Market Scout", 2.5)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, "Can I speak to Market Scout?")
        await said_after(wire, 0, lambda t: t == meet.talk_opening("market_scout"), 15)
        mark = len(texts(wire))
        asked = asyncio.get_running_loop().time()
        await say(session, "Who are our rivals there?")
        await said_after(wire, mark, lambda t: t == boardroom.LOOK_AT_THAT, 3)
        took = asyncio.get_running_loop().time() - asked
        assert took < 1.5, took  # about a second, never a silent gap
        ack = next(m for m in wire.of("say")[mark:] if m["text"] == boardroom.LOOK_AT_THAT)
        assert ack["speaker"] == "market_scout"  # the floor holder acknowledges, in its own voice
        await wait_for(
            lambda: any(w == "market_scout" and t != boardroom.LOOK_AT_THAT for w, t in says(wire)[mark:]), 15
        )  # then the answer itself
        await say(session, "Back to the Advisor")
        await asyncio.sleep(0.3)
        notices = [(who, t) for who, t in says(wire) if t == MODEL_LOCAL]
        assert notices == [(HOST, MODEL_LOCAL)]  # once per session, by the Advisor
        no_loops(wire, voices)
    finally:
        await session.close()


def test_g13_the_model_notice_names_a_paid_key(finance: Any) -> None:
    session, _wire, manager, _voices = golden(finance)
    router = manager.orchestrator.router
    router.cloud = FakeProvider(name="groq", model="llama", is_cloud=True)
    router.cloud_allowed = True
    assert session.model_notice() == (
        f"I'm using your {PROVIDER_LABELS['groq']} key, which is paid. You can switch to local in Settings."
    )
    router.cloud_allowed = False
    assert session.model_notice() == MODEL_LOCAL


# --- G14 talk-to from Home moves to the boardroom; in a meeting everyone stays seated ---------------------------------
@pytest.mark.parametrize("policy", POLICIES)
async def test_g14_talk_from_home_goes_to_the_boardroom_and_the_team_stays_seated(finance: Any, policy: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, "Can I speak to Market Scout?")
        handed = f"{boardroom.hand_over_to('market_scout')} {meet.to_boardroom('market_scout')}"
        await said_after(wire, 0, lambda t: t == handed, 15)
        moved = [m for m in wire.of("turn") if m["outcome"].get("talking_to") == "market_scout"]
        assert moved and moved[-1]["outcome"]["go_to"] == "boardroom"  # the app moves there
        await say(session, "Back to the Advisor")
        await meeting(session, wire)
        floor = manager.session(session.session_id).floor
        team = floor.meeting
        mark = len(texts(wire))
        await session.control({"type": "talk_to", "agent": "librarian"})
        await said_after(wire, mark, lambda t: t == boardroom.hand_over_to("librarian"), 15)
        turns = [m for m in wire.of("turn") if m["outcome"].get("talking_to") == "librarian"]
        assert turns and turns[-1]["outcome"]["go_to"] is None  # already in the room
        assert turns[-1]["outcome"].get("meeting") is None  # nobody leaves the table
        asked = len(texts(wire))
        await say(session, "What did we decide last time?")
        await wait_for(lambda: any(who == "librarian" for who, _ in says(wire)[asked:]), 15)
        await asyncio.sleep(0.3)
        assert all(who == "librarian" for who, _ in says(wire)[asked:])  # the others stay silent
        assert floor.meeting == team and floor.state is FloorState.AGENT and floor.in_meeting
        no_loops(wire, voices)
    finally:
        await session.close()


# --- G15 the highlight follows the voice ------------------------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
async def test_g15_each_line_says_when_it_will_be_heard(finance: Any, policy: str) -> None:
    session, wire, _manager, voices = golden(finance, policy)
    session.tts.ms_per_word = 120.0  # lines take time to play, so later lines wait behind earlier ones
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await agreed(session, wire)
        await said_after(wire, 0, lambda t: t == boardroom.CONCUR_ASK, 60)
        lines = wire.of("say")
        assert all(isinstance(m.get("starts_in_ms"), int) and m["starts_in_ms"] >= 0 for m in lines)
        behind = [m for m in lines if m["starts_in_ms"] > 0]
        assert behind  # a line made while another plays is not heard yet: the face waits for its audio (§11.4)
        no_loops(wire, voices)
    finally:
        await session.close()


# --- G16 a raised hand, then the owner's tap wins ---------------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
async def test_g16_raised_hand_then_owner_tap_overrides_it(finance: Any, policy: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    session.tts.ms_per_word = 60.0  # lines take real time to hear, so the tap lands while the finding is heard
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await agreed(session, wire)
        await wait_for(lambda: any(m.get("hand") == "devils_advocate" for m in wire.of("say")), 60)  # ✋ raised
        floor = manager.session(session.session_id).floor
        await wait_for(lambda: "devils_advocate" in floor.hands, 60)  # raised when that finding is heard
        point = boardroom.you_had_a_point("devils_advocate")
        # The current speaker has not finished: the hand is still up (it comes down when "…you had a point?" is heard;
        # lines are made ahead of the audio, so the wire may already carry it, timed by its starts_in_ms).
        assert "devils_advocate" in floor.hands
        mark = len(texts(wire))
        await session.control({"type": "talk_to", "agent": "librarian"})  # the owner taps the Librarian
        await said_after(wire, mark, lambda t: t == boardroom.hand_over_to("librarian"), 15)
        asked = len(texts(wire))
        await say(session, "What did we decide last time?")
        await wait_for(lambda: any(who == "librarian" for who, _ in says(wire)[asked:]), 15)
        await asyncio.sleep(0.5)
        assert point not in texts(wire)[mark:]  # the raised hand waits: the owner's choice wins
        assert "devils_advocate" in floor.hands
        assert all(who == "librarian" for who, _ in says(wire)[asked:])  # the Librarian answers the owner
        mark = len(texts(wire))
        await say(session, "Back to the Advisor")
        await said_after(wire, mark, lambda t: t == point, 30)  # back with her, the hand gets the floor
        at = next(i for i, (_, t) in enumerate(says(wire)[mark:]) if t == point)
        await wait_for(lambda: len(says(wire)[mark:]) > at + 1, 30)  # the challenge that follows it
        after = says(wire)[mark:]
        assert after[at][0] == HOST and after[at + 1][0] == "devils_advocate"
        await said_after(wire, mark, lambda t: t == boardroom.CONCUR_ASK, 60)  # the agenda resumes where it was
        no_loops(wire, voices)
    finally:
        await session.close()


# --- G17 concurrence before conclusions -------------------------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
async def test_g17_concurrence_step_before_the_options(finance: Any, policy: str) -> None:
    session, wire, _manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await agreed(session, wire)
        await said_after(wire, 0, lambda t: t == boardroom.CONCUR_ASK, 30)
        await asyncio.sleep(0.6)
        lines = texts(wire)
        assert not any(t.startswith("The options.") for t in lines)  # nothing concluded before the owner answers
        table = says(wire)
        position = {
            "challenge": next(i for i, (who, _) in enumerate(table) if who == "devils_advocate"),
            "add": lines.index(boardroom.ANYTHING_TO_ADD),
            "concur": lines.index(boardroom.CONCUR_ASK),
        }
        assert position["challenge"] < position["add"] < position["concur"]
        between = table[position["add"] + 1 : position["concur"]]
        assert between and all(who != HOST or t.endswith("you had a point?") for who, t in between)
        assert any(t in boardroom.NOTHING_TO_ADD for _, t in between)  # the others: "Nothing to add."
        mark = len(lines)
        await say(session, "I agree")
        await said_after(wire, mark, lambda t: t == boardroom.DECIDE_ASK, 30)
        after = texts(wire)[mark:]
        assert after[0].startswith("The options.") and any(t.startswith("My recommendation is") for t in after)
        no_loops(wire, voices)
    finally:
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
async def test_g17_look_into_something_first_then_the_options(finance: Any, policy: str) -> None:
    session, wire, _manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await agreed(session, wire)
        await said_after(wire, 0, lambda t: t == boardroom.CONCUR_ASK, 30)
        # The owner answers once the question has been heard (fix round 3: the fake voice sends the agenda ahead;
        # a turn while it is still being heard is a question during the findings, not the answer to this one).
        ahead = max(0.0, session.speaking_until - session.clock()) + 1.0
        real = session.clock
        session.clock = lambda: real() + ahead
        mark = len(texts(wire))
        await say(session, "What is our runway?")  # "should we look into something?": the owner's point first
        await said_after(wire, mark, lambda t: t == boardroom.DECIDE_ASK, 60)
        after = says(wire)[mark:]
        options = next(i for i, (_, t) in enumerate(after) if t.startswith("The options."))
        assert any(who == "financial_analyst" for who, _ in after[:options])  # answered before the options
        no_loops(wire, voices)
    finally:
        await session.close()


# --- G18 close, then total silence ------------------------------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
async def test_g18_close_then_total_silence(finance: Any, policy: str) -> None:
    session, wire, manager, voices = golden(finance, policy, close_remind_s=0.3, silence_ask_s=0.3)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        mark = len(texts(wire))
        await say(session, "Thanks, let's close the meeting")
        await said_after(wire, mark, lambda t: t.endswith(boardroom.CLOSE_ASK), 15)
        summary = next(t for t in texts(wire)[mark:] if t.endswith(boardroom.CLOSE_ASK))
        assert summary.startswith(boardroom.CLOSE_OPEN) and "The team found" in summary
        assert "Next:" not in summary  # the next actions come after "memo or keep open"
        await say(session, "Keep it open")
        await said_after(wire, mark, lambda t: t.endswith(boardroom.THANKS), 15)
        thanks = texts(wire)[-1]
        assert thanks.startswith(boardroom.KEPT_OPEN) and "Next:" in thanks  # actions, then "Thank you, everyone."
        end = len(texts(wire))
        for _ in range(3):
            await say(session, "Close the meeting.")  # pressed again: ignored
        await asyncio.sleep(1.2)  # no reminder, no "Anything else?", no line of any kind
        assert texts(wire)[end:] == []
        assert manager.session(session.session_id).floor.state is FloorState.CLOSED
        await say(session, "What is our runway?")  # the owner starts something new: she answers again
        await wait_for(lambda: len(texts(wire)) > end, 15)
        no_loops(wire, voices)
    finally:
        await session.close()


# --- G19 the cost check-in at the estimate ----------------------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
async def test_g19_cost_check_in_at_the_estimate(
    finance: Any, policy: str, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.conversation.manager as lane

    monkeypatch.setattr(lane, "AGENT_TOKENS", (5, 5))  # the fake's calls are tiny; so is its estimate
    session, wire, manager, voices = golden(finance, policy)
    router = manager.orchestrator.router
    router.cloud = FakeProvider(default=responder, name="groq", model="paid-model", is_cloud=True)
    router.cloud_allowed = True
    router.ledger = CostLedger(tmp_path / "calls.jsonl", prices={"paid-model": (400.0, 2000.0)})
    manager.orchestrator.approval_policy = "never"  # the team's agreement at the table is the one approval (§9)
    manager.orchestrator.currency_rate = lambda: ("INR", 85.0)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await agreed(session, wire)
        await said_after(wire, 0, lambda t: "This should cost about ₹" in t, 15)
        estimate = next(t for t in texts(wire) if "This should cost about" in t)
        assert "\u2013" in estimate  # a range
        await said_after(wire, 0, lambda t: t.startswith("We've used about ₹") and t.endswith("Shall I continue?"))
        calls = len(router.cloud.calls)
        await asyncio.sleep(0.5)
        assert len(router.cloud.calls) == calls  # no further cloud calls until the owner says yes
        checks = [m for m in manager.bus.history() if m.data.get("kind") == "cost_check"]
        assert len(checks) == 1  # asked once, with its Continue button (the narration kind)
        mark = len(texts(wire))
        await say(session, "Continue")
        await said_after(wire, mark, lambda t: t == boardroom.CONCUR_ASK, 60)  # the meeting carries on
        assert len(router.cloud.calls) > calls
        assert sum(t.endswith("Shall I continue?") for t in texts(wire)) == 1  # never asked again
        no_loops(wire, voices)
    finally:
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
async def test_g19_local_only_never_asks(finance: Any, policy: str) -> None:
    session, wire, _manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        assert not any("This should cost" in t or "Shall I continue?" in t for t in texts(wire))
        no_loops(wire, voices)
    finally:
        await session.close()


# --- G20 continue a kept-open meeting ---------------------------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
async def test_g20_continue_a_kept_open_meeting_without_intros(finance: Any, policy: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        await say(session, "Let's park it")
        await said_after(wire, 0, lambda t: t.endswith(boardroom.THANKS), 15)
        assert manager.kept_meeting is not None
        mark = len(texts(wire))
        await say(session, "Continue the meeting")
        await said_after(wire, mark, lambda t: t.startswith(boardroom.WELCOME_BACK), 15)
        recap = next(t for t in texts(wire)[mark:] if t.startswith(boardroom.WELCOME_BACK))
        assert "Last time we found" in recap and recap.endswith(boardroom.PICK_UP)
        assert not any(m.get("intro") for m in wire.of("say")[mark:])  # no introductions
        turn = next(m for m in wire.of("turn") if m["text"] == "Continue the meeting")
        assert turn["outcome"]["go_to"] == "boardroom" and turn["outcome"]["meeting"] == "open"
        assert any(m.get("continued") for m in wire.of("meeting"))  # the same team re-seated, the charter shown
        await say(session, "Yes")
        await said_after(wire, mark, lambda t: t == boardroom.DECIDE_ASK, 30)
        after = texts(wire)[mark:]
        assert any(t.startswith("The options.") for t in after)
        assert not any(boardroom.unframed(t) in FINDINGS.values() for t in after)  # no findings round again
        no_loops(wire, voices)
    finally:
        await session.close()


async def test_continue_typed_with_voice_off_gives_the_options(finance: Any) -> None:
    session, wire, manager, _voices = golden(finance)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        await say(session, "Let's park it")
        await said_after(wire, 0, lambda t: t.endswith(boardroom.THANKS), 15)
        recap = await manager.turn(session.session_id, "Continue the meeting")
        assert recap.reply.startswith(boardroom.WELCOME_BACK)
        options = await manager.turn(session.session_id, "Yes")  # typed: the options come as the reply
        assert options.reply.startswith("The options.") and options.reply.endswith(boardroom.DECIDE_ASK)
        assert manager.session(session.session_id).floor.waiting is None
        assert manager.cost.run_id is None  # a closed meeting's cost check-in never outlives it
    finally:
        await session.close()


# --- G21 talk-to routing is exact -------------------------------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize(
    ("said", "agent"),
    [
        ("I want to talk to Devil's Advocate", "devils_advocate"),
        ("I want to talk to the Devil's Advocate.", "devils_advocate"),
        ("I want to talk to devils advocate", "devils_advocate"),
        ("I want to talk to the Librarian", "librarian"),
        ("I want to talk to Regulatory and Tax", "regulatory_tax"),
    ],
)
async def test_g21_i_want_to_talk_to_brings_that_exact_agent(finance: Any, policy: str, said: str, agent: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, said)
        await said_after(wire, 0, lambda t: t == meet.talk_opening(agent), 3)  # within about a second (§11.1)
        assert manager.session(session.session_id).floor.talking_to == agent
        others = {who for who, _ in says(wire)} - {HOST, agent}
        assert not others  # never another agent
        no_loops(wire, voices)
    finally:
        await session.close()


def test_silence_question_is_said_once(finance: Any) -> None:
    assert SILENCE_ASK == "Anything else you'd like to discuss on this?"


# --- §11.8 silence and filler -----------------------------------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
async def test_silence_after_an_answer_brings_one_question_then_silence(finance: Any, policy: str) -> None:
    session, wire, _manager, voices = golden(finance, policy, silence_ask_s=0.4)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, "What's the situation in Dubai?")
        await said_after(wire, 0, lambda t: t == meet.explore_question("Dubai"), 20)
        await said_after(wire, 0, lambda t: t == SILENCE_ASK, 10)
        await asyncio.sleep(1.2)
        assert texts(wire).count(SILENCE_ASK) == 1 and texts(wire)[-1] == SILENCE_ASK  # once, then she waits
        no_loops(wire, voices)
    finally:
        await session.close()


async def test_no_on_screen_filler_a_figure_is_said_the_spoken_way(finance: Any) -> None:
    from app.voice.session import ON_SCREEN

    session, wire, _manager, _voices = golden(finance)
    await session.start()
    try:
        await session._say("conversation", "Our runway is 11.2 months at $32,347 a month.", None, None, keep=True)
        await wait_for(lambda: any("11.2" in m["text"] for m in wire.of("say")), 10)  # after the greeting and notice
        line = wire.of("say")[-1]
        assert line["text"] != ON_SCREEN and "11.2" in line["text"]  # the words on screen are the line itself
        assert not any(m["text"] == ON_SCREEN for m in wire.of("say"))
    finally:
        await session.close()


# --- §11.10 time-aware moderation -------------------------------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize("answer", ["Carry on", "Yes, let's hear them"])
async def test_a_long_one_to_one_brings_one_moderation_question(finance: Any, policy: str, answer: str) -> None:
    session, wire, manager, voices = golden(finance, policy, one_to_one_s=0.0)
    session.tts.ms_per_word = 60.0
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await agreed(session, wire)
        floor = manager.session(session.session_id).floor
        await wait_for(lambda: any(t == "Librarian, what do we know?" for t in texts(wire)), 60)
        await session.control({"type": "talk_to", "agent": "librarian"})  # others still have findings to give
        await said_after(wire, 0, lambda t: t == boardroom.hand_over_to("librarian"), 15)
        mark = len(texts(wire))
        await say(session, "What did we decide last time?")
        await said_after(wire, mark, lambda t: t.startswith("We still have "), 20)
        ask = next(t for t in texts(wire)[mark:] if t.startswith("We still have "))
        assert ask.endswith("Shall we come back to the Librarian after?") and "Financial Analyst" in ask
        mark = len(texts(wire))
        await say(session, answer)
        if answer == "Carry on":
            asked = len(texts(wire))
            await say(session, "Why did we park it?")
            await wait_for(lambda: any(w == "librarian" for w, _ in says(wire)[asked:]), 15)
            await asyncio.sleep(0.5)
            assert not any(t.startswith("We still have ") for t in texts(wire)[mark:])  # never asked again
            assert floor.talking_to == "librarian"
        else:
            await said_after(wire, mark, lambda t: t == boardroom.CONCUR_ASK, 60)  # the agenda resumes
            assert floor.talking_to is None
        no_loops(wire, voices)
    finally:
        await session.close()
