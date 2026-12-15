"""B3-fix: the founder's Windows test of PR #28 (15 Dec, cloud Groq then local qwen3:8b). Fake providers only, never a
real key. Each test fails on 2249911 unless it is marked as a guard. Items in HANDOVER ("B3-fix: Founder feedback").
"""

from __future__ import annotations

import asyncio
import re
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

from app.voice.session import _Say, _words, echo_of
from tests.test_m7g2b import finance as finance_fixture
from tests.test_voice import make, stream, wav_bytes
from tests.test_voice_round2 import wait_for

finance = finance_fixture
pytestmark = pytest.mark.asyncio

# --- item 1: its own speech heard by the mic is never the founder's turn ---------------------------------------------
VICTOR = (
    "I'm sorry, Meera, I interrupted without raising my hand. The pilot still leaves the hiring risk open, and nobody "
    "owns the launch."
)


@pytest.mark.parametrize(
    ("heard", "echo"),
    [
        ("I'm sorry Mira, I interrupted without raising my hand.", True),  # the founder's 15 Dec bubble
        ("Sorry Meera I interrupted without raising my hand", True),
        ("nobody owns the launch", True),
        ("Victor, hold on. What about the visa costs?", False),  # guard: a real barge-in
        ("Wait, the pilot still leaves what open?", False),  # guard: quoting a few of its words
        ("Yes", False),  # guard: a plain answer
    ],
)
async def test_item1_its_own_line_misheard_is_still_its_echo(finance: Any, heard: str, echo: bool) -> None:
    assert echo_of(_words(heard), _words(VICTOR)) is echo
    session, *_ = make(finance, [])
    session._own_words.append((session.clock(), VICTOR))
    assert session._own_echo(heard) is echo


async def test_item1_the_echo_over_its_speech_is_never_a_turn_and_a_real_barge_in_is(finance: Any) -> None:
    """While Victor's line plays (and up to ~10 s after it ends), the mic's "I'm sorry Mira, …" is dropped: no turn, no
    founder row. The founder's own words over the same line still interrupt and are answered."""
    session, wire, _stt, _tts, manager = make(
        finance, ["I'm sorry Mira, I interrupted without raising my hand.", "What is our runway?"], mode="duplex"
    )
    await session.start()
    try:
        await asyncio.sleep(0.1)
        start = session.clock() - 25  # a long line: it began 25 s ago and is still being heard
        session._own_words.append((start, VICTOR))
        session.speaking_until = session.clock() + 5
        session._played(
            _Say("conversation", VICTOR, None, None, session.epoch, speaker="devils_advocate")
        )  # its audio runs to speaking_until
        await stream(session, wav_bytes("dubai"))
        await wait_for(lambda: bool(wire.of("echo")), 10)
        assert not wire.of("turn")
        rows = manager.meeting_record(session.session_id)
        assert rows is None or not any("interrupted" in str(r) for r in getattr(rows, "lines", []))
        session.speaking_until = session.clock() + 5
        await stream(session, wav_bytes("runway"))
        await wait_for(lambda: bool(wire.of("turn")), 10)
        assert wire.of("turn")[0]["text"] == "What is our runway?"
    finally:
        await session.close()


# --- item 9: no "Fair enough." in front of her sum-up -----------------------------------------------------------------
@pytest.mark.parametrize(
    ("line", "said"),
    [
        (
            "Fair enough. So the real question is whether to hire a CFO.",
            "So the real question is whether to hire a CFO.",
        ),
        (
            "Okay, sounds like the real question is whether to open in Dubai.",
            "Sounds like the real question is whether to open in Dubai.",
        ),
        ("Fair enough. What's prompting this now?", "Fair enough. What's prompting this now?"),  # guard: a reaction
    ],
)
async def test_item9_no_acknowledgement_before_the_sum_up(line: str, said: str) -> None:
    from app.conversation import gate

    assert gate.line(line) == said


async def test_item9_a_varied_sum_up_never_gets_an_acknowledgement() -> None:
    from app.conversation.speech import Speech

    speech = Speech()
    line = "So the real question is whether to hire a CFO."
    speech.note(line)  # said already: the varied form must not glue "Fair enough." in front
    out = await speech.render(line)
    assert not out.startswith(("Fair enough", "Right.", "Okay.", "Sure.")), out


