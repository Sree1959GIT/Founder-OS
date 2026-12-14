"""B2b-fix: the money verdict and the founder's Windows test of 14 Dec 15:01-15:15 IST (cloud Groq, on 5479f5f). Fake
providers only, never a real key. Each test fails on 5479f5f unless it is marked as a guard. The browser checks are in
`frontend/e2e/b2b.spec.ts`.
"""

from __future__ import annotations

import re
from typing import Any

import pytest

from app.voice.cast import HOST
from tests.test_b1e import say
from tests.test_fix_round11 import at_the_table
from tests.test_m7g2b import finance as finance_fixture

finance = finance_fixture
FA = "financial_analyst"
GOAL = "Extend runway past 12 months without new financing"


# --- item 1: the money verdict is the asked option's own ------------------------------------------------------------
def _founders_figures(manager: Any, session: Any) -> Any:
    """The founder's record (14 Dec): the Monte Carlo of the business as it is says 81 % of 1,000 runs run out of cash
    within 12 months, and the goal check (the full office's) moves away from the 12-month runway goal."""
    from app.agents.cash_risk import CashRisk
    from app.agents.decision_frame import GoalCheck
    from app.engine.lineage import Lineage

    state = manager.session(session.session_id)
    decision = manager.orchestrator.runs.get(state.floor.meeting or "") or manager._open_decision(state)
    result = decision.result
    lineage = Lineage(metric="cash_risk", sql=[], source_files=[], source_rows=[], formula="Monte Carlo")
    result.cash_risk = CashRisk(probability=0.81, runs=1000, as_of="2026-10-31", sentence="", lineage=lineage)
    result.decision_frame.goals = [
        GoalCheck(goal=GOAL, status="moves_away", sentence=f'This moves you away from your goal "{GOAL}".'),
        GoalCheck(goal="Keep churn under 3 %", status="moves_away", sentence="The office's churn risk."),
    ]
    return state, result


@pytest.mark.asyncio
async def test_item1_each_option_gets_its_own_verdict_from_its_own_effect(finance: Any) -> None:
    """15:09:48 / 15:10:53: every option got "No" because the baseline Monte Carlo (81 %) and the full office's goal
    check were applied to it. Now the pilot and the partner are not "No"; the full office is "No" or "Only if"; each
    names its option; every figure is the engine's; the Monte Carlo is context, worded as the business as it is."""
    session, _wire, manager, _ = await at_the_table(finance)
    try:
        state, result = _founders_figures(manager, session)
        options = {o.name: o for o in result.decision_frame.options}
        base = result.decision_frame.cost_model.case("base")
        cases = {
            "George, can we afford the travel-led pilot?": ("Travel-led pilot", ("Yes",)),
            "George, do we have enough money for the partner or distributor?": ("Partner or distributor", ("Yes",)),
            "George, do we have enough money for the full office?": ("Full office", ("No", "Only if")),
        }
        for question, (name, verdicts) in cases.items():
            said = manager._money_verdict(state, question)
            assert len(said) == 1, said
            line = said[0]
            assert line.startswith(verdicts), (question, line)
            assert name.lower() in line.lower(), line  # it names the asked option
            change = options[name].runway_change_months
            after = base.base_runway_months + change
            assert f"{base.base_runway_months:.2f} to {after:.2f} months ({change:+.2f})" in line, line
            assert "Even without this, in 81 % of simulated futures cash runs out within 12 months." in line, line
            figures = {float(x.replace(",", "")) for x in re.findall(r"\d[\d,]*\.?\d*", line)}
            engine = {base.base_runway_months, after, abs(change), 81.0, 12.0, 6.0}
            engine |= {options[name].monthly, options[name].one_off}
            assert figures <= {round(x, 2) for x in engine}, (figures - engine, line)
        full = manager._money_verdict(state, "George, do we have enough money for the full office?")[0]
        assert "12-month runway goal" in full, full  # the goal check belongs to the full office
        pilot = manager._money_verdict(state, "George, can we afford the travel-led pilot?")[0]
        assert "goal" not in pilot.split(" Even without")[0], pilot  # never the full office's goal check
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_item1_whatever_sarah_said_finds_sarahs_option(finance: Any, monkeypatch: Any) -> None:
    """ "George, do you have enough money with us to whatever Sarah said?": Sarah's last point is the option asked about
    (the travel-led pilot), and the answer is its own verdict, not "No" from the baseline Monte Carlo."""
    import tests.test_meeting_golden as golden
    from app.conversation.gate import verdict_first
    from tests.test_meeting_golden import says
    from tests.test_voice_round2 import wait_for

    pilot = "I'd start with a travel-led pilot; it tests the demand for the least money."
    monkeypatch.setattr(golden, "FINDINGS", {**golden.FINDINGS, "Prioritiser": pilot})
    monkeypatch.setattr(golden, "ANSWERS", {**golden.ANSWERS, "Financial Analyst": [("enough money", "Cash is fine.")]})
    session, wire, manager, _ = await at_the_table(finance)
    try:
        _founders_figures(manager, session)
        await say(session, wire, "Can I get Sarah?")
        mark = len(says(wire))
        await say(session, wire, "Sarah, what should we do first?")
        await wait_for(lambda: any(s == "prioritiser" and "pilot" in t for s, t in says(wire)[mark:]), 20)
        mark = len(says(wire))
        await say(session, wire, "George, do you have enough money with us to whatever Sarah said?")
        await wait_for(lambda: any(s == FA for s, _t in says(wire)[mark:]), 20)
        george = [t for s, t in says(wire)[mark:] if s == FA]
        assert george and verdict_first(george[0]), george
        assert george[0].startswith("Yes") and "travel-led pilot" in george[0].lower(), george
    finally:
        await session.close()


