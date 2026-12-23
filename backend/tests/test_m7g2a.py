"""M7g-2a, "the conversation" (founder brief `docs/design/M7G2_BRIEF.md`). Fakes only: no model, GPU or network.

Explore, then intent, then agree the team (item 2); talk to one agent (3); natural speech (4); one voice at a time
(5); ask the name once (6); reset_demo keeps the name and the AI model (7).
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.agents.events import EventBus
from app.agents.graph import AgentOrchestrator, TeamEdit
from app.agents.tools import ToolContext
from app.conversation import agree as meet
from app.conversation.classifier import intent_of, talk_target
from app.conversation.manager import NOTHING_TO_STOP, SAY_AGAIN, STOP_QUESTION, ConversationManager
from app.decision.base import DecisionService, FakeDecisionProvider
from app.engine.calibration import CalibrationStore
from app.engine.duckdb_engine import FinanceDB
from app.engine.metrics import MetricsEngine
from app.engine.scenario import ScenarioEngine
from app.llm.fake import FakeProvider
from app.llm.router import LLMRouter
from app.profile import Profile
from app.voice.cast import load_cast
from app.voice.session import MISSED
from tests.test_m7g1 import meeting, said, with_meeting
from tests.test_packaging_scripts import make_settings
from tests.test_voice import make, stream, wav_bytes
from tests.test_voice_round2 import finished, wait_for

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def finance(loaded_db: FinanceDB, tmp_path: Path) -> Any:
    return SimpleNamespace(
        db=loaded_db,
        metrics=MetricsEngine(loaded_db),
        scenario=ScenarioEngine(loaded_db),
        calibration=CalibrationStore(tmp_path / "cal"),
    )


def lane(finance: Any, *, agree_team: bool = True, provider: Any = None) -> ConversationManager:
    orch = AgentOrchestrator(
        LLMRouter(provider or FakeProvider(default=lambda m, t, s: "Dubai looks steady in the notes.")),
        DecisionService(FakeDecisionProvider()),
        EventBus(),
        lambda aid: ToolContext(finance, None, aid),
        approval_policy="never",
        approval_timeout_s=5,
    )
    return ConversationManager(orch, agree_team=agree_team, offer_deeper=False)  # the proposal step itself


def lines(manager: ConversationManager, session_id: str, kind: str | None = None) -> list[dict[str, Any]]:
    return [
        e.data
        for e in manager.bus.history()
        if e.type == "narration"
        and e.data.get("session_id") == session_id
        and (kind is None or e.data.get("kind") == kind)
    ]


async def proposed(manager: ConversationManager, session_id: str) -> dict[str, Any]:
    await wait_for(lambda: bool(lines(manager, session_id, "agree")), 10)
    return lines(manager, session_id, "agree")[-1]


# --- item 2, 3: the intent step, labelled sentences ---------------------------------------------------------------
@pytest.mark.parametrize(
    ("text", "intent"),
    [
        # the brief's own sentences
        ("What's the situation in Dubai?", "explore"),
        ("I'm thinking of a small office", "decision"),
        ("I just want to speak to the Financial Analyst", "talk_to"),
        ("I want to speak to Devil's Advocate", "talk_to"),
        ("What is our runway?", None),  # a fact: a direct answer, as before
        # more of each
        ("Tell me about the market in Pune", "explore"),
        ("What do we know about Acme?", "explore"),
        ("How are things in Singapore?", "explore"),
        ("Should we open a Dubai office?", "decision"),
        ("We're considering hiring two engineers.", "decision"),
        ("I might open a store in Pune", "decision"),
        ("Can we afford two more engineers this year?", "decision"),
        ("Can I talk to the Librarian?", "talk_to"),
        ("Let me speak with Market Scout.", "talk_to"),
        ("What's our burn rate?", None),
        ("Hello", None),
        ("Stop the team", None),
        # code review: "thinking of" must name something one decides on
        ("I'm looking at the dashboard", None),
        ("I'm thinking about what you said", None),
    ],
)
def test_the_intent_step(text: str, intent: str | None) -> None:
    assert intent_of(text) == intent


def test_who_the_founder_wants_to_speak_to() -> None:
    assert talk_target("I just want to speak to the Financial Analyst") == "Financial Analyst"
    assert ConversationManager.agent_named("Financial Analyst") == "financial_analyst"
    assert ConversationManager.agent_named("Devil's Advocate") == "devils_advocate"
    assert ConversationManager.agent_named("the advisor") == "advisor"
    assert ConversationManager.agent_named("my accountant") is None


@pytest.mark.parametrize(
    ("text", "place", "line"),
    [
        (
            "I'm thinking of a small office",
            "Dubai",
            "So the question is whether to open a small office in Dubai. That's worth a proper discussion.",
        ),
        ("We're thinking about hiring two engineers", "", "So the question is whether to hire two engineers."),
        ("Should we open a Dubai office?", "", "So the question is whether to open a Dubai office."),
    ],
)
def test_a_decision_is_restated_in_one_line(text: str, place: str, line: str) -> None:
    restated = meet.restate(text, place)
    assert restated.line.startswith(line)
    assert restated.question.startswith("Should we ")


def test_the_place_an_exploring_question_is_about() -> None:
    assert meet.place_in("What's the situation in Dubai?") == "Dubai"
    assert meet.place_in("Tell me about the market in Abu Dhabi") == "Abu Dhabi"
    assert meet.place_in("what's going on") == ""


def test_the_team_is_proposed_with_a_few_words_each() -> None:
    line = meet.proposal(["financial_analyst", "librarian", "devils_advocate"], load_cast())
    assert line == (
        "I'd bring in the Financial Analyst for the numbers, the Librarian for what you decided before and "
        "Devil's Advocate to challenge it. Anyone else, or fewer?"
    )


@pytest.mark.parametrize(
    ("text", "action", "team"),
    [
        ("Yes", "go", ["financial_analyst", "librarian"]),
        ("No, that's fine.", "go", ["financial_analyst", "librarian"]),
        ("Nobody else", "go", ["financial_analyst", "librarian"]),
        ("Just the Financial Analyst", "edit", ["financial_analyst"]),
        ("Only the Librarian and Devil's Advocate", "edit", ["librarian", "devils_advocate"]),
        ("Add Devil's Advocate", "edit", ["financial_analyst", "librarian", "devils_advocate"]),
        ("Market Scout as well", "edit", ["financial_analyst", "librarian", "market_scout"]),
        ("Without the Librarian", "edit", ["financial_analyst"]),
        ("Drop the Librarian and add Market Scout", "edit", ["financial_analyst", "market_scout"]),
        ("Approve", "go", ["financial_analyst", "librarian"]),
        ("Hold it", "hold", None),
        ("Not now", "hold", None),
    ],
)
def test_the_founders_answer_to_anyone_else(text: str, action: str, team: list[str] | None) -> None:
    answer = meet.team_answer(text, ConversationManager.agent_named)
    assert answer is not None and answer.action == action
    if team is not None:
        assert meet.edited_team(["financial_analyst", "librarian"], answer) == team


def test_a_question_is_not_an_answer_about_the_team() -> None:
    assert meet.team_answer("What is our runway?", ConversationManager.agent_named) is None


# --- item 2: explore, then decision, then agree the team -----------------------------------------------------------
async def test_explore_then_decide_then_agree_the_team(finance: Any) -> None:
    manager = lane(finance)
    explore = await manager.turn("s", "What's the situation in Dubai?")
    run = manager.orchestrator.runs[explore.run_id or ""]
    assert explore.started_run and run.plan_override is not None and run.plan_override.intent == "knowledge"
    # data and vault, no team; a place also gets Market Scout (founder answer, 3 Dec)
    assert [i.type for i in run.plan_override.team] == ["financial_analyst", "librarian", "market_scout"]
    await finished(manager, explore.run_id)
    asked_back = lines(manager, "s", "explore_question")
    assert len(asked_back) == 1 and asked_back[0]["text"].endswith("?") and "Dubai" in asked_back[0]["text"]

    decide = await manager.turn("s", "I'm thinking of a small office")
    assert decide.started_run and decide.go_to is None
    run = manager.orchestrator.runs[decide.run_id or ""]
    assert run.message == "Should we open a small office in Dubai?"
    line = (await proposed(manager, "s"))["text"]
    assert line.startswith("So the question is whether to open a small office in Dubai. That's worth a proper")
    assert line.endswith("Anyone else, or fewer?")
    assert not run.approval.is_set()  # nothing runs until the founder agrees
    assert not [e for e in manager.bus.history(decide.run_id) if e.type == "agent.spawned"]

    agreed = await manager.turn("s", "Just the Financial Analyst")
    assert agreed.reply == "Just the Financial Analyst, then. Let's go to the boardroom."
    assert agreed.go_to == "boardroom"
    await finished(manager, decide.run_id)
    assert run.plan is not None and [i.type for i in run.plan.team] == ["financial_analyst"]  # the founder's choice
    assert lines(manager, "s", "team")  # the agreed team, for the intros at the table


async def test_a_typed_full_decision_question_goes_through_the_one_short_turn(finance: Any) -> None:
    manager = lane(finance)
    outcome = await manager.turn("s", "Should we open a Dubai office?")
    line = (await proposed(manager, "s"))["text"]
    assert line.startswith("So the question is whether to open a Dubai office.")
    yes = await manager.turn("s", "Yes, go ahead.")
    assert yes.reply == meet.TO_BOARDROOM and yes.go_to == "boardroom"
    result = await finished(manager, outcome.run_id)
    assert result.status == "done"


async def test_adding_and_holding_the_team(finance: Any) -> None:
    manager = lane(finance)
    first = await manager.turn("s", "Should we open a Dubai office?")
    await proposed(manager, "s")
    added = await manager.turn("s", "Add the Prioritiser")
    assert added.reply.startswith("Okay: ") and "Prioritiser" in added.reply
    await finished(manager, first.run_id)
    run = manager.orchestrator.runs[first.run_id or ""]
    assert run.plan is not None and "prioritiser" in [i.type for i in run.plan.team]

    second = await manager.turn("s2", "Should we raise our prices?")
    await proposed(manager, "s2")
    held = await manager.turn("s2", "Not now")
    assert held.reply == meet.HELD
    result = await finished(manager, second.run_id)
    assert result.status == "rejected"


async def test_the_approval_panel_can_agree_the_team(finance: Any) -> None:
    """The panel calls /api/runs/{id}/approve with its edit, as before; the lane closes its spoken question."""
    manager = lane(finance)
    outcome = await manager.turn("s", "Should we open a Dubai office?")
    await proposed(manager, "s")
    run = manager.orchestrator.runs[outcome.run_id or ""]
    assert run.plan is not None
    keep = next(i for i in run.plan.team if i.type == "librarian")
    remove = [i.id for i in run.plan.team if i.id != keep.id]
    assert manager.orchestrator.approve(run.run_id, True, TeamEdit(remove=remove))
    await finished(manager, outcome.run_id)
    assert [i.type for i in run.plan.team] == ["librarian"]
    asked = manager.session("s").asked
    assert asked is None or asked.kind != "team"  # the spoken question about the team is over
    assert lines(manager, "s", "team")


async def test_with_agree_team_off_a_decision_starts_at_once(finance: Any) -> None:
    manager = lane(finance, agree_team=False)
    outcome = await manager.turn("s", "Should we open a Dubai office?")
    await finished(manager, outcome.run_id)
    assert not lines(manager, "s", "agree")


# --- item 3: talk to one agent ------------------------------------------------------------------------------------
async def test_talk_to_one_agent_and_it_answers_as_itself(finance: Any) -> None:
    manager = lane(finance, provider=FakeProvider(default=lambda m, t, s: "Runway is the cash we have left."))
    sure = await manager.turn("s", "I just want to speak to the Financial Analyst")
    assert sure.reply == "Sure, here's the Financial Analyst." and sure.talking_to == "financial_analyst"
    assert not sure.started_run  # a talk request is not a decision
    opening = lines(manager, "s", "talk")[-1]
    assert opening["speaker"] == "financial_analyst" and opening["text"].startswith("Financial Analyst here.")

    asked = await manager.turn("s", "What should I watch this quarter?")
    run = manager.orchestrator.runs[asked.run_id or ""]
    assert run.solo == "financial_analyst" and run.plan_override is not None
    assert [i.type for i in run.plan_override.team] == ["financial_analyst"]  # only that agent
    result = await finished(manager, asked.run_id)
    assert result.answer == next(r.text for r in result.agents if r.type == "financial_analyst")

    da = await manager.turn("s", "I want to speak to Devil's Advocate")
    assert da.reply == "Sure, here's Devil's Advocate."
    assert (
        lines(manager, "s", "talk")[-1]["text"]
        == "Devil's Advocate here. I'll argue the other side of whatever you bring me."
    )
    back = await manager.turn("s", "I want to talk to the Advisor")
    assert back.talking_to == "advisor" and manager.session("s").talking_to is None


async def test_a_decision_while_talking_to_one_goes_back_to_the_team(finance: Any) -> None:
    manager = lane(finance)
    await manager.turn("s", "I want to speak to Devil's Advocate")
    decide = await manager.turn("s", "Should we open a Dubai office?")
    assert decide.talking_to == "advisor" and manager.session("s").talking_to is None
    run = manager.orchestrator.runs[decide.run_id or ""]
    assert run.solo is None and run.agree  # the team is proposed and agreed, as for any decision


# --- founder re-test of 3 Dec: F52, F53 and the two answers -----------------------------------------------------
async def test_f52_explore_never_announces_a_team(finance: Any) -> None:
    """ "What's the situation in Dubai?": a short answer and ONE question back. No "Team: …" line, no introduction;
    at most "Let me check the numbers." while the lookup runs."""
    manager = lane(finance)
    explore = await manager.turn("s", "What's the situation in Dubai?")
    await finished(manager, explore.run_id)
    await wait_for(lambda: bool(lines(manager, "s", "explore_question")), 5)
    kinds = [line.get("kind") for line in lines(manager, "s")]
    assert "team" not in kinds and "approval" not in kinds and "wave" not in kinds
    assert [line["text"] for line in lines(manager, "s", "check")] == [meet.CHECKING]
    assert all("team" not in line["text"].lower() for line in lines(manager, "s"))


async def test_f52_the_voice_says_no_team_while_exploring(finance: Any) -> None:
    session, wire, *_ = make(finance, ["What's the situation in Dubai?"], mode="duplex", intros=True)
    await session.start()
    try:
        await stream(session, wav_bytes("dubai"))
        await wait_for(lambda: any(m["text"].startswith("Is there something") for m in wire.of("say")), 15)
        words = [m["text"] for m in wire.of("say")]
        assert not any("bring in the team" in w or w.startswith("Team:") or "approval" in w for w in words)
        assert not wire.of("meet")
    finally:
        await session.close()


async def test_f52_explore_never_waits_for_approval(finance: Any) -> None:
    """MEETING_SPEC §9 replaces "explore runs locally": the lookup follows the privacy setting (here only the local
    model exists) and never waits for an approval."""
    manager = lane(finance)
    manager.orchestrator.approval_policy = "always"  # the founder's PC: cloud_only with a verified key, or always
    explore = await manager.turn("s", "What's the situation in Dubai?")
    run = manager.orchestrator.runs[explore.run_id or ""]
    assert run.lookup and not any(i.local_only for i in run.plan_override.team)  # type: ignore[union-attr]
    result = await finished(manager, explore.run_id)
    assert result.status == "done"


@pytest.mark.parametrize("before_it_ends", [False, True])
async def test_f53_just_the_financial_analyst_typed(finance: Any, before_it_ends: bool) -> None:
    """The founder's flow on the PC (approval policy on): explore, decide, "Just the Financial Analyst"."""
    manager = lane(finance)
    manager.orchestrator.approval_policy = "always"
    explore = await manager.turn("s", "What's the situation in Dubai?")
    if not before_it_ends:
        await finished(manager, explore.run_id)
    decide = await manager.turn("s", "I'm thinking of a small office")
    assert decide.started_run and decide.queue_id is None  # never queued behind the lookup
    await proposed(manager, "s")
    agreed = await manager.turn("s", "Just the Financial Analyst")
    assert agreed.reply == "Just the Financial Analyst, then. Let's go to the boardroom."
    assert agreed.go_to == "boardroom"
    result = await finished(manager, decide.run_id)
    run = manager.orchestrator.runs[decide.run_id or ""]
    assert result.status == "done" and [i.type for i in run.plan.team] == ["financial_analyst"]  # type: ignore[union-attr]
    if before_it_ends:
        recaps = [e.data for e in manager.bus.history(explore.run_id) if e.type == "recap"]
        assert not recaps  # the lookup the decision took over from ends without "That run was cancelled."