# --- item 8: the leading option leads; the full office only as the costliest -----------------------------------------
async def test_item8_the_close_leads_with_the_leading_option_and_its_figures(finance: Any) -> None:
    """15 Dec: "The team found that the full office would cost $30k up front …" while the pilot led. Now the leading
    option comes first with its own figures, and the full office is named only as the costliest."""
    from tests.test_b1e import say
    from tests.test_fix_round11 import at_the_table

    session, wire, _manager, _ = await at_the_table(finance)
    try:
        said = [t for _s, t in await say(session, wire, "Close the meeting")]
        close = next(t for t in said if t.startswith("Thanks, let's close."))
        lead = close.index("The leading option is")
        assert "The team found that the full office" not in close, close
        assert "full office" not in close[:lead].lower(), close
        assert "dollars" in close[lead : close.index(".", lead)], close  # its own figures, said the spoken way
        assert "is the costliest" in close, close
    finally:
        await session.close()


@pytest.mark.parametrize(
    ("topic", "said"),
    [
        ("a full Dubai office", "Let's stay focused on the Dubai office."),
        ("Full office in Dubai", "Let's stay focused on the office in Dubai."),
        ("a Dubai office", "Let's stay focused on the Dubai office."),  # guard
    ],
)
async def test_item8_focus_is_on_the_topic_never_the_full_option(topic: str, said: str) -> None:
    from app.voice import boardroom

    assert boardroom.focus_line(topic, None).startswith(said)


# --- item 4: "can we get / bring in / get me / call in <role or name>", and Meera heard as "Vira" or "Miro" -----------
@pytest.mark.parametrize(
    ("words", "agent"),
    [
        ("Meera, can we get People & Ops?", "people_ops"),
        ("Vira, can we get People & Ops?", "people_ops"),
        ("Miro, could you bring in Priya?", "people_ops"),
        ("Can we call in the Market Scout?", "market_scout"),
        ("Can you get me Leo?", "market_scout"),
        ("Can we get the numbers?", None),  # guard: not a member
        ("Can we get Leo's view on this?", None),  # guard: his view, not an add
    ],
)
async def test_item4_the_add_phrasings_name_the_member(words: str, agent: str | None) -> None:
    from app.conversation.manager import ConversationManager, add_words

    who = add_words(words)
    assert (ConversationManager.agent_named(who) if who else None) == agent


async def test_item4_meera_can_we_get_people_and_ops_brings_priya_in(finance: Any) -> None:
    """15 Dec: "Meera, can we get People & Ops?" got "Sorry, I didn't follow that." Now Priya joins the table."""
    from tests.test_b1e import say
    from tests.test_fix_round11 import at_the_table

    session, wire, manager, _ = await at_the_table(finance)
    try:
        said = [t for _s, t in await say(session, wire, "Meera, can we get People & Ops?")]
        assert any("People & Ops" in t and ("joining" in t or "joined" in t) for t in said), said
        assert not any("didn't follow" in t or "decision behind this" in t for t in said), said
        assert "people_ops" in (manager.session(session.session_id).floor.seats() or [])
    finally:
        await session.close()


# --- item 5: "Nobody is speaking." states the team's state, never only "Let's carry on." ----------------------------
async def test_item5_nobody_is_speaking_says_the_state_with_an_agent_on_the_floor(finance: Any) -> None:
    from tests.test_b1e import say
    from tests.test_fix_round11 import at_the_table

    session, wire, _manager, _ = await at_the_table(finance)
    try:
        await say(session, wire, "Leo, what's your suggestion?")
        said = [t for _s, t in await say(session, wire, "Nobody is speaking.")]
        assert said and said[0] != "Let's carry on.", said
        assert "Leo has answered" in said[0] and "nobody is working" in said[0].lower(), said
    finally:
        await session.close()