# --- item 2: "thinking of" is an open decision, never a re-confirm -------------------------------------------------
REFIRM = "So you'd like to start an office in Dubai. Is that right?"


@pytest.mark.parametrize(
    "words",
    [
        "I'm thinking of starting Dubai office.",
        "I'm considering a Dubai office.",
        "I'm wondering about opening an office in Dubai.",
        "We're exploring a Dubai office.",
        "I'm not sure whether to open a Dubai office.",
    ],
)
@pytest.mark.asyncio
async def test_item2_an_open_decision_is_deliberated_without_a_re_confirm(finance: Any, words: str) -> None:
    """Home, 14 Dec: "I'm thinking of starting Dubai office." got the understanding model's "So you'd like to start an
    office in Dubai. Is that right?". Now (the model still saying that) she deliberates it: one question at a time,
    then she sums it up ("whether to open an office in Dubai") and offers the deeper look; never a re-confirm."""
    from app.conversation.manager import DEEPER
    from tests.test_meeting_golden import golden, texts
    from tests.test_meeting_golden_g33 import turn
    from tests.test_spec12_golden import with_router

    session, wire, manager, _voices = golden(finance, "always")
    manager.converse = True
    with_router(manager, {words: {"action": "confirm_intent", "decision": "start an office in Dubai", "reply": REFIRM}})
    await session.start()
    try:
        first = await turn(session, wire, words, lambda t: t.endswith("?"))
        assert first and all("Is that right?" not in t and "So you'd like" not in t for t in first), first
        await turn(session, wire, "Our clients there keep asking for local support", lambda t: t.endswith("?"))
        last = await turn(session, wire, "We'd want it running before March", lambda t: t == DEEPER, timeout=20)
        lines = texts(wire)
        summed = "Sounds like the real question is whether to open"
        assert any(t.startswith(summed) and "Dubai" in t for t in last), last
        assert not any(t.endswith(("Is that it?", "Is that right?")) for t in lines), lines
    finally:
        await session.close()


# --- item 3: a raised hand wins over "continue" ---------------------------------------------------------------------
DA = "devils_advocate"
VICTOR_POINT = "A partner could test the demand there first, for a fraction of the office's cost."


async def _victors_hand_up(finance: Any, monkeypatch: Any) -> tuple[Any, Any, Any, Any]:
    """15:09:48: Victor raised a hand on George's answer, and the pause to give it never came (the owner kept talking
    to George)."""
    import app.voice.session as voice
    from tests.test_meeting_golden import says
    from tests.test_voice_round2 import wait_for

    monkeypatch.setattr(voice, "HAND_PAUSE_S", 60.0)  # no quiet pause: only the owner's words can give the floor
    session, wire, manager, _ = await at_the_table(finance)
    state = manager.session(session.session_id)
    mark = len(says(wire))
    await say(session, wire, "George, what about the office costs?")
    await wait_for(lambda: any(s == FA for s, _t in says(wire)[mark:]), 20)
    assert state.floor.raise_point(DA, VICTOR_POINT, FA)
    return session, wire, manager, state


@pytest.mark.parametrize("words", ["Yes, let's continue.", "Keep hashing out things.", "Go on.", "Carry on, please."])
@pytest.mark.asyncio
async def test_item3_continue_while_a_hand_waits_gives_the_hand_the_floor(
    finance: Any, monkeypatch: Any, words: str
) -> None:
    """15:10:41: "Yes, let's continue." logged "Continue: financial_analyst goes on": George carried on and Victor was
    never given the floor. Now Meera gives the raised hand the floor ("Victor has a point. Victor?") and Victor says
    his point; George does not go on."""
    from tests.test_meeting_golden import says
    from tests.test_voice_round2 import wait_for

    session, wire, _manager, state = await _victors_hand_up(finance, monkeypatch)
    try:
        mark = len(says(wire))
        await say(session, wire, words)
        await wait_for(lambda: (DA, VICTOR_POINT) in says(wire)[mark:], 20)
        lines = says(wire)[mark:]
        give = lines.index((HOST, "Victor has a point. Victor?"))
        assert give < lines.index((DA, VICTOR_POINT)), lines
        assert not any(s == FA for s, _t in lines), lines  # the answering agent never goes on while the hand waits
        assert state.floor.hands == [] and state.floor.talking_to == DA
    finally:
        await session.close()


