"""Fix round 2 for M7g-2b (founder test on 34e7e41, 7 Dec; MEETING_SPEC §11.41-11.45): behaviour tests through the
app's own wiring (the real voice session, manager and orchestrator with fake models), plus the rules they rest on.
Each test failed on 34e7e41."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from app.agents.runtime import AgentResult
from app.conversation import agree as meet
from app.conversation.manager import joined_line
from app.llm.fake import FakeProvider
from app.voice import boardroom
from app.voice.cast import HOST
from tests.test_meeting_golden import (
    DUBAI,
    golden,
    meeting,
    no_loops,
    responder,
    said_after,
    say,
    says,
    texts,
)
from tests.test_meeting_golden import finance as finance_fixture
from tests.test_voice_round2 import wait_for

finance = finance_fixture
WHO = "Sure. Who would you like to hear from?"
POLICIES = ["always", "cloud_only"]


async def until_concur(session: Any, wire: Any, text: str = DUBAI) -> None:
    await say(session, text)
    await said_after(wire, 0, lambda t: t.endswith("Want a deeper look? I can have the team work on it."), 15)
    await say(session, "Yes")
    await said_after(wire, 0, lambda t: t.endswith("Anyone else, or fewer?"), 15)
    await say(session, "That's fine")
    await said_after(wire, 0, lambda t: t == boardroom.CONCUR_ASK, 30)


# --- F126 (§11.44) no guessing names ----------------------------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
async def test_f126_a_talk_request_without_a_name_asks_who(finance: Any, policy: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        mark = len(texts(wire))
        await say(session, "I want to speak to the")
        await said_after(wire, mark, lambda t: t == WHO, 15)
        await asyncio.sleep(0.3)
        assert all(who == HOST for who, _ in says(wire)[mark:])  # nobody is handed the floor on a guess
        assert manager.session(session.session_id).floor.talking_to in (None, "advisor")
        mark = len(texts(wire))
        await say(session, "The Financial Analyst")
        await wait_for(lambda: any(who == "financial_analyst" for who, _ in says(wire)[mark:]), 15)
        no_loops(wire, voices)
    finally:
        await session.close()


# --- F127 (§11.45) the topic in plain words ---------------------------------------------------------------------------
def test_f127_the_topic_is_the_question_in_plain_words() -> None:
    assert boardroom.topic_words("Should we open an office in Dubai?") == "opening an office in Dubai"
    asked = "What should we decide about the hiring plan for Dubai?"
    assert boardroom.topic_words(asked) == "the hiring plan for Dubai"
    assert boardroom.topic_words("Should we hire two engineers in Dubai?") == "hiring two engineers in Dubai"
    assert boardroom.topic_words("Is it time to let the contractors go?") == "letting the contractors go"
    assert boardroom.topic_words("This hire") == ""  # a placeholder is never the topic


@pytest.mark.parametrize("policy", POLICIES)
async def test_f127_let_me_bring_in_the_team_names_the_question(finance: Any, policy: str) -> None:
    session, wire, _manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await until_concur(session, wire)
        lead = [t for t in texts(wire) if t.startswith("Let me bring in the team")]
        assert lead == ["Let me bring in the team on opening an office in Dubai."], lead
        no_loops(wire, voices)
    finally:
        await session.close()


# --- F128 an agent asked directly answers in a real sentence ----------------------------------------------------------
def lazy_prioritiser(messages: list[Any], tools: Any, schema: Any) -> str:
    """The local model's one-word answer for the Prioritiser (7 Dec: "OK.")."""
    system = str(messages[0].content) if messages else ""
    if "You are the Prioritiser" in system or "You are the Financial Analyst" in system:
        return "OK."
    return responder(messages, tools, schema)


