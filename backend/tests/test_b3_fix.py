"""B3-fix: the founder's Windows test of PR #28 (15 Dec, cloud Groq then local qwen3:8b). Fake providers only, never a
real key. Each test fails on 2249911 unless it is marked as a guard. Items in HANDOVER ("B3-fix: Founder feedback").
"""

from __future__ import annotations

import asyncio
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