@pytest.mark.parametrize(
    "words",
    [
        "I think Devil's Advocate had a point. He had raised his hands.",
        "Victor raised his hand.",
        "Let Victor speak.",
    ],
)
@pytest.mark.asyncio
async def test_item3_the_owner_pointing_at_the_hand_gives_it_the_floor_even_after_it_came_down(
    finance: Any, monkeypatch: Any, words: str
) -> None:
    """ "I think Devil's Advocate had a point. He had raised his hands." got no response (the hand had come down
    unsaid). Now Victor is given the floor and says the point he had."""
    from tests.test_meeting_golden import says
    from tests.test_voice_round2 import wait_for

    session, wire, manager, _state = await _victors_hand_up(finance, monkeypatch)
    try:
        assert manager.lower_hands(session.session_id)  # the topic moved on: the hand came down unsaid
        mark = len(says(wire))
        await say(session, wire, words)
        await wait_for(lambda: (DA, VICTOR_POINT) in says(wire)[mark:], 20)
        lines = says(wire)[mark:]
        assert lines.index((HOST, "Victor has a point. Victor?")) < lines.index((DA, VICTOR_POINT)), lines
    finally:
        await session.close()


# --- item 4: a raised hand's point is a sentence, never a risk card's field -------------------------------------------
RISK_CARD = (
    "- Risk: contractor costs in Dubai run above the plan. Likelihood: medium. Impact: high. "
    "Mitigation: pre-negotiate contractor agreements with fixed rates.\n"
    "- Risk: the visa process delays the first hire by a quarter. Likelihood: high. Impact: medium. "
    "Mitigation: start the visa paperwork before signing the office lease."
)
LABEL = re.compile(r"\b(?:Risk|Likelihood|Impact|Mitigation)\s*:", re.I)


def test_item4_a_risk_card_is_said_as_sentences_never_labels() -> None:
    """15:12:11: Victor's point was "Mitigation: pre-negotiate contractor agreements…". A risk card goes through the
    same prose path as findings: the risk as a sentence, the mitigation as one, no labels."""
    from types import SimpleNamespace

    from app.voice import boardroom

    said = boardroom.statements(SimpleNamespace(text=RISK_CARD, type=DA, figures=[], lineage=[], tool_results=[]))
    assert said and not any(LABEL.search(s) for s in said), said
    assert "Contractor costs in Dubai run above the plan." in said, said
    assert "To reduce that risk, we could pre-negotiate contractor agreements with fixed rates." in said, said


@pytest.mark.asyncio
async def test_item4_victors_point_is_a_sentence_and_a_mitigation_only_when_it_answers_the_topic(
    finance: Any, monkeypatch: Any
) -> None:
    """Victor's findings are a risk card. After George's answer on the visa and the first hire, Victor's point is the
    risk as a sentence (no label); a mitigation about contractor rates is no point on that topic, and after an answer
    on contractor rates the mitigation is said as a sentence."""
    session, _wire, manager, _ = await at_the_table(finance)
    try:
        state = manager.session(session.session_id)
        decision = manager.orchestrator.runs.get(state.floor.meeting or "") or manager._open_decision(state)
        victor = next(a for a in decision.result.agents if a.type == DA)
        monkeypatch.setattr(victor, "text", RISK_CARD)
        monkeypatch.setattr(victor, "status", "done")
        visa = manager._point_of(state, DA, "The first hire in Dubai needs a visa, which slows the start.", "")
        assert visa and not LABEL.search(visa), visa
        assert not visa.startswith("To reduce that risk"), visa  # the contractor mitigation does not answer the visa
        rates = manager._point_of(
            state, DA, "Contractor agreements in Dubai are priced per month.", "What do contractor agreements cost?"
        )
        assert rates and not LABEL.search(rates), rates
    finally:
        await session.close()


# --- item 5: bringing an agent in, "People & Scout", the Advisor's turn ---------------------------------------------
PO, MS = "people_ops", "market_scout"
FOUNDERS_ADDS = [
    "Can we get people and scout inside the boardroom?",
    "I wanted the People & Scout to be part of this discussion.",
    "Meera, can you get People & Scout in the boardroom?",
    "Now I want Meera to get People & Scout in the boardroom.",
]


