"""Golden conversations (MEETING_SPEC §10): G1-G10 and G12, with team approval ON, fakes only.

Each test drives the real voice session (typed turns over its socket, as the panel's box does) against the real
conversation manager and orchestrator, with fake models, a fake recogniser and a fake voice. G11 (the next day, from
the decision record) is the next session's (§8).

G12 runs inside every test from G3 on: no line is spoken twice in a row, and every line is said in its speaker's own
voice (F60).
"""

from __future__ import annotations

import asyncio
import itertools
import re
from typing import Any

import pytest

from app.conversation import agree as meet
from app.conversation.floor import FloorState
from app.conversation.manager import DEEPER, RETURN_TO_PROPOSAL
from app.llm.fake import FakeProvider
from app.voice import boardroom
from app.voice.cast import HOST, load_cast
from tests.test_m7g2b import FINDINGS, voiced
from tests.test_m7g2b import finance as finance_fixture
from tests.test_voice_round2 import wait_for

finance = finance_fixture

DUBAI = "Should we open an office in Dubai?"
# One-to-one answers differ by question, as a real agent's would (the same answer twice is G12's "I covered that").
ANSWERS = {
    "Market Scout": [
        ("rival", "Three local rivals sell into our space there, mostly to large firms."),
        ("situation", "Demand for our product in Dubai is still unproven, but enquiries are growing."),
        ("rent", "Office rents in the free zones keep rising this year."),
        ("weather", "That is outside my market brief, so I can't say."),
        ("football", "Sport is not something I research for this decision."),
        ("holiday", "Holidays are outside what I look at."),
        ("film", "Films are not part of my market research."),
    ],
    "Financial Analyst": [
        ("afford", "We can afford a small office if local rents stay flat."),
        ("cash", "Our cash position is steady this quarter."),
    ],
    "Devil's Advocate": [("worry", "My worry is that nobody owns the launch.")],
}


def responder(messages: list[Any], tools: Any, schema: Any) -> str:
    system = str(messages[0].content) if messages else ""
    asked = str(messages[-1].content).lower() if messages else ""
    for name, text in FINDINGS.items():
        if f"You are the {name}" in system:
            question = asked.split("founder's message:", 1)[-1]
            for word, answer in ANSWERS.get(name, []):
                if word in question:
                    return answer
            return text
    return "My view: start small and check demand first."


def golden(finance: Any, policy: str = "always", **options: Any) -> tuple[Any, ...]:
    options.setdefault("spec11", True)  # MEETING_SPEC §11 (founder re-test 5 Dec) wins where it differs
    options.setdefault("provider", FakeProvider(default=responder))
    session, wire, _stt, tts, manager = voiced(finance, approval_policy=policy, **options)
    manager.spec11 = options["spec11"]
    manager.offer_deeper = True  # the whole journey (§1): "Want a deeper look?" before the team is proposed
    voices: list[tuple[str, str | None]] = []
    synthesize = tts.synthesize

    def heard(text: str, voice: str | None = None) -> Any:
        current = session._current  # the line being said: whose voice it must be (None: a warm-up, not a line)
        if current is not None:
            voices.append((current.speaker, voice))
        return synthesize(text, voice)

    tts.synthesize = heard  # type: ignore[method-assign]
    return session, wire, manager, voices


def says(wire: Any) -> list[tuple[str, str]]:
    return [(m.get("speaker") or HOST, m["text"]) for m in wire.of("say")]


def texts(wire: Any) -> list[str]:
    return [t for _, t in says(wire)]


def no_loops(wire: Any, voices: list[tuple[str, str | None]]) -> None:
    """G12: no line is spoken twice in a row, and every line is said in its speaker's voice (F60)."""
    lines = texts(wire)
    repeats = [a for a, b in itertools.pairwise(lines) if a == b]
    assert not repeats, repeats
    cast = load_cast()
    wrong = [(who, voice) for who, voice in voices if voice != cast.voice(who)]
    assert not wrong, wrong


async def say(session: Any, text: str) -> None:
    await session.control({"type": "text", "text": text})


