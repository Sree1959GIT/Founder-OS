"""MEETING_SPEC §12 units: the safety fast path, the floor's check, the understanding step, the brain's layers, the
agents' own brains and generated speech. All with fakes: no model, no network."""

from __future__ import annotations

import asyncio
import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.conversation.decision_text import clean  # B4b: the one door (was manager.as_question)
from app.conversation.intent import ACTIONS, IntentRouter, TurnState, Understood, check, safety
from app.conversation.manager import keeps_figures
from app.conversation.speech import Speech, is_fixed, keeps_facts
from app.knowledge.brains import AgentBrain, advisor_summary, brain_block, remember_result
from app.knowledge.layers import AdvisorBrain
from app.knowledge.memory import MeetingMemory
from app.knowledge.retrieval import FakeRetriever, Snippet
from app.llm.base import LLMUnavailable
from app.llm.fake import FakeProvider

AGENTS = {"financial analyst": "financial_analyst", "devil's advocate": "devils_advocate", "prioritiser": "prioritiser"}


def resolve(name: str) -> str | None:
    key = name.lower().removeprefix("the ").replace("_", " ")
    return AGENTS.get(key) or (name if name in AGENTS.values() else None)


# --- §12.3 safety -----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("words", "kind"),
    [
        ("Stop", "stop"),
        ("stop the team", "stop"),
        ("Close the meeting", "close"),
        ("I would like to close the meeting right now", "close"),  # founder 6 Dec: was ignored
        ("Stop the meeting", "close"),  # founder 6 Dec: was ignored
        ("Let's wrap up the discussion", "close"),
        ("Voice off", "voice_off"),
        ("Excuse me", "excuse_me"),
    ],
)
def test_safety_commands_are_caught_without_the_model(words: str, kind: str) -> None:
    assert safety(words) == kind


@pytest.mark.parametrize(
    "words",
    ["Can I have a say here?", "Stop hiring contractors in Dubai?", "Pardon, can you come again?", "That's okay"],
)
def test_ordinary_turns_are_not_safety_commands(words: str) -> None:
    assert safety(words) is None


# --- §12.2 the floor decides what is allowed -------------------------------------------------------------------------
def test_agree_team_needs_a_proposal() -> None:
    home = TurnState()
    assert check(Understood(action="agree_team"), home, resolve) == "nothing is proposed"
    proposed = TurnState(pending="Should we open Dubai?", asked="team")
    assert check(Understood(action="agree_team"), proposed, resolve) is None


def test_talk_to_needs_a_real_agent_and_low_confidence_asks() -> None:
    state = TurnState()
    assert check(Understood(action="talk_to", agent=""), state, resolve) == "no agent named"
    assert check(Understood(action="talk_to", agent="Wizard"), state, resolve) == "no such agent"
    assert check(Understood(action="talk_to", agent="prioritiser"), state, resolve) is None
    assert check(Understood(action="talk_to", agent="prioritiser", confidence=0.3), state, resolve) == "low confidence"
    assert check(Understood(action="scenario"), state, resolve) == "no meeting"
    assert check(Understood(action="confirm_intent"), state, resolve) == "no decision stated"


def test_an_unknown_action_becomes_a_question() -> None:
    assert Understood.model_validate({"action": "launch_rocket"}).action == "clarify"


# --- §12.1 the understanding step ------------------------------------------------------------------------------------
async def test_the_step_returns_structured_json_with_the_state_and_layers() -> None:
    provider = FakeProvider(['{"action": "talk_to", "agent": "devils_advocate", "reply": "", "confidence": 0.9}'])
    router = IntentRouter(lambda: provider)
    state = TurnState(place="boardroom", in_meeting=True, team=["devils_advocate"], roster=["devils_advocate"])
    u = await router.understand("let the devil speak", state, talk="founder: hi", layers="Knowledge: Dubai memo")
    assert u is not None and u.action == "talk_to" and u.agent == "devils_advocate"
    call = provider.calls[0]
    assert call["json_schema"]["properties"]["action"]["enum"] == list(ACTIONS)
    user = str(call["messages"][-1].content)
    assert "In a meeting: yes" in user and "Dubai memo" in user and "let the devil speak" in user


@pytest.mark.parametrize(
    "reply",
    ["not json at all", LLMUnavailable("down"), '{"action": "chat", "confidence": "high"}', '["a list"]'],
    ids=str,
)
async def test_any_failure_falls_back(reply: Any) -> None:
    router = IntentRouter(lambda: FakeProvider([reply]))
    assert await router.understand("hello", TurnState()) is None
    assert router.failures == 1