async def test_f53_just_the_financial_analyst_spoken(finance: Any) -> None:
    script = ["What's the situation in Dubai?", "I'm thinking of a small office", "Just the Financial Analyst."]
    session, wire, _, _, manager = make(finance, script, mode="duplex", intros=True, approval_policy="always")
    manager.agree_team = True  # as in the app (CONVERSATION_AGREE_TEAM defaults to true)
    manager.offer_deeper = False  # the proposal step itself
    await session.start()
    try:
        await stream(session, wav_bytes("dubai"))
        await wait_for(lambda: any(m["text"].startswith("Is there something") for m in wire.of("say")), 15)
        await stream(session, wav_bytes("dubai"))
        await wait_for(lambda: any(m["text"].endswith("Anyone else, or fewer?") for m in wire.of("say")), 15)
        await stream(session, wav_bytes("dubai"))
        agreed = "Just the Financial Analyst, then. Let's go to the boardroom."
        await wait_for(lambda: agreed in [m["text"] for m in wire.of("say")], 15)
        outcome = wire.of("turn")[-1]["outcome"]
        assert outcome["go_to"] == "boardroom"
        result = await finished(manager, outcome["run_id"])
        run = manager.orchestrator.runs[outcome["run_id"]]
        assert result.status == "done" and [i.type for i in run.plan.team] == ["financial_analyst"]  # type: ignore[union-attr]
    finally:
        await session.close()


