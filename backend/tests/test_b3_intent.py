"""B3 Part C: the intent conversation on Home (CONTEXT_DELIBERATION part 5, MEETING_SPEC §13). Fake providers only.

She reacts briefly, adds one useful fact from the workspace, and asks the one question that fills the next gap (what,
why or limits). Within 3 turns she sums up in one line in the owner's own terms ("Sounds like the real question is
whether to open an office in Dubai before March, under 40 lakh.") and the deeper look is offered next. Never "So
you want to … Is that right?", on the cloud or the local path. "I'm thinking of X" is an open question, never a
decision made.
"""

from __future__ import annotations

import asyncio
import itertools
import json
from pathlib import Path
from typing import Any

import pytest

from app.conversation.contexts import GlobalContext
from app.conversation.counsel import Counsel, fallback_turn, with_fact
from app.conversation.manager import DEEPER
from app.llm.base import Completion
from tests.test_m7g2b import finance as finance_fixture
from tests.test_meeting_golden import golden, says
from tests.test_meeting_golden import say as typed

finance = finance_fixture
BOOKS = "Your books run to November 2026"
NEVER = ("Is that right?", "So you want", "So you'd like", "So the question is", "Got it")
LINES = (
    "I'm thinking of opening an office in Dubai.",
    "We have 10 to 15 customers there who need on-site support.",
    "Before March, and under 40 lakh.",
)


async def _home(finance: Any, lines: tuple[str, ...], fast: Any = None) -> list[list[str]]:
    session, wire, manager, _ = golden(finance)
    manager.converse = True
    manager.global_context = lambda: GlobalContext(latest_month="2026-11", first_month="2025-01")
    if fast is not None:
        manager.fast = fast
    await session.start()
    replies: list[list[str]] = []
    try:
        await asyncio.sleep(0.05)
        for line in lines:
            mark = len(says(wire))
            await typed(session, line)
            for _ in range(60):
                await asyncio.sleep(0.05)
                got = [t for _s, t in says(wire)[mark:]]
                if any(t.endswith("?") for t in got):
                    break
            await asyncio.sleep(0.2)
            replies.append([t for _s, t in says(wire)[mark:]])
    finally:
        await session.close()
    return replies


def _flat(replies: list[list[str]]) -> list[str]:
    return [t for r in replies for t in r]


@pytest.mark.asyncio
async def test_c1_home_intent_in_three_turns_with_a_fact_and_one_question(finance: Any) -> None:
    replies = await _home(finance, LINES)
    first, second, third = replies
    assert any(BOOKS in t for t in first), first  # one useful fact from the workspace, in her first reply
    assert sum(t.count("?") for t in first) == 1, first  # one question
    assert not any(BOOKS in t for t in second + third), (second, third)  # the fact once
    summed = [t for t in third if t.startswith("Sounds like the real question is")]
    assert summed == [
        "Sounds like the real question is whether to open an office in Dubai before March, under 40 lakh."
    ], third
    assert any(DEEPER in t for t in third), third  # the deeper look offered next
    bad = [t for t in _flat(replies) for n in NEVER if n in t]
    assert not bad, bad


@pytest.mark.asyncio
async def test_c1_the_model_path_carries_the_workspace_fact_too(finance: Any) -> None:
    class Fast:
        name = "groq"

        async def complete(self, messages: Any, **_: Any) -> Completion:
            return Completion(text="That's a big step. What's prompting this now?", provider="groq", model="fake-fast")

    replies = await _home(finance, LINES[:1], fast=Fast())
    assert replies[0] == [
        f"That's a big step. {BOOKS}, so the team can work from real numbers. What's prompting this now?"
    ]


@pytest.mark.parametrize(
    ("said", "when", "limit"),
    [
        ("Before March, and under 40 lakh.", "before March", "under 40 lakh"),
        ("By June, no more than two people.", "by June", "no more than two people"),
        ("Before June, and under 40 lakh a year.", "before June", "under 40 lakh a year"),
        ("Within budget, I hope.", "", ""),  # guard: no amount, no limit made up
    ],
)
def test_c1_counsel_keeps_his_time_and_limit_in_his_own_words(said: str, when: str, limit: str) -> None:
    counsel = Counsel(first="I'm thinking of opening an office in Dubai.")
    counsel.hear(counsel.first, True, "Dubai")
    counsel.hear(said, False)
    assert counsel.when == when
    assert counsel.limit == limit


