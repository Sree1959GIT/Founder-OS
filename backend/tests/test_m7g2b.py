"""M7g-2b, "the meeting" (founder brief `docs/design/M7G2_BRIEF.md` §M7g-2b). Fakes only: no model, GPU or network.

Agents report their own findings in their own voice (item 1); the Advisor moderates (2); one challenge round (3);
closing the meeting (4, F50); resume the intros and the summary (5, F47, F49). Team approval is ON in the flows
that agree a team (`always`, as with `cloud_only` and a verified key on the founder's PC), and off ("never") too.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from app.agents.events import EventBus
from app.agents.graph import AgentOrchestrator
from app.agents.tools import ToolContext
from app.agents.verifier import fact_for
from app.conversation.floor import FloorState
from app.conversation.manager import ConversationManager, TurnOutcome
from app.decision.base import DecisionService, FakeDecisionProvider
from app.engine.calibration import CalibrationStore
from app.engine.duckdb_engine import FinanceDB
from app.engine.metrics import MetricsEngine
from app.engine.scenario import ScenarioEngine
from app.llm.fake import FakeProvider
from app.llm.router import LLMRouter
from app.profile import Profile
from app.voice import boardroom
from app.voice.cast import HOST
from app.voice.meeting import INTRO_REST, MEET_TEAM, RESUME
from app.voice.session import _Say
from tests.test_m7g1 import meeting, said, with_meeting
from tests.test_m7g2a import lines, proposed
from tests.test_ui_apis import client  # noqa: F401  (the app client fixture)
from tests.test_voice_round2 import finished, wait_for


@pytest.fixture
def finance(loaded_db: FinanceDB, tmp_path: Any) -> Any:
    return SimpleNamespace(
        db=loaded_db,
        metrics=MetricsEngine(loaded_db),
        scenario=ScenarioEngine(loaded_db),
        calibration=CalibrationStore(tmp_path / "cal"),
    )


FINDINGS = {
    "Financial Analyst": "A small office fits our cash if local rents stay flat. Hiring locally is the biggest cost.",
    "Market Scout": "Dubai has three local rivals in our space. Demand for our product there is still unproven.",
    "Librarian": "Our notes show we parked Dubai last spring. The reason then was the visa process.",
    "People & Ops": "We would need one local hire to start. A senior hire there takes about a quarter to find.",
    "Regulatory & Tax": "A free-zone licence keeps the tax simple. It limits who we can sell to locally.",
    "Devil's Advocate": "The office costs more than planned because rents keep rising. Nobody owns the launch.",
}


def responder(messages: list[Any], tools: Any, schema: Any) -> str:
    """Each agent says its own findings (by its prompt), so the meeting has something to report."""
    system = str(messages[0].content) if messages else ""
    for name, text in FINDINGS.items():
        if f"You are the {name}" in system:
            return text
    return "My view: start small and check demand first."


def lane(finance: Any, *, policy: str = "always") -> ConversationManager:
    orch = AgentOrchestrator(
        LLMRouter(FakeProvider(default=responder)),
        DecisionService(FakeDecisionProvider()),
        EventBus(),
        lambda aid: ToolContext(finance, None, aid),
        approval_policy=policy,
        approval_timeout_s=5,
    )
    return ConversationManager(orch, agree_team=True, offer_deeper=False)  # the proposal step itself


DUBAI = "Should we open an office in Dubai?"


async def decided(manager: ConversationManager, session_id: str = "s", text: str = DUBAI) -> tuple[Any, Any]:
    decide = await manager.turn(session_id, text)
    await proposed(manager, session_id)
    agreed = await manager.turn(session_id, "Go ahead")
    assert agreed.go_to == "boardroom"
    result = await finished(manager, decide.run_id)
    assert result.status == "done"
    return decide.run_id, result


# --- item 1, 3: the meeting script, from code ---------------------------------------------------------------------
def agent(type_: str, name: str, text: str, facts: list[Any] | None = None) -> Any:
    return SimpleNamespace(type=type_, name=name, text=text, status="done", facts=facts or [], inherited=[])


def frame(subject: str = "Dubai office") -> Any:
    option = SimpleNamespace(
        name="Small office",
        one_off=5000.0,
        monthly=3000.0,
        modelled=True,
        is_full=False,
        runway_change_months=-0.5,
        trade_off="slower hiring",
    )
    return SimpleNamespace(
        subject=subject,
        options=[option],
        default_option="Small office",
        goals=[],
        currency="USD",
        cost_model=None,
        cost_sentence=lambda: "",
    )


def result(*agents: Any, **extra: Any) -> Any:
    base = dict(
        status="done",
        answer="Start small.",
        decision_frame=frame(),
        metrics=[],
        cash_risk=None,
        verification=SimpleNamespace(state="verified"),
        assumptions_to_confirm=0,
        agents=list(agents),
        intent="decision",
    )
    base.update(extra)
    return SimpleNamespace(**base)


def test_agents_report_their_own_findings_and_the_advisor_chairs() -> None:
    """MEETING_SPEC §4: open, findings round (seat order from the role cards), challenge, options, recommendation,
    decide. Each agent's lines are its own; the Advisor's are code's."""
    fa = agent("financial_analyst", "Financial Analyst", FINDINGS["Financial Analyst"])
    ms = agent("market_scout", "Market Scout", FINDINGS["Market Scout"])
    lib = agent("librarian", "Librarian", FINDINGS["Librarian"])
    da = agent("devils_advocate", "Devil's Advocate", FINDINGS["Devil's Advocate"])
    memo = agent("memo_writer", "Memo Writer", "Memo written.")
    table = boardroom.meeting_lines(result(fa, ms, lib, da, memo), owner="Sreedhar", objective=DUBAI)
    who = [(x.speaker, x.kind) for x in table]
    assert who[0] == (HOST, "open")
    assert table[0].text.endswith("Sreedhar has this question. Let's hear from each of you.")
    assert "Our objective: Should we open an office in Dubai?" in table[0].text
    reports = [x.speaker for x in table if x.kind == "report"]
    assert reports == ["librarian", "financial_analyst", "market_scout"]  # Librarian, FA, Market Scout, others
    assert table[1].text == "Librarian, what do we know?"
    assert boardroom.unframed(table[2].text) == FINDINGS["Librarian"]  # its own words, in its own voice: 1-2 sentences
    kinds = [k for _, k in who]
    assert kinds.index("challenge") < kinds.index("options") < kinds.index("recommendation") < kinds.index("decide")
    challenge = who[kinds.index("challenge") - 1 : kinds.index("challenge") + 4]
    assert challenge == [
        (HOST, "call"),
        ("devils_advocate", "challenge"),
        (HOST, "call"),
        ("financial_analyst", "reply"),  # the owning agent (costs) replies once
        (HOST, "note"),  # the Advisor notes it
    ]
    options = next(x for x in table if x.kind == "options")
    assert options.speaker == HOST and "Small office" in options.text and "Wait, or do nothing" in options.text
    assert "runway down 0.5 months" in options.text  # cost and runway effect, engine figures
    recommendation = next(x for x in table if x.kind == "recommendation")
    assert recommendation.text.startswith("My recommendation is Small office, with ")
    assert table[-1].text == boardroom.DECIDE_ASK
    assert "pre_mortem" not in kinds  # Quick: no pre-mortem
    assert "Memo written." not in " ".join(x.text for x in table)  # the Memo Writer does not report
    assert not any(x.speaker == HOST and x.kind == "report" for x in table)  # never another agent's findings


