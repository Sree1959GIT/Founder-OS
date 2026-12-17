"""Golden conversations G28-G32 (MEETING_SPEC §11.20-11.24, founder test 5 Dec on 35f54e3), team approval ON.

Each test drives the real voice session against the real conversation manager and orchestrator, under both approval
policies, with the founder's exact phrases, and ends with the G12 check (no line twice in a row, every line in its
speaker's own voice). The meeting record (§11.20) is the single context every agent turn of a meeting reads.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from app.conversation import agree as meet
from app.conversation.floor import FloorState
from app.conversation.manager import DEEPER, RETURN_TO_PROPOSAL, new_question
from app.conversation.record import NOTHING_YET, MeetingRecord, slug
from app.voice import boardroom
from tests.test_m7g2b import finance as finance_fixture
from tests.test_meeting_golden import floor_to, golden, meeting, no_loops, responder, said_after, say, says, texts
from tests.test_voice_round2 import wait_for

finance = finance_fixture
POLICIES = ["always", "cloud_only"]
FILLER = ("The answer is ready", "Want me to go on?", "Want me to go through the risks?", RETURN_TO_PROPOSAL)


def prompts_seen(manager: Any) -> list[tuple[str, str]]:
    """Every (system, user) prompt the fake model was given, in order (wraps the golden responder)."""
    seen: list[tuple[str, str]] = []
    provider = manager.orchestrator.router.local

    def spy(messages: list[Any], tools: Any, schema: Any) -> str:
        system = str(messages[0].content) if messages else ""
        user = "\n".join(str(m.content) for m in messages[1:])
        seen.append((system, user))
        return responder(messages, tools, schema)

    provider.default = spy
    return seen


def runs_started(manager: Any) -> int:
    return len(manager.orchestrator.runs)


def team_lines(wire: Any, start: int = 0) -> list[str]:
    return [t for t in texts(wire)[start:] if t.startswith("Team:") or t.endswith("writing your answer now.")]


# --- G28 "repeat what you said" from the record -----------------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
async def test_g28_devils_advocate_repeats_his_challenge_from_the_record(finance: Any, policy: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire, "Should we open an office in Dubai?")
        record = manager.meeting_record(session.session_id)
        challenge = record.challenge[0][1]  # the challenge as it was said at the table
        assert record.challenge[0][0] == "devils_advocate" and (record.challenge[0][0], challenge) in says(wire)
        mark = len(texts(wire))
        await say(session, "I want to speak to Devil's Advocate")
        await floor_to(wire, mark, "devils_advocate", 15)
        before = runs_started(manager)
        mark = len(texts(wire))
        await say(session, "Repeat what you said")
        await said_after(wire, mark, lambda t: t.startswith("I said:"), 15)
        who, line = next((w, t) for w, t in says(wire)[mark:] if t.startswith("I said:"))
        assert who == "devils_advocate"  # in his own voice
        assert challenge in line  # his earlier challenge, from the record
        assert "I don't know" not in line
        assert runs_started(manager) == before  # a turn inside the meeting, never a new run
        assert not team_lines(wire, mark)  # never "Team: Devil's Advocate."
        floor = manager.session(session.session_id).floor
        assert floor.state is FloorState.AGENT and floor.talking_to == "devils_advocate"
        no_loops(wire, voices)
    finally:
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
async def test_g28_a_one_to_one_answer_reads_the_meeting_record(finance: Any, policy: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    seen = prompts_seen(manager)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire, "Should we open an office in Dubai?")
        challenge = manager.meeting_record(session.session_id).challenge[0][1]
        await say(session, "I want to speak to Devil's Advocate")
        mark, asked = len(texts(wire)), len(seen)
        await say(session, "What worries you most?")
        await wait_for(lambda: any(w == "devils_advocate" for w, _ in says(wire)[mark:]), 20)
        await wait_for(lambda: any("Devil's Advocate" in s for s, _ in seen[asked:]), 20)
        prompt = next(u for s, u in seen[asked:] if "Devil's Advocate" in s)
        assert "MEETING RECORD" in prompt and "Objective: Should we open an office in Dubai?" in prompt
        assert "Findings so far:" in prompt and challenge in prompt  # every agent's findings and the challenge
        assert "Last turns of talk:" in prompt and "Founder: I want to speak to Devil's Advocate" in prompt
        assert not team_lines(wire, mark)
        no_loops(wire, voices)
    finally:
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
async def test_g28_what_did_the_financial_analyst_say(finance: Any, policy: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire, "Should we open an office in Dubai?")
        finding = manager.meeting_record(session.session_id).said_by("financial_analyst")[-1]
        assert ("financial_analyst", finding) in says(wire)  # said at the table in his own voice
        await say(session, "I want to speak to Devil's Advocate")
        before, mark = runs_started(manager), len(texts(wire))
        await say(session, "What did the Financial Analyst say?")
        await said_after(wire, mark, lambda t: t.startswith("The Financial Analyst said:"), 15)
        who, line = next((w, t) for w, t in says(wire)[mark:] if t.startswith("The Financial Analyst said:"))
        assert who == "devils_advocate" and finding in line  # answered from the record by the floor holder
        assert runs_started(manager) == before
        no_loops(wire, voices)
    finally:
        await session.close()


# --- G29 the founder's 5 Dec sequence: a related follow-up stays in the meeting --------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
async def test_g29_hire_five_people_in_dubai_stays_in_the_dubai_meeting(finance: Any, policy: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    seen = prompts_seen(manager)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire, "Should we open an office in Dubai?")
        floor = manager.session(session.session_id).floor
        team = floor.seats()
        meeting_id = floor.meeting
        assert team and "financial_analyst" in team and "devils_advocate" in team
        # The founder's sequence: speak to Devil's Advocate, repeat, speak to the Financial Analyst.
        await say(session, "I want to speak to Devil's Advocate")
        await say(session, "Repeat what you said")
        mark = len(texts(wire))
        await say(session, "I want to speak to the Financial Analyst")
        await floor_to(wire, mark, "financial_analyst", 15)
        mark, asked = len(texts(wire)), len(seen)
        await say(session, "I want to hire five people in Dubai")
        await wait_for(lambda: any(w == "financial_analyst" for w, _ in says(wire)[mark:]), 20)
        lines = texts(wire)[mark:]
        assert not any(
            DEEPER in t or "Anyone else, or fewer?" in t or t.startswith("So the question is") for t in lines
        )
        assert not team_lines(wire, mark)
        assert floor.meeting == meeting_id and floor.seats() == team  # same meeting, same team seated
        assert floor.talking_to == "financial_analyst"
        await wait_for(lambda: any("Financial Analyst" in s for s, _ in seen[asked:]), 20)
        scenario_prompt = next(u for s, u in seen[asked:] if "Financial Analyst" in s)
        assert "MEETING RECORD" in scenario_prompt and "I want to hire five people in Dubai" in scenario_prompt
        await wait_for(lambda: bool(manager.meeting_record(session.session_id).scenarios), 15)
        scenario = manager.meeting_record(session.session_id).scenarios[-1]
        assert scenario[0] == "financial_analyst" and scenario[1] == "I want to hire five people in Dubai"
        # "Devil's Advocate, your take?" comments on the scenario, from the record.
        mark, asked = len(texts(wire)), len(seen)
        await say(session, "Devil's Advocate, your take?")
        await wait_for(lambda: sum(w == "devils_advocate" for w, _ in says(wire)[mark:]) >= 1, 20)
        assert boardroom.hand_over_to("devils_advocate") not in texts(wire)[mark:]  # B1e item 1: at the table
        await wait_for(lambda: any("Devil's Advocate" in s for s, _ in seen[asked:]), 20)
        take_prompt = next(u for s, u in seen[asked:] if "Devil's Advocate" in s)
        assert "I want to hire five people in Dubai" in take_prompt and scenario[2][:30] in take_prompt
        assert floor.meeting == meeting_id and floor.seats() == team
        assert not any(DEEPER in t or "Anyone else, or fewer?" in t for t in texts(wire)[mark:])
        # Close: the same meeting closes.
        mark = len(texts(wire))
        await wait_for(lambda: not session.speaking(), 15)  # not while an agent still speaks ("finish or stop?")
        await say(session, "Close the meeting")
        await said_after(wire, mark, lambda t: boardroom.CLOSE_ASK in t or t.startswith(boardroom.CLOSE_OPEN), 20)
        no_loops(wire, voices)
    finally:
        await session.close()


@pytest.mark.parametrize(
    "said", ["What about two people?", "What if rent is higher?", "Can we afford it?", "Hire two people instead"]
)
async def test_g29_other_related_follow_ups_stay_in_the_meeting(finance: Any, said: str) -> None:
    session, wire, manager, voices = golden(finance, "cloud_only")
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire, "Should we open an office in Dubai?")
        floor = manager.session(session.session_id).floor
        team, meeting_id = floor.seats(), floor.meeting
        mark = len(texts(wire))
        await say(session, said)
        await wait_for(lambda: any(m["text"] == said for m in wire.of("turn")), 10)
        outcome = next(m["outcome"] for m in wire.of("turn") if m["text"] == said)
        agent = outcome["talking_to"]
        assert agent and agent != "advisor"  # an agent answers it as a scenario on the record
        await wait_for(lambda: any(w == agent for w, _ in says(wire)[mark:]), 20)
        assert not any(DEEPER in t or "Anyone else, or fewer?" in t for t in texts(wire)[mark:])
        assert floor.meeting == meeting_id and floor.seats() == team
        no_loops(wire, voices)
    finally:
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
async def test_g29_a_clearly_different_decision_asks_finish_or_park(finance: Any, policy: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire, "Should we open an office in Dubai?")
        floor = manager.session(session.session_id).floor
        team, meeting_id = floor.seats(), floor.meeting
        outcome = await manager.turn(session.session_id, "Should we open a shop in London?")
        assert outcome.reply == new_question("Dubai")
        assert outcome.reply == "That's a new question. Shall we finish Dubai first, or park it and start this one?"
        assert floor.meeting == meeting_id and floor.seats() == team
        finish = await manager.turn(session.session_id, "Let's finish Dubai first")
        assert finish.reply == "Okay, let's finish Dubai first." and floor.meeting == meeting_id
        await manager.turn(session.session_id, "Should we open a shop in London?")
        parked = await manager.turn(session.session_id, "Park it and start this one")
        assert parked.reply.startswith("Okay, I'll park Dubai; you can continue it any time.")
        assert manager.kept_meeting is not None and manager.kept_meeting[0] == meeting_id  # Continue the meeting works
        await said_after(wire, 0, lambda t: "London" in t and t.endswith(DEEPER), 20)
        no_loops(wire, voices)
    finally:
        await session.close()


# --- G30 "Good to go" agrees the team ---------------------------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize(
    "agree",
    ["Good to go", "I'm good to go", "Go ahead", "Okay", "Yes", "Sounds good", "Let's do it", "That's fine"],
)
async def test_g30_the_agreement_phrases_agree_the_team(finance: Any, policy: str, agree: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, "Should we open an office in Dubai?")
        await said_after(wire, 0, lambda t: t.endswith(DEEPER), 15)
        await say(session, agree)  # the same phrases answer "Want a deeper look?"
        await said_after(wire, 0, lambda t: t.endswith("Anyone else, or fewer?"), 15)
        await say(session, agree)
        floor = manager.session(session.session_id).floor
        await wait_for(lambda: floor.state is FloorState.ROUND, 15)
        assert any(m["outcome"].get("go_to") == "boardroom" for m in wire.of("turn"))
        no_loops(wire, voices)
    finally:
        await session.close()


# --- G31 "I want to speak to a Financial Analyst" is a talk-to --------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize(
    "said",
    [
        "I want to speak to a Financial Analyst",
        "I want to speak to the Financial Analyst",
        "I want to speak to Financial Analyst",
    ],
)
async def test_g31_speak_to_a_financial_analyst_is_a_talk_to(finance: Any, policy: str, said: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire, "Should we open an office in Dubai?")
        floor = manager.session(session.session_id).floor
        team, mark = floor.seats(), len(texts(wire))
        await say(session, said)
        await floor_to(wire, mark, "financial_analyst", 15)
        assert floor.talking_to == "financial_analyst" and floor.seats() == team
        assert not any(DEEPER in t or "Anyone else, or fewer?" in t for t in texts(wire)[mark:])
        no_loops(wire, voices)
    finally:
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
async def test_g31_from_home_too(finance: Any, policy: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, "I want to speak to a Financial Analyst")
        await floor_to(wire, 0, "financial_analyst", 15)
        assert manager.session(session.session_id).floor.talking_to == "financial_analyst"
        assert not any(DEEPER in t for t in texts(wire))
        no_loops(wire, voices)
    finally:
        await session.close()


# --- G32 the founder's voice during an agent's line is heard and answered --------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
async def test_g32_join_in_by_voice_during_an_agents_line(finance: Any, policy: str) -> None:
    session, wire, _manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire, "Should we open an office in Dubai?")
        mark = len(texts(wire))
        await say(session, "I want to speak to Devil's Advocate")
        await said_after(wire, mark, lambda t: t.startswith("Devil's Advocate here"), 15)
        await asyncio.sleep(0.3)
        session.tts.ms_per_word = 600.0  # a long line: time to speak over it
        session.stt.script = ["Excuse me.", "What did the Financial Analyst say?"]
        session.stt.heard = []
        mark = len(texts(wire))
        await say(session, "What worries you most?")
        await wait_for(lambda: any(w == "devils_advocate" for w, _ in says(wire)[mark:]), 20)
        assert session.speaking()  # his line is being heard
        audio = np.full(8000, 0.1, dtype=np.float32)
        await session._utterance(audio, session.clock(), 500.0, paused=False)  # the founder speaks over his line
        await said_after(wire, mark, lambda t: t == "Yes, Sreedhar, go ahead.", 15)
        assert any(i["reason"] == "join_in" for i in wire.of("interrupt"))
        session.tts.ms_per_word = 5.0
        await session._utterance(audio, session.clock(), 500.0, paused=False)
        await said_after(wire, mark, lambda t: t.startswith("The Financial Analyst said:"), 20)
        no_loops(wire, voices)
    finally:
        await session.close()


# --- §11.23 no filler; §11.24 transcripts ---------------------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
async def test_no_filler_after_answers_in_and_after_a_meeting(finance: Any, policy: str) -> None:
    session, wire, _manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, "What is our runway?")
        await said_after(wire, 0, lambda t: "runway is" in t.lower(), 15)
        await asyncio.sleep(0.3)
        await meeting(session, wire, "Should we open an office in Dubai?")
        await say(session, "I want to speak to the Financial Analyst")
        mark = len(texts(wire))
        await say(session, "Can we afford it?")
        try:
            await wait_for(lambda: any(w == "financial_analyst" for w, _ in says(wire)[mark:]), 20)
        except AssertionError:
            raise AssertionError((says(wire)[mark - 3 :], [m["outcome"] for m in wire.of("turn")][-1])) from None
        await asyncio.sleep(0.5)
        assert not [t for t in texts(wire) if any(f in t for f in FILLER)]
        no_loops(wire, voices)
    finally:
        await session.close()


async def test_every_meeting_writes_a_transcript_and_a_record(finance: Any, tmp_path: Path) -> None:
    session, wire, manager, _voices = golden(finance, "cloud_only")
    manager.meetings_dir = tmp_path / "default" / "meetings"
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire, "Should we open an office in Dubai?")
        await say(session, "I want to speak to Devil's Advocate")
        await say(session, "Repeat what you said")
        await said_after(wire, 0, lambda t: t.startswith("I said:"), 15)
        files = sorted(p.name for p in manager.meetings_dir.iterdir())
        assert any(f.endswith("-open-office-dubai.md") for f in files), files
        assert any(f.endswith("-open-office-dubai.json") for f in files), files
        md = next(manager.meetings_dir.glob("*.md")).read_text(encoding="utf-8")
        assert "| Time | Speaker | Line | Via | Floor | Answered by run |" in md  # F149: the Via column
        assert "| Repeat what you said | typed | AGENT(devils_advocate) |" in md
        rows = md.splitlines()
        assert any(row.startswith("| ") and "| Owner" in row and "Repeat what you said" in row for row in rows)
        assert "| Devil's Advocate | I said:" in md
        assert "| ROUND |" in md  # the agenda's lines carry the floor state
        await wait_for(lambda: not session.speaking(), 15)  # not while an agent still speaks ("finish or stop?")
        await say(session, "Close the meeting")
        await said_after(wire, 0, lambda t: boardroom.CLOSE_ASK in t, 20)
        await say(session, "Write the memo")
        await said_after(wire, 0, lambda t: t.endswith(boardroom.THANKS), 30)
        await asyncio.sleep(0.3)
        md = next(manager.meetings_dir.glob("*.md")).read_text(encoding="utf-8")
        assert boardroom.THANKS in md  # the last line of the meeting is in its transcript
        await say(session, "What is our runway?")  # after the meeting: not part of its transcript
        await asyncio.sleep(0.5)
        assert "What is our runway?" not in next(manager.meetings_dir.glob("*.md")).read_text(encoding="utf-8")
        assert manager.meeting_record(session.session_id) is None
    finally:
        await session.close()


# --- the record itself (§11.20) ---------------------------------------------------------------------------------------
def test_the_record_recalls_by_code() -> None:
    record = MeetingRecord("run_1", "Should we open an office in Dubai?")
    record.add_finding(
        "financial_analyst", "We can afford a small office if rents stay flat.", ["Runway: 18"], ["a.csv"]
    )
    record.note("devils_advocate", "My worry is that nobody owns the launch.", floor="ROUND", kind="challenge")
    record.note("financial_analyst", "That's fair. It rests on assumptions.", floor="ROUND", kind="reply")
    record.note("devils_advocate", "Sure, I'll hand over to Devil's Advocate.", floor="ROUND")

    def named(who: str) -> str | None:
        return {"the financial analyst": "financial_analyst", "financial analyst": "financial_analyst"}.get(who.lower())

    assert record.recall("Repeat what you said", "devils_advocate", named) == (
        "devils_advocate",
        "I said: My worry is that nobody owns the launch.",
    )
    assert record.recall("Can you say that again?", "devils_advocate", named) is not None
    assert record.recall("Repeat what you said", "librarian", named) == ("librarian", NOTHING_YET)  # nothing yet
    who, words = record.recall("What did the Financial Analyst say?", "devils_advocate", named) or ("", "")
    assert who == "devils_advocate" and words.startswith("The Financial Analyst said:")
    assert record.recall("What is our runway?", "devils_advocate", named) is None
    block = record.prompt_block("devils_advocate")
    assert "Runway: 18" in block and "source a.csv" in block
    assert "Challenge and replies:" in block and "nobody owns the launch" in block
    assert record.challenge[0][0] == "devils_advocate" and len(record.challenge) == 2


def test_the_record_keeps_only_the_last_ten_turns_in_the_prompt() -> None:
    record = MeetingRecord("run_1", "Dubai office")
    for n in range(15):
        record.note("founder", f"Question number {n} about Dubai")
    block = record.prompt_block()
    assert "Question number 14" in block and "Question number 4 " not in block


def test_topic_slugs_are_file_safe() -> None:
    assert slug("Should we open an office in Dubai?") == "open-office-dubai"
    assert slug('What: "a/b" <c>?') == "what-b-c"
    assert meet.place_in("I want to hire five people in Dubai") == "Dubai"