@pytest.mark.parametrize("words", FOUNDERS_ADDS)
@pytest.mark.parametrize("spend_check", [False, True])
@pytest.mark.asyncio
async def test_item5_the_founders_lines_bring_people_and_ops_in(finance: Any, words: str, spend_check: bool) -> None:
    """14 Dec afternoon: four tries got "That's a new question…", the spend check-in, Victor answering, and "Let's stay
    focused…". Now each is the Advisor's: Market Scout is already seated, so People & Ops is brought in ("Market Scout
    is here; bringing in People & Ops.") and joins the table, before a pending spend check-in; the agent holding the
    floor never answers it."""
    from tests.test_meeting_golden import says, texts
    from tests.test_voice_round2 import wait_for

    session, wire, manager, _ = await at_the_table(finance)
    try:
        state = manager.session(session.session_id)
        assert MS in (state.floor.seats() or []) and PO not in (state.floor.seats() or [])
        await say(session, wire, "I want to speak to Victor.")
        if spend_check:
            assert manager.dev_cost_check(session.session_id)
            await wait_for(lambda: any(t.endswith("Shall I continue?") for t in texts(wire)), 10)
        mark, shown = len(says(wire)), len(texts(wire))
        await say(session, wire, words)
        await wait_for(lambda: PO in (state.floor.seats() or []), 20)
        lines = texts(wire)[shown:]
        assert "Market Scout is here; bringing in People & Ops." in lines, lines
        assert not any("new question" in t or "stay focused" in t.lower() for t in lines), lines
        assert not any(t.endswith("Shall I continue?") for t in lines), lines  # not the check-in again first
        assert not any(s == DA for s, _t in says(wire)[mark:]), says(wire)[mark:]
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_item5_neither_seated_gets_one_short_question(finance: Any) -> None:
    """A two-agent name with neither at the table gets "People & Ops or Market Scout?", and the answer brings that one
    in."""
    from tests.test_meeting_golden import texts
    from tests.test_voice_round2 import wait_for

    session, wire, manager, _ = await at_the_table(finance)
    try:
        state = manager.session(session.session_id)
        state.floor.roster = [a for a in state.floor.roster if a != MS]
        mark = len(texts(wire))
        await say(session, wire, "Can we get people and scout inside the boardroom?")
        await wait_for(lambda: "People & Ops or Market Scout?" in texts(wire)[mark:], 20)
        await say(session, wire, "People & Ops.")
        await wait_for(lambda: PO in (state.floor.seats() or []), 20)
    finally:
        await session.close()


# --- item 6: local means no cloud calls ------------------------------------------------------------------------------
@pytest.mark.parametrize("words", ["Change to the local model.", "No, finish it on the local model."])
@pytest.mark.asyncio
async def test_item6_a_call_waiting_at_the_gate_goes_straight_to_local(finance: Any, words: str) -> None:
    """15:14:13: after "Change to the local model." (the spend check-in) the log showed "LLM groq failed, falling back
    to groq: the owner chose to finish this meeting on the local model": a call waiting at the gate walked its cloud
    chain (and recorded Groq as failing) before it reached local. Now it goes straight to the local model: no cloud
    provider is tried or recorded, and the next call's chain is local only."""
    import asyncio

    from loguru import logger

    from app.conversation.manager import CostCheck
    from app.llm.base import Message
    from app.llm.fake import FakeProvider

    session, _wire, manager, _ = await at_the_table(finance)
    warnings: list[str] = []
    sink = logger.add(lambda m: warnings.append(str(m)), level="WARNING")
    try:
        state = manager.session(session.session_id)
        router = manager.orchestrator.router
        groq = FakeProvider(name="groq", model="openai/gpt-oss-120b", is_cloud=True, default="from the cloud")
        router.cloud, router.cloud_allowed = groq, True
        assert [p.is_cloud for p in router.chain("cloud", agent_type=DA)] == [True, False]
        manager.cost = CostCheck(state.id, state.floor.meeting, 0.0, 0.0, router.spent_usd)
        waiting = asyncio.create_task(router.complete("cloud", [Message.user("Victor's next point")], agent_type=DA))
        await asyncio.sleep(0.3)  # the call waits at the gate, the check-in asked
        assert manager.cost_waiting(state) and not waiting.done()
        await say(session, _wire, words)
        answer = await asyncio.wait_for(waiting, 10)
        assert answer.text != "from the cloud" and not groq.calls, groq.calls
        assert not any("falling back" in w for w in warnings), warnings
        if "Change" in words:
            assert [p.is_cloud for p in router.chain("cloud", agent_type=DA)] == [False]
    finally:
        logger.remove(sink)
        await session.close()
