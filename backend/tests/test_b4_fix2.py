"""B4-fix2: the founder's second Windows re-test, 29-30 Dec 2026 (HANDOVER, F6 and F16-F26).

Every test here failed on the code he tested (c91e17e). Fakes only: no model, GPU, network, sound card or Windows."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.llm.fake import FakeProvider
from app.llm.local_openai import LocalOpenAIProvider
from app.llm.ollama import OllamaProvider
from tests.test_m7g2b import finance as finance_fixture

finance = finance_fixture


# --- F17: Lite mode by itself while the chat model shares the graphics card -----------------------------------------
@pytest.mark.parametrize(
    ("local", "cloud", "expected"),
    [
        (LocalOpenAIProvider("http://127.0.0.1:47831/v1", "qwen4"), False, True),
        (OllamaProvider("http://localhost:11434", "qwen3:8b"), False, True),
        (OllamaProvider("http://ollama.example.org:11434", "qwen3:8b"), False, False),  # not on this PC
        (LocalOpenAIProvider("http://127.0.0.1:47831/v1", "qwen4"), True, False),  # she speaks through the cloud
    ],
)
def test_f17_health_says_when_the_chat_model_runs_on_this_pc(
    make_client: Any, local: Any, cloud: bool, expected: bool
) -> None:
    client = make_client([])
    router = client.app.state.orchestrator.router
    router.local = local
    if cloud:
        far = FakeProvider(name="groq", model="far")
        far.is_cloud = True
        router.cloud, router.cloud_allowed, router.pool, router.ledger = far, True, None, None
    assert client.get("/api/health").json()["chat_on_this_pc"] is expected


# --- F18: the pick-up loop -------------------------------------------------------------------------------------------
POP_UP = "Can we do a pop-up store at a trade fair in Dubai?"


async def _two_dubai(finance: Any, folder: Path) -> tuple[Any, Any, Any, Any, Any]:
    """His Home on 29 Dec: "Dubai office (3)" was discussed and kept open; "Dubai office (4)" is newer and was never
    discussed. (session, wire, manager, third, fourth)"""
    from tests.test_b4b import _kept

    session, wire, manager, third = await _kept(finance, folder)
    manager.converse = True
    third.title = "Dubai office (3)"
    manager.threads.save(third, touch=False, retitle=True)
    fourth = manager.threads.create("Should we open an office in Dubai?", ["financial_analyst"])
    fourth.title, fourth.status, fourth.updated = "Dubai office (4)", "kept", "2099-01-01T09:00:00+00:00"
    manager.threads.save(fourth, touch=False, retitle=True)
    return session, wire, manager, third, fourth


async def _said(session: Any, wire: Any, text: str) -> str:
    from tests.test_b4b import _say

    return " ".join(line for _who, line in await _say(session, wire, text))


async def _asks_about_it(session: Any, wire: Any) -> str:
    """His pop-up store question on Home, explored until she asks "Pick that up, or is this new?"."""
    said = ""
    for words in (POP_UP, "Our clients there keep asking for it", "We'd want it running before March"):
        said = await _said(session, wire, words)
        if "is this new?" in said:
            return said
    raise AssertionError(f"she never asked about the thread: {said}")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "words",
    ["Okay. Pick Dubai office.", "You picked it back up", "Pick that.", "That one.", "Pick it up", "Yes, pick it up."],
)
@pytest.mark.parametrize("asked_by", ["her question", "Home"])
async def test_f18_every_way_he_picked_it_up_picks_it_up(
    finance: Any, tmp_path: Path, words: str, asked_by: str
) -> None:
    from tests.test_b4b import _kept

    session, wire, manager, _thread = await _kept(finance, tmp_path)
    manager.converse = True
    try:
        if asked_by == "Home":
            assert manager.greeting_thread(session.session_id)
        else:
            await _asks_about_it(session, wire)
        said = await _said(session, wire, words)
        assert "Back to Dubai office:" in said, said
    finally:
        await session.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "words",
    [
        "This is something which came up to my mind.",
        "It's a new direction",
        "Something new",
        "No, this just came to mind",
    ],
)
async def test_f18_something_new_is_a_new_thread_with_his_question_and_she_never_asks_again(
    finance: Any, tmp_path: Path, words: str
) -> None:
    from tests.test_b4b import _kept

    session, wire, manager, thread = await _kept(finance, tmp_path)
    manager.converse = True
    try:
        await _asks_about_it(session, wire)
        said = await _said(session, wire, words)
        assert said.startswith("Okay, a new discussion: "), said
        state = manager.session(session.session_id)
        assert state.floor.pending is not None and "pop-up store" in state.floor.pending.question
        assert state.thread_id != thread.id
        said = await _said(session, wire, "Should we rent a stand at the trade fair in Dubai for the pop-up store?")
        assert "is this new?" not in said and "something new?" not in said, said
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_f18_an_unclear_answer_and_his_question_is_still_there(finance: Any, tmp_path: Path) -> None:
    """B4-fix3 F18 (31 Dec: "ask once at most"): an unclear answer is never asked again; she says what she does, and his
    question is a new discussion (never lost)."""
    from tests.test_b4b import _kept

    session, wire, manager, _thread = await _kept(finance, tmp_path)
    manager.converse = True
    try:
        await _asks_about_it(session, wire)
        first = await _said(session, wire, "The local customers keep asking")
        assert first.startswith("I'll leave Dubai office open. Okay, a new discussion: "), first
        assert "something new?" not in first
        pending = manager.session(session.session_id).floor.pending
        assert pending is not None and "pop-up store" in pending.question
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_f18_his_words_before_something_new_are_kept_after_homes_offer(finance: Any, tmp_path: Path) -> None:
    from tests.test_b4b import _kept

    session, wire, manager, _thread = await _kept(finance, tmp_path)
    manager.converse = True
    try:
        manager.greeting_thread(session.session_id)
        assert "something new?" in await _said(session, wire, "A pop-up store at a trade fair in Dubai")
        said = await _said(session, wire, "This is something which came up to my mind")
        assert "What's on your mind?" not in said and "pick" not in said.lower(), said
        state = manager.session(session.session_id)
        kept = [*state.context, state.floor.pending.question if state.floor.pending else ""]
        assert any("pop-up store" in x for x in kept), (said, kept)
    finally:
        await session.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("words", "title"),
    [
        ("Pick Dubai office.", "Dubai office (4)"),
        ("Pick up number three", "Dubai office (3)"),
        ("Dubai office 3, please", "Dubai office (3)"),
        ("The fourth one", "Dubai office (4)"),
    ],
)
async def test_f18_three_and_four_are_never_confused(finance: Any, tmp_path: Path, words: str, title: str) -> None:
    """Home offered (4); his next question was asked about against (3)."""
    session, wire, manager, _third, _fourth = await _two_dubai(finance, tmp_path)
    try:
        assert "Dubai office (4)" in manager.greeting_thread(session.session_id)
        asked = await _asks_about_it(session, wire)
        assert "Dubai office (4)" in asked and "(3)" not in asked, asked
        said = await _said(session, wire, words)
        thread = manager.threads.get(manager.session(session.session_id).thread_id)
        assert thread is not None and thread.title == title, said
    finally:
        await session.close()


@pytest.mark.parametrize(
    "words",
    [
        "What about a pop-up store at a trade fair in Dubai?",
        "Should we have a pop-up store at a trade fair in Dubai?",
        "How about a pop-up store at a trade fair in Dubai",
    ],
)
def test_f18_his_question_passes_the_one_door(words: str) -> None:
    from app.conversation.decision_text import clean

    said = clean(words)
    assert said.startswith("Should we ") and said.endswith("a pop-up store at a trade fair in Dubai?"), said


# --- F24: the team works on the current charter ----------------------------------------------------------------------
PART_TIME_CFO = "Should we hire a part-time CFO?"
FULL_TIME = "11,423.62"  # the average loaded cost of a full-time person, in the demo books


@pytest.fixture
def books(loaded_db: Any) -> Any:
    from app.engine.metrics import MetricsEngine
    from app.engine.scenario import ScenarioEngine

    return SimpleNamespace(db=loaded_db, metrics=MetricsEngine(loaded_db), scenario=ScenarioEngine(loaded_db))


def _said_options(frame: Any) -> str:
    from app.voice import boardroom

    result = SimpleNamespace(decision_frame=frame, agents=[], verification=None, assumptions_to_confirm=0)
    [line] = boardroom.options_lines(result)
    return f"{line.text} {line.spoken} {boardroom.options_so_far(result)}"


def _frame_of(books: Any, message: str) -> Any:
    from app.agents.decision_frame import build_frame
    from app.agents.tools import ToolContext

    return build_frame(message, ToolContext(finance=books, vault=None))


@pytest.mark.parametrize(
    "words", [PART_TIME_CFO, "Should we hire a fractional CFO?", "Should we hire a CFO part time?"]
)
def test_f24_a_part_time_hire_is_never_priced_as_a_full_time_one(books: Any, words: str) -> None:
    frame = _frame_of(books, words)
    assert FULL_TIME not in frame.model_dump_json() and "11423.62" not in frame.model_dump_json()
    said = _said_options(frame)
    assert "11" not in said and "not priced yet" in said, said
    assert "Hire 1 as asked" not in said and "Part-time CFO, as asked: not priced yet" in said, said
    assert "part-time" in frame.for_agents().lower() and "not priced" in frame.for_agents().lower()
    assert frame.questions and "week" in frame.questions[0]


@pytest.mark.parametrize(
    ("words", "monthly"),
    [
        ("Should we hire a part-time CFO for two days a week?", round(11423.62 * 2 / 5, 2)),
        ("Should we hire a part-time CFO at $4,000 a month?", 4000.0),
    ],
)
def test_f24_a_part_time_hire_is_priced_from_what_he_said(books: Any, words: str, monthly: float) -> None:
    frame = _frame_of(books, words)
    asked = next(o for o in frame.options if o.is_full)
    assert asked.modelled and asked.monthly == pytest.approx(monthly, abs=0.02) and asked.one_off == 0
    assert (asked.runway_change_months or 0) < 0


def test_f24_an_unpriced_option_is_never_free(books: Any) -> None:
    said = _said_options(_frame_of(books, "Should we hire a CFO?"))
    contractor = said.split("A contractor", 1)[1].split(";", 1)[0]
    assert "not priced yet" in contractor and "no new cost" not in contractor and "runway" not in contractor, said


def test_f24_old_findings_are_background_without_their_figures(tmp_path: Path) -> None:
    from datetime import date

    from app.knowledge.brains import AgentBrain

    brain = AgentBrain(tmp_path, "librarian")
    brain.add_found("Should we hire a CFO?", f"A CFO costs ${FULL_TIME} a month.", [], date(2026, 12, 20))
    brain.add_found(PART_TIME_CFO, "Two advisers offered $3,000.00 a month.", [], date(2026, 12, 28))
    block = brain.prompt_block(PART_TIME_CFO)
    assert FULL_TIME not in block and "$3,000.00" in block, block
    old = block.index("Should we hire a CFO?")
    assert "background" in block[:old].lower() and block.index("$3,000.00") < old


def test_f24_a_vault_search_leaves_out_findings_on_another_question(tmp_path: Path) -> None:
    from datetime import date

    from app.agents.tools import ToolContext, _search_vault
    from app.knowledge.brains import AgentBrain
    from tests.test_past_decisions import make_vault

    vault = make_vault(tmp_path / "vault")
    brain = AgentBrain(tmp_path / "vault", "librarian")
    brain.add_found("Should we hire a CFO?", f"A CFO costs ${FULL_TIME} a month.", [], date(2026, 12, 20))
    brain.add_found(PART_TIME_CFO, "Two advisers offered $3,000.00 a month.", [], date(2026, 12, 28))
    vault.index.refresh(["agents/librarian/found.md"], dense=False)
    ctx = ToolContext(finance=None, vault=vault, charter=PART_TIME_CFO)
    outcome = _search_vault(ctx, {"query": "CFO cost a month", "k": 6})
    assert FULL_TIME not in str(outcome.content) and "$3,000.00" in str(outcome.content), outcome.content
    assert all(f.value != 11423.62 for f in outcome.facts)


# --- F22: a failed agent is tried once more, and nobody is promised and forgotten -------------------------------------
def _hire_team(finance: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answers: dict[str, list[Any]]) -> Any:
    """A team run on a hire, where each agent's successive tries give `answers` (an exception: that try breaks)."""
    from app.agents.runtime import AgentResult, AgentRunner
    from app.llm.fake import FakeProvider
    from tests.test_decision_frame import orchestrator
    from tests.test_past_decisions import make_vault

    tried: dict[str, int] = {}

    async def run(self: Any, inst: Any, message: str, upstream: Any = None, frame: Any = None) -> AgentResult:
        n = tried[inst.type] = tried.get(inst.type, 0) + 1
        said = answers.get(inst.type, ["Payroll was $68,541.72 last month."])
        said = said[min(n, len(said)) - 1]
        if isinstance(said, Exception):
            raise said
        return AgentResult(agent_id=inst.id, type=inst.type, name=inst.name, brief=inst.brief, text=said)

    monkeypatch.setattr(AgentRunner, "run", run)
    return orchestrator(FakeProvider(), finance, make_vault(tmp_path / "vault")), tried