async def said_after(wire: Any, start: int, check: Any, timeout: float = 20) -> None:
    await wait_for(lambda: any(check(t) for t in texts(wire)[start:]), timeout)


async def floor_to(wire: Any, start: int, agent: str, timeout: float = 20) -> None:
    """The floor went to `agent`: its own first line (B3 0.3: in the boardroom a seated agent just answers, with no
    "Sure, I'll hand over to <role>."), or the hand-over line where it is still said (from Home)."""
    handed = boardroom.hand_over_to(agent)
    seen = [i for i, m in enumerate(wire.messages) if isinstance(m, dict) and m.get("type") == "say"]
    begin = seen[start] if start < len(seen) else len(wire.messages)

    def given() -> bool:
        messages = [m for m in wire.messages[begin:] if isinstance(m, dict)]
        if any(m.get("type") == "say" and str(m.get("text", "")).startswith(handed) for m in messages):
            return True
        turned = next(
            (
                i
                for i, m in enumerate(messages)
                if m.get("type") == "turn" and (m.get("outcome") or {}).get("talking_to") == agent
            ),
            None,
        )
        if turned is None and any(m.get("type") == "turn" for m in messages):
            return False  # an owner turn gave the floor to someone else
        # a face tapped (a control, no owner turn): the agent's own first line after the tap
        return any(
            m.get("type") == "say" and m.get("speaker") == agent and not m.get("intro") for m in messages[turned or 0 :]
        )

    await wait_for(given, timeout)


async def answered_by(wire: Any, start: int, speaker: str, count: int = 1, timeout: float = 20) -> None:
    """Waits until `speaker` has said `count` lines after `start` (Market Scout's own no-data rule may answer
    before the model, so the words are hers, not the fake's)."""
    await wait_for(lambda: sum(who == speaker for who, _ in says(wire)[start:]) >= count, timeout)


def spawned(manager: Any) -> list[str]:
    return [e.agent_id or "" for e in manager.bus.history() if e.type == "agent.spawned"]


async def meeting(session: Any, wire: Any, text: str = DUBAI) -> None:
    """The journey to a finished agenda: decision, "Want a deeper look?", yes, the team, agreed, the agenda."""
    await say(session, text)
    await said_after(wire, 0, lambda t: t.endswith(DEEPER), 15)
    await say(session, "Yes")
    await said_after(wire, 0, lambda t: t.endswith("Anyone else, or fewer?"), 15)
    await say(session, "That's fine")
    await said_after(wire, 0, lambda t: t == boardroom.CONCUR_ASK, 30)  # §11.6: the owner's concurrence first
    await say(session, "I agree")
    await said_after(wire, 0, lambda t: t == boardroom.DECIDE_ASK, 30)


# --- G1 explore ------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("policy", ["always", "cloud_only"])
async def test_g1_explore_gives_a_short_answer_and_one_question_no_team(finance: Any, policy: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, "What's the situation in Dubai?")
        await said_after(wire, 0, lambda t: t == meet.explore_question("Dubai"), 20)
        lines = texts(wire)
        assert sum(t.endswith("?") and "weighing up" in t for t in lines) == 1  # one question back
        assert not any(DEEPER in t or "Anyone else, or fewer?" in t or t.startswith("Team:") for t in lines)
        assert not any("approval" in t.lower() for t in lines)
        assert not any(run.agree for run in manager.orchestrator.runs.values())  # no team
        no_loops(wire, voices)
    finally:
        await session.close()


# --- G2 intent -> offer -> proposal -> boardroom ----------------------------------------------------------------------
@pytest.mark.parametrize("policy", ["always", "cloud_only"])
async def test_g2_intent_offer_then_proposal_then_boardroom(finance: Any, policy: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, "I'm thinking of a small office")
        await said_after(wire, 0, lambda t: t.endswith(DEEPER), 15)
        offer = next(t for t in texts(wire) if t.endswith(DEEPER))
        assert offer.startswith("So the question is whether to open a small office")
        await asyncio.sleep(0.3)
        assert not any("Anyone else, or fewer?" in t for t in texts(wire))  # no team before the yes
        assert not spawned(manager)
        await say(session, "yes")
        await said_after(wire, 0, lambda t: t.endswith("Anyone else, or fewer?"), 15)
        assert not spawned(manager)  # proposed, not run
        await say(session, "That's fine")
        await wait_for(lambda: any(m["outcome"].get("go_to") == "boardroom" for m in wire.of("turn")), 15)
        await wait_for(lambda: any(m.get("intro") for m in wire.of("say")), 15)  # the members are introduced
        assert manager.session(session.session_id).floor.state is FloorState.ROUND
        no_loops(wire, voices)
    finally:
        await session.close()