# --- item 3: the founder never needs to raise a hand ----------------------------------------------------------------
async def test_item3_his_voice_over_its_speech_is_heard_without_a_raised_hand(finance: Any) -> None:
    """15 Dec, after "Continue": George did not hear him until he pressed Raise hand. Cause: the echo gate. While it
    plays, sound under 0.3 of his learnt level was taken for its own echo, and the browser's echo cancelling lowers his
    voice while it plays (a raised hand pauses the audio, which turns the gate off). Now the gate is 0.15 (its echo,
    measured at 8 % of the playback level, is still gated) and its own words are dropped by what they say (item 1)."""
    from app.config import Settings
    from app.voice.audio import float_to_pcm16, pcm16_to_float
    from tests.test_voice_round2 import AnyVoice

    assert Settings(_env_file=None).voice_echo_gate_level == 0.15  # type: ignore[call-arg]
    session, wire, *_ = make(
        finance, ["What is our runway?", "George, what would one remote rep cost us?"], mode="duplex"
    )
    session.vad = AnyVoice()
    await session.start()
    try:
        await stream(session, wav_bytes("runway"))  # his level is learnt while nothing plays
        await wait_for(lambda: bool(wire.of("turn")), 10)
        session.speaking_until = session.clock() + 30  # an agent is speaking
        softer = float_to_pcm16(pcm16_to_float(wav_bytes("dubai")) * 0.2)  # his voice, lowered by echo cancelling
        await stream(session, softer)
        await wait_for(lambda: len(wire.of("turn")) == 2, 10)
        assert wire.of("turn")[1]["outcome"]["talking_to"] == "financial_analyst"
    finally:
        await session.close()


# --- item 6: in an open meeting an agent answers; it never opens with a question of its own --------------------------
async def test_item6_victor_named_in_the_meeting_answers_never_asks(finance: Any) -> None:
    from app.conversation.agree import talk_opening
    from tests.test_b1e import say
    from tests.test_fix_round11 import at_the_table

    assert not talk_opening("devils_advocate").endswith("?")
    session, wire, _manager, _ = await at_the_table(finance)
    try:
        said = await say(session, wire, "Victor.")
        victor = [t for s, t in said if s == "devils_advocate"]
        assert victor and not any(t.endswith("?") or "Advocate here" in t for t in victor), said
    finally:
        await session.close()


@pytest.mark.parametrize("words", ["I want to speak to the Librarian.", "speech to the Librarian"])
async def test_item6_a_speak_to_request_in_the_meeting_answers_never_asks(finance: Any, words: str) -> None:
    """Item 6 for every agent (CI on Windows, messy_6dec): "speed to Prioritiser" in an open meeting got "Prioritiser
    here. What shall I help you rank?", a question of its own; a seated agent asked for answers the question open in
    the meeting."""
    from tests.test_b1e import say
    from tests.test_fix_round11 import at_the_table

    session, wire, _manager, _ = await at_the_table(finance)
    try:
        said = await say(session, wire, words)
        lines = [t for s, t in said if s == "librarian"]
        assert lines and not any(t.endswith("?") or "Librarian here" in t for t in lines), said
    finally:
        await session.close()


# --- item 7: the Advisor never speaks while an agent holds the floor --------------------------------------------------
async def test_item7_her_line_waits_for_the_answer_of_the_agent_with_the_floor(finance: Any) -> None:
    """15 Dec: Meera spoke over Victor. A line of hers that answers no owner turn (a notice, the agenda) while Victor
    has the floor and is still making his answer waits until his answer has been said."""
    from tests.test_b1e import say, says
    from tests.test_fix_round11 import at_the_table, settled, spoken

    session, wire, manager, _ = await at_the_table(finance)
    try:
        await say(session, wire, "Victor, go ahead.")
        assert manager.dev_agent("devils_advocate", delay_s=2.0)
        mark = len(says(wire))
        task = asyncio.ensure_future(spoken(session, "Victor, what do you advise?"))
        await wait_for(lambda: session._agent_answer_coming("devils_advocate"), 10)
        await session._say("conversation", "We have about fifteen minutes left.", None, None, keep=True)
        await task
        await wait_for(lambda: any(s == "devils_advocate" for s, _t in says(wire)[mark:]), 20)
        await settled(wire, session, quiet_s=1.0)
        lines = says(wire)[mark:]
        hers = next((i for i, (s, t) in enumerate(lines) if s == "advisor" and "fifteen" in t), None)
        assert hers is not None, lines
        his = [i for i, (s, _t) in enumerate(lines) if s == "devils_advocate"]
        assert his and his[0] < hers, lines
    finally:
        manager.dev_agent("devils_advocate", 0)
        await session.close()