async def test_f22_a_failed_agent_is_tried_once_more(
    finance: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = {"financial_analyst": [RuntimeError("HTTP 500"), "Runway is 9.9 months."], "librarian": ["", "OK."]}
    team, tried = _hire_team(finance, tmp_path, monkeypatch, answers)
    run = team.start("Should we hire a CFO?")
    await run.task
    by_type = {a.type: a for a in run.result.agents}
    assert tried["financial_analyst"] == 2 and by_type["financial_analyst"].text == "Runway is 9.9 months."
    assert by_type["financial_analyst"].status == "done"
    assert tried["librarian"] == 2  # an empty answer is a failure too, and it is tried once, not for ever


@pytest.mark.parametrize("reporting", [0, 1, 2])
def test_f22_every_seat_speaks_and_the_round_ends_on_her_question(books: Any, reporting: int) -> None:
    from app.voice import boardroom

    texts = ["Payroll was $68,541.72 last month.", "The CFO search was parked in October."]
    seats = [("financial_analyst", "Financial Analyst"), ("librarian", "Librarian")]
    agents = [
        SimpleNamespace(
            type=kind,
            name=name,
            status="done" if i % 2 == 0 else "failed",
            artifacts=[],
            citations=[],
            text=texts[i] if i < reporting else "",
            error=None,
        )
        for i, (kind, name) in enumerate(seats)
    ]
    if reporting == 2:
        agents[1].status = "done"
    result = SimpleNamespace(
        status="done", agents=agents, decision_frame=_frame_of(books, "Should we hire a CFO?"), verification=None,
        assumptions_to_confirm=0, answer="",
    )  # fmt: skip
    lines = boardroom.with_missing(boardroom.agenda_lines(result, objective="Should we hire a CFO?"), result)
    assert lines and lines[-1].text == boardroom.CONCUR_ASK
    assert {"financial_analyst", "librarian"} <= {line.speaker for line in lines}
    assert not any("come back to" in line.text for line in lines), [line.text for line in lines]


# --- F26: who is asked answers, as itself; F23: "the people" is the whole team; F25: "restart the discussion" ---------
async def _in_the_meeting(finance: Any, said: str, wait_s: float = 8.0) -> tuple[list[tuple[str, str]], Any, Any]:
    """An open meeting, Leo has the floor; the owner says `said`: what is said back, by whom, and the session."""
    import asyncio

    from tests.test_b3_fix3 import _meeting_with_leo
    from tests.test_meeting_golden import say, says

    session, wire, manager = await _meeting_with_leo(finance)
    try:
        mark = len(says(wire))
        await say(session, said)
        for _ in range(int(wait_s * 10)):
            await asyncio.sleep(0.1)
            if len(says(wire)) > mark and not session._busy():
                break
        lines = list(says(wire)[mark:])
        # the fake page never says what it has played, so the meeting's own lines come again after the reply: left out
        # (her Home line "So the question is whether …" came first there until B4-fix6: never said in the room now)
        agenda = ("So the question is whether", "Everything runs locally on our server.")
        again = next((i for i, (_, t) in enumerate(lines) if t.startswith(agenda)), len(lines))
        return lines[:again], manager.session(session.session_id), manager
    finally:
        await session.close()


async def test_f26_do_you_have_one_is_for_the_agent_he_selected(finance: Any) -> None:
    """B4-fix3 F26 (founder, 31 Dec): with an agent's seat selected "Do you have a recruitment manager?" is that agent's
    (it was hers after 30 Dec); only a question about her team stays hers."""
    lines, _, _ = await _in_the_meeting(finance, "Do you have a recruitment manager?")
    assert {who for who, _ in lines} == {"market_scout"}, lines


async def test_f26_a_question_for_the_host_goes_to_the_host(finance: Any) -> None:
    lines, _, _ = await _in_the_meeting(finance, "Is there a recruitment manager on your team?")
    assert {who for who, _ in lines} == {"advisor"}, lines
    assert lines[0][1].startswith("We don't have a recruitment manager. Priya covers hiring"), lines


@pytest.mark.parametrize("said", ["What is your name?", "Leo, what is your name?"])
async def test_f26_an_agent_knows_its_own_name(finance: Any, said: str) -> None:
    lines, _, _ = await _in_the_meeting(finance, said)
    assert lines == [("market_scout", "I'm Leo, Market Scout.")], lines


def test_f26_every_agent_is_told_its_name_and_the_others() -> None:
    from app.agents import role_cards

    block = role_cards.prompt_block("people_ops")
    assert "Your name is Priya" in block and "Meera" in block and "George" in block


@pytest.mark.parametrize(
    ("agent", "text", "kept"),
    [
        (
            "people_ops",
            "I don't have a Priya on my team. A CFO search takes a quarter.",
            "A CFO search takes a quarter.",
        ),
        ("financial_analyst", "George and Emma haven't landed yet. Runway is 9.9 months.", "Runway is 9.9 months."),
        ("people_ops", "I'm Priya. George has the figures.", "I'm Priya. George has the figures."),
    ],
)
def test_f26_an_agent_never_speaks_of_itself_as_someone_else(agent: str, text: str, kept: str) -> None:
    from app.agents.role_cards import as_itself

    assert as_itself(text, agent) == kept


async def test_f26_georges_verdict_is_only_georges(finance: Any) -> None:
    """29 Dec: Priya said "Yes, we have the money for hire 1 as asked" (George's line)."""
    from tests.test_b3_fix3 import _meeting_with_leo

    session, _, manager = await _meeting_with_leo(finance)
    try:
        asked = "Do we have the money for a remote rep?"
        sid = session.session_id
        priya = [
            manager.own_answer(sid, "people_ops", asked),
            *manager.straight_answer(sid, "people_ops", asked, ["OK."]),
        ]
        assert not any("have the money for" in x or "$" in x for x in priya), priya
        assert "George" in priya[0]
        assert "one remote rep" in manager.straight_answer(sid, "financial_analyst", asked, ["OK."])[0]
    finally:
        await session.close()


@pytest.mark.parametrize(
    "said", ["I need to hear from the people.", "I would like to hear from the team.", "What does everyone think?"]
)
async def test_f23_the_people_are_the_whole_team(finance: Any, said: str) -> None:
    lines, _, _ = await _in_the_meeting(finance, said)
    seats = {who for who, _ in lines}
    assert {"advisor", "financial_analyst", "librarian", "market_scout"} <= seats, lines
    assert "people_ops" not in seats and not any("joining" in t for _, t in lines), lines
    assert len({t for _, t in lines}) == len(lines)


async def test_f25_restart_the_discussion_restarts_it(finance: Any) -> None:
    said = "Can you restart the discussion on opening a Dubai office?"
    lines, session, manager = await _in_the_meeting(finance, said)
    assert lines and all(who == "advisor" for who, _ in lines[:1]), lines
    run = manager.orchestrator.runs[session.run_id]
    assert "Dubai" in run.message and run.message.startswith("Should we"), run.message
    assert not any("focus on" in t or "Do you want" in t for _, t in lines), lines


@pytest.mark.parametrize(
    "raw",
    ["Should we can the team look at a CFO option?", "Yeah. Can the team look at a CFO option?",
     "whether to can the team look at a CFO option"],
)  # fmt: skip
def test_f25_a_request_is_never_the_question(raw: str) -> None:
    from app.conversation.decision_text import clean

    assert clean(raw) == ""


@pytest.mark.parametrize(
    "said", ["", "This flags points to verify with a qualified adviser; it is not legal or tax advice."]
)
def test_f22_arjun_says_what_to_check(books: Any, said: str) -> None:
    """29 Dec: his tax answer was only "verify with a qualified adviser"."""
    from app.agents.registry import REGISTRY
    from app.agents.runtime import AgentInstance, AgentResult, AgentRunner
    from app.voice import boardroom

    runner = AgentRunner.__new__(AgentRunner)
    runner.frame = _frame_of(books, PART_TIME_CFO)
    inst = AgentInstance(id="a1", type="regulatory_tax", name="Regulatory & Tax", brief="tax")
    result = AgentResult(agent_id="a1", type="regulatory_tax", name="Regulatory & Tax", brief="tax", text=said)
    runner._finish_specialist(REGISTRY["regulatory_tax"], inst, result)
    heard = " ".join(boardroom.finding(result))
    assert "payroll" in heard and "employee" in heard, result.text
    assert "adviser" not in heard and "not legal or tax advice" in result.text


async def test_f22_arjun_asked_alone_says_what_to_check_once(finance: Any) -> None:
    """The simulator (f173_same_agent): two questions to him got the same two sentences."""
    from tests.test_b3_fix3 import _meeting_with_leo

    voice, _wire, manager = await _meeting_with_leo(finance)
    try:
        manager.orchestrator.runs[manager.session(voice.session_id).floor.meeting].result.agents = []
        first, second = (
            manager.own_answer(voice.session_id, "regulatory_tax", asked)
            for asked in ("Which licences do we need?", "Which of those costs the most?")
        )
        assert "licence" in first and "tax" in first and "adviser" not in first, first
        assert second and second != first and "licence and registration" not in second, second
    finally:
        await voice.close()


@pytest.mark.parametrize("fails", [False, True])
async def test_f22_a_named_agent_who_is_not_at_the_table_always_answers(finance: Any, fails: bool) -> None:
    """ "Victor, what's your take?" in the CFO meeting got no answer: Victor was not in that team."""
    from app.conversation.manager import DEEPER
    from app.voice.boardroom import CONCUR_ASK, FAILED_ALONE
    from tests.test_fix_round11 import settled
    from tests.test_meeting_golden import golden, said_after, say, says
    from tests.test_voice_round2 import wait_for

    voice, wire, manager, _voices = golden(finance)
    await voice.start()
    try:
        for words, then in (
            ("Should we hire a part-time CFO?", DEEPER),
            ("Yes", "Anyone else, or fewer?"),
            ("That's fine", CONCUR_ASK),
        ):
            await say(voice, words)
            await said_after(wire, 0, lambda t, end=then: t.endswith(end), 30)
        await settled(wire, voice)
        state = manager.session(voice.session_id)
        assert "devils_advocate" not in (state.floor.seats() or [])
        if fails:
            manager.dev_agent("devils_advocate", 0.0, True)
        at = len(says(wire))
        await say(voice, "Victor, what's your take?")
        await wait_for(lambda: any(who == "devils_advocate" for who, _ in says(wire)[at:]))
        await settled(wire, voice)
        his = [text for who, text in says(wire)[at:] if who == "devils_advocate"]
        assert his and (his == [FAILED_ALONE]) is fails, says(wire)[at:]
        assert "devils_advocate" in state.floor.seats()
    finally:
        await voice.close()


# --- F20: raw or error text is never kept, never summed up; the table's topic is repaired ----------------------------
RAW = "The 17th of December 2026 · Should we go ahead with sorry, I didn't follow that."


def test_f20_raw_text_is_never_filed_and_is_taken_out_of_a_finding(tmp_path: Path) -> None:
    from app.knowledge import brains

    vault = SimpleNamespace(vault=SimpleNamespace(root=tmp_path), brains_enabled=True)
    only = SimpleNamespace(text=RAW, citations=[], verified=True)
    brains.remember_result(vault, "librarian", "Should we hire a CFO?", only)
    part = SimpleNamespace(text=f"{RAW} The CFO search was parked in October.", citations=[], verified=True)
    brains.remember_result(vault, "librarian", "Should we hire a CFO?", part)
    kept = (tmp_path / "agents" / "librarian" / "found.md").read_text(encoding="utf-8")
    assert "didn't follow" not in kept and kept.count("\n## ") == 1 and "parked in October" in kept


def test_f20_raw_text_is_never_said_or_summed_up(books: Any) -> None:
    from app.agents.runtime import AgentResult
    from app.voice import boardroom
    from app.voice.spoken import summarise

    def agent(kind: str, text: str) -> AgentResult:
        return AgentResult(agent_id=kind, type=kind, name=kind, brief="", text=text)

    result = SimpleNamespace(
        status="done", answer=f"{RAW} We should wait.", decision_frame=_frame_of(books, "Should we hire a CFO?"),
        agents=[agent("librarian", RAW), agent("people_ops", "A CFO search takes about a quarter to finish.")],
        metrics=[], cash_risk=None, verification=None, assumptions_to_confirm=0,
    )  # fmt: skip
    assert boardroom.finding(result.agents[0]) == []
    said = " ".join([*boardroom.closing_summary(result), *summarise(result).lead])
    assert "follow" not in said and "17th of December" not in said, said


def test_f20_the_clean_up_finds_raw_text_inside_a_finding(tmp_path: Path) -> None:
    from datetime import date

    from app.knowledge import brain_cleanup
    from app.knowledge.brains import AgentBrain

    for agent in ("librarian", "devils_advocate"):
        brain = AgentBrain(tmp_path / "vault", agent)
        brain.add_found("Should we hire a CFO?", RAW, [], date(2026, 12, 29))
        brain.add_found("Should we hire a CFO?", "The CFO search was parked in October.", [], date(2026, 12, 29))
        assert not any("follow" in s.text for s in brain.found())  # never read either, before the clean-up
    bad = brain_cleanup.bad_entries(tmp_path / "vault")
    assert [(e.agent, e.decision) for e in bad] == [("devils_advocate", ""), ("librarian", "")]
    done = brain_cleanup.apply(tmp_path / "vault", tmp_path / "quarantine", bad)
    assert done.moved == 2
    for agent in ("librarian", "devils_advocate"):
        left = (tmp_path / "vault" / "agents" / agent / "found.md").read_text(encoding="utf-8")
        assert "follow" not in left and "parked in October" in left


def test_f20_the_startup_repair_fixes_the_tables_topic(tmp_path: Path) -> None:
    """The title had been repaired before; the question, the saved result and its frame still held the raw words."""
    from app.conversation.threads import ThreadStore, TopicThread

    raw = "Should we go ahead with it's a local market there?"
    store = ThreadStore(tmp_path)
    thread = TopicThread(title="Dubai office", question=raw)
    thread.intent.what = "Should we open an office in Dubai?"
    thread.result = {"message": raw, "decision_frame": {"message": raw, "subject": "Go ahead with it's a local market"}}
    thread.plan = {"frame": {"message": raw, "subject": "Go ahead with it's a local market"}}
    store.save(thread, touch=False, retitle=True)
    ThreadStore(tmp_path).repair_titles()
    mended = ThreadStore(tmp_path).all()[0]
    assert "it's a local" not in mended.model_dump_json(), mended.model_dump_json()
    assert mended.question == "Should we open an office in Dubai?" and mended.title == "Dubai office"
    assert mended.result["decision_frame"]["subject"] and "Dubai" in mended.result["message"]


# --- F16: the piano, the same on every wait, and every start and stop in the log --------------------------------------
@pytest.fixture
def piano_log() -> Any:
    from loguru import logger

    lines: list[str] = []
    sink = logger.add(lambda m: lines.append(str(m.record["message"])), level="INFO")
    yield lines
    logger.remove(sink)


def _pianos(lines: list[str]) -> list[str]:
    return [x for x in lines if x.startswith("Piano |")]


async def test_f16_agents_one_after_another_are_one_long_wait(finance: Any, piano_log: list[str]) -> None:
    """Each agent is quick (6 s, as seen before), but the wait is long: no music on the old code."""
    from app.voice.music import MUSIC_LINE
    from tests.test_b4_fix1 import _long_work, _order
    from tests.test_voice_round2 import wait_for

    voice, wire, _manager = await _long_work(finance, 14.0)
    try:
        await wait_for(lambda: voice.music_on, 12)
        assert not [x for x in _order(wire) if x.endswith(MUSIC_LINE)]  # B4-fix3 F27: no line about it (on purpose)
        assert any("Piano | on | reason=waiting for the team" in x for x in _pianos(piano_log))
        await voice.control({"type": "ptt_start"})
        assert _pianos(piano_log)[-1] == "Piano | off | reason=you acted (ptt_start)"
        await voice.control({"type": "ptt_end"})
        await voice.control({"type": "music_state", "playing": False, "reason": "a sample plays"})
        assert _pianos(piano_log)[-1] == "Piano | silent on the screen | reason=a sample plays"
    finally:
        await voice.close()


async def test_f16_a_wait_goes_on_with_music_after_the_page_was_loaded_again(finance: Any) -> None:
    """The team started before this voice session did: its "team" event is in the past."""
    from app.voice.session import VoiceSession
    from tests.test_b4_fix1 import _long_work
    from tests.test_voice import Wire
    from tests.test_voice_round2 import wait_for

    voice, _wire, manager = await _long_work(finance, 14.0)
    again = None
    try:
        await voice.close()
        wire = Wire()
        again = VoiceSession(
            manager,
            voice.stt,
            voice.tts,
            voice.vad,
            wire.send,
            session_id=voice.session_id,
            config=voice.config,
            meeting=voice.meeting,
        )
        await again.start()
        await wait_for(lambda: again.music_on, 10)
    finally:
        if again is not None:
            await again.close()


async def test_f16_no_piano_while_she_waits_for_his_yes_to_the_team(finance: Any) -> None:
    """At the table, a team proposed again: nobody works yet, and his answer takes longer than a long wait."""
    import asyncio

    from tests.test_b3_fix3 import _meeting_with_leo
    from tests.test_b4_fix1 import _order
    from tests.test_meeting_golden import said_after, say, says

    voice, wire, manager = await _meeting_with_leo(finance)
    try:
        manager.team_seconds.append(30.0)
        mark = len(says(wire))
        await say(voice, "Can you restart the discussion on opening a Dubai office?")
        await said_after(wire, mark, lambda t: t.endswith("Anyone else, or fewer?"), 15)
        at = len(_order(wire))
        await asyncio.sleep(12.0)
        assert not voice.music_on and not any("piano" in x for x in _order(wire)[at:]), _order(wire)[at:]
    finally:
        await voice.close()


async def test_f16_an_open_question_does_not_keep_the_room_silent(finance: Any) -> None:
    from app.conversation.manager import Asked
    from tests.test_b4_fix1 import _long_work
    from tests.test_voice_round2 import wait_for

    voice, _wire, manager = await _long_work(finance, 20.0)
    try:
        session = manager.sessions[voice.session_id]
        await wait_for(lambda: voice.music_on, 8)
        session.asked = Asked(kind="open", text="Anything to add?")
        await voice.control({"type": "ptt_start"})
        await voice.control({"type": "ptt_end"})
        await wait_for(lambda: voice.music_on, 12)
    finally:
        await voice.close()


# --- F6: the model is freed while he still speaks ---------------------------------------------------------------------
async def test_f6_the_teams_call_is_cut_when_he_starts_to_speak_not_when_his_line_is_there() -> None:
    """His PC: 0.5 s to stop, then the live prompt is read. A second of speech hides the first part (1.4 s before)."""
    import asyncio
    import functools
    import time

    from app.llm.base import Message
    from app.llm.local_gate import LocalGate, Rank
    from tests.fake_strata import MODEL, FakeStrata

    words = "one two three four five " * 40
    with FakeStrata(reply=words, cold_s=0.3, token_s=0.02, one_at_a_time=True, remembers=1, free_s=0.8) as fake:
        provider, gate = LocalOpenAIProvider(fake.url, MODEL), LocalGate()

        async def first_word() -> float:
            started = time.perf_counter()
            stream = gate.stream(functools.partial(_opened, provider), [Message.user("Hello?")], rank=Rank.LIVE)
            async for _chunk in stream:
                break
            await stream.aclose()  # type: ignore[attr-defined]
            return time.perf_counter() - started

        work = functools.partial(provider.complete, [Message.user("A long job")])
        job = asyncio.create_task(gate.run(work, cuttable=True, rank=Rank.WORK))
        await asyncio.sleep(0.6)
        gate.owner_speaks(True)
        await asyncio.sleep(1.0)
        assert fake.dropped == 1 and not fake.running, "the team's call went on while he spoke"
        gate.owner_speaks(False)
        waited = await first_word()
        assert waited < 0.8, waited  # 0.3 s of reading; with the cut at the line it is 1.1 s and more
        assert (await asyncio.wait_for(job, 20)).text.startswith("one two")  # the job was made again, whole


async def _opened(provider: Any, messages: Any) -> Any:
    return await provider.complete(messages, stream=True)


async def test_f6_a_noisy_room_never_starves_the_team() -> None:
    import asyncio

    from app.llm.local_gate import EARLY_CUTS, LocalGate, Rank

    gate, tries = LocalGate(), 0

    async def job() -> str:
        nonlocal tries
        tries += 1
        await asyncio.sleep(0.3)
        return "done"

    import app.llm.local_gate as module

    spoke, module.SPOKE_S = module.SPOKE_S, 0.01
    try:
        task = asyncio.create_task(gate.run(job, cuttable=True, rank=Rank.WORK))
        for _ in range(12):
            await asyncio.sleep(0.08)
            gate.owner_speaks(True)
            await asyncio.sleep(0.01)
            gate.owner_speaks(False)
        assert await asyncio.wait_for(task, 5) == "done" and tries == EARLY_CUTS + 1
    finally:
        module.SPOKE_S = spoke


async def test_f6_half_a_second_of_his_voice_frees_the_model(finance: Any) -> None:
    import numpy as np

    from app.voice.audio import float_to_pcm16
    from app.voice.vad import EnergyVAD
    from tests.test_meeting_golden import golden

    voice, _wire, manager, _voices = golden(finance, mode="duplex")
    voice.vad = EnergyVAD()
    calls: list[bool] = []
    manager.orchestrator.router.gate.owner_speaks = calls.append
    await voice.start()
    try:
        loud = 0.1 * np.sin(2 * np.pi * 220 * np.arange(32000) / 16000).astype(np.float32)
        for at in range(0, 5120, 512):  # 0.3 s: it may be a cough
            await voice.audio(float_to_pcm16(loud[at : at + 512]))
        assert True not in calls
        for at in range(5120, 12800, 512):
            await voice.audio(float_to_pcm16(loud[at : at + 512]))
        assert calls[-1] is True
        await voice.control({"type": "mute", "muted": True})
        assert calls[-1] is False
    finally:
        await voice.close()


# --- F19: the whole table is back after a pick-up ---------------------------------------------------------------------
async def test_f19_a_thread_without_its_saved_result_seats_the_team_with_all_options(
    finance: Any, tmp_path: Path
) -> None:
    from app.voice import boardroom
    from tests.test_b4b import _kept, _say

    session, wire, manager, _thread = await _kept(finance, tmp_path, result=None, plan=None)
    try:
        await _say(session, wire, "Continue the Dubai office discussion")
        state = manager.session(session.session_id)
        assert {"financial_analyst", "librarian"} <= set(manager.turn_step.seats(state)), "only her seat is taken"
        [options] = boardroom.options_lines(manager._meeting_result(state))
        assert options.text.count(";") >= 2, options.text  # "Wait, or do nothing" was the only one
        at = len(wire.messages)
        await _say(session, wire, "I would like to hear from the team")
        lines = [m for m in wire.messages[at:] if isinstance(m, dict) and m.get("type") == "say"]
        said = {m["speaker"]: m["text"] for m in lines}
        assert {"financial_analyst", "librarian"} <= set(said) and "parked Dubai" in said["librarian"], said
        assert not any("landed yet" in t or "MRR" in t for t in said.values())
    finally:
        await session.close()


async def test_f19_a_saved_result_without_options_gets_them_from_the_question(finance: Any, tmp_path: Path) -> None:
    from app.voice import boardroom
    from tests.test_b4b import _kept

    session, _wire, manager, thread = await _kept(finance, tmp_path)
    try:
        thread.result["decision_frame"] = None
        manager.orchestrator.runs.clear()
        [options] = boardroom.options_lines(manager._thread_run(thread).result)
        assert options.text.count(";") >= 2, options.text
    finally:
        await session.close()