def test_thorough_adds_the_pre_mortem_from_the_agents_own_words() -> None:
    fa = agent("financial_analyst", "Financial Analyst", FINDINGS["Financial Analyst"])
    ms = agent("market_scout", "Market Scout", FINDINGS["Market Scout"])
    da = agent("devils_advocate", "Devil's Advocate", FINDINGS["Devil's Advocate"])
    table = boardroom.meeting_lines(result(fa, ms, da), depth="thorough")
    kinds = [x.kind for x in table]
    assert "phase" in kinds and kinds.index("options") < kinds.index("phase") < kinds.index("recommendation")
    lines = [x for x in table if x.kind == "pre_mortem"]
    assert 1 <= len(lines) <= 2 and all(x.speaker != HOST for x in lines)


def test_the_charter() -> None:
    plan = SimpleNamespace(reversibility="one_way")
    c = boardroom.charter(DUBAI, plan, frame(), "thorough")
    assert c.decision_type == "one-way door" and c.depth == "thorough" and "15 minutes" in c.time_box
    assert c.as_dict()["objective"] == DUBAI
    assert boardroom.charter("Should we raise prices?", None, None).decision_type == "two-way door"


def test_a_finding_says_only_figures_the_engine_gave() -> None:
    backed = agent(
        "financial_analyst",
        "Financial Analyst",
        "Our net burn is $32,150 a month. Rent would be $9,999 a month. Cash covers it.",
        facts=[fact_for("net_burn", 32150.0, "Net burn", "USD")],
    )
    said_ = boardroom.statements(backed)
    assert "Our net burn is $32,150 a month." in said_
    assert "Rent would be $9,999 a month." not in said_  # a figure no tool gave it: never said
    other = agent("market_scout", "Market Scout", FINDINGS["Market Scout"])
    table = boardroom.meeting_lines(result(backed, other), challenge=False)
    report = next(x for x in table if x.speaker == "financial_analyst")
    assert report.text.startswith("Our net burn is $32,150 a month.")  # exact on screen
    assert "32 thousand dollars" in report.spoken and "$" not in report.spoken  # rounded aloud