# --- item 10: closing with a question pending -----------------------------------------------------------------------
async def test_item10_the_close_includes_the_pending_answer_and_it_is_on_his_thread(finance: Any) -> None:
    """15 Dec: "George, what would one remote rep cost us?" then "Close the meeting": George never answered (the close
    stopped his answer). Now the close waits for it, says it first, and it is in his thread memory."""
    from tests.test_b1e import says
    from tests.test_fix_round11 import at_the_table, settled, spoken

    session, wire, manager, _ = await at_the_table(finance)
    try:
        state = manager.session(session.session_id)
        assert manager.dev_agent("financial_analyst", delay_s=1.5)
        mark = len(says(wire))
        await spoken(session, "George, what would one remote rep cost us?")
        assert manager._answer_coming("financial_analyst") is not None
        await spoken(session, "Close the meeting")
        await wait_for(lambda: any(t.startswith("Thanks, let's close.") for _s, t in says(wire)[mark:]), 20)
        await settled(wire, session)
        close = next(t for _s, t in says(wire)[mark:] if t.startswith("Thanks, let's close."))
        assert "First, George's answer." in close, close
        thread = manager.thread_of(state)
        assert thread is not None
        said = [e.text for e in thread.of("financial_analyst").said]
        assert any(x in close for x in said), (said, close)
    finally:
        manager.dev_agent("financial_analyst", 0)
        await session.close()


# --- item 2: every founder line addressed to an agent (or the team) gets its answer -----------------------------------
async def test_item2_team_what_should_we_conclude_is_answered_by_the_chair(finance: Any) -> None:
    """15 Dec: "Okay team, what should we conclude?" got no reply in the transcript (on the fake, Leo, who held the
    floor, said his finding again). It is for the chair: she gives the recommendation and asks for a decision."""
    from tests.test_b1e import say
    from tests.test_fix_round11 import at_the_table

    session, wire, _manager, _ = await at_the_table(finance)
    try:
        await say(session, wire, "Leo, what's your suggestion?")
        said = await say(session, wire, "Okay team, what should we conclude?")
        assert said and said[0][0] == "advisor", said
        assert not any(s == "market_scout" for s, _t in said), said
    finally:
        await session.close()


@pytest.mark.parametrize(
    "line",
    [
        "Priya, what's your take on what Victor mentioned?",
        "Victor, what do you advise?",
        "Leo, what's your suggestion?",
    ],
)
async def test_item2_each_agent_named_answers_in_its_own_voice(finance: Any, line: str) -> None:
    """The founder's lines in order: each named agent answers (Priya, not seated, joins first)."""
    from tests.test_b1e import say
    from tests.test_fix_round11 import at_the_table

    who = {"Priya": "people_ops", "Victor": "devils_advocate", "Leo": "market_scout"}[line.split(",")[0]]
    session, wire, _manager, _ = await at_the_table(finance)
    try:
        said = await say(session, wire, line)
        assert any(s == who for s, _t in said), said
    finally:
        await session.close()


# --- items 11, 12, 14: Continue and memory ---------------------------------------------------------------------------
RAW_FIGURE = re.compile(r"[$₹€£]\s?\d[\d,]*\.\d\d|(?<![\w.])-?\d+\.\d{2}\b|\(assumption", re.I)


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]


async def _next_day(finance: Any, tmp_path: Path, open_item: str = "") -> tuple[Any, Any, Any]:
    from app.conversation.threads import ThreadStore
    from tests.test_b3_threads import _kept_dubai, _restarted

    await _kept_dubai(finance, tmp_path)
    if open_item:
        store = ThreadStore(tmp_path)
        [thread] = store.all()
        thread.open_items = [open_item, *thread.open_items]
        store.save(thread)
    return await _restarted(finance, tmp_path)


async def test_item11_yes_lets_start_there_is_the_open_items_owner_on_that_item(finance: Any, tmp_path: Path) -> None:
    """The founder's run: "Still open: runway drops below 9 months. Shall we start there?" -> "Yes, let's start
    there." George, who owns the runway, answers about it: the leading option's figures first, the full office only
    as the costliest (it was George's full-office card line, read out)."""
    from app.conversation.threads import spoken_day, today
    from tests.test_b3_threads import _turn
    from tests.test_meeting_golden import says

    session, wire, _manager = await _next_day(finance, tmp_path, "runway drops below 9 months")
    try:
        back = await _turn(session, wire, "Continue a discussion")
        assert any("Still open: runway drops below 9 months. Shall we start there?" in t for t in back), back
        mark = len(says(wire))
        await _turn(session, wire, "Yes, let's start there.")
        george = [t for who, t in says(wire)[mark:] if who == "financial_analyst"]
        assert george, says(wire)[mark:]
        line = george[0]
        assert line.startswith(f"On {spoken_day(today())} I said the leading option, Travel-led pilot"), line
        assert "runway" in line and line.index("Travel-led pilot") < line.index("costliest"), line
    finally:
        await session.close()