@pytest.mark.parametrize("policy", POLICIES)
async def test_f128_an_agent_asked_directly_never_answers_just_ok(finance: Any, policy: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    manager.orchestrator.router.local = FakeProvider(default=lazy_prioritiser)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        for agent, ask in (("prioritiser", "What should we do first?"), ("financial_analyst", "What is our runway?")):
            name = "Prioritiser" if agent == "prioritiser" else "Financial Analyst"
            mark = len(texts(wire))
            await say(session, f"I want to speak to the {name}")
            # B2 A1: an absent agent joins with the Advisor's "<Name>, the <role>, has joined." (no line of its own)
            joined = joined_line(agent)
            await wait_for(lambda a=agent, m=mark, j=joined: any(w == a or t == j for w, t in says(wire)[m:]), 15)
            await asyncio.sleep(0.5)
            mark = len(texts(wire))
            await say(session, ask)
            await wait_for(lambda a=agent, m=mark: any(w == a for w, _ in says(wire)[m:]), 20)
            await asyncio.sleep(0.5)
            answers = [t for w, t in says(wire)[mark:] if w == agent and not t.startswith("Let me look at that")]
            assert answers and all(len(t.split()) >= 4 for t in answers), answers
        no_loops(wire, voices)
    finally:
        await session.close()


def test_f128_the_own_answer_comes_from_findings_then_says_what_it_needs(finance: Any) -> None:
    _session, _wire, manager, _voices = golden(finance)
    sid = manager.session(None).id
    assert manager.own_answer(sid, "librarian", "What did we decide?") == boardroom.NOTHING_BECAUSE["librarian"]


# --- F129 every seated agent speaks in the round ----------------------------------------------------------------------
def _agent(kind: str, name: str, text: str = "", status: str = "done") -> AgentResult:
    return AgentResult(agent_id=kind, type=kind, name=name, brief="", text=text, status=status)  # type: ignore[arg-type]


def test_f129_a_seated_agent_with_nothing_says_why_in_one_line() -> None:
    people = [_agent("financial_analyst", "Financial Analyst", "The office costs more than the pilot does.")]
    result = type("R", (), {})()
    result.agents = [
        *people,
        _agent("librarian", "Librarian"),
        _agent("prioritiser", "Prioritiser"),
        _agent("devils_advocate", "Devil's Advocate"),
        _agent("market_scout", "Market Scout", status="failed"),
        _agent("verifier", "Verifier"),
    ]
    silent = boardroom.silent_seats(result, people, challenged=False)
    assert [a.type for a in silent] == ["librarian", "market_scout", "devils_advocate", "prioritiser"] or {
        a.type for a in silent
    } == {"librarian", "market_scout", "devils_advocate", "prioritiser"}
    lines = {a.type: boardroom.nothing_because(a) for a in silent}
    assert lines["market_scout"] == boardroom.NOTHING_FAILED
    assert len(set(lines.values())) == len(lines)  # each in its own words
    assert "devils_advocate" not in {a.type for a in boardroom.silent_seats(result, people, challenged=True)}


@pytest.mark.parametrize("policy", POLICIES)
async def test_f129_every_seated_agent_presents_or_says_why_not(finance: Any, policy: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await until_concur(session, wire)
        spoken = says(wire)
        start = next(i for i, (_, t) in enumerate(spoken) if t.startswith("Our objective:"))
        end = next(i for i, (_, t) in enumerate(spoken) if t == boardroom.CONCUR_ASK)
        seated = set(manager.session(session.session_id).floor.roster)
        spoke = {who for who, _ in spoken[start:end]}
        assert seated and seated <= spoke, seated - spoke
        no_loops(wire, voices)
    finally:
        await session.close()


# --- F120 a caveat said once ------------------------------------------------------------------------------------------
def test_f120_a_caveat_in_other_words_is_not_said_again() -> None:
    fa = _agent(
        "financial_analyst",
        "Financial Analyst",
        "A small office costs more than the pilot. Costs only: no new revenue from this decision is assumed. "
        "Costs only; no new revenue is assumed.",
    )
    said = boardroom.statements(fa)
    assert said == [
        "A small office costs more than the pilot.",
        "Costs only: no new revenue from this decision is assumed.",
    ]
    assert boardroom.repeats("Costs only; no new revenue is assumed.", said)
    assert not boardroom.repeats("Rents in the free zone keep rising.", said)


# --- §11.41 cards are prompts, not scripts ----------------------------------------------------------------------------
def test_11_41_card_points_are_short_notes_never_read_out() -> None:
    sentence = "A full Dubai office is modelled at $30,000.00 up front and $32,347.24 a month (assumption, confirm)."
    fa = _agent("financial_analyst", "Financial Analyst", f"{sentence} Rents in the free zones keep rising this year.")
    card = boardroom.presenter_card(fa, sentence)
    assert card is not None
    for line in [card["headline"], *card["points"]]:
        assert not line.endswith(("\u2026", "..."))  # F158 (fix round 8): whole sentences, never cut
        assert boardroom._shared_run(line, sentence) is None, line


# --- F124 (§11.42) the owner's turn comes first -----------------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
async def test_f124_an_owner_turn_during_the_agenda_is_answered_before_the_next_agenda_line(
    finance: Any, policy: str
) -> None:
    session, wire, _manager, voices = golden(finance, policy)
    session.tts.ms_per_word = 150.0  # lines take time to play: the agenda is still being heard when the owner speaks
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, DUBAI)
        await said_after(wire, 0, lambda t: t.endswith("Want a deeper look? I can have the team work on it."), 15)
        await say(session, "Yes")
        await said_after(wire, 0, lambda t: t.endswith("Anyone else, or fewer?"), 15)
        await say(session, "That's fine")
        await said_after(wire, 0, lambda t: t.endswith("what do we know?"), 60)
        await asyncio.sleep(0.2)
        mark = len(wire.of("say"))
        await say(session, "You didn't take me to the boardroom")
        await wait_for(lambda: any(m["text"] == boardroom.CONCUR_ASK for m in wire.of("say")[mark:]), 90)
        after = [m for m in wire.of("say")[mark:]]
        first = after[0]
        assert first["speaker"] == HOST and first["kind"] == "", first  # the reply, never the agenda's next line
        assert first["text"] != meet.TO_BOARDROOM  # already there: never "Let's go to the boardroom."
        assert not any(m["text"].startswith(meet.TO_BOARDROOM) for m in after)
        no_loops(wire, voices)
    finally:
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
async def test_f124_an_agenda_line_queued_after_the_owner_spoke_still_waits_for_the_reply(
    finance: Any, policy: str
) -> None:
    """Windows CI (e53df13): on a slow machine the agenda's next lines are queued just after the owner's turn began
    (or resumed by "back to the Advisor" before the reply was said). They still wait until the owner is answered."""
    from app.voice.session import _Say

    session, wire, _manager, voices = golden(finance, policy)
    session.tts.ms_per_word = 150.0
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, DUBAI)
        await said_after(wire, 0, lambda t: t.endswith("Want a deeper look? I can have the team work on it."), 15)
        await say(session, "Yes")
        await said_after(wire, 0, lambda t: t.endswith("Anyone else, or fewer?"), 15)
        await say(session, "That's fine")
        await said_after(wire, 0, lambda t: t.endswith("what do we know?"), 60)
        await asyncio.sleep(0.2)
        hold = session._hold_for_owner
        late = "A late agenda line queued after the owner spoke."

        async def hold_then_queue_late() -> None:
            await hold()
            meeting_run = session.manager.session(session.session_id).floor.meeting
            session._says.put_nowait(_Say("answer", late, meeting_run, None, session.epoch, keep=True, kind="report"))
            await asyncio.sleep(3.0)  # a slow machine: the reply is worked out well after the late line is queued

        session._hold_for_owner = hold_then_queue_late
        mark = len(wire.of("say"))
        await say(session, "You didn't take me to the boardroom")
        await wait_for(lambda: any(m["kind"] and not m["intro"] for m in wire.of("say")[mark:]), 90)
        after = [m for m in wire.of("say")[mark:] if not m["intro"]]
        assert after[0]["text"] != late, [m["text"] for m in after[:3]]  # the reply first, then the agenda
        first = [(m["speaker"], m["text"][:40], m["kind"]) for m in after[:3]]
        assert after[0]["speaker"] == HOST and after[0]["kind"] == "", first
        no_loops(wire, voices)
    finally:
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
async def test_f124_after_a_question_to_the_owner_the_room_waits(finance: Any, policy: str) -> None:
    session, wire, _manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await until_concur(session, wire)
        asked = session._owner_asked
        assert asked is not None  # the room waits for the owner's answer to "Do you agree…?"
        late = session._Say if hasattr(session, "_Say") else None
        del late
        from app.voice.session import _Say

        stale = _Say("conversation", "A late line.", None, None, session.epoch, keep=True)
        assert session._waits_for_owner(stale)  # anything else waits for the owner (or 8 s)
        mark = len(texts(wire))
        await say(session, "I agree")
        await said_after(wire, mark, lambda t: t == boardroom.DECIDE_ASK, 30)
        no_loops(wire, voices)
    finally:
        await session.close()