# --- G3 the full agenda -----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("policy", ["always", "cloud_only"])
async def test_g3_the_full_agenda_in_order(finance: Any, policy: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        table = says(wire)
        start = next(i for i, (_, t) in enumerate(table) if t.startswith("Our objective:"))
        agenda = table[start:]
        assert agenda[0][0] == HOST and agenda[0][1].endswith(
            "Sreedhar has this question. Let's hear from each of you."
        )
        reporters = [who for who, t in agenda if who != HOST and boardroom.unframed(t) in FINDINGS.values()]
        assert len(set(reporters)) >= 2  # each agent in its own voice
        if "librarian" in reporters:
            assert reporters[0] == "librarian"  # Librarian first: what we know
        position = {
            "challenge": next(i for i, (who, _) in enumerate(agenda) if who == "devils_advocate"),
            "options": next(i for i, (_, t) in enumerate(agenda) if t.startswith("The options.")),
            "recommendation": next(i for i, (_, t) in enumerate(agenda) if t.startswith("My recommendation is")),
            "decide": next(i for i, (_, t) in enumerate(agenda) if t == boardroom.DECIDE_ASK),
        }
        assert position["challenge"] < position["options"] < position["recommendation"] < position["decide"]
        options = agenda[position["options"]][1]
        assert "Wait, or do nothing" in options and "runway" in options
        assert re.search(r"with (low|medium|high) confidence", agenda[position["recommendation"]][1])
        assert wire.of("meeting")[-1]["charter"]["objective"] == DUBAI  # the charter is on screen
        mark = len(texts(wire))
        await say(session, "Let's park it")  # decide: park it
        # §11.11: kept open, then up to three next actions, then "Thank you, everyone."
        await said_after(wire, mark, lambda t: t.startswith(boardroom.KEPT_OPEN) and t.endswith(boardroom.THANKS), 15)
        assert manager.session(session.session_id).floor.state is FloorState.CLOSED
        no_loops(wire, voices)
    finally:
        await session.close()


# --- G4 founder bug 3 Dec ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("policy", ["always", "cloud_only"])
async def test_g4_speak_to_market_scout_during_her_answer(finance: Any, policy: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, "Can we open dubai office?")
        await say(session, "Can I speak to Market Scout?")  # during her answer
        await said_after(wire, 0, lambda t: t == meet.talk_opening("market_scout"), 15)
        mark = len(texts(wire))
        await say(session, "What's the situation in Dubai?")
        await answered_by(wire, mark, "market_scout")  # Market Scout answers
        assert all(who == "market_scout" for who, _ in says(wire)[mark:])  # and not the Advisor
        await asyncio.sleep(0.3)
        decide = [r for r in manager.orchestrator.runs.values() if r.agree]
        assert decide and all(r.approved is not True for r in decide)
        assert not spawned_for(manager, decide)  # no team runs
        mark = len(texts(wire))
        await say(session, "Back to the Advisor")
        await said_after(wire, mark, lambda t: t == RETURN_TO_PROPOSAL, 15)
        await asyncio.sleep(0.3)
        assert not spawned_for(manager, [r for r in manager.orchestrator.runs.values() if r.agree])  # waits for yes
        no_loops(wire, voices)
    finally:
        await session.close()


def spawned_for(manager: Any, runs: list[Any]) -> list[str]:
    ids = {r.run_id for r in runs}
    return [e.agent_id or "" for e in manager.bus.history() if e.type == "agent.spawned" and e.run_id in ids]


# --- G5 one-to-one ----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("policy", ["always", "cloud_only"])
async def test_g5_three_questions_in_a_row_all_answered_by_market_scout(finance: Any, policy: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, "Can I speak to Market Scout?")
        await said_after(wire, 0, lambda t: t == meet.talk_opening("market_scout"), 15)
        mark = len(texts(wire))
        for question in ("What's the situation in Dubai?", "Who are our rivals there?", "Are rents going up there?"):
            asked = len(texts(wire))
            await say(session, question)
            await answered_by(wire, asked, "market_scout")
            await wait_for(lambda: manager.state(session.session_id)["running"] is False, 20)
        after = says(wire)[mark:]
        assert after and all(who == "market_scout" for who, _ in after), after  # no Advisor lines at all
        assert not any(t in ("On it.", "Want me to go on?") for _, t in after)  # no filler (F59)
        assert not any(r.approved is False for r in manager.orchestrator.runs.values())  # no approval held it
        no_loops(wire, voices)
    finally:
        await session.close()


# --- G6 switch --------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("policy", ["always", "cloud_only"])
async def test_g6_switch_from_market_scout_to_the_financial_analyst(finance: Any, policy: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, "Can I speak to Market Scout?")
        await said_after(wire, 0, lambda t: t == meet.talk_opening("market_scout"), 15)
        await say(session, "Can I speak to the Financial Analyst?")
        # B3 0.3: in the boardroom an agent who is not seated joins through the B2 hand-in
        await said_after(wire, 0, lambda t: t == "George, the Financial Analyst, has joined.", 15)
        assert boardroom.hand_over_to("financial_analyst") not in texts(wire)
        assert manager.session(session.session_id).floor.talking_to == "financial_analyst"
        mark = len(texts(wire))
        await say(session, "How does our cash look this quarter?")
        await answered_by(wire, mark, "financial_analyst")  # F61: the agent switched to answers next
        assert not any(m["speaker"] == "market_scout" for m in wire.of("say")[mark:])
        no_loops(wire, voices)
    finally:
        await session.close()


# --- G7 drift ---------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("policy", ["always", "cloud_only"])
async def test_g7_four_off_topic_questions_bring_one_focus_line(finance: Any, policy: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        await say(session, "Can I speak to Market Scout?")
        await said_after(wire, 0, lambda t: t == meet.talk_opening("market_scout"), 15)
        mark = len(texts(wire))
        for question in (
            "What's the weather like?",
            "Who won the football?",
            "Where should I go on holiday?",
            "Any good films?",
        ):
            asked = len(texts(wire))
            await say(session, question)
            await answered_by(wire, asked, "market_scout")
            await wait_for(lambda: manager.state(session.session_id)["running"] is False, 20)
        await said_after(wire, mark, lambda t: t.startswith("Let's stay focused on"), 15)
        await asyncio.sleep(0.3)
        focus = [(who, t) for who, t in says(wire)[mark:] if t.startswith("Let's stay focused on")]
        assert len(focus) == 1 and focus[0][0] == HOST  # one focus line, from the Advisor
        assert "Market Scout before we move on?" in focus[0][1]
        no_loops(wire, voices)
    finally:
        await session.close()


# --- G8 join in during findings ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("policy", ["always", "cloud_only"])
async def test_g8_join_in_during_findings_then_the_agenda_resumes(finance: Any, policy: str) -> None:
    session, wire, _manager, voices = golden(finance, policy)
    await session.start()
    session.tts.ms_per_word = 250.0  # spoken at a pace, so Join in lands in the findings round
    try:
        await asyncio.sleep(0.05)
        await say(session, DUBAI)
        await said_after(wire, 0, lambda t: t.endswith(DEEPER), 15)
        await say(session, "Yes")
        await said_after(wire, 0, lambda t: t.endswith("Anyone else, or fewer?"), 15)
        await say(session, "That's fine")
        await said_after(
            wire, 0, lambda t: boardroom.unframed(t) in FINDINGS.values(), 30
        )  # the findings round has begun
        await session.control({"type": "join_in"})
        await said_after(wire, 0, lambda t: t.endswith("go ahead."), 15)  # the floor is the member's
        mark = len(texts(wire))
        assert boardroom.DECIDE_ASK not in texts(wire)  # joined during the findings, before the options
        await say(session, "What is our runway?")
        await said_after(wire, mark, lambda t: t.startswith("As I was saying"), 60)  # the agenda resumes
        # §11.6: the question may have been taken as the answer to the concurrence question (then the options follow
        # it); if it came before that question, she asks it and waits for the owner.
        await said_after(wire, mark, lambda t: t in (boardroom.CONCUR_ASK, boardroom.DECIDE_ASK), 90)
        if boardroom.DECIDE_ASK not in texts(wire)[mark:]:
            await asyncio.sleep(0.5)
        if boardroom.DECIDE_ASK not in texts(wire)[mark:]:
            await say(session, "I agree")
        await said_after(wire, mark, lambda t: t == boardroom.DECIDE_ASK, 90)  # and runs to the decision
        assert boardroom.FINISH_OR_MOVE_ON not in texts(wire)
        runway = [m for m in wire.of("say")[mark:] if "runway" in m["text"].lower() and m["speaker"] != HOST]
        assert runway and runway[0]["speaker"] == "financial_analyst"  # handed to its owner
        no_loops(wire, voices)
    finally:
        await session.close()


# --- G9 commands go to the Advisor ------------------------------------------------------------------------------------
@pytest.mark.parametrize("policy", ["always", "cloud_only"])
async def test_g9_create_the_memo_while_talking_to_the_devils_advocate(finance: Any, policy: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        await say(session, "Can I speak to the Devil's Advocate?")
        await said_after(wire, 0, lambda t: t == meet.talk_opening("devils_advocate"), 15)
        mark = len(texts(wire))
        await say(session, "What worries you most?")
        await answered_by(wire, mark, "devils_advocate")
        await wait_for(lambda: manager.state(session.session_id)["running"] is False, 20)
        mark = len(texts(wire))
        await say(session, "Create the memo")
        await said_after(wire, mark, lambda t: t.startswith("Writing the memo"), 15)
        memo = next(m for m in wire.of("say")[mark:] if m["text"].startswith("Writing the memo"))
        assert memo["speaker"] == HOST  # F57: the Advisor handles it
        assert manager.session(session.session_id).floor.talking_to is None
        no_loops(wire, voices)
    finally:
        await session.close()


# --- G10 close mid-speech ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("policy", ["always", "cloud_only"])
async def test_g10_close_mid_speech_finish_or_stop_then_one_summary(finance: Any, policy: str) -> None:
    session, wire, _manager, voices = golden(finance, policy, close_remind_s=0.4)
    session.tts.ms_per_word = 400.0  # long lines, so the close lands mid-speech
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, DUBAI)
        await said_after(wire, 0, lambda t: t.endswith(DEEPER), 30)
        await say(session, "Yes")
        await said_after(wire, 0, lambda t: t.endswith("Anyone else, or fewer?"), 30)
        await say(session, "That's fine")
        await said_after(wire, 0, lambda t: boardroom.unframed(t) in FINDINGS.values(), 60)
        await wait_for(lambda: heard(session) not in (None, HOST), 60)  # an agent is mid-point
        await say(session, "Close the meeting")
        await said_after(
            wire, 0, lambda t: t.startswith("Shall I let ") and t.endswith("finish the point, or stop now?")
        )
        mark = len(texts(wire))
        await say(session, "stop now")
        await said_after(wire, mark, lambda t: t.endswith(boardroom.CLOSE_ASK), 30)
        for _ in range(5):  # Close pressed five times
            await say(session, "Close the meeting.")
        await said_after(wire, mark, lambda t: t == boardroom.CLOSE_REMIND, 30)
        await asyncio.sleep(1.5)
        after = texts(wire)[mark:]
        assert not any(t == boardroom.DECIDE_ASK or t.startswith("The options.") for t in after)  # silence at once
        assert sum(t.endswith(boardroom.CLOSE_ASK) for t in after) == 1  # one summary, one question
        assert after.count(boardroom.CLOSE_REMIND) == 1  # one reminder, then silence
        assert sum(t.endswith("finish the point, or stop now?") for t in texts(wire)) == 1  # no repeats
        assert after[-1] == boardroom.CLOSE_REMIND
        no_loops(wire, voices)
    finally:
        await session.close()


def heard(session: Any) -> str | None:
    """Whose line the owner hears now (the audio plays behind the lines being made)."""
    now = session.clock()
    playing = [item.speaker for end, item in session._playing if end > now]
    return playing[0] if playing else None


@pytest.mark.parametrize("policy", ["always", "cloud_only"])
async def test_g10_close_mid_speech_finish_lets_that_one_point_end(finance: Any, policy: str) -> None:
    session, wire, _manager, voices = golden(finance, policy, close_remind_s=5)
    session.tts.ms_per_word = 400.0
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, DUBAI)
        await said_after(wire, 0, lambda t: t.endswith(DEEPER), 30)
        await say(session, "Yes")
        await said_after(wire, 0, lambda t: t.endswith("Anyone else, or fewer?"), 30)
        await say(session, "That's fine")
        await said_after(wire, 0, lambda t: boardroom.unframed(t) in FINDINGS.values(), 60)
        await wait_for(lambda: heard(session) not in (None, HOST), 60)  # an agent is mid-point
        await say(session, "Close the meeting")
        await said_after(wire, 0, lambda t: t.endswith("finish the point, or stop now?"))
        asked = next(t for t in texts(wire) if t.endswith("finish the point, or stop now?"))
        mark = len(texts(wire))
        await say(session, "Let them finish")
        await said_after(wire, mark, lambda t: t.endswith(boardroom.CLOSE_ASK), 30)
        after = says(wire)[mark:]
        speaker = after[0][0]
        assert speaker != HOST and load_cast().get(speaker).name in asked  # that one point, by whom she named
        assert after[1][1].endswith(boardroom.CLOSE_ASK)  # then CLOSING: no other queued turn is said
        no_loops(wire, voices)
    finally:
        await session.close()


# --- §5: while the team works, a one-to-one question is answered at once ----------------------------------------------
async def test_while_the_team_works_the_agent_answers_at_once_or_says_it_is_busy(finance: Any) -> None:
    from app.conversation.manager import BUSY
    from tests.test_m7g2a import proposed
    from tests.test_m7g2b import lane as plain_lane
    from tests.test_voice_round2 import finished

    manager = plain_lane(finance)
    gate = asyncio.Event()
    provider = manager.orchestrator.router.local
    complete = provider._complete

    async def held(*args: Any, **kwargs: Any) -> Any:
        system = str(args[0][0].content) if args and args[0] else ""
        if "You are the Financial Analyst" in system and not gate.is_set():
            await asyncio.wait_for(gate.wait(), 10)  # the team's numbers take a while
        return await complete(*args, **kwargs)

    provider._complete = held  # type: ignore[method-assign]
    decide = await manager.turn("s", "Should we open an office in Dubai?")
    await proposed(manager, "s")
    await manager.turn("s", "Go ahead")
    team = manager.orchestrator.runs[decide.run_id]
    for _ in range(500):
        working = manager._working_in(team)
        if "financial_analyst" in working and "market_scout" not in working:  # she has done her part; he has not
            break
        await asyncio.sleep(0.02)
    await manager.turn("s", "Can I speak to Market Scout?")
    asked = await manager.turn("s", "Who are our rivals there?")
    assert asked.run_id != team.run_id and manager.orchestrator.runs[asked.run_id].solo == "market_scout"
    assert manager.session("s").run_id == team.run_id  # the team carries on as the session's run
    await finished(manager, asked.run_id)
    assert not team.task.done()  # answered at once, beside the team
    await manager.turn("s", "Can I speak to the Financial Analyst?")
    busy = await manager.turn("s", "What are you finding?")
    assert busy.talking_to == "financial_analyst" and BUSY in manager.session("s").narration
    await manager.turn("s", "Can I speak to Market Scout?")
    beside = await manager.turn("s", "Are rents going up there?")
    await manager.turn("s", "Close the meeting.")  # stop now: the answer beside the team goes quiet too
    side = manager.orchestrator.runs[beside.run_id]
    assert beside.run_id in manager.session("s").superseded and (side.cancel_requested or side.task.done())
    gate.set()
    await finished(manager, team.run_id)