async def test_item12_a_memory_answer_is_spoken_never_the_card_read_out(finance: Any, tmp_path: Path) -> None:
    """ "George, what did you say about the money last time?" three times (with a switch of model): each answer is
    date, verdict and rounded figures in one or two sentences; never "$32,347.24 … (assumption, confirm) … -1.06"."""
    from tests.test_b3_threads import _turn
    from tests.test_meeting_golden import says

    session, wire, _manager = await _next_day(finance, tmp_path)
    try:
        await _turn(session, wire, "Continue a discussion")
        answers: list[str] = []
        for _ in range(3):
            mark = len(says(wire))
            await _turn(session, wire, "George, what did you say about the money last time?")
            answers += [t for who, t in says(wire)[mark:] if who == "financial_analyst"][:1]
        assert len(answers) == 3 and len(set(answers)) == 3, answers  # never the same line twice
        for line in answers:
            assert " I said " in line and not RAW_FIGURE.search(line), line
            assert len(_sentences(line)) <= 2, line
    finally:
        await session.close()


@pytest.mark.parametrize(
    ("words", "meant"),
    [
        ("George, what did we decide last time?", ("decided", "George", "")),
        ("What did we decide last time about Dubai?", ("decided", "", "Dubai")),  # guard: nobody named
    ],
)
def test_item14_the_agent_named_in_a_decided_question_is_known(words: str, meant: tuple[str, str, str]) -> None:
    from app.conversation import room

    assert room.last_time(words) == meant


async def test_item14_george_what_did_we_decide_is_answered_by_george(finance: Any, tmp_path: Path) -> None:
    """The founder's run: "George, what did we decide last time?" was answered by Meera. George answers, quoting
    Emma's record of the thread."""
    from tests.test_b3_threads import _turn
    from tests.test_meeting_golden import says

    session, wire, _manager = await _next_day(finance, tmp_path)
    try:
        await _turn(session, wire, "Continue a discussion")
        mark = len(says(wire))
        await _turn(session, wire, "George, what did we decide last time?")
        said = says(wire)[mark:]
        assert said and said[0][0] == "financial_analyst", said
        assert said[0][1].startswith("Emma's record says we haven't decided yet: on "), said
        assert not any(who == "advisor" for who, _t in said[:1]), said
    finally:
        await session.close()


# --- item 16: one greeting per app start, on Home only ----------------------------------------------------------------
async def test_item16_she_greets_once_per_app_start_and_only_on_home(finance: Any) -> None:
    """15 Dec: "Good afternoon, Sreedhar…" again when the founder opened the Decisions page (a new voice connection).
    The opening is said once per app start, on Home; never in the boardroom, never on a second connection."""
    from tests.test_m7g1 import SREEDHAR, meeting, said, with_meeting

    m = meeting(SREEDHAR)
    first, wire, *_ = with_meeting(finance, m)
    await first.start()
    await first.control({"type": "greet", "hour": 15, "place": "home"})
    await wait_for(lambda: any(t.startswith("Good afternoon") for t in said(wire)), 10)
    await first.close()
    for place in ("home", "boardroom"):  # a second connection (the Decisions page, the boardroom)
        again, wire2, *_ = with_meeting(finance, m)
        await again.start()
        await again.control({"type": "greet", "hour": 15, "place": place})
        await asyncio.sleep(0.3)
        await again.close()
        assert not any(t.startswith("Good afternoon") for t in said(wire2)), (place, said(wire2))
    fresh, wire3, *_ = with_meeting(finance, meeting(SREEDHAR))  # guard: the boardroom first never greets either
    await fresh.start()
    await fresh.control({"type": "greet", "hour": 15, "place": "boardroom"})
    await asyncio.sleep(0.3)
    await fresh.close()
    assert not any(t.startswith("Good afternoon") for t in said(wire3)), said(wire3)