# --- F125 (§11.43) close means close ----------------------------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
async def test_f125_a_second_meeting_closed_while_its_team_works(finance: Any, policy: str) -> None:
    """The second meeting is closed while its team still works: its summary and memo never reuse the first meeting's
    findings, and nothing is said after "Thank you, everyone." when the team finishes later."""
    session, wire, manager, _voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        await say(session, "Close the meeting")
        await said_after(wire, 0, lambda t: t.endswith(boardroom.CLOSE_ASK), 15)
        first_summary = next(t for t in texts(wire) if t.endswith(boardroom.CLOSE_ASK))
        assert "The leading option is" in first_summary  # B3-fix item 8
        await say(session, "Keep it open")
        await said_after(wire, 0, lambda t: t.endswith(boardroom.THANKS), 15)
        slow = asyncio.Event()
        original = manager.orchestrator.router.local

        class Slow(FakeProvider):
            async def _complete(self, messages: Any, tools: Any, json_schema: Any) -> Any:
                if json_schema is None:
                    await slow.wait()  # the agents' research waits; planning and understanding do not
                return await original._complete(messages, tools, json_schema)

        manager.orchestrator.router.local = Slow()
        mark = len(texts(wire))
        await say(session, "Should we hire two engineers in Dubai?")
        # B3 A3: Dubai was kept open, so she asks first whether this picks it up; it is new
        await said_after(wire, mark, lambda t: t.endswith("Pick that up, or is this new?"), 15)
        await say(session, "It's new.")
        await said_after(wire, mark, lambda t: t.endswith("Want a deeper look? I can have the team work on it."), 15)
        await say(session, "Yes")
        await said_after(wire, mark, lambda t: t.endswith("Anyone else, or fewer?"), 15)
        await say(session, "That's fine")
        await wait_for(lambda: manager.session(session.session_id).floor.in_meeting, 15)
        await asyncio.sleep(0.5)
        await say(session, "Close the meeting")
        await said_after(wire, mark, lambda t: t.endswith(boardroom.CLOSE_ASK), 15)
        summary = [t for t in texts(wire)[mark:] if t.endswith(boardroom.CLOSE_ASK)][-1]
        assert "The team found" not in summary and "The leading option is" not in summary, (
            summary
        )  # never the first meeting's findings
        await say(session, "Write the memo")
        await said_after(wire, mark, lambda t: t.endswith(boardroom.THANKS), 15)
        assert not [t for t in texts(wire)[mark:] if t.startswith("Writing the memo")]  # no memo of the first one
        thanks = len(texts(wire))
        slow.set()  # the team finishes after the close
        await asyncio.sleep(2.0)
        assert texts(wire)[thanks:] == [], texts(wire)[thanks:]  # §11.43: nothing after "Thank you, everyone."
    finally:
        await session.close()


