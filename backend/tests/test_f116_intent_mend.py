"""F116 (founder test 7 Dec, local qwen3:8b 59/68): what a smaller model leaves out is filled from the owner's words.

- talk_to or repeat without an agent: the agent the turn names, by the fuzzy name matching of 11.28.
- A team proposal is pending: a named agent ("Just the Financial Analyst") is change_team, never a talk-to.
- "Come again?" may be clarify as well as repeat; "Is it time to let the contractors go?" may be clarify.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from app.conversation.intent import IntentRouter, TurnState, Understood, mend
from app.conversation.intent_eval import evaluate, load, state_of
from app.conversation.manager import named_in
from app.llm.fake import FakeProvider
from tests.test_m7g2b import finance as finance_fixture

finance = finance_fixture

MEETING = TurnState(place="boardroom", in_meeting=True, decision="Dubai office", roster=["prioritiser"])
PROPOSED = TurnState(place="home", asked="team", pending="Dubai office", decision="Dubai office")


@pytest.mark.parametrize(
    ("text", "action", "agent"),
    [
        ("Speed to Prioritiser", "talk_to", "prioritiser"),
        ("Can I get a response from People and Ops on hiring three people?", "talk_to", "people_ops"),
        ("What did devils advocat say?", "repeat", "devils_advocate"),
        ("Ask the librarien", "talk_to", "librarian"),
    ],
)
def test_a_missing_agent_is_filled_from_the_turn(text: str, action: str, agent: str) -> None:
    got = mend(Understood(action=action), text, MEETING, named_in)  # type: ignore[arg-type]
    assert (got.action, got.agent) == (action, agent)


def test_repeat_with_no_name_stays_a_repeat_of_the_speaker() -> None:
    got = mend(Understood(action="repeat"), "Come again?", MEETING, named_in)
    assert (got.action, got.agent) == ("repeat", "")


def test_plain_words_are_not_names() -> None:
    for text in ("What did the memo say?", "What about our finance numbers?", "Where would the market go?"):
        assert named_in(text) is None, text


@pytest.mark.parametrize(
    ("text", "key"),
    [
        ("Just the Financial Analyst", "keep_only"),
        ("Without Devil's Advocate, please", "remove"),
        ("Can we have the Prioritiser as well?", "add"),
    ],
)
def test_a_named_agent_while_a_team_is_proposed_changes_the_team(text: str, key: str) -> None:
    got = mend(Understood(action="talk_to"), text, PROPOSED, named_in)
    assert got.action == "change_team" and getattr(got, key) and not got.agent


def test_the_phrasings_accept_clarify_for_the_two_ambiguous_turns() -> None:
    rows = {r["text"]: r for r in load()}
    assert "clarify" in rows["Come again?"].get("also", [])
    assert "clarify" in rows["Is it time to let the contractors go?"].get("also", [])


def weak_model(rows: list[dict[str, Any]]) -> FakeProvider:
    """A model that makes the local model's mistakes of 7 Dec: agents left out of talk_to and repeat, a named member
    under a proposal read as a talk-to, clarify for the two ambiguous turns; right on everything else."""
    by_text = {r["text"]: r for r in rows}

    def answer(messages: list[Any], tools: Any, schema: Any) -> str:
        said = str(messages[-1].content).split("## The owner just said\n", 1)[-1].split("\n\nReturn", 1)[0].strip()
        row = by_text[said]
        action, agent = row["action"], row.get("agent", "")
        if action in ("talk_to", "repeat"):
            agent = ""
        if action == "change_team" and said.startswith("Just"):
            action = "talk_to"
        if said.startswith("Not quite"):
            action = "new_decision"  # F123 (7 Dec): a correction while she confirms, read as a new decision
        if said in ("Come again?", "Is it time to let the contractors go?"):
            action = "clarify"
        return json.dumps({"action": action, "agent": agent, "reply": "", "confidence": 0.9})

    return FakeProvider(default=answer)


async def test_the_evaluation_with_a_weak_model_is_mended_to_100_percent() -> None:
    rows = load()
    provider = weak_model(rows)
    report = await evaluate(IntentRouter(lambda: provider, find=named_in), rows)
    assert report.correct == report.total, report.lines()
    assert all(state_of(r) for r in rows)


async def test_the_apps_understanding_step_mends_a_weak_models_answers(finance: Any) -> None:
    """Through the app's own wiring (`ConversationManager(intent=True)`), not a router built by the test."""
    from app.conversation.manager import ConversationManager
    from tests.test_meeting_golden import golden

    _session, _wire, built, _voices = golden(finance, "always")
    manager = ConversationManager(built.orchestrator, intent=True)
    assert manager.router is not None
    rows = load()
    weak = weak_model(rows)
    manager.router.pick = lambda: weak
    report = await evaluate(manager.router, rows)
    assert report.correct == report.total, report.lines()


# --- F123 (founder test 7 Dec on 34e7e41): a correction while she confirms is confirm_intent -----------------------
CONFIRMING = TurnState(place="home", asked="intent", decision="Should we open an office in Dubai?")


@pytest.mark.parametrize(
    "text",
    [
        "Not quite, it's about two engineers, not an office.",
        "No, it's about hiring two engineers.",
        "Actually it's about the Riyadh lease.",
    ],
)
def test_f123_a_correction_while_confirming_is_confirm_intent(text: str) -> None:
    got = mend(Understood(action="new_decision"), text, CONFIRMING, named_in)
    assert got.action == "confirm_intent"
    assert got.decision


def test_f123_a_new_decision_in_a_meeting_stays_a_new_decision() -> None:
    meeting = TurnState(place="boardroom", in_meeting=True, decision="Dubai office")
    got = mend(Understood(action="new_decision"), "Should we change our pricing in the UK?", meeting, named_in)
    assert got.action == "new_decision"
