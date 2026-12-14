"""Golden G33 (MEETING_SPEC §11.31, F106, founder 6 Dec): a natural conversation with the Advisor on Home.

She talks like a counsellor in a chat: no echo of the owner's words, no list formatting, at most 3 sentences per turn,
one question at a time, and no team offer before the real decision is confirmed in her own words. Team approval ON,
both policies, the real voice session, manager and orchestrator.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

import pytest

from app.conversation.counsel import ECHO, LISTY, Counsel, natural, sentence_count
from app.conversation.manager import DEEPER, DEEPER_AGAIN
from app.llm.base import Message
from tests.test_m7g2b import finance as finance_fixture
from tests.test_meeting_golden import golden, no_loops, responder, say, texts
from tests.test_voice_round2 import wait_for

finance = finance_fixture
POLICIES = ["always", "cloud_only"]
CHAT = [
    "I'm thinking of opening an office in Dubai",
    "Our clients there keep asking for local support",
    "We'd want it running before March",
]
TEAM_OFFER = (DEEPER, "Anyone else, or fewer?", "I'd bring in", "Team:", "Let me bring in the team")


def echoes(line: str, owner: str) -> bool:
    words = re.findall(r"[a-z']+", owner.lower())
    said = " ".join(re.findall(r"[a-z']+", line.lower()))
    runs = [" ".join(words[i : i + 4]) for i in range(max(0, len(words) - 3))]
    return bool(ECHO.match(line)) or any(r in said for r in runs)


async def turn(session: Any, wire: Any, text: str, check: Any = None, timeout: float = 15) -> list[str]:
    mark = len(texts(wire))
    await say(session, text)
    await wait_for(
        lambda: len(texts(wire)) > mark and (check is None or any(check(t) for t in texts(wire)[mark:])), timeout
    )
    await asyncio.sleep(0.15)
    return texts(wire)[mark:]


def chatty(manager: Any, reply: Any) -> list[str]:
    """The model behind her Home turns (the golden responder for every other prompt)."""
    seen: list[str] = []
    provider = manager.orchestrator.router.local

    def answer(messages: list[Any], tools: Any, schema: Any) -> str:
        system = str(messages[0].content) if messages else ""
        if "talking with the founder on Home" in system:
            seen.append(str(messages[-1].content))
            return reply(len(seen))
        return responder(messages, tools, schema)

    provider.default = answer
    return seen


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize("model", ["own words", "model", "bad model"])
async def test_g33_five_turn_exploratory_chat(finance: Any, policy: str, model: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    manager.converse = True
    good = {
        1: "That's a big step, and Dubai moves fast. What's got you thinking about it now?",
        2: "Ah, so the demand is already there. What would a good result look like for you?",
    }
    bad = {  # echo, a list and team talk: none of it may reach the owner
        1: "So you want to open an office in Dubai. Key considerations:\n- Cost\n- Hiring",
        2: "You said your clients keep asking for local support. I'll have the team look into it.",
    }
    seen: list[str] = []
    if model != "own words":
        seen = chatty(manager, lambda n: (good if model == "model" else bad).get(n, "Okay."))
    await session.start()
    try:
        await asyncio.sleep(0.05)
        spoken: list[str] = []
        for i, words in enumerate(CHAT):
            last = i == len(CHAT) - 1
            lines = await turn(session, wire, words, (lambda t: t == DEEPER) if last else (lambda t: t.endswith("?")))
            lines = [t for t in lines if t != DEEPER]  # the offer after her summing up (B2b-fix item 2)
            spoken += lines
            for line in lines:
                assert sentence_count(line) <= 3, line
                assert not LISTY.search(line) and "\n" not in line and "*" not in line, line
                assert not echoes(line, words), (line, words)
                assert line.count("?") <= 1, line
                assert not any(offer in line for offer in TEAM_OFFER), line
            if i < 2:
                assert not any(r.agree for r in manager.orchestrator.runs.values())  # no team before the intent
                assert not any(t.startswith("Sounds like the real question") for t in lines)
        # B2b-fix item 2 (founder rule, 14 Dec): she sums it up and offers the deeper look; never "Is that it?"
        summary = "Sounds like the real question is whether to open an office in Dubai before March."
        await wait_for(lambda: DEEPER in texts(wire), 15)
        assert summary in texts(wire) and not any("Is that it?" in t for t in texts(wire))
        assert not any(t.startswith("So the question is") for t in texts(wire))  # not restated
        if model == "model":
            assert good[1] in spoken and good[2] in spoken  # the model's own words, checked, are used
            assert "He just said: Our clients there keep asking for local support" in seen[1]
        lines = await turn(session, wire, "Yes", lambda t: t.endswith("Anyone else, or fewer?"))
        assert any(t.startswith("I'd bring in") for t in lines)
        no_loops(wire, voices)
    finally:
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
async def test_g33_small_talk_and_a_simple_question_get_no_team_offer(finance: Any, policy: str) -> None:
    session, wire, manager, _voices = golden(finance, policy)
    manager.converse = True
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await turn(session, wire, "Hello")
        await turn(session, wire, "What's our runway?")
        await asyncio.sleep(1.0)
        assert not any(offer in t for t in texts(wire) for offer in TEAM_OFFER)
        assert manager.session(session.session_id).counsel is None
        assert not any(r.agree for r in manager.orchestrator.runs.values())
    finally:
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
async def test_g33_a_correction_is_confirmed_again(finance: Any, policy: str) -> None:
    session, wire, manager, _voices = golden(finance, policy)
    manager.converse = True
    await session.start()
    try:
        await asyncio.sleep(0.05)
        for words in CHAT[:-1]:
            await turn(session, wire, words, lambda t: t.endswith("?"))
        await turn(session, wire, CHAT[-1], lambda t: t == DEEPER)  # B2b-fix item 2: summed up, then the offer
        lines = await turn(
            session,
            wire,
            "Not quite, I'm thinking of hiring two salespeople in Dubai",
            lambda t: DEEPER in t or DEEPER_AGAIN in t,  # B3 Part D: the offer again, in other words
        )
        assert any("whether to hire two salespeople" in t for t in lines), lines  # the newest decision, summed up
        assert not any("Is that it?" in t for t in texts(wire))
    finally:
        await session.close()


def test_natural_keeps_speech_and_drops_echo_lists_and_team_talk() -> None:
    owner = "I'm thinking of opening an office in Dubai"
    assert (
        natural("That's a big step. What's prompting it now?", owner) == "That's a big step. What's prompting it now?"
    )
    assert natural("So you want to open an office. Why now?", owner) == "Why now?"
    assert natural("Okay. Opening an office in Dubai is big. Why now?", owner) == ""  # five of his words back
    assert natural("Thoughts:\n- cost\n- people\nWhy now?", owner) == ""
    assert natural("Want a deeper look? I can bring in the team.", owner) == ""
    assert natural("Nice. That's good.", owner) == ""  # no question: her own words instead
    long = "One. Two. Three. Four. Why now? And when?"
    assert natural(long, owner) == "Three. Four. Why now?"


def test_counsel_confirms_once_two_answers_are_in() -> None:
    c = Counsel(first=CHAT[0])
    c.hear(CHAT[0], True)
    assert not c.ready() and c.next_aspect() == "why"
    c.asked.append("why")
    c.hear(CHAT[1], False)
    c.asked.append("outcome")
    assert not c.ready()
    c.hear(CHAT[2], False)
    assert c.ready() and c.whether() == "whether to open an office in Dubai before March"


def test_the_home_prompt_is_the_advisors_spoken_role_card() -> None:
    from app.conversation.counsel import home_prompt

    prompt = home_prompt()
    assert "1 to 3 short sentences" in prompt and "Never echo" in prompt and "No lists" in prompt
    assert isinstance(Message.system(prompt), Message)


def test_the_app_converses_by_default() -> None:
    from app.config import Settings

    assert Settings.model_fields["voice_converse"].default is True