# --- F122 every recovery logs the full exception and traceback at ERROR -----------------------------------------------
def test_f122_a_console_that_cannot_encode_still_logs_the_error(tmp_path: Any, monkeypatch: Any) -> None:
    import io
    import sys

    from loguru import logger

    from app.logging_setup import configure_logging

    raw = io.BytesIO()
    console = io.TextIOWrapper(raw, encoding="cp1252", errors="strict", write_through=True)
    monkeypatch.setattr(sys, "stderr", console)
    log = tmp_path / "logs" / "backend.log"
    configure_logging("INFO", log)
    try:
        raise RuntimeError("Sorry, I lost my thread… ₹30 lakh")
    except RuntimeError as exc:
        logger.opt(exception=exc).error("Owner turn failed ({}): the Advisor says the recovery line", exc)
    console.flush()
    out = raw.getvalue().decode("cp1252")
    assert "Owner turn failed" in out and "Traceback" in out  # never lost on the console
    text = log.read_text(encoding="utf-8")
    assert "Owner turn failed" in text and "₹30 lakh" in text and "Traceback" in text
    configure_logging("INFO")


async def test_f122_the_recovery_line_comes_with_an_error_and_its_traceback(finance: Any) -> None:
    from loguru import logger

    _session, _wire, manager, _voices = golden(finance)
    records: list[Any] = []
    sink = logger.add(lambda m: records.append(m.record), level="ERROR")

    async def broken(*_: Any, **__: Any) -> Any:
        raise KeyError("label")

    manager.owner_turn = broken  # type: ignore[method-assign]  # B1: the turn step's model path (was _owner_turn)
    try:
        outcome = await manager.turn(None, "How is it going?")
    finally:
        logger.remove(sink)
    assert outcome.reply == manager.RECOVERY
    assert records and records[0]["level"].name == "ERROR" and records[0]["exception"] is not None


