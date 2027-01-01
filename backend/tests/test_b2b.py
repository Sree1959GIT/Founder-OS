"""B2b: the founder's B2 test of 14 Dec (cloud Groq). Fake providers only, never a real key. Each test fails on main
de62cdd unless it is marked as a guard. The browser checks are in `frontend/e2e/b2b.spec.ts`.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.voice.cast import HOST
from tests.test_b1e import say
from tests.test_fix_round11 import at_the_table, hands_served
from tests.test_m7g2b import finance as finance_fixture

finance = finance_fixture
PO = "people_ops"


# --- item 4: bringing an agent in, more phrasings and names as heard ------------------------------------------------
@pytest.mark.parametrize(
    "words",
    [
        "Can we get People & Ops in the meeting, Neera?",
        "I want to get People & Ops into the boardroom.",
        "Get People & Ops into the room.",
        "Bring People & Ops into the meeting.",
        "Call People & Ops into the boardroom.",
        "Mira, can we bring People & Ops in?",
        "Meera, can I get Priya in the room?",
    ],
)
def test_item4_get_bring_call_into_the_meeting_names_the_member(words: str) -> None:
    from app.conversation.manager import add_words

    who = add_words(words)
    assert who in ("People & Ops", "Priya"), (words, who)


@pytest.mark.parametrize(
    ("word", "agent"),
    [("Mira", "advisor"), ("Neera", "advisor"), ("Meara", "advisor"), ("Mera", "advisor"), ("Meera", "advisor"),
     ("Josh", "financial_analyst"), ("Georg", "financial_analyst"), ("Jorge", "financial_analyst"),
     ("George", "financial_analyst")],
)  # fmt: skip
def test_item4_names_as_the_recogniser_hears_them(word: str, agent: str) -> None:
    from app.conversation.manager import ConversationManager, first_named

    assert first_named(word) == agent
    assert ConversationManager.agent_named(word) == agent


def test_item4_guard_never_a_fuzzy_name() -> None:
    """Guard: exact words only, as for the names themselves ("Mirage", "Joshua's plan" name nobody)."""
    from app.conversation.manager import first_named

    assert first_named("Mirage") is None and first_named("Joshua") is None


def test_item4_no_acknowledgement_in_front_of_an_apology() -> None:
    """14 Dec: "Fair enough. Sorry, I'm not quite with you." A line said recently gets a ready alternative or is said
    as it is; an apology never gets "Fair enough." in front."""
    from app.conversation.speech import ACKS, Speech

    speech = Speech(None)  # type: ignore[arg-type]
    line = "Sorry, I'm not quite with you. Could you put that another way?"
    heard = []
    for _ in range(6):
        said = speech.vary(line)
        speech.note(said)
        heard.append(said)
    assert not [h for h in heard if h.startswith(tuple(a.rstrip(".") for a in ACKS))], heard


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "words", ["Can we get People & Ops in the meeting, Neera?", "I want to get People & Ops into the boardroom."]
)
async def test_item4_the_founders_lines_bring_people_and_ops_in(finance: Any, words: str) -> None:
    """14 Dec: both lines got "Sorry, I'm not quite with you" (once with "Fair enough." in front). Now People & Ops
    joins the table: "People & Ops is joining us." then "Priya, People & Ops, has joined."."""
    session, wire, manager, _ = await at_the_table(finance)
    try:
        state = manager.session(session.session_id)
        assert PO not in (state.floor.seats() or [])
        lines = await say(session, wire, words)
        hers = [t for s, t in lines if s == HOST]
        assert not [t for t in hers if "not quite with you" in t or t.startswith("Fair enough")], lines
        assert PO in (state.floor.seats() or []), lines
        assert any("has joined" in t or "joining" in t or "People & Ops" in t for t in hers), lines
    finally:
        await session.close()


# --- item 1: natural raised hands, from the agents' own findings and the record ------------------------------------
FA = "financial_analyst"
DA = "devils_advocate"
# Each agent's findings as its fake model writes them. The first two of each are presented in the findings round and
# the third is the agent's "anything to add" point; the Financial Analyst holds two more it never got to say.
RISING = "Free-zone rents rise at every renewal, which the plan leaves out."
NOBODY = "Nobody owns the launch budget either, so the spending could drift past the plan."
FINDINGS_B2B = {
    "Financial Analyst": (
        "A small office fits our cash at today's local rents. Hiring locally is the biggest cost. "
        "Our books close every month on time. " + RISING + " " + NOBODY
    ),
    "Market Scout": "Dubai has three local rivals in our space. Demand for our product there is still unproven.",
    "Librarian": "Our notes show we parked Dubai last spring. The reason then was the visa process.",
    "Regulatory & Tax": "A free-zone licence keeps the tax simple. It limits who we can sell to locally.",
    "Devil's Advocate": "The plan leans on demand we have not seen. A partner could test the market first.",
}
ANSWERS_B2B = {
    "Devil's Advocate": [("rents", "Office rents there keep rising, and the plan assumes they stay flat."),
                         ("worr", "My worry is that nobody owns the launch."),
                         ("weather", "The weather is not part of my challenge.")],
}  # fmt: skip


def _natural(monkeypatch: Any) -> None:
    import app.voice.session as voice
    import tests.test_meeting_golden as golden

    monkeypatch.setattr(golden, "FINDINGS", FINDINGS_B2B)
    monkeypatch.setattr(golden, "ANSWERS", ANSWERS_B2B)
    monkeypatch.setattr(voice, "HAND_PAUSE_S", 0.3)


def _hands(wire: Any, start: int = 0) -> list[list[str]]:
    return [list(m.get("hands") or []) for m in wire.messages[start:] if m.get("type") == "hands"]


@pytest.mark.asyncio
async def test_item1_george_raises_a_hand_from_his_own_findings_each_time_he_has_something(
    finance: Any, monkeypatch: Any
) -> None:
    """14 Dec: hands in the findings round, but in free discussion George did not raise a hand the second time he had
    something to add (no hand from anything but `dev_agent`). Now: after Victor's answer on rents George's own unsaid
    finding on rising rents raises ✋ and Meera gives him the floor at the pause; after Victor's answer on the launch
    owner, his other unsaid finding raises it again. Agents never speak unasked."""
    from tests.test_meeting_golden import says
    from tests.test_voice_round2 import wait_for

    _natural(monkeypatch)
    session, wire, manager, _ = await at_the_table(finance)
    try:
        state = manager.session(session.session_id)
        assert FA in (state.floor.seats() or []) and not manager.dev_points
        heard = [t for _s, t in says(wire)]
        assert RISING not in heard and NOBODY not in heard  # never said in the findings round
        shown = len(wire.messages)
        mark = len(says(wire))
        await say(session, wire, "Victor, what about the office rents?")
        await wait_for(lambda: (FA, RISING) in says(wire)[mark:], 20)
        lines = says(wire)[mark:]
        victor = next(i for i, (s, _t) in enumerate(lines) if s == DA)
        give = lines.index((HOST, manager.give_line(FA)))
        assert victor < give < lines.index((FA, RISING)), lines
        assert [FA] in _hands(wire, shown), _hands(wire, shown)
        await hands_served(session)  # (he has heard it to its end: cut, it would come again)
        # the second time
        mark = len(says(wire))
        await say(session, wire, "Victor, what worries you most?")
        await wait_for(lambda: (FA, NOBODY) in says(wire)[mark:], 20)
        lines = says(wire)[mark:]
        assert lines.index((HOST, manager.give_line(FA))) < lines.index((FA, NOBODY)), lines
        assert [t for s, t in says(wire) if s == FA].count(RISING) == 1  # each point once
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_item1_no_hand_for_an_unrelated_answer_or_a_point_already_said(finance: Any, monkeypatch: Any) -> None:
    """Guard and rule: an answer nobody's findings bear on raises no hand; a point already said at the table (George's
    point given once) is never raised again for the same answer."""
    from tests.test_meeting_golden import says
    from tests.test_voice_round2 import wait_for

    _natural(monkeypatch)
    session, wire, manager, _ = await at_the_table(finance)
    try:
        shown = len(wire.messages)
        await say(session, wire, "Victor, what about the weather?")
        await wait_for(lambda: any(s == DA for s, _t in says(wire)[-3:]), 20)
        assert manager.session(session.session_id).floor.hands == [] and not [h for h in _hands(wire, shown) if h]
        mark = len(says(wire))
        await say(session, wire, "Victor, what about the office rents?")
        await wait_for(lambda: (FA, RISING) in says(wire)[mark:], 20)
        await hands_served(session)
        mark, shown = len(says(wire)), len(wire.messages)
        await say(session, wire, "Victor, tell me about the rents once more.")
        lines = says(wire)[mark:]
        assert (FA, RISING) not in lines and not [h for h in _hands(wire, shown) if FA in h], lines
    finally:
        await session.close()


def test_item1_the_point_is_read_from_the_findings() -> None:
    """The reading itself: a related risk, a corrected figure and a contradiction raise a hand; an unrelated line or a
    point already heard does not."""
    from app.voice import boardroom

    answer = "Office rents there keep rising, and the plan assumes they stay flat."
    from app.conversation.manager import _NOT_A_POINT, _said_already

    assert not _said_already(RISING, [answer]) and _said_already(RISING, [answer, RISING])
    assert not _said_already(NOBODY, ["My worry is that nobody owns the launch."])  # a short answer inside the point
    assert _NOT_A_POINT.search("To find: market size and growth; main competitors; demand; local costs.")
    assert boardroom._content(RISING) & boardroom._content(answer)


# --- item 2: straight answers to a yes/no question -------------------------------------------------------------------
FOUNDERS_Q = "George, do we have enough money to start Dubai office or whatever Prioritiser mentioned now?"
STATUS = "As of October 2026, our cash position is steady and the books are closed."
SARAH = "I'd start with one remote rep; it tests the demand for the least money."


def _straight(monkeypatch: Any) -> None:
    import tests.test_meeting_golden as golden

    findings = {**golden.FINDINGS, "Prioritiser": SARAH}
    answers = {**golden.ANSWERS, "Financial Analyst": [("enough money", STATUS)]}
    monkeypatch.setattr(golden, "FINDINGS", findings)
    monkeypatch.setattr(golden, "ANSWERS", answers)


@pytest.mark.asyncio
async def test_item2_the_founders_question_gets_a_verdict_first_about_what_sarah_mentioned(
    finance: Any, monkeypatch: Any
) -> None:
    """14 Dec: "George, do we have enough money to start Dubai office or whatever Prioritiser mentioned now?" got the
    October 2026 status. Now George answers first (yes / no / only if …) about Sarah's last point (one remote rep),
    then the runway figures from the record, then stops."""
    from app.conversation.gate import verdict_first
    from tests.test_meeting_golden import says
    from tests.test_voice_round2 import wait_for

    _straight(monkeypatch)
    session, wire, _manager, _ = await at_the_table(finance)
    try:
        await say(session, wire, "Can I get Sarah?")
        mark = len(says(wire))
        await say(session, wire, "Sarah, what should we do first?")
        await wait_for(lambda: any(s == "prioritiser" and "remote rep" in t for s, t in says(wire)[mark:]), 20)
        mark = len(says(wire))
        await say(session, wire, FOUNDERS_Q)
        await wait_for(lambda: any(s == FA for s, _t in says(wire)[mark:]), 20)
        george = [t for s, t in says(wire)[mark:] if s == FA]
        assert george and verdict_first(george[0]), george
        assert "one remote rep" in george[0].lower() and "runway" in george[0], george
        assert "October 2026" not in " ".join(george), george
        assert len(george) == 1 and len(george[0].split(". ")) <= 3, george  # then it stops
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_item2_a_named_option_with_a_date_keeps_the_date_and_says_the_runway_once(finance: Any) -> None:
    """B1f item 2 kept: "… a remote rep in Dubai in January, 2027?" is answered as asked ("One remote rep from January
    2027"), and the verdict says the runway once (from → to), not also the option's "runway down 0.8 months"."""
    from app.conversation.gate import verdict_first
    from tests.test_meeting_golden import says
    from tests.test_voice_round2 import wait_for

    session, wire, _manager, _ = await at_the_table(finance)
    try:
        mark = len(says(wire))
        await say(session, wire, "George, do we have the money to appoint a remote rep in Dubai in January, 2027?")
        await wait_for(lambda: any(s == FA for s, _t in says(wire)[mark:]), 20)
        george = [t for s, t in says(wire)[mark:] if s == FA]
        assert george and verdict_first(george[0]), george
        assert "the money for one remote rep from january 2027" in george[0].lower(), george
        assert george[0].count("runway") == 1, george
    finally:
        await session.close()


@pytest.mark.parametrize(
    ("question", "yes_no"),
    [(FOUNDERS_Q, True), ("Can we afford a remote rep?", True), ("Victor, is it worth the risk?", True),
     ("Should we wait until March?", True), ("What is our runway?", False), ("What should be our priority now?", False),
     ("Victor, what worries you most?", False)],
)  # fmt: skip
def test_item2_yes_no_questions_are_known(question: str, yes_no: bool) -> None:
    from app.conversation.gate import yes_no_question

    assert yes_no_question(question) is yes_no


@pytest.mark.parametrize(
    ("answer", "verdict"),
    [("Yes, we have the money for One remote rep.", True), ("No: runway falls to 4 months.", True),
     ("Only if we accept a shorter runway.", True), ("We can, but only just.", True), (STATUS, False),
     ("The plan leans on demand we have not seen.", False)],
)  # fmt: skip
def test_item2_the_gate_checks_a_verdict_comes_first(answer: str, verdict: bool) -> None:
    from app.conversation.gate import verdict_first

    assert verdict_first(answer) is verdict


def test_item2_any_agents_answer_to_a_yes_no_question_leads_with_its_verdict() -> None:
    """Every agent, not only money: the agent's own verdict sentence goes first and the answer stops after the one or
    two sentences behind it; with no verdict at all, "It depends." leads it. Any other question is left as it was."""
    from app.conversation.manager import ConversationManager

    m = ConversationManager.__new__(ConversationManager)
    m.session = lambda _sid: None  # type: ignore[method-assign,assignment,return-value]
    lead = ["The plan leans on demand we have not seen. No, I would not do it yet. A partner could test it. More."]
    out = ConversationManager.straight_answer(m, "s", DA, "Victor, should we do it now?", lead)
    assert out == ["No, I would not do it yet. The plan leans on demand we have not seen. A partner could test it."]
    out = ConversationManager.straight_answer(m, "s", DA, "Victor, is it worth it?", ["The plan leans on demand."])
    assert out == ["It depends. The plan leans on demand."]
    assert ConversationManager.straight_answer(m, "s", DA, "Victor, what worries you?", lead) == lead


# --- item 3: the agents come prepared -------------------------------------------------------------------------------
OPENING = "Let's hear from each of you."


@pytest.mark.asyncio
async def test_item3_thats_okay_agrees_the_team_by_rule_and_the_team_starts_at_once(finance: Any) -> None:
    """14 Dec: "That's okay" to "Anyone else, or fewer?" was no yes by rule: the team waited for the understanding
    call (on Groq, behind its token budget) before it could start. Now it is agreed on the owner's words: the run's
    approval is set within the turn and the app moves to the boardroom."""
    from tests.test_meeting_golden import DEEPER, DUBAI, golden, said_after
    from tests.test_meeting_golden import say as typed

    session, wire, manager, _ = golden(finance)
    await session.start()
    try:
        await typed(session, DUBAI)
        await said_after(wire, 0, lambda t: t.endswith(DEEPER), 15)
        await typed(session, "Yes")
        await said_after(wire, 0, lambda t: t.endswith("Anyone else, or fewer?"), 15)
        run = manager.orchestrator.runs[manager.session(session.session_id).run_id]
        assert not run.approval.is_set()
        await typed(session, "That's okay.")
        from tests.test_voice_round2 import wait_for

        await wait_for(lambda: run.approval.is_set(), 5)
        assert run.approved, "the team did not start on 'That's okay.'"
        await said_after(wire, 0, lambda t: "boardroom" in t.lower(), 15)
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_item3_the_advisor_opens_right_after_the_introductions_while_the_team_works(finance: Any) -> None:
    """14 Dec: after the introductions the room was silent until the whole run was done (the opening was part of the
    finished run's agenda). Now, with the team's research still going (a slow team, fake models), the Advisor's
    opening follows the introductions at once; the findings follow when ready; the opening is said once."""
    from tests.test_meeting_golden import DEEPER, DUBAI, golden, said_after, texts
    from tests.test_meeting_golden import say as typed
    from tests.test_voice_round2 import wait_for

    session, wire, manager, _ = golden(finance)
    await session.start()
    try:
        assert manager.dev_team(3.0)
        await typed(session, DUBAI)
        await said_after(wire, 0, lambda t: t.endswith(DEEPER), 15)
        await typed(session, "Yes")
        await said_after(wire, 0, lambda t: t.endswith("Anyone else, or fewer?"), 15)
        await typed(session, "That's okay.")
        run = manager.orchestrator.runs[manager.session(session.session_id).run_id]
        await wait_for(lambda: any(t.endswith(OPENING) for t in texts(wire)), 10)
        assert run.task is not None and not run.task.done(), "the opening waited for the team's run"
        lines = texts(wire)
        opening = next(i for i, t in enumerate(lines) if t.endswith(OPENING))
        intros = [i for i, t in enumerate(lines) if "I'll argue the other side" in t or t.startswith("Let me bring in")]
        assert all(i < opening for i in intros), lines  # after the introductions, when there are any
        await wait_for(lambda: any(t.endswith("what do we know?") for t in texts(wire)), 20)
        assert sum(t.endswith(OPENING) for t in texts(wire)) == 1, texts(wire)
    finally:
        manager.dev_team(0)
        await session.close()


# --- Item 5: People & Ops' "Last time … I found this: Owner: You Trade-off: …" dump ----------------------------------
PEOPLE_FOUND = (
    "Owner: You (People & Ops) Trade-off: you would pause the product roadmap for about two months while you hire "
    "locally and train the new team on the support playbook Key person: the sales lead, who holds every client "
    "relationship today First steps: 1. Write the support role. 2. Post it in Dubai. 3. Interview in two weeks."
)


def test_item5_a_past_finding_is_said_as_natural_sentences_never_labels(finance: Any, tmp_path: Any) -> None:
    from datetime import date
    from types import SimpleNamespace

    from app.conversation import gate
    from app.knowledge.brains import AgentBrain
    from app.voice import boardroom
    from tests.test_meeting_golden import golden

    _session, _wire, manager, _voices = golden(finance, "always")
    sid = manager.session(None).id
    AgentBrain(tmp_path, "people_ops").add_found("Should we open a Dubai office?", PEOPLE_FOUND, [], date(2026, 12, 6))
    manager.brain = SimpleNamespace(vault_root=tmp_path)
    said = manager.own_answer(sid, "people_ops", "Who would run the hiring for the Dubai team?")
    assert said.startswith("Last time on 2026-12-06 I found"), said
    for label in ("Owner:", "Trade-off:", "Key person:", "First steps:", "1.", "(People & Ops)"):
        assert label not in said, said
    assert said.endswith("."), said  # whole sentences, never cut mid-word
    body = said.split(":", 1)[-1] if ":" in said[:45] else said
    assert len(body.split()) <= boardroom.MAX_WORDS + 8, said
    assert gate.clean(said) == said