async def test_f53_a_queued_decision_is_agreed_when_it_comes_up(finance: Any) -> None:
    from tests.test_specialists import slow_provider

    provider = slow_provider()
    manager = lane(finance, provider=provider)
    busy = await manager.turn("s", "What do the notes say about our pricing history?")
    assert busy.started_run
    queued = await manager.turn("s", "Should we raise our prices?")
    assert queued.queue_id is not None
    provider.release.set()
    await finished(manager, busy.run_id)
    await wait_for(lambda: any(q.status == "offered" for q in manager.session("s").queue), 10)
    yes = await manager.turn("s", "Yes")
    assert yes.started_run and yes.reply == ""
    line = (await proposed(manager, "s"))["text"]
    assert line.endswith("Anyone else, or fewer?")
    agreed = await manager.turn("s", "Just the Financial Analyst")
    assert agreed.reply == "Just the Financial Analyst, then. Let's go to the boardroom."


async def test_a_decision_while_talking_to_one_keeps_that_agent_in_the_team(finance: Any) -> None:
    """Founder answer 1 (3 Dec): the decision goes to the Advisor; the Financial Analyst stays and is proposed."""
    manager = lane(finance)
    await manager.turn("s", "I just want to speak to the Financial Analyst")
    decide = await manager.turn("s", "Should we open an office in Dubai?")
    assert decide.talking_to == "advisor"
    line = (await proposed(manager, "s"))["text"]
    assert line.startswith("Let's make this a proper discussion. The Financial Analyst stays; shall I add ")
    assert "Market Scout" in line and line.endswith("?")
    run = manager.orchestrator.runs[decide.run_id or ""]
    team = [i.type for i in run.plan.team]  # type: ignore[union-attr]
    assert team[0] == "financial_analyst" and "market_scout" in team
    no = await manager.turn("s", "No.")
    assert no.reply == "Just the Financial Analyst, then. Let's go to the boardroom."
    await finished(manager, decide.run_id)
    assert [i.type for i in run.plan.team] == ["financial_analyst"]  # type: ignore[union-attr]