def test_no_meeting_for_one_agent_or_no_decision() -> None:
    fa = agent("financial_analyst", "Financial Analyst", FINDINGS["Financial Analyst"])
    assert boardroom.meeting_lines(result(fa)) == []
    assert boardroom.solo_speaker(result(fa)) == "financial_analyst"  # R5: it gives the answer itself
    ms = agent("market_scout", "Market Scout", FINDINGS["Market Scout"])
    assert boardroom.meeting_lines(result(fa, ms, decision_frame=None)) == []
    assert boardroom.solo_speaker(result(fa, ms)) is None
    assert boardroom.meeting_lines(result(fa, ms), challenge=True)  # no Devil's Advocate: no challenge, still a meeting
    assert not any(x.kind == "challenge" for x in boardroom.meeting_lines(result(fa, ms)))


@pytest.mark.parametrize(
    ("text", "owner"),
    [
        ("What would the office cost us?", "financial_analyst"),
        ("What is our runway?", "financial_analyst"),
        ("Who are the competitors there?", "market_scout"),
        ("How long would a hire take?", "people_ops"),
        ("Which licence do we need?", "regulatory_tax"),
        ("What's the weather like?", None),
    ],
)
def test_whose_question_it_is(text: str, owner: str | None) -> None:
    team = ["financial_analyst", "market_scout", "people_ops", "regulatory_tax", "devils_advocate"]
    assert boardroom.owner_of(text, team) == owner


def test_moderation_lines() -> None:
    assert boardroom.hand_over("financial_analyst") == "That's one for the Financial Analyst."
    assert boardroom.focus_line("A Dubai office", "financial_analyst") == (
        "Let's stay focused on the Dubai office. Anything else you'd like to ask the Financial Analyst before we "
        "move on?"
    )


# --- item 4: closing the meeting (F50) ------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("text", "closes"),
    [
        ("Let's end the discussion", True),
        ("Let's conclude this", True),
        ("Wrap up", True),
        ("Okay, let's wrap it up.", True),
        ("Close the meeting", True),
        ("Close meeting", True),
        ("Let's end the meeting here.", True),
        ("close", False),
        ("Close the office in Dubai", False),
        ("What is our runway?", False),
        ("Finish the summary", False),
    ],
)
def test_close_phrases(text: str, closes: bool) -> None:
    assert boardroom.wants_to_close(text) is closes


def test_the_closing_summary_is_two_or_three_sentences_from_code() -> None:
    fa = agent("financial_analyst", "Financial Analyst", FINDINGS["Financial Analyst"])
    summary = boardroom.closing_summary(result(fa, assumptions_to_confirm=2))
    assert 2 <= len(summary[:-1]) <= 3  # §7: 2-3 sentences, then the next actions
    assert any(s.startswith("The leading option is Small office: ") for s in summary)  # B3-fix item 8: its figures
    assert summary[-2] == boardroom.STILL_OPEN_ASSUMED
    assert summary[-1].startswith("Next: ") and summary[-1].endswith("I'll put a review in 30 days.")