def test_c1_a_limit_given_is_not_asked_for_again() -> None:
    counsel = Counsel(first="Should we hire a CFO?")
    counsel.hear(counsel.first, True)
    counsel.asked = ["why", "outcome"]
    counsel.hear("Under 30 lakh a year.", False)
    assert counsel.next_aspect() == "timing"
    counsel.asked.append("timing")
    assert counsel.next_aspect() is None  # limits are known


def test_c1_the_fact_is_said_once_and_before_the_question() -> None:
    counsel = Counsel(first="Should we open in Dubai?", fact="We looked at Dubai office on 14 Dec.")
    line = with_fact("Interesting. What's prompting this now?", counsel)
    assert line == "Interesting. We looked at Dubai office on 14 Dec. What's prompting this now?"
    assert (
        with_fact("Okay. What would a good result look like?", counsel) == "Okay. What would a good result look like?"
    )
    fallback = Counsel(first="Should we open in Dubai?", fact="F.")
    assert fallback_turn(fallback, "why").count("F.") == 1
    assert fallback_turn(fallback, "outcome").count("F.") == 0


@pytest.mark.asyncio
async def test_c2_thinking_of_is_an_open_question_never_a_decision_made(finance: Any) -> None:
    replies = await _home(finance, LINES[:1])
    first = replies[0]
    assert first and first[-1].endswith("?"), first  # she explores
    assert not any("decided" in t.lower() or "Sounds like" in t or "deeper look" in t for t in first), first


@pytest.mark.asyncio
async def test_c1_a_plain_fact_gets_a_direct_answer(finance: Any) -> None:
    replies = await _home(finance, ("What's our runway?",))
    first = replies[0]
    assert first, first
    assert not any(t.startswith("Sounds like the real question") or "What's prompting" in t for t in first), first


def test_c3_the_founders_b3_phrasings_are_in_intent_eval() -> None:
    rows = json.loads((Path(__file__).parent / "data" / "intent_phrasings.json").read_text(encoding="utf-8"))
    rows = rows["phrasings"] if isinstance(rows, dict) else rows
    b3 = [r for r in rows if r.get("b3")]
    assert len(b3) >= 10
    texts = " ".join(str(r.get("text") or r.get("utterance") or "") for r in b3)
    assert "political analyst" in texts and ("thinking of" in texts.lower() or "considering" in texts.lower())


def test_c3_meeting_spec_has_the_intent_conversation() -> None:
    spec = (Path(__file__).parents[2] / "docs" / "design" / "MEETING_SPEC.md").read_text(encoding="utf-8")
    assert "## 13" in spec and "intent conversation" in spec.lower()


F141 = (
    "Can I start a Dubai office?",
    "I have a few customers in Dubai who require support. So I want to start an office over there.",
    "We are planning to open a branch in Riyadh.",
)


@pytest.mark.asyncio
async def test_c2_the_local_model_with_no_decision_still_gets_a_sum_up_on_every_turn(finance: Any) -> None:
    """Simulator f141_home_decision (local only; the understanding model says confirm_intent with no decision): turn 2
    got "Sorry, I'm not quite with you." and turn 3 nothing at all (the same line, dropped as a loop). Each turn that
    states a decision is summed up and offered; never re-confirmed."""
    from app.conversation.intent import IntentRouter
    from app.llm.fake import FakeProvider
    from tests.test_meeting_golden import texts

    session, wire, manager, _ = golden(finance, "always")
    manager.converse = True
    manager.orchestrator.router.stay_local = True
    blank = json.dumps({"action": "confirm_intent", "decision": "", "reply": "", "confidence": 0.9})
    provider = FakeProvider(default=lambda _m, _t, _s: blank)
    manager.router = IntentRouter(lambda: provider, timeout_s=2.0)
    await session.start()
    heard: list[list[str]] = []
    try:
        for line in F141:
            mark = len(texts(wire))
            await typed(session, line)
            for _ in range(60):
                await asyncio.sleep(0.05)
                if any(t.endswith("?") for t in texts(wire)[mark:]):
                    break
            await asyncio.sleep(0.2)
            heard.append(texts(wire)[mark:])
    finally:
        await session.close()
    for reply in heard:
        assert not any(n in t for t in reply for n in (*NEVER, "not quite with you")), heard
    assert any("whether to start an office in Dubai" in t for t in heard[1]), heard
    assert any("whether to open a branch in Riyadh" in t for t in heard[2]), heard
    offers = [t for reply in heard for t in reply if t.endswith("?")]
    assert all(a != b for a, b in itertools.pairwise(offers)), offers  # never the same offer twice in a row