async def test_a_slow_model_falls_back() -> None:
    async def slow(*_: Any, **__: Any) -> Any:
        await asyncio.sleep(1)

    provider = FakeProvider()
    provider._complete = slow  # type: ignore[method-assign]
    router = IntentRouter(lambda: provider, timeout_s=0.05)
    assert await router.understand("hello", TurnState()) is None


def test_decisions_become_clean_questions_and_replies_keep_given_figures() -> None:
    assert clean("whether to open a Dubai office with two engineers") == (
        "Should we open a Dubai office with two engineers?"
    )
    assert clean("Should we hire three people?") == "Should we hire three people?"
    assert keeps_figures("Your runway is 14 months.", "Runway: 14 months (engine)")
    assert not keeps_figures("Your runway is 15 months.", "Runway: 14 months (engine)")


# --- §12.10 the three layers -----------------------------------------------------------------------------------------
def test_memory_recalls_earlier_meetings_by_topic_and_for_vague_turns(tmp_path: Path) -> None:
    folder = tmp_path / "meetings"
    folder.mkdir()
    record = {
        "objective": "Should we open an office in Dubai?",
        "leading": "a travel-led pilot",
        "options": [{"label": "Travel-led pilot"}, {"label": "Small office"}],
        "talk": [
            {"speaker": "founder", "text": "I'd rather not sign a long lease."},
            {"speaker": "advisor", "text": "Shall I write the memo, or keep this open?"},
        ],
    }
    (folder / "2026-12-06-open-office-dubai.json").write_text(json.dumps(record), encoding="utf-8")
    (folder / "2026-12-05-pricing.json").write_text(json.dumps({"objective": "Raise prices?"}), encoding="utf-8")
    (folder / "broken.json").write_text("{nope", encoding="utf-8")
    memory = MeetingMemory(folder)
    dubai = memory.recall("the Dubai thing")
    assert dubai and dubai[0].date == "2026-12-06" and "travel-led pilot" in dubai[0].text
    assert "long lease" in dubai[0].text  # the owner's stated preference
    assert memory.recall("same as yesterday?")  # vague: the latest meetings
    assert MeetingMemory(tmp_path / "missing").recall("Dubai") == []


def test_layers_put_knowledge_memory_and_context_in_one_block(tmp_path: Path) -> None:
    retriever = FakeRetriever(
        [
            Snippet(
                text="Dubai memo: travel-led pilot first.",
                source="decisions/2026-12-06-dubai.md",
                title="Dubai memo",
                date="2026-12-06",
            )
        ]
    )
    brain = AdvisorBrain(retriever, MeetingMemory(None), tmp_path)
    layers = brain.layers("what about Dubai?", "founder: hello")
    block = layers.prompt_block()
    assert "[Dubai memo, 2026-12-06]" in block and "founder: hello" in block
    assert layers.sources() == ["decisions/2026-12-06-dubai.md"]


# --- §12.11 the agents' own brains -----------------------------------------------------------------------------------
def test_an_agent_brain_keeps_findings_with_dates_and_sources_and_what_is_missing(tmp_path: Path) -> None:
    brain = AgentBrain(tmp_path, "financial_analyst")
    brain.add_found("Dubai office?", "Rent eats most of the budget.", ["sources/dubai-rents.md"], date(2026, 12, 6))
    brain.add_found("Hire two?", "Two hires take about two months off the runway.", [], date(2026, 12, 7))
    brain.note_missing(["the Dubai rent quotes"])
    for name in ("role.md", "found.md", "missing.md", "notes.md"):
        assert (tmp_path / "agents" / "financial_analyst" / name).is_file()
    found = brain.found()
    assert [s.date for s in found] == ["2026-12-06", "2026-12-07"]
    assert "[[sources/dubai-rents]]" in (tmp_path / "agents/financial_analyst/found.md").read_text(encoding="utf-8")
    block = brain.prompt_block("Dubai office rent")
    assert block.index("Rent eats") < block.index("Two hires")  # the relevant finding first
    assert "the Dubai rent quotes" in block and "research only what is missing" in block
    assert "financial_analyst: 2 findings" in advisor_summary(tmp_path)


def test_brains_are_written_only_when_the_app_turns_them_on(tmp_path: Path) -> None:
    vault = SimpleNamespace(vault=SimpleNamespace(root=tmp_path), brains_enabled=False)
    result = SimpleNamespace(text="Demand looks strong.", citations=[SimpleNamespace(path="sources/market.md")])
    remember_result(vault, "market_scout", "Dubai?", result)
    assert not (tmp_path / "agents").exists()
    vault.brains_enabled = True
    remember_result(vault, "market_scout", "Should we open an office in Dubai?", result)  # B4b: a decision only
    needs = SimpleNamespace(text="I don't know; I'd need the rent quotes.", citations=[])
    remember_result(vault, "market_scout", "Rent?", needs)
    assert "Demand looks strong" in brain_block(vault, "market_scout", "Dubai demand")
    assert "the rent quotes" in brain_block(vault, "market_scout", "rent")