@pytest.mark.parametrize("policy", ["always", "never"])
async def test_closing_keeps_the_decision_open(finance: Any, policy: str) -> None:
    manager = lane(finance, policy=policy)
    run_id, _ = await decided(manager)
    close = await manager.turn("s", "Let's end the discussion")
    assert "The leading option is" in close.reply
    assert close.reply.endswith(boardroom.CLOSE_ASK)
    assert close.spoken == close.reply  # code's figures: said aloud on the answer lane
    keep = await manager.turn("s", "Keep it open for later")
    assert keep.reply == f"{boardroom.KEPT_OPEN} {boardroom.THANKS}"
    assert keep.meeting == "closed"
    session = manager.session("s")
    assert session.decision_run_id == run_id  # nothing found is lost
    assert session.floor.state is FloorState.CLOSED and session.floor.meeting is None


async def test_closing_with_the_memo(finance: Any) -> None:
    manager = lane(finance)
    await decided(manager)
    await manager.turn("s", "Wrap up")
    memo = await manager.turn("s", "Write the memo")
    assert memo.started_run and memo.meeting == "closed"
    assert memo.reply.startswith("Writing the memo") and memo.reply.endswith(boardroom.THANKS)
    await finished(manager, memo.run_id)


@pytest.mark.parametrize("answer", ["No memo, thanks", "Don't write it", "Do not record it yet"])
async def test_closing_a_no_to_the_memo_keeps_it_open(finance: Any, answer: str) -> None:
    manager = lane(finance)
    await decided(manager)
    await manager.turn("s", "Wrap up")
    keep = await manager.turn("s", answer)
    assert not keep.started_run and keep.meeting == "closed"
    assert keep.reply == f"{boardroom.KEPT_OPEN} {boardroom.THANKS}"


async def test_closing_while_the_team_works(finance: Any) -> None:
    """§5: research may finish quietly in the background; nothing of it is said, and the closing question comes."""
    from tests.test_specialists import slow_provider

    provider = slow_provider()
    orch = AgentOrchestrator(
        LLMRouter(provider),
        DecisionService(FakeDecisionProvider()),
        EventBus(),
        lambda aid: ToolContext(finance, None, aid),
        approval_policy="never",
        approval_timeout_s=5,
    )
    manager = ConversationManager(orch, agree_team=False)
    run = await manager.turn("s", "Should we open an office in Dubai?")
    await wait_for(lambda: any(e.type == "agent.spawned" for e in manager.bus.history(run.run_id)), 10)
    close = await manager.turn("s", "Let's end the discussion")
    assert close.reply == f"{boardroom.STILL_RESEARCHING} {boardroom.CLOSE_ASK}"
    assert manager.state("s")["running"]  # the research carries on, quietly
    again = await manager.turn("s", "Wrap up")
    assert again.reply == ""  # pressed again: ignored
    keep = await manager.turn("s", "Keep it open")
    assert keep.meeting == "closed"
    provider.release.set()
    task = manager.orchestrator.runs[run.run_id or ""].task
    await wait_for(lambda: task is not None and task.done(), 10)
    await asyncio.sleep(0.1)
    recaps = [e.data for e in manager.bus.history(run.run_id) if e.type == "recap"]
    assert not recaps  # finished quietly: nothing said after the close


async def test_nothing_to_close(finance: Any) -> None:
    manager = lane(finance)
    outcome = await manager.turn("s", "Let's end the discussion")
    assert outcome.reply == boardroom.NOTHING_TO_CLOSE


# --- item 2: the Advisor moderates ----------------------------------------------------------------------------------
async def test_a_question_goes_to_her_first_and_she_hands_over(finance: Any) -> None:
    manager = lane(finance)
    await decided(manager)
    cost = await manager.turn("s", "What would the office cost us?")
    assert cost.reply == "That's one for the Financial Analyst."
    assert cost.talking_to == "financial_analyst" and cost.started_run
    run = manager.orchestrator.runs[cost.run_id or ""]
    assert run.solo == "financial_analyst"  # it answers in its own words and voice
    await finished(manager, cost.run_id)
    again = await manager.turn("s", "And what about the cost of hiring there?")
    assert again.reply == "" and again.started_run  # the same owner: no second hand-over line
    await finished(manager, again.run_id)


async def test_after_four_one_to_one_turns_she_steers_back(finance: Any) -> None:
    manager = lane(finance)
    await decided(manager)
    await manager.turn("s", "I just want to speak to the Financial Analyst")
    for i in range(4):
        asked = await manager.turn("s", f"Tell me about the hiring costs, part {i + 1}.")
        await finished(manager, asked.run_id)
    await wait_for(lambda: bool(lines(manager, "s", "focus")), 10)
    await asyncio.sleep(0.1)
    focus = lines(manager, "s", "focus")
    assert len(focus) == 1
    assert focus[0]["text"].startswith("Let's stay focused on")
    assert focus[0]["text"].endswith("Anything else you'd like to ask the Financial Analyst before we move on?")