def test_the_staying_proposal_line() -> None:
    line = meet.staying_proposal("financial_analyst", ["financial_analyst", "market_scout"])
    assert line == "Let's make this a proper discussion. The Financial Analyst stays; shall I add Market Scout?"
    assert meet.staying_proposal("librarian", ["librarian"]).endswith("The Librarian stays. Anyone else, or fewer?")


async def test_a_place_proposes_market_scout_and_the_founder_can_remove_it(finance: Any) -> None:
    """Founder answer 2 (3 Dec)."""
    manager = lane(finance)
    await manager.turn("s", "What's the situation in Dubai?")
    await wait_for(lambda: bool(lines(manager, "s", "explore_question")), 10)
    decide = await manager.turn("s", "I'm thinking of a small office")
    line = (await proposed(manager, "s"))["text"]
    assert "Market Scout" in line
    dropped = await manager.turn("s", "Drop Market Scout")
    assert "Market Scout" not in dropped.reply
    await finished(manager, decide.run_id)
    run = manager.orchestrator.runs[decide.run_id or ""]
    assert "market_scout" not in [i.type for i in run.plan.team]  # type: ignore[union-attr]


# --- item 4: natural speech ---------------------------------------------------------------------------------------
async def test_natural_speech(finance: Any) -> None:
    manager = lane(finance)
    assert (await manager.turn("s", "stop")).reply == NOTHING_TO_STOP
    assert NOTHING_TO_STOP == "The team has already finished, so there's nothing to stop."
    unclear = await manager.turn("s", "The Dubai thing worries me", spoken=True)
    assert unclear.reply == SAY_AGAIN == "Sorry, I missed that. Could you say it again?"
    assert STOP_QUESTION == "Just to check: shall I stop the team?"
    assert MISSED == SAY_AGAIN