# --- item 15: Home threads and the intent chat (checklist steps 7, 7b, 7c, 8) ----------------------------------------
@pytest.mark.parametrize(
    ("question", "title"),
    [
        ("Should we hire a CFO?", "Hire a CFO"),  # was "Should we hire a CFO" ("We looked at Should we hire a CFO")
        ("Should we open a sales office in Dubai?", "Dubai sales office"),  # was "Dubai sales"
        ("Should we open an office in Dubai?", "Dubai office"),  # guard
    ],
)
def test_item15_a_thread_title_is_never_the_question_itself(question: str, title: str) -> None:
    from app.conversation.threads import short_title

    assert short_title(question) == title


async def test_item15_not_now_thanks_ends_her_questions(finance: Any) -> None:
    """Simulator b3fix_threads: "Should we hire a CFO?" -> her question; "Not now, thanks." got "Right, that's a good
    reason. What would a good result look like for you?". It ends the conversation."""
    from tests.test_b3_intent import _home

    first, second = await _home(finance, ("Should we hire a CFO?", "Not now, thanks."))
    assert any(t.endswith("?") for t in first), first
    assert second[:1] == ["Okay, we'll leave it there."] and not any(t.endswith("?") for t in second), second


async def test_item15_a_new_question_while_she_explores_starts_over_on_it(finance: Any) -> None:
    """Checklist 7b: during the CFO questions "Should we open a sales office in Dubai?" got "Sounds like the real
    question is whether to hire a CFO.". The conversation starts over on Dubai."""
    from tests.test_b3_intent import _home

    replies = await _home(
        finance, ("Should we hire a CFO?", "Should we open a sales office in Dubai?", "Our clients there need support.")
    )
    later = [t for r in replies[1:] for t in r]
    assert not any("CFO" in t for t in later), replies
    assert any("Dubai" in t for t in later) or any(t.endswith("?") for t in replies[1]), replies


STEP7 = (
    "Should we hire a CFO?",
    "Not now, thanks.",
    "Should we open a sales office in Dubai?",
    "Our clients there keep asking for local support",
    "We'd want it running before March",
    "It's new.",
    "Not now, thanks.",
    "Should we open a sales office in Dubai?",
    "Our clients there keep asking for local support",
    "We'd want it running before March",
    "Pick it up.",
)


async def test_item15_step7_its_new_then_pick_it_up(finance: Any, tmp_path: Path) -> None:
    """Checklist 7, 7b, 7c with Dubai kept open: the CFO question asks nothing about Dubai; the sales office in Dubai
    is asked about once per time it is raised ("Pick that up, or is this new?"); "It's new." gives the deeper look;
    raised again, "Pick it up." continues Dubai (it was taken by a model: "On it. … My view: …"). Every line of hers
    differs from the one before it (a line said twice is dropped by the voice: silence)."""
    from app.conversation.contexts import GlobalContext
    from tests.test_b3_threads import _kept_dubai, _restarted, _turn

    await _kept_dubai(finance, tmp_path)
    session, wire, manager = await _restarted(finance, tmp_path)
    manager.converse = True
    manager.global_context = lambda: GlobalContext(latest_month="2026-11", first_month="2025-01")
    try:
        replies = [await _turn(session, wire, line) for line in STEP7]
    finally:
        await session.close()
    assert not any("Dubai" in t for t in replies[0]), replies[0]
    asked = [i for i, r in enumerate(replies) if any(t.endswith("Pick that up, or is this new?") for t in r)]
    assert asked == [4, 9], replies
    assert any(t.startswith("Want a deeper look?") for t in replies[5]), replies[5]
    assert any(t.startswith("Back to Dubai office:") for t in replies[10]), replies[10]
    firsts = [r[0] for r in replies if r]
    assert all(a != b for a, b in pairwise(firsts)), firsts
    assert replies[2][0] != replies[7][0], (replies[2], replies[7])  # raised again: never the same opening line


# --- item 17: "Yes, let's start there." reaches the open item's owner, even with her question lost -------------------
async def test_item17_start_there_after_her_question_was_lost(finance: Any, tmp_path: Path) -> None:
    """Local simulator 15 Dec (qwen3:8b): "Yes, let's start there." got "Sorry, I didn't catch that." (her "Shall we
    start there?" was no longer the open question). George, who owns the costs, answers about them."""
    from tests.test_b3_threads import _turn
    from tests.test_meeting_golden import says

    session, wire, manager = await _next_day(finance, tmp_path)
    try:
        await _turn(session, wire, "Continue a discussion")
        manager.session(session.session_id).asked = None  # as the local model's turn left it
        mark = len(says(wire))
        await _turn(session, wire, "Yes, let's start there.")
        said = says(wire)[mark:]
        assert said and said[0][0] == "financial_analyst" and " I said " in said[0][1], said
        assert not any("say it again" in t.lower() or "didn't catch" in t.lower() for _w, t in said), said
    finally:
        await session.close()