async def test_an_off_topic_turn_brings_her_back(finance: Any) -> None:
    manager = lane(finance)
    await decided(manager)
    other = await manager.turn("s", "What's the situation in Singapore?")
    await finished(manager, other.run_id)
    await wait_for(lambda: bool(lines(manager, "s", "focus")), 10)
    line = lines(manager, "s", "focus")[0]["text"]
    assert line.endswith("Anything else you'd like to ask the team before we move on?")
    assert not lines(manager, "s", "explore_question")  # no question back about Singapore: the meeting comes first


# --- the voice: the meeting said in each agent's voice --------------------------------------------------------------
def voiced(finance: Any, **options: Any) -> tuple[Any, ...]:
    options.setdefault("approval_policy", "always")  # approval ON, as on the founder's PC
    options.setdefault("provider", FakeProvider(default=responder))
    session, wire, stt, tts, manager = with_meeting(
        finance,
        meeting(Profile(first_name="Sreedhar")),
        meeting=True,
        **options,
    )
    manager.agree_team = True
    manager.offer_deeper = False  # these suites test the proposal step; the goldens run the whole journey
    return session, wire, stt, tts, manager


def says(wire: Any) -> list[tuple[str, str]]:
    return [(m.get("speaker") or HOST, m["text"]) for m in wire.of("say")]


async def test_the_meeting_is_said_in_each_agents_own_voice(finance: Any) -> None:
    session, wire, *_ = voiced(finance)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await session.control({"type": "text", "text": "Should we open an office in Dubai?"})
        await wait_for(lambda: any(t.endswith("Anyone else, or fewer?") for t in said(wire)), 15)
        await session.control({"type": "text", "text": "Go ahead"})
        await wait_for(lambda: boardroom.DECIDE_ASK in said(wire), 20)
        spoken = says(wire)
        start = next(i for i, (_, t) in enumerate(spoken) if t.startswith("Our objective:"))
        table = spoken[start:]
        reporters = {
            who
            for who, t in table
            if boardroom.unframed(t) in FINDINGS.values()
            or t in {" ".join(v.split(". ")[:2]) for v in FINDINGS.values()}
        }
        assert len({w for w in reporters if w != HOST}) >= 2  # at least two agents spoke their own findings
        assert all(
            who != HOST for who, t in table if boardroom.unframed(t) in FINDINGS.values()
        )  # never the Advisor reading them
        assert any(who == "devils_advocate" for who, _ in table)  # the challenge round
        assert next(who for who, t in table if t.startswith("My recommendation is")) == HOST
        assert wire.of("meeting")
    finally:
        await session.close()


async def test_r5_after_no_the_financial_analyst_answers_not_the_advisor(finance: Any) -> None:
    session, wire, _, _, manager = voiced(finance)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await session.control({"type": "text", "text": "I just want to speak to the Financial Analyst"})
        await wait_for(lambda: any(t.startswith("Financial Analyst here.") for t in said(wire)), 10)
        await session.control({"type": "text", "text": "Should we open an office in Dubai?"})
        await wait_for(lambda: any("shall I add" in t for t in said(wire)), 15)
        await session.control({"type": "text", "text": "No."})
        await wait_for(lambda: "Just the Financial Analyst, then. Let's go to the boardroom." in said(wire), 15)
        outcome = wire.of("turn")[-1]["outcome"]
        await finished(manager, outcome["run_id"])
        await wait_for(lambda: any(t.startswith("My proposal is") for t in said(wire)), 15)
        proposal = next(m for m in wire.of("say") if m["text"].startswith("My proposal is"))
        assert proposal.get("speaker") == "financial_analyst"
    finally:
        await session.close()


# --- item 5: resume (F47, F49) --------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("text", "rest", "whole"),
    [
        ("Introduce the rest of the team", True, False),
        ("Continue the intros", True, False),
        ("Introduce the whole team again", False, True),
        ("Introduce the team", False, True),
    ],
)
def test_intro_phrases(text: str, rest: bool, whole: bool) -> None:
    assert bool(INTRO_REST.match(text)) is rest
    assert bool(MEET_TEAM.match(text)) is whole