def test_no_zero_up_front() -> None:
    from app.agents.decision_frame import cost_phrase

    money = "${:,.0f}".format
    assert cost_phrase(0, 3000, money) == "$3,000 a month"
    assert cost_phrase(5000, 0, money) == "$5,000 up front"
    assert cost_phrase(5000, 3000, money) == "$5,000 up front and $3,000 a month"


# --- the voice: one voice at a time, the name, the talk ------------------------------------------------------------
async def test_meet_the_team_while_an_intro_plays_never_starts_a_second_copy(finance: Any) -> None:
    session, wire, *_ = with_meeting(finance, meeting(Profile(first_name="Sreedhar")))
    await session.start()
    try:
        await session.control({"type": "meet_team"})
        await session.control({"type": "meet_team"})
        await wait_for(lambda: len(wire.of("meet")) >= 1, 10)
        await asyncio.sleep(0.3)
        assert len(wire.of("meet")) == 1
        assert said(wire).count("Let me bring in the team.") == 1
    finally:
        await session.close()


async def test_join_in_while_she_waits_for_the_name_is_never_join_in(finance: Any) -> None:
    m = meeting()
    session, wire, *_ = with_meeting(finance, m)
    await session.start()
    try:
        await session.control({"type": "greet", "hour": 10})
        await wait_for(lambda: "What should I call you?" in said(wire), 10)
        await session.control({"type": "join_in"})
        await session.control({"type": "text", "text": "Call me Sreedhar."})
        await wait_for(lambda: m.profiles.load().first_name == "Sreedhar", 10)
        await wait_for(lambda: any(t.startswith("Did I say it right") for t in said(wire)), 10)
        assert not any(t.startswith("Yes,") and "go ahead" in t for t in said(wire))
    finally:
        await session.close()


