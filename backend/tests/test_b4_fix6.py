"""B4-fix6: the founder's real-model re-test of the evening of 1 Jan 2027 (build ed21237), his sentences through the
whole turn pipeline with fake models that are as slow as his were. Every test here fails on ed21237."""

from __future__ import annotations

import asyncio
import re
from typing import Any

import pytest

from tests.test_b4_fix5 import everything_is_busy
from tests.test_m7g2b import finance as finance_fixture
from tests.test_meeting_replay import ARJUN, CFO, HOST, POP_UP, PRIYA, VICTOR, Replay
from tests.test_meeting_replay import replay as replay_fixture

finance = finance_fixture
replay = replay_fixture
pytestmark = pytest.mark.asyncio
GEORGE, EMMA = "financial_analyst", "librarian"
EMMA_SAYS = "Our notes say we tried this before."


def spoken(replay: Replay, start: int = 0) -> list[dict[str, Any]]:
    return replay.wire.of("say")[start:]


def real(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Without the lines that only ask him to wait, and the one that says somebody joins."""
    from app.conversation.floor_back import is_waiting_line
    from app.conversation.manager import is_hold

    joins = re.compile(r"is joining us\.$|has joined\.$|runs locally")
    return [m for m in lines if not (is_hold(m["text"]) or is_waiting_line(m["text"]) or joins.search(m["text"]))]


def who(lines: list[dict[str, Any]]) -> list[str]:
    return [m.get("speaker") or HOST for m in lines]


async def ask(replay: Replay, words: str) -> int:
    at = len(spoken(replay))
    await replay.session.control({"type": "text", "text": words})
    return at


async def quiet(replay: Replay, seconds: float = 2.5, limit_s: float = 40.0) -> None:
    """Until nobody has said anything new, and nobody is speaking, for `seconds`."""
    from tests.test_fix_round11 import settled

    await settled(replay.wire, replay.session, seconds, limit_s)


# --- F46: the one he asks answers first ------------------------------------------------------------------------------
FOUND = "I've looked through everything we have on file, and there is no earlier decision on a part-time CFO."
RISK = "The risk is that nobody checks the books between the visits."


async def slow_answers(replay: Replay, seconds: float) -> None:
    """Every agent asked alone needs `seconds`; the holding lines are ready, as on his PC."""
    await everything_is_busy(replay, 0.0)
    replay.session.tts.inner.delay_s = 0.0
    for agent in (GEORGE, EMMA, ARJUN, PRIYA, VICTOR):
        assert replay.manager.dev_agent(agent, delay_s=seconds)


async def team_reports(replay: Replay, *reports: tuple[str, str]) -> None:
    """The team's work is done: its reports come in, as the voice queues them."""
    for agent, text in reports:
        await replay.session._say("answer", "Your turn.", replay.meeting, None, script=True, kind="call")
        await replay.session._say("answer", text, replay.meeting, None, speaker=agent, kind="report")


ASKED = [
    (("Can we get Arjun in?",), "Arjun, any tax issue with a part-time CFO?", ARJUN),
    (("Victor, what worries you?",), "Victor, what's your take?", VICTOR),
    (("I want to talk to Priya", "Do we have a recruitment manager?"), "Who would look after them?", PRIYA),
    (
        ("I want to talk to Priya", "Do we have a recruitment manager?"),
        "Park it and start this one. I'm asking Priya",
        PRIYA,
    ),
]


@pytest.mark.parametrize(("before", "asked", "agent"), ASKED)
async def test_f46_the_teams_reports_never_answer_his_sentence(
    replay: Replay, before: tuple[str, ...], asked: str, agent: str
) -> None:
    """The reports land while the one he asked is still thinking, after the holding line has been said."""
    replay.session.config.floor_back_s = 1.8
    await replay.say(*CFO)
    await replay.opened()
    await replay.say(*before)
    await slow_answers(replay, 2.5)
    at = await ask(replay, asked)
    await asyncio.sleep(1.2)
    assert not real(spoken(replay, at)), "the one he asked still thinks"
    await team_reports(replay, (EMMA, FOUND), (VICTOR if agent != VICTOR else GEORGE, RISK))
    await quiet(replay, 3.0)
    lines = real(spoken(replay, at))
    assert who(lines)[0] == agent, [(m.get("speaker"), m["text"]) for m in lines]
    # ... and then each of them, when she gives it the floor (D2)
    said = [(m.get("speaker"), m["text"]) for m in lines]
    for report in (FOUND, RISK):
        i = next(i for i, (_w, text) in enumerate(said) if text == report)
        assert said[i - 1][0] == HOST, said


# --- D2: the raised hands, one after the other, then the floor is his -------------------------------------------------
NOBODY = "Nobody owns the handover of the books."


async def with_hands(replay: Replay, *hands: tuple[str, str]) -> None:
    replay.session.config.floor_back_s = 1.8
    await replay.say(*CFO)
    await replay.opened()
    await replay.say("Meera, what are the options?")
    for agent in {a for a, _p in hands} - set(replay.state.floor.seats() or []):
        replay.state.floor.add_member(agent)
    replay.manager.dev_points.update(dict(hands))


async def test_d2_the_hands_are_served_one_by_one_then_the_floor_is_his(replay: Replay) -> None:
    await with_hands(replay, (EMMA, EMMA_SAYS), (VICTOR, NOBODY))
    at = await ask(replay, "George, can we afford it?")
    await quiet(replay, 2.6)
    lines = real(spoken(replay, at))
    kinds = [m.get("kind") for m in lines]
    assert who(lines)[0] == GEORGE, lines
    rest = lines[next(i for i, w in enumerate(who(lines)) if w != GEORGE) :]
    gives = [i for i, m in enumerate(rest) if m["kind"] == "hand_give"]
    assert gives[0] == 0 and len(gives) == 2, [(m.get("speaker"), m["text"]) for m in rest]
    for i, (name, agent, point) in zip(gives, [("Emma", EMMA, EMMA_SAYS), ("Victor", VICTOR, NOBODY)], strict=True):
        assert name in rest[i]["text"] and who(rest)[i : i + 2] == [HOST, agent], rest
        assert rest[i + 1]["text"] == point and rest[i + 2]["kind"] == "hand_reply", rest
    assert "Back to you, " in rest[-1]["text"] and kinds.count("") == who(lines).count(GEORGE), rest
    assert not replay.state.floor.hands and "Back to you" not in " ".join(m["text"] for m in rest[:-1])


async def test_d2_at_once_and_the_selected_seat_stays_selected(replay: Replay) -> None:
    await with_hands(replay, (EMMA, EMMA_SAYS))
    await replay.say("I want to talk to Priya")
    replay.manager.dev_points[EMMA] = EMMA_SAYS
    at = await ask(replay, "Do we have a recruitment manager?")
    await quiet(replay, 1.5)
    lines = real(spoken(replay, at))
    assert who(lines)[0] == PRIYA and (EMMA, EMMA_SAYS) in [(m["speaker"], m["text"]) for m in lines], lines
    assert replay.state.floor.talking_to == PRIYA
    at = await ask(replay, "What would you need for it?")
    await quiet(replay, 1.0)
    assert who(real(spoken(replay, at)))[0] == PRIYA


async def test_d2_he_speaks_during_the_round_and_is_answered_first(replay: Replay) -> None:
    """Emma has been given the floor; he asks George before she has said her point: George, then Emma again."""
    await with_hands(replay, (EMMA, EMMA_SAYS), (VICTOR, NOBODY))
    speak = replay.session._speak

    async def slowly(item: Any, words: str) -> None:
        if item.text == EMMA_SAYS:
            await asyncio.sleep(0.6)
        await speak(item, words)

    replay.session._speak = slowly
    await ask(replay, "George, can we afford it?")
    for _ in range(200):
        if any(m["kind"] == "hand_give" for m in replay.wire.of("say")):
            break
        await asyncio.sleep(0.02)
    at = await ask(replay, "George, how sure are you of the numbers?")
    await quiet(replay, 2.6)
    lines = real(spoken(replay, at))
    said = [m["text"] for m in lines]
    assert who(lines)[0] == GEORGE, [(m["speaker"], m["text"]) for m in lines]
    assert said.count(EMMA_SAYS) == said.count(NOBODY) == 1 and said.index(EMMA_SAYS) < said.index(NOBODY), said


async def test_d2_what_an_agent_found_is_never_lost(replay: Replay) -> None:
    """One hand per agent: a finding of the team takes the place of its waiting point, and two findings are one."""
    from app.voice.boardroom import Line

    await with_hands(replay, (EMMA, EMMA_SAYS))
    session, floor = replay.session, replay.state.floor
    floor.raise_point(EMMA, EMMA_SAYS, GEORGE)
    session._asked_quiet = True  # nobody is given the floor yet
    session._reports_as_hands([Line(EMMA, FOUND, "report"), Line(VICTOR, RISK, "challenge")], replay.meeting)
    assert floor.hands == [EMMA, VICTOR] and floor.points == {EMMA: FOUND, VICTOR: RISK}
    session._reports_as_hands([Line(EMMA, NOBODY, "report")], replay.meeting)
    assert floor.points[EMMA] == f"{FOUND} {NOBODY}" and session._hand_reports[EMMA][0] == f"{FOUND} {NOBODY}"


async def test_d2_the_hands_wait_while_she_asks_about_the_spend(replay: Replay) -> None:
    """CI, 1 Jan: "We've used about $0.75 so far. Shall I continue?" and, with no answer yet, "Emma, you're next."."""
    await with_hands(replay, (EMMA, EMMA_SAYS))
    session, state = replay.session, replay.state
    assert replay.manager.dev_cost_check(state.id)
    try:
        at = len(spoken(replay))
        state.floor.raise_point(EMMA, EMMA_SAYS, GEORGE)
        session._owner_asked = None  # (well after her question)
        session._serve_hands()
        await quiet(replay, 2.6)
        assert EMMA not in who(real(spoken(replay, at))) and state.floor.hands == [EMMA]
        at = await ask(replay, "Yes, continue")
        await quiet(replay, 2.6)
        assert EMMA in who(real(spoken(replay, at))) and not state.floor.hands
    finally:
        replay.manager.orchestrator.router.gate_local = False


async def test_the_voice_goes_idle_after_her_last_line_even_when_the_sleep_ends_early(
    replay: Replay, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The screen said "Advisor, speaking" for good: the one look at the clock came a hair before the line's end."""
    session, real_sleep = replay.session, asyncio.sleep
    session.state = "speaking"
    session.speaking_until = session.clock() + 0.05

    async def early(seconds: float) -> None:
        await real_sleep(max(0.0, seconds - 0.01))

    monkeypatch.setattr("app.voice.session.asyncio.sleep", early)
    await asyncio.wait_for(session._idle_after(session.speaking_until, session.epoch), 5)
    assert session.state == "idle"


async def test_her_offer_from_home_is_not_made_again_in_the_room(replay: Replay) -> None:
    """CI, 1 Jan: "… That's worth a proper discussion. Want a deeper look?" after the raised hands, in the meeting."""
    from app.conversation.manager import DEEPER
    from app.voice.metrics import TurnMetric
    from app.voice.session import _Say

    offer = _Say("conversation", f"That's worth a discussion. {DEEPER}", None, TurnMetric(), 0, speaker=HOST)
    assert not replay.session._stale(offer)  # on Home it is hers to make
    await with_hands(replay)
    assert replay.session._stale(offer)


async def test_d2_one_that_found_nothing_is_still_heard_but_has_no_hand_to_speak_of(replay: Replay) -> None:
    """F129: everyone seated is heard. "Emma, your hand is up: what did you find" -> "Nothing on record yet" is odd."""
    from app.voice.boardroom import NOTHING_TO_ADD, Line

    nothing = "Nothing on record yet: no earlier decision or memo on this."
    await with_hands(replay, (EMMA, EMMA_SAYS))
    session, floor, give = replay.session, replay.state.floor, replay.manager.give_line
    floor.hands.clear()
    floor.points.clear()
    session._asked_quiet = True  # nobody is given the floor yet
    lines = [Line(VICTOR, RISK, "report"), Line(EMMA, nothing, "nothing"), Line(VICTOR, NOTHING_TO_ADD[0], "nothing")]
    session._reports_as_hands(lines, replay.meeting)
    assert floor.points == {VICTOR: RISK, EMMA: nothing} and session._hand_quiet == {EMMA}
    assert give(EMMA, 0, report=True, quiet=True) == "Emma, anything from you?"
    session._reports_as_hands([Line(EMMA, FOUND, "report")], replay.meeting)  # then it did find something
    assert floor.points[EMMA] == FOUND and not session._hand_quiet


async def test_d2_cut_at_her_line_the_point_is_still_to_come(replay: Replay) -> None:
    """He speaks while she gives the floor, before the point itself is in the queue: the hand is up again."""
    from app.voice.session import _Say

    await with_hands(replay, (EMMA, EMMA_SAYS))
    session, floor = replay.session, replay.state.floor
    session._asked_quiet = True
    session._hand_now = (EMMA, EMMA_SAYS)
    give = _Say("conversation", "Emma, your hand is up.", None, None, session.epoch, speaker=HOST, kind="hand_give")
    assert session._hands_withdrawn([give]) == []
    assert floor.hands[0] == EMMA and floor.points[EMMA] == EMMA_SAYS


async def test_d2_the_agent_it_concerns_is_brought_in(replay: Replay, monkeypatch: pytest.MonkeyPatch) -> None:
    await with_hands(replay, (VICTOR, "The cash could run out before the hire pays for itself."))
    monkeypatch.setattr(
        replay.manager, "_on_point", lambda _s, agent, _p: "The cash covers it." if agent == GEORGE else ""
    )
    await ask(replay, "Emma, what did we decide before?")
    await quiet(replay, 2.6)
    lines = real(spoken(replay))
    i = next(i for i, m in enumerate(lines) if m["kind"] == "hand_point")
    assert who(lines)[i : i + 4] == [VICTOR, HOST, GEORGE, HOST], [(m["speaker"], m["text"]) for m in lines[i:]]
    assert "George" in lines[i + 1]["text"] and lines[i + 3]["text"].startswith("Thank you both. Back to you")


async def test_f42_george_then_the_floor_is_his(replay: Replay) -> None:
    """ "George, can we afford it?" as the first thing after "Continue …" (the replay's order): her greeting of the day
    was said after his answer."""
    from app.conversation.floor_back import is_floor_line

    replay.session.config.floor_back_s = 1.8
    replay.session._model_noticed = False
    await replay.say(*CFO)
    await replay.opened()
    replay.session._model_noticed = False  # nothing of hers has carried the greeting yet
    at = await ask(replay, "George, can we afford it?")
    await quiet(replay, 2.6)
    lines = real(spoken(replay, at))
    assert set(who(lines[:-1])) == {GEORGE} and is_floor_line(lines[-1]["text"]), [
        (m["speaker"], m["text"]) for m in lines
    ]
    assert not any("Hello" in m["text"] or "locally" in m["text"] for m in spoken(replay, at))


# --- D1: the first waiting line for a new question is about 3 s of speech ---------------------------------------------
async def test_d1_a_new_question_gets_a_longer_waiting_line_and_only_one(replay: Replay) -> None:
    from app.conversation.floor_back import is_waiting_line
    from app.conversation.manager import is_hold

    replay.session.config.floor_back_s = 1.8
    await replay.say(*CFO)
    await replay.opened()
    await slow_answers(replay, 3.0)
    held: list[dict[str, Any]] = []
    for asked in ("George, what would it cost us each month?", "George, which costs am I missing?"):
        at = await ask(replay, asked)
        await quiet(replay, 1.0, limit_s=12.0)
        waiting = [m for m in spoken(replay, at) if is_hold(m["text"])]
        assert len(waiting) == 1 and is_waiting_line(waiting[0]["text"]), spoken(replay, at)
        held += waiting
    for line in held:
        assert line["speaker"] == GEORGE and 9 <= len(line["text"].split()) <= 18, line  # about 3 s at 3 words a second
        assert "the team's view" not in line["text"]  # (hers to say)
    assert held[0]["text"] != held[1]["text"]
    replay.manager.begin_turn(replay.session.session_id, "Okay then")  # no question: the short line stays
    assert len(replay.manager.hold_text(replay.state).split()) <= 9


async def test_d1_never_the_same_line_twice_running_whoever_waits_with_him(
    replay: Replay, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hers, an agent's, hers ...: one counter for both, and the first line ("the team's view") is hers alone."""
    import itertools

    manager, state = replay.manager, replay.state
    for pattern in itertools.product((None, GEORGE), repeat=6):
        manager._asks_now[state.id] = True
        lines = []
        for agent in pattern:
            monkeypatch.setattr(manager, "for_an_agent", lambda _s, agent=agent: agent)
            lines.append(manager.hold_text(state))
            assert agent is None or "the team's view" not in lines[-1]
        assert not [a for a, b in itertools.pairwise(lines) if a == b], (pattern, lines)


async def test_d1_the_longer_lines_are_made_when_the_app_starts(tmp_path: Any) -> None:
    from app.conversation.floor_back import LONG_HOLDS
    from app.conversation.manager import hold_lines

    hers, theirs = hold_lines("Sreedhar"), hold_lines("Sreedhar", hers=False)
    assert hers[: len(LONG_HOLDS)] == [x.format(name=", Sreedhar") for x in LONG_HOLDS]
    assert hers[0] not in theirs and set(theirs) < set(hers)


# --- F47: no internal scores -----------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("said", "heard"),
    [
        ("0.65", ""),
        ("The part-time CFO comes first, 0.65.", "The part-time CFO comes first."),
        ("The part-time CFO scores highest at 0.65.", "The part-time CFO scores highest."),
        ("I rank the part-time CFO first (score 0.65).", "I rank the part-time CFO first."),
        ("Confidence: 0.8. The rent is too high.", "The rent is too high."),
        ("The rent is too high, with a confidence of 82%.", "The rent is too high."),
        ("The plan from run_7e3e58c2b3 is still open.", "The plan is still open."),
        # what he may hear: a unit, a currency, a ratio, a score of his own
        ("Runway falls by 0.65 months.", "Runway falls by 0.65 months."),
        ("It adds $0.65 to every order.", "It adds $0.65 to every order."),
        ("This should cost about ₹0.05\u20130.10.", "This should cost about ₹0.05\u20130.10."),
        ("This should cost about INR 0.10.", "This should cost about INR 0.10."),
        ("Churn is 0.65% a month.", "Churn is 0.65% a month."),
        ("Your LTV to CAC ratio is 0.65.", "Your LTV to CAC ratio is 0.65."),
        ("Customers rated us 4.5 out of 5.", "Customers rated us 4.5 out of 5."),
        ("My recommendation is the part-time CFO, with medium confidence.",) * 2,
    ],
)
def test_f47_no_score_passes_the_gate(said: str, heard: str) -> None:
    from app.conversation import gate

    assert gate.line(said) == heard
    shown = gate.card({"headline": "The part-time CFO is first", "points": [said], "figures": []})
    assert not re.search(r"0\.65(?! months|%)|82%|run_", " ".join(shown["points"])) or said == heard  # type: ignore[index]


async def test_f47_the_team_round_says_no_score(replay: Replay) -> None:
    await replay.say(*CFO)
    await replay.opened()
    result = replay.manager._meeting_result(replay.state)
    agent = next(a for a in result.agents if a.status == "done" and a.type in replay.state.floor.seats())
    agent.text = "The part-time CFO is the strongest option on the table, 0.65."
    agent.artifacts = []
    at = len(spoken(replay))
    await replay.say("I would like to hear more from the team")
    await quiet(replay, 1.0)
    lines = [m["text"] for m in spoken(replay, at)]
    assert "The part-time CFO is the strongest option on the table." in lines, lines
    assert not [x for x in lines if re.search(r"\b0?\.\d+", x)], lines


# --- F48: the recap --------------------------------------------------------------------------------------------------
DONT_KNOW = "I don't know; I'd need a note or document on it in the vault."


def _run(*texts: tuple[str, str], options: bool = False) -> Any:
    from types import SimpleNamespace as New

    agents = [New(type=kind, name=kind, status="done", text=text, artifacts=[], findings=[]) for kind, text in texts]
    option = New(
        name="Hire a part-time CFO", modelled=True, one_off=0, monthly=0, runway_change_months=0.0, trade_off=""
    )
    frame = New(options=[option], default_option=option.name, cost_model=None, currency="USD") if options else None
    return New(agents=agents, decision_frame=frame, verification=None, assumptions_to_confirm=0, currency="USD")


def test_f48_a_fallback_is_never_a_finding_and_names_keep_their_capitals() -> None:
    from app.voice import boardroom

    people = "People & Ops has nobody who can keep the books."
    assert boardroom.recap(_run((EMMA, DONT_KNOW), (PRIYA, people))) == (
        "Welcome back. Last time we found that People & Ops has nobody who can keep the books. "
        "Shall we pick up from the options?"
    )
    for text in (
        DONT_KNOW,
        FOUND,
        "Nothing on record yet: no earlier decision or memo on this.",
        boardroom.FAILED_ALONE,
    ):
        said = boardroom.recap(_run((EMMA, text)))
        assert said == "Welcome back. Last time we heard from the team. Shall we pick up from the options?", text
    assert "Last time we got as far as the options." in boardroom.recap(_run((EMMA, DONT_KNOW), options=True))
    rent = "The rent is the largest part of the cost."
    assert "we found that the rent is the largest" in boardroom.recap(_run((EMMA, rent)))


async def test_f48_the_apps_caveat_is_never_an_agents_finding(replay: Replay, monkeypatch: pytest.MonkeyPatch) -> None:
    """Asked a second time, George said "From what I found." and nothing else: what followed was the caveat "Costs only:
    no new revenue from this decision is assumed.", which is said once in a meeting and so was cut out."""
    from types import SimpleNamespace

    from app.voice import boardroom

    mine = SimpleNamespace(type=GEORGE, status="done", name="Financial Analyst", text="")
    decision = SimpleNamespace(result=SimpleNamespace(agents=[mine]), message="")
    monkeypatch.setattr(replay.manager.orchestrator, "runs", {"run_x": decision})
    monkeypatch.setattr(replay.manager, "option_answer", lambda *_a: "")
    caveat = "Costs only: no new revenue from this decision is assumed."
    monkeypatch.setattr(boardroom, "statements", lambda _a: ["Hiring locally is the biggest cost.", caveat])
    replay.state.floor.meeting = "run_x"
    lines = [replay.manager.own_answer(replay.state.id, GEORGE, "And the rest?") for _ in range(3)]
    assert lines[0] == "From what I found: hiring locally is the biggest cost."
    assert not [x for x in lines if "no new revenue" in x], lines


def test_f48_a_recap_never_recaps_a_recap_or_a_nothing_new() -> None:
    """ "I covered that earlier: I covered that earlier: …" and "I covered that earlier: Nothing new from me …"."""
    from app.conversation.floor import NOTHING_AGAIN, NOTHING_MORE, Floor

    recap = "I covered that earlier: a full Dubai office shortens the runway by two months."
    for line, want in ((recap, [recap] * 3), (NOTHING_MORE, [NOTHING_MORE, *NOTHING_AGAIN])):
        floor = Floor()
        said = []
        for _ in range(3):
            said.append(floor.guard(GEORGE, line, answer=True, question="Can we afford it?"))
            floor.guard("advisor", f"Thank you, George. {len(said)}")
        assert said == want, said


# --- F28: no piano on the way to the boardroom -----------------------------------------------------------------------
class SlowWords:
    """Her lines in a model's words, as on his PC: the model is busy with the team, so they take a while."""

    owner_name = ""

    def note(self, text: str) -> None:
        """What was said (it keeps no list)."""

    def __getattr__(self, name: str) -> Any:
        return None

    async def render(self, reply: str, **_more: Any) -> str:
        await asyncio.sleep(3.5)
        return reply.replace("Let's go to the boardroom.", "Let's head to the boardroom.")


@pytest.mark.parametrize("first", [(), (*CFO, POP_UP, "This is something which came up to my mind now")])
async def test_f28_no_piano_at_lets_go_to_the_boardroom(
    replay: Replay, first: tuple[str, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    """From Home, and from the room with another discussion at the table: the piano came in while the model put "Let's
    go to the boardroom." in its own words."""
    from tests.test_voice_round2 import wait_for

    replay.session.config.floor_back_s = 1.8
    await replay.say(*(first or CFO[:1]), "Take that up" if first else "Yes")
    monkeypatch.setattr(replay.manager, "speech", SlowWords())
    mark = len(replay.wire.messages)
    await replay.session.control({"type": "text", "text": "That's fine"})

    def events() -> list[dict[str, Any]]:
        return [m for m in replay.wire.messages[mark:] if isinstance(m, dict) and m.get("type") in ("say", "music")]

    await wait_for(lambda: sum(m["type"] == "say" for m in events()) >= 2, 20)
    said = [i for i, m in enumerate(events()) if m["type"] == "say"]
    assert "boardroom" in events()[said[0]]["text"] and "bring in the team" in events()[said[1]]["text"]
    assert not [m for m in events()[: said[1]] if m["type"] == "music" and m["on"]], events()[: said[1] + 1]
    assert not any("head to" in m["text"] for m in events() if m["type"] == "say")


# --- F49: small wording ----------------------------------------------------------------------------------------------
def test_f49_the_review_is_hers_to_put() -> None:
    from app.voice import boardroom

    assert boardroom.next_actions(_run()) == "I'll put a review in 30 days."


async def test_f49_no_waiting_line_after_shall_we_decide(replay: Replay) -> None:
    """An earlier sentence's waiting line still runs while the whole team speaks; then she asks, and it came after."""
    from app.conversation.manager import is_hold

    replay.session.config.floor_back_s = 1.8
    await replay.say(*CFO)
    await replay.opened()
    await replay.say("I want to talk to Priya")
    earlier, mark = replay.session.current_turn, len(replay.heard)
    replay.session._waited.discard(earlier.id)
    await replay.say("I would like to hear more from the team")
    at = len(spoken(replay))
    held = asyncio.create_task(replay.session._hold("One moment, Sreedhar.", earlier, HOST, lambda: True))
    await asyncio.sleep(2.5)
    held.cancel()
    assert replay.heard[-1][1].endswith("?") and len(replay.heard) > mark + 3, replay.heard[mark:]
    assert not [m["text"] for m in spoken(replay, at) if is_hold(m["text"])]


def test_f49_an_option_that_costs_nothing_changes_nothing() -> None:
    from app.agents.decision_frame import OptionCost

    wait = OptionCost(name="Wait", modelled=True, one_off=0, monthly=0, runway_change_months=0.0)
    assert wait.line("USD").endswith(", runway unchanged.")


def test_f49_the_full_card_is_blamed_on_the_program_that_grew() -> None:
    from app.api.health import GPU_FULL, GPU_OTHER, gpu_warning
    from app.voice.gpu_memory import GpuWatch
    from tests.test_b4_fix3_gpu import _gpu

    held = [0.96]
    watch = GpuWatch(lambda: held[0])
    for at in range(0, 1200, 120):
        watch.refresh(float(at))
    full = _gpu(11.8, 12.0)
    assert gpu_warning(full, 0.6, watch) == ""  # the chat model fills the card by design; FounderOS is flat
    assert gpu_warning(full, 0.6, watch, others_at_start=10.8) == ""
    assert gpu_warning(full, 0.6, watch, others_at_start=9.0) == GPU_OTHER and "FounderOS" not in GPU_OTHER
    held[0] = 2.1
    watch.refresh(1250.0)
    assert watch.now == 2.1 and gpu_warning(full, 0.6, watch) == GPU_FULL and "restart FounderOS" in GPU_FULL
    assert gpu_warning(_gpu(9.0, 12.0), 0.6, watch) == ""  # room enough


def test_f49_the_speech_models_loading_is_no_growth() -> None:
    from app.voice.gpu_memory import GpuWatch

    readings = iter([None, 0.1, 0.35, 0.96, 0.96, 0.97])
    watch = GpuWatch(lambda: next(readings))
    for at in range(0, 720, 120):
        watch.refresh(float(at))
        watch.refresh(float(at) + 5)  # fresh: not read again
        assert not watch.grew
    assert watch.now == 0.97