# --- items 18, 19: one Advisor call per owner turn --------------------------------------------------------------------
async def test_item18_her_counsel_line_makes_no_second_call_in_a_turn(finance: Any) -> None:
    """Local simulator 15 Dec: 2 Advisor calls in the intent turns (the understanding step, then her next question
    from the model: 3-5 s of silence on qwen3:8b). Once the turn's call is made, her question is her own."""
    from app.conversation.counsel import Counsel
    from app.conversation.situation import Situation
    from app.conversation.turn_step import CURRENT
    from app.llm.fake import FakeProvider
    from tests.test_meeting_golden import golden

    _session, _wire, manager, _ = golden(finance)
    fast = FakeProvider(text="That's a big step. What's prompting this now?")
    manager.fast = fast
    state = manager.session(None)
    sit = Situation(session_id=state.id)
    token = CURRENT.set(sit)
    try:
        sit.advisor_calls = 1  # the understanding step's call
        line = await manager._counsel_line(state, Counsel(first="I'm thinking of hiring a CFO."), "Hmm", "why")
        assert fast.calls == [] and line.endswith("?"), (fast.calls, line)
        sit.advisor_calls = 0  # guard: with no call made yet, the model gives her line, and it is counted
        await manager._counsel_line(state, Counsel(first="I'm thinking of hiring a CFO."), "Hmm", "why")
        assert len(fast.calls) == 1 and sit.advisor_calls == 1
    finally:
        CURRENT.reset(token)


async def test_item18_generated_speech_makes_no_second_call_in_a_turn() -> None:
    from app.conversation.situation import Situation
    from app.conversation.speech import Speech
    from app.conversation.turn_step import CURRENT
    from app.llm.fake import FakeProvider

    model = FakeProvider(text="The team is on it now.")
    speech = Speech(lambda: model)
    sit = Situation(session_id="ses_x", advisor_calls=1)
    token = CURRENT.set(sit)
    try:
        out = await speech.render("The team is working on it.")
    finally:
        CURRENT.reset(token)
    assert model.calls == [] and out, (model.calls, out)


# --- items 12, 15, 20: the simulator's own checks -------------------------------------------------------------------
def _sim() -> Any:
    import importlib.util
    import sys

    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location("meeting_sim", root / "scripts" / "meeting_sim.py")
    assert spec is not None and spec.loader is not None
    sim = importlib.util.module_from_spec(spec)
    sys.modules["meeting_sim"] = sim  # its dataclasses look their module up
    spec.loader.exec_module(sim)
    return sim


def test_item12_the_card_read_out_count_covers_memory_answers() -> None:
    sim = _sim()
    m = sim.Meeting("b3_next_day", 1)
    raw = (
        "On 15 Dec I said: A full Dubai office is modelled at $30,000.00 up front and $32,347.24 a month (assumption, "
        "confirm), moving projected runway from 11.23 to 9.16 months (-2.07 months); from -1.06 months in the low case."
    )
    spoken = (
        "On 15 Dec I said the leading option, Travel-led pilot, would cost 3 thousand dollars a month, which shortens "
        "your runway by about a week. The full office is the costliest, at 30 thousand dollars up front."
    )
    # §11.20 in the same meeting ("What did the Financial Analyst say?") repeats the line: no memory answer
    repeat = "I said: " + raw.removeprefix("On 15 Dec I said: ")
    m.heard += [
        sim.Heard(1.0, "financial_analyst", raw),
        sim.Heard(5.0, "financial_analyst", spoken),
        sim.Heard(9.0, "financial_analyst", repeat),
    ]
    found = m.card_read()
    assert len(found) == 1 and "$30,000.00" in found[0], found