async def test_a_tapped_face_brings_only_that_agent_in_its_own_voice(finance: Any) -> None:
    session, wire, *_ = with_meeting(finance, meeting(Profile(first_name="Sreedhar")))
    await session.start()
    try:
        await asyncio.sleep(0.05)  # the session is listening to the lane
        await session.control({"type": "talk_to", "agent": "devils_advocate"})
        await wait_for(
            lambda: "Devil's Advocate here. I'll argue the other side of whatever you bring me." in said(wire), 10
        )
        line = next(m for m in wire.of("say") if m["text"].startswith("Devil's Advocate here."))
        assert line.get("speaker") == "devils_advocate"
        words = said(wire)
        opening = "Devil's Advocate here. I'll argue the other side of whatever you bring me."
        assert words.index("Sure, here's Devil's Advocate.") < words.index(opening)  # the hand-over comes first
    finally:
        await session.close()


# --- item 7: reset_demo keeps the name and the AI model ------------------------------------------------------------
def test_reset_demo_keeps_profile_and_ai_model(tmp_path: Path) -> None:
    spec = importlib.util.spec_from_file_location("reset_demo", ROOT / "scripts" / "reset_demo.py")
    assert spec is not None and spec.loader is not None
    reset_demo = importlib.util.module_from_spec(spec)
    sys.modules["reset_demo"] = reset_demo
    spec.loader.exec_module(reset_demo)
    settings = make_settings(tmp_path)
    data = settings.workspace_data_dir("default")
    data.mkdir(parents=True)
    for name in ("ui_settings.json", "profile.json", "ai_model.json", "founder.duckdb"):
        (data / name).write_text("{}", encoding="utf-8")
    reset_demo.reset(settings, "default")
    assert sorted(p.name for p in data.iterdir()) == ["ai_model.json", "profile.json", "ui_settings.json"]


# --- item 1: Home first; opening Workspace directly ----------------------------------------------------------------
def test_the_boardroom_welcome_when_workspace_is_opened_directly() -> None:
    from app.voice.meeting import opening

    profile = Profile(first_name="Sreedhar", say_as="Shreedhar")
    line = opening(profile, 15, "boardroom")
    assert line.text == "Welcome to the boardroom, Sreedhar. What shall we look at?"
    assert line.said == "Welcome to the boardroom, Shreedhar. What shall we look at?"
    assert opening(profile, 15).text.startswith("Good afternoon, Sreedhar.")  # Home: where she meets the member