# --- §12.12 generated speech -----------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "line",
    ["Thank you, everyone.", "This should cost about ₹15\u201330.", "We've used about ₹30 so far. Shall I continue?"],
)
def test_fixed_lines_stay_word_for_word(line: str) -> None:
    assert is_fixed(line)
    assert asyncio.run(Speech().render(line)) == line


async def test_without_a_model_the_gist_is_varied_and_never_repeated() -> None:
    speech = Speech()
    said = [await speech.render("Anything else you'd like to discuss on this?") for _ in range(6)]
    assert len(set(said)) == 6
    # F119: the hand-written alternatives first, then the line as written; an acknowledgement only after both
    assert said[3] == "Anything else you'd like to discuss on this?"
    assert said[0] != said[3] and not said[0].startswith(("Got it", "Fair enough"))


async def test_a_generated_line_must_keep_every_figure_and_name() -> None:
    good = FakeProvider(["Right, rent's the big one: about 32 thousand a month, says the Financial Analyst."])
    speech = Speech(lambda: good, names=["Financial Analyst"])
    line = "The Financial Analyst says rent is about 32 thousand a month."
    assert (await speech.render(line)).startswith("Right, rent's")
    bad = FakeProvider(["Rent is about 35 thousand a month."])  # a changed figure and a dropped name
    speech = Speech(lambda: bad, names=["Financial Analyst"])
    out = await speech.render(line)
    assert "35" not in out and "32" in out and speech.fallbacks == 1
    assert not keeps_facts(line, "Rent is fine.", ["Financial Analyst"])


async def test_the_owners_name_is_used_sparingly() -> None:
    speech = Speech()
    speech.owner_name = "Sreedhar"
    first = await speech.render("Sreedhar, what should we focus on?")
    second = await speech.render("Sreedhar, shall we look at the options?")
    assert "Sreedhar" in first and "Sreedhar" not in second


# --- §12.9 the labelled phrasings ------------------------------------------------------------------------------------
def test_the_phrasing_set_is_large_enough_and_well_formed() -> None:
    from app.conversation.intent_eval import load

    rows = load()
    assert len(rows) >= 60
    assert all(r["action"] in ACTIONS for r in rows)
    assert sum("founder" in r["source"] for r in rows) >= 15  # the founder's own words, misreads included
    assert {r["action"] for r in rows} >= {
        "chat",
        "clarify",
        "confirm_intent",
        "agree_team",
        "talk_to",
        "close_meeting",
    }


def test_the_floor_never_refuses_a_correct_understanding() -> None:
    """Every labelled action is allowed in the state it was said in (§12.2): a good model is never second-guessed."""
    from app.conversation.intent_eval import ROSTER, load, state_of

    def known(name: str) -> str | None:
        return name if name in ROSTER else None

    for row in load():
        u = Understood(action=row["action"], agent=row.get("agent", ""), decision="open Dubai", add=["people_ops"],
                       memo="keep", confidence=0.9)  # fmt: skip
        if u.action == "talk_to" and not u.agent:
            continue  # "somebody else": no one named, so she asks who (the 12.11 example)
        assert check(u, state_of(row), known) is None, row["text"]


def test_safety_phrasings_in_the_set_never_reach_the_model() -> None:
    from app.conversation.intent_eval import load

    closing = [r["text"] for r in load() if r["action"] == "close_meeting"]
    assert closing and all(safety(t) == "close" for t in closing if "meeting" in t.lower())


async def test_the_evaluation_scores_a_perfect_model_at_100_percent() -> None:
    from app.conversation.intent_eval import evaluate, load

    rows = load()
    by_text = {r["text"]: r for r in rows}

    def oracle(messages: list[Any], tools: Any, schema: Any) -> str:
        said = str(messages[-1].content).split("## The owner just said\n", 1)[-1].split("\n\nReturn", 1)[0]
        row = by_text[said.strip()]
        decision = said.strip() if row["action"] in ("confirm_intent", "new_decision", "propose_team") else ""
        return json.dumps(
            {
                "action": row["action"],
                "agent": row.get("agent", ""),
                "reply": "",
                "confidence": 0.9,
                "decision": decision,
            }
        )  # fmt: skip  (a perfect model states the decision: F141)

    report = await evaluate(IntentRouter(lambda: FakeProvider(default=oracle)), rows)
    assert report.correct == report.total == len(rows) and report.accuracy == 1.0