def test_item20_a_one_to_one_is_not_timed_as_a_meeting_opening() -> None:
    sim = _sim()
    m = sim.Meeting("b3_one_to_one", 1)
    m.heard += [
        sim.Heard(1.0, "advisor", "Let's go to the boardroom."),
        sim.Heard(2.0, "financial_analyst", "Financial Analyst here. Which numbers shall we look at?"),
    ]
    assert sim.prepared(m) == (None, None, None)
    meeting = sim.Meeting("b3_dubai_kept", 2)  # guard: a team meeting is still timed
    meeting.heard += [
        sim.Heard(1.0, "advisor", "Let's go to the boardroom."),
        sim.Heard(3.0, "advisor", "Our objective: Should we open an office in Dubai? … Let's hear from each of you."),
    ]
    assert sim.prepared(meeting)[1] == 2.0


def test_item15_the_checklist_steps_7_and_8_are_simulator_scripts() -> None:
    sim = _sim()
    for name in ("b3fix_threads", "b3fix_cfo", "b3fix_threads_qwen", "b3fix_cfo_qwen"):
        assert name in sim.DEFAULT_SCRIPTS and name in sim.SCRIPTS
    assert "LLM_FAKE_INTENT" in sim.SCRIPT_ENV["b3fix_cfo_qwen"]


QWEN_CHAT = "So you want to talk about this. Can you tell me more about what you mean?"


async def test_item15_step8_with_a_qwen_style_understanding_step(finance: Any) -> None:
    """Checklist 8 on local qwen3:8b went badly: after her first question the understanding step's own chat reply
    took every line (the same "Can you tell me more…?", a loop) and the sum-up never came. Her questions hear his
    answers; within 3 turns the sum-up in his own terms."""
    import json

    from app.conversation.contexts import GlobalContext
    from app.conversation.intent import IntentRouter
    from app.conversation.manager import named_in
    from app.llm.fake import FakeProvider
    from tests.test_meeting_golden import golden

    _session, _wire, manager, _ = golden(finance)
    qwen = FakeProvider(intent_json=json.dumps({"action": "chat", "reply": QWEN_CHAT, "confidence": 0.9}))
    manager.router = IntentRouter(lambda: qwen, 4.0, find=named_in)
    manager.converse = True
    manager.global_context = lambda: GlobalContext(latest_month="2026-11", first_month="2025-01")
    sid = None
    replies = []
    for line in (
        "Should we hire a CFO?",  # checklist 7: her CFO questions
        "Not now, thanks.",
        "I'm thinking of hiring a CFO.",  # checklist 8
        "Our books are getting complicated and investors ask for forecasts.",
        "Before June, and under 40 lakh a year.",
    ):
        outcome = await manager.turn(sid, line)
        sid = outcome.session_id
        replies.append(outcome.reply)
    assert not any(QWEN_CHAT in r for r in replies), replies
    assert replies[0].endswith("?") and replies[1] == "Okay, we'll leave it there.", replies
    assert replies[4] == "Sounds like the real question is whether to hire a CFO before June, under 40 lakh a year."


async def test_item15_never_the_same_line_twice_on_a_qwen_style_understanding_step(finance: Any) -> None:
    """Simulator b3fix_threads_qwen: qwen3:8b's own chat line ("Can you tell me more…?") answered line after line,
    the voice dropped each repeat and he heard nothing; a second "Not now, thanks." got the same words again (a
    loop). Every turn has a reply, and no reply is the same as an earlier one."""
    import json

    from app.conversation.contexts import GlobalContext
    from app.conversation.intent import IntentRouter
    from app.conversation.manager import named_in
    from app.llm.fake import FakeProvider
    from tests.test_meeting_golden import golden

    _session, _wire, manager, _ = golden(finance)
    qwen = FakeProvider(intent_json=json.dumps({"action": "chat", "reply": QWEN_CHAT, "confidence": 0.9}))
    manager.router = IntentRouter(lambda: qwen, 4.0, find=named_in)
    manager.converse = True
    manager.global_context = lambda: GlobalContext(latest_month="2026-11", first_month="2025-01")
    sid = None
    replies = []
    for line in ("Should we hire a CFO?", "Not now, thanks.", "Should we hire a CFO?", "Not now, thanks."):
        outcome = await manager.turn(sid, line)
        sid = outcome.session_id
        replies.append(outcome.reply)
    assert all(replies) and len(set(replies)) == len(replies), replies
    assert replies[1] == "Okay, we'll leave it there." and replies[3] != replies[1], replies