# --- F121: the usage-limit switch is announced once and the turn is still answered ----------------------------------
async def test_f121_how_is_it_going_after_the_limit_gets_the_switch_once_and_an_answer(finance: Any) -> None:
    from app.conversation.manager import LIMIT_SWITCH, MEETING_GOING

    session, wire, manager, _voices = golden(finance, "always")
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        await asyncio.sleep(1.0)
        manager.orchestrator.router.cloud_allowed = True
        manager._usage_limit("groq")  # the turn's own model call hit the per-minute limit
        mark = len(texts(wire))
        runs = len(manager.orchestrator.runs)
        await say(session, "How is it going?")
        switch = LIMIT_SWITCH.format(provider="Groq")
        await said_after(wire, mark, lambda t: t.startswith(MEETING_GOING.split("{")[0]), 10)
        await said_after(wire, mark, lambda t: t == switch, 10)
        assert sum(1 for t in texts(wire) if t == switch) == 1
        assert len(manager.orchestrator.runs) == runs  # no new team on "How is it going?"
        assert "On it." not in texts(wire)[mark:]
    finally:
        await session.close()


def test_f128_a_bare_ok_is_never_kept_or_repeated_as_a_finding(tmp_path: Any) -> None:
    from types import SimpleNamespace

    from app.conversation.manager import _finding
    from app.knowledge.brains import AgentBrain, remember_result

    vault = SimpleNamespace(root=tmp_path, settings=None)
    brain = AgentBrain(tmp_path, "devils_advocate")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("app.knowledge.brains.enabled", lambda v: True)
        mp.setattr(AgentBrain, "of", staticmethod(lambda v, a: brain))
        dubai = "Should we open an office in Dubai?"
        remember_result(vault, "devils_advocate", dubai, SimpleNamespace(text="OK.", citations=[]))
    assert not brain.found()
    assert _finding("OK. Sources: the books") == "OK."


def test_f125_a_bare_ok_is_never_summed_up_as_what_the_team_found(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    monkeypatch.setattr(boardroom, "summarise", lambda result: SimpleNamespace(lead=["OK."]))
    monkeypatch.setattr(boardroom, "leading_option", lambda result: None)
    lines = boardroom.closing_summary(SimpleNamespace(verification=None, assumptions_to_confirm=0))
    assert not any(line.startswith("The team found that") for line in lines)


def test_f120_the_findings_round_never_repeats_a_sentence_another_agent_reported() -> None:
    from types import SimpleNamespace

    from app.agents.decision_frame import COSTS_ONLY

    caveat = COSTS_ONLY  # fix round 8 (F120): the app's caveat; a model's restatement never reaches the round

    def agent(kind: str, name: str, text: str) -> Any:
        return SimpleNamespace(type=kind, name=name, status="done", text=text, summary=text, figures=[], citations=[])

    people = [
        agent("librarian", "Librarian", caveat),
        agent("regulatory_tax", "Regulatory & Tax", f"{caveat} Check the licence rules with an adviser first."),
    ]
    advocate = agent("devils_advocate", "Devil's Advocate", caveat)
    frame = SimpleNamespace(subject="Dubai office", currency="USD", options=[])
    result = SimpleNamespace(agents=[*people, advocate], decision_frame=frame, status="done", verification=None)
    lines = boardroom.agenda_lines(result, open_line=False)
    said = [line.text for line in lines if line.speaker != HOST]
    assert sum(caveat in t for t in said) == 1, said
    assert any(line.speaker == "devils_advocate" for line in lines)  # F129: it still speaks in the round


def test_f128_an_agent_that_said_why_it_has_nothing_never_says_the_same_line_again(finance: Any) -> None:
    _session, _wire, manager, _voices = golden(finance, "always")
    sid = manager.session(None).id
    nothing = boardroom.NOTHING_BECAUSE["devils_advocate"]
    assert manager.own_answer(sid, "devils_advocate", "Your take?") == nothing
    record = SimpleNamespace(talk=[SimpleNamespace(speaker="devils_advocate", text=nothing)])
    manager.meeting_record = lambda session_id: record
    assert manager.own_answer(sid, "devils_advocate", "Your take?") == boardroom.NOTHING_NEW