async def test_f47_continue_the_intros_after_skip(finance: Any) -> None:
    session, wire, *_ = with_meeting(finance, meeting(Profile(first_name="Sreedhar")))
    await session.start()
    try:
        await session.control({"type": "meet_team"})
        await wait_for(lambda: "Let me bring in the team." in said(wire), 10)
        await session.control({"type": "skip_intro"})
        skipped = wire.of("intro_skipped")[-1]
        assert skipped["left"]  # who was not reached yet
        before = len(said(wire))
        await session.control({"type": "continue_intros"})
        await wait_for(lambda: "Let me introduce the rest of the team." in said(wire), 10)
        await wait_for(lambda: len(wire.of("meet")) >= 1, 10)
        assert wire.of("meet")[-1]["team"] == skipped["left"]  # only the rest, not the whole team again
        assert "Let me bring in the team." not in said(wire)[before:]
    finally:
        await session.close()


async def test_f49_after_a_new_subject_she_asks_finish_or_move_on(finance: Any) -> None:
    session, wire, *_ = voiced(finance, approval_policy="never")
    await session.start()
    try:
        await asyncio.sleep(0.05)
        cut = _Say("answer", "My proposal is a small office.", None, None, session.epoch, keep=True)
        session._joined = [cut]  # a Join in cut this line off
        await session._turn("Should we hire a sales lead in Pune?", session.clock(), None)
        await wait_for(lambda: boardroom.FINISH_OR_MOVE_ON in said(wire), 15)
        assert not any(t.startswith(RESUME) for t in said(wire))  # not resumed over the new subject
        await session._turn("Finish the summary", session.clock(), None)
        await wait_for(lambda: f"{RESUME}My proposal is a small office." in said(wire), 10)
    finally:
        await session.close()


async def test_f49_a_plain_question_resumes_as_i_was_saying(finance: Any) -> None:
    session, wire, *_ = voiced(finance, approval_policy="never")
    await session.start()
    try:
        await asyncio.sleep(0.05)
        session._joined = [_Say("answer", "The trade-off: slower hiring.", None, None, session.epoch, keep=True)]
        await session._turn("What is our runway?", session.clock(), None)
        await wait_for(lambda: f"{RESUME}The trade-off: slower hiring." in said(wire), 15)
        assert boardroom.FINISH_OR_MOVE_ON not in said(wire)
    finally:
        await session.close()


# --- item 6: F41, an entry can be taken off the Prioritisation Matrix -------------------------------------------------
def test_f41_remove_an_entry_from_the_matrix_the_last_one_too(client: Any) -> None:  # noqa: F811
    criteria = client.get("/api/priorities").json()["criteria"]
    options = [
        {"name": "Dubai office", "scores": {c["name"]: 3 for c in criteria}},
        {"name": "Onboarding fix", "scores": {c["name"]: 4 for c in criteria}},
    ]
    client.put("/api/priorities", json={"criteria": criteria, "options": options})
    view = client.delete("/api/priorities/options/Dubai office").json()
    assert [o["name"] for o in view["options"]] == ["Onboarding fix"]
    assert client.delete("/api/priorities/options/Dubai office").status_code == 404
    last = client.delete("/api/priorities/options/Onboarding fix").json()
    assert last["options"] == [] and last["scoring"] is None
    assert client.get("/api/priorities").json()["options"] == []


async def test_f49_closing_the_meeting_drops_the_cut_summary(finance: Any) -> None:
    session, wire, *_ = voiced(finance, approval_policy="never")
    await session.start()
    try:
        await asyncio.sleep(0.05)
        session._joined = [_Say("answer", "The trade-off: slower hiring.", None, None, session.epoch, keep=True)]

        async def closed(*_: Any, **__: Any) -> None:
            session._last_outcome = TurnOutcome(session_id="s", reply="", meeting="closed")

        session._take_turn = closed  # type: ignore[method-assign]
        await session._turn("Keep it open", session.clock(), None)
        await asyncio.sleep(0.2)
        assert session._joined is None and session._finish_or_move is None
        assert boardroom.FINISH_OR_MOVE_ON not in said(wire)
        assert not any(t.startswith(RESUME) for t in said(wire))
    finally:
        await session.close()
