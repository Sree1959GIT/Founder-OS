"""Golden conversations for MEETING_SPEC §11.37 and §11.38 (founder test 6 Dec on 0a37aea), team approval ON.

The founder's findings: "I'm thinking of hiring three people for my support team in Dubai" got "That's one for the
People & Ops" and a new team run with memo-style text ("Owner: You… First steps: 2️⃣…") and its own cost line; status
chatter ("Team: …", "… is waiting for a cloud model.", "… are done; three to go.", "The answer is ready…", "This
decision cost about ₹…") was spoken and shown in the conversation; an echo remained on Home; a numbered list was read
aloud.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

import pytest

from app.conversation.counsel import natural
from app.voice.cast import HOST
from app.voice.spoken import meeting_turn, speakable
from tests.test_m7g2b import finance as finance_fixture
from tests.test_meeting_golden import golden, meeting, no_loops, responder, say, says, texts
from tests.test_meeting_golden_f98 import no_legacy
from tests.test_voice_round2 import wait_for

finance = finance_fixture
POLICIES = ["always", "cloud_only"]
HIRING = "I'm thinking of hiring three people for my support team in Dubai"
MEMO = (
    "**Owner:** You want three support hires in Dubai. **Trade-off:** faster local replies against a higher monthly "
    "cost. First steps: 2️⃣ post the roles 3️⃣ check the visa rules. Risks: hiring takes a quarter. "
    "Bottom line: start with one."
)
CHATTER = re.compile(
    r"^Team:|is waiting for a cloud model|per-minute limit|The Verifier sent|(?:is|are) done;|to go\.$|"
    r"The answer is ready|cost about|cost nothing|While the team works",
)
MEMO_MARKS = re.compile(r"\b(?:Owner|Trade-?off|First steps|Bottom line|Risks?)\s*:|⃣|\*\*|^\s*\d[.)]\s", re.M)


def memo_for_hiring(manager: Any) -> None:
    """Every agent asked about the three hires answers in memo style, as the founder saw."""
    provider = manager.orchestrator.router.local

    def reply(messages: list[Any], tools: Any, schema: Any) -> str:
        asked = " ".join(str(m.content) for m in messages[1:]).lower()  # the last message may be a tool's result
        if "three people" in asked:
            return MEMO
        return responder(messages, tools, schema)

    provider.default = reply


def runs_with_team(manager: Any) -> list[Any]:
    return [r for r in manager.orchestrator.runs.values() if r.plan is not None and len(r.plan.team) > 1]


# --- §11.37 questions in a meeting are turns ---------------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
async def test_g41_a_related_question_is_a_turn_by_the_right_agent(finance: Any, policy: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    memo_for_hiring(manager)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        teams = len(runs_with_team(manager))
        mark = len(texts(wire))
        spends = len([e for e in manager.bus.history() if e.type == "spend"])
        await say(session, HIRING)
        await wait_for(lambda: any(who != HOST and "hires" in t for who, t in says(wire)[mark:]), 20)
        await asyncio.sleep(0.3)
        said = says(wire)[mark:]
        assert not any("That's one for" in t or "That's a new question" in t for _, t in said)
        agent = next(who for who, t in said if who != HOST and "hires" in t)
        answer = " ".join(t for who, t in said if who == agent)
        assert not MEMO_MARKS.search(answer), answer  # spoken naturally, never memo text
        assert len(re.findall(r"[.!?](?:\s|$)", answer)) <= 3, answer
        assert len(runs_with_team(manager)) == teams  # no new team run
        await asyncio.sleep(0.3)
        late = [e for e in manager.bus.history() if e.type == "spend"][spends:]
        assert all(e.data.get("chatter") for e in late)  # no cost line of its own in the conversation
        assert not any(CHATTER.search(t) for t in texts(wire)[mark:])
        # The screen shows the same turn: the answer text itself is condensed, not only what is spoken.
        solo = [r for r in manager.orchestrator.runs.values() if getattr(r, "solo", None) and r.message == HIRING]
        assert solo and solo[-1].result is not None and not MEMO_MARKS.search(solo[-1].result.answer)
        no_legacy(wire)
        no_loops(wire, voices)
    finally:
        await session.close()


def test_meeting_turn_condenses_memo_text() -> None:
    turn = meeting_turn(MEMO)
    assert not MEMO_MARKS.search(turn), turn
    assert turn.startswith("You want three support hires in Dubai.")
    assert len(re.findall(r"[.!?](?:\s|$)", turn)) <= 3
    plain = "Three hires cost about $34,000 a month together, which takes about two months off your runway."
    assert meeting_turn(plain) == plain  # a scenario figure is said clearly, as it is


# --- §11.38 no status chatter in the conversation ---------------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
async def test_g42_no_status_chatter_spoken_or_in_the_conversation(finance: Any, policy: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        spoken = [t for t in texts(wire) if CHATTER.search(t)]
        assert not spoken, spoken
        lane = [
            e
            for e in manager.bus.history()
            if e.type in ("narration", "recap", "spend") and CHATTER.search(str(e.data.get("text", "")))
        ]
        assert lane  # the team's progress is still reported, for the Agents window
        assert all(e.data.get("chatter") is True for e in lane), [e.data.get("text") for e in lane]
        no_loops(wire, voices)
    finally:
        await session.close()


def test_numbered_lists_are_not_read_aloud() -> None:
    said = speakable("The Prioritiser ranks the options as follows: 1. Pilot first 2. Wait a quarter 3. Full office.")
    assert "as follows" not in said and not re.search(r"\b\d[.)]\s", said), said
    assert said == "The Prioritiser ranks the options: Pilot first. Wait a quarter. Full office."
    assert speakable("Runway is 14.5 months. We need 3. Then wait.") == "Runway is 14.5 months. We need 3. Then wait."


@pytest.mark.parametrize(
    "line",
    [
        "So you're hearing that from the clients themselves. What would change for them?",
        "You're hearing that from the clients. What would change for them?",
        "So the clients keep asking. What would change for them?",
    ],
)
def test_no_echo_on_home(line: str) -> None:
    assert natural(line) == "What would change for them?"
