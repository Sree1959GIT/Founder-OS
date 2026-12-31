"""B4b "Understanding and memory" (docs/design/B4_MEETING_ENGINE.md, sections 6, 7.6-7.8 and 9). Fake providers only,
never a real key. The B3 carry-overs A1-A10 were written first and run on the B4a code, where each failed (guards are
marked as such).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from tests.test_m7g2b import finance as finance_fixture

finance = finance_fixture
ROOT = Path(__file__).resolve().parents[2]


# --- messy_6dec on Windows CI (main, 23 Dec): "Repeated question" ---------------------------------------------------
OPENING = (
    "Our objective: Should we open an office in Dubai before March? It's a one-way door, and we're done when we have "
    "the options with their cost and runway effect, and a recommendation. You have this question. Let's hear from "
    "each of you."
)


@pytest.mark.asyncio
@pytest.mark.parametrize("begun", [True, False])
async def test_messy_the_objective_is_asked_once_when_the_owner_speaks_over_the_opening(
    finance: Any, begun: bool
) -> None:
    """ "You didn't take me to the boardroom" landed 0.2 s into her opening: the opening was set aside and then said
    again from its start, so the owner heard "Our objective: Should we open …?" twice. Cut before it was heard at all,
    it is still said whole (guard)."""
    from app.voice.session import _Say
    from tests.test_fix_round11 import at_the_table

    session, _wire, _manager, _voices = await at_the_table(finance)
    try:
        await session._interrupt("test")
        # The lines held while she answered "I agree" go on by themselves; on slow Windows CI (31 Dec) that fell
        # between the two cuts below. A real owner turn takes them over; here only the opening is being said.
        session._agenda_held = []
        now = session.clock()
        line = _Say("conversation", OPENING, "run_x", None, session.epoch, keep=True, script=True, kind="open")
        session.speaking_until = now if begun else now + 60  # the line before it is still being heard
        await session._first_audio(line, now)
        session._playing.append((now + 90, line))
        await asyncio.sleep(0.02)
        [again] = await session._interrupt("owner")
        assert ("Our objective" in again.text) is not begun, again.text
        assert again.text.endswith("It's a one-way door, and we're done when" + OPENING.split("we're done when")[1])
    finally:
        await session.close()


# --- helpers ------------------------------------------------------------------------------------------------------
FA, LEO, DA = "financial_analyst", "market_scout", "devils_advocate"


async def _say(session: Any, wire: Any, text: str) -> list[tuple[str, str]]:
    """The owner says `text` (typed on the voice socket): the lines said after it, (speaker, words)."""
    from tests.test_fix_round11 import settled
    from tests.test_meeting_golden import says

    mark = len(says(wire))
    await session.control({"type": "text", "text": text})
    await asyncio.sleep(0.4)
    await settled(wire, session)
    return says(wire)[mark:]


async def _kept(finance: Any, folder: Path, **fields: Any) -> tuple[Any, Any, Any, Any]:
    """The next day: the Dubai meeting was kept open, the app started again. (session, wire, manager, thread)"""
    from app.conversation.threads import ThreadStore
    from tests.test_b3_threads import _kept_dubai, _restarted

    await _kept_dubai(finance, folder)
    store = ThreadStore(folder)
    [thread] = store.all()
    for name, value in fields.items():
        setattr(thread, name, value)
    store.save(thread, touch=False)
    session, wire, manager = await _restarted(finance, folder)
    return session, wire, manager, manager.threads.all()[0]


def _home(finance: Any) -> tuple[Any, Any]:
    """(manager, session) on Home with her exploring conversation on, no understanding model."""
    from tests.test_meeting_golden import golden

    _voice, _wire, manager, _ = golden(finance)
    manager.converse = True
    return manager, manager.session(None)


def _at_the_decision_question(session: Any) -> None:
    """She has explored and just asked "What's the decision you're weighing, then?"."""
    from app.conversation.counsel import ASPECTS, Counsel

    session.counsel = Counsel(first="Something has been on my mind lately", asked=[*ASPECTS, "decision"],
                              said=["Something has been on my mind lately", "It keeps coming up", "Soon"])  # fmt: skip


# --- A1: "Bring the entire team" ------------------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "words",
    ["Bring the entire team", "I want the whole team in here", "Get everyone to the table",
     "Can we have the full team?", "Bring everybody in, please"],
)  # fmt: skip
async def test_a1_the_whole_agreed_team_is_seated_and_no_run_starts(finance: Any, tmp_path: Path, words: str) -> None:
    session, wire, manager, thread = await _kept(finance, tmp_path)
    try:
        await _say(session, wire, "Continue a discussion")
        state = manager.session(session.session_id)
        team = list(state.floor.seats() or [])
        assert len(team) >= 3
        for agent in team[1:]:
            state.floor.remove_member(agent)
        runs = len(manager.orchestrator.runs)
        said = await _say(session, wire, words)
        assert set(state.floor.seats() or []) == set(team), said
        assert said and all(who == "advisor" for who, _t in said), said
        assert len(manager.orchestrator.runs) == runs, "a run started without a yes"
        assert set(thread.team) == set(team)
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_a1_with_no_agreed_team_she_proposes_one_and_waits(finance: Any) -> None:
    """On Home with the decision summed up: "Bring the entire team" brings the proposal; the yes is still his."""
    from tests.test_meeting_golden import golden

    session, wire, manager, _ = golden(finance)
    manager.converse = True
    await session.start()
    try:
        await asyncio.sleep(0.05)
        state = manager.session(session.session_id)
        from app.conversation.counsel import Counsel

        state.counsel = Counsel(first="Should we open an office in Dubai?", asked=["why"],
                                question="Should we open an office in Dubai?",
                                said=["Should we open an office in Dubai?"])  # fmt: skip
        said = await _say(session, wire, "Bring the entire team")
        assert any(t.endswith("Anyone else, or fewer?") for _w, t in said), said
        run = manager.orchestrator.runs[state.run_id]
        assert run.message == "Should we open an office in Dubai?" and not run.approval.is_set()
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_a1_with_nothing_on_the_table_she_asks_for_the_choice(finance: Any) -> None:
    manager, session = _home(finance)
    outcome = await manager.turn(session.id, "Bring the entire team")
    assert outcome.reply.endswith("should we do what?"), outcome.reply
    assert not manager.orchestrator.runs


# --- A2: one agent speaks, the others stay --------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "words",
    ["Talk to Market Scout with others present", "I want to speak to Leo while the others stay",
     "Let me talk to Market Scout in front of everyone", "Talk to Leo and keep the others here"],
)  # fmt: skip
async def test_a2_leo_answers_and_the_other_seats_stay(finance: Any, words: str) -> None:
    from tests.test_fix_round11 import at_the_table

    session, wire, manager, _voices = await at_the_table(finance)
    try:
        state = manager.session(session.session_id)
        seats = list(state.floor.seats() or [])
        said = await _say(session, wire, words)
        assert state.floor.talking_to == LEO, said
        assert state.floor.seats() == seats
        assert any(who == LEO for who, _t in said), said
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_a2_on_a_continued_thread_leo_is_not_introduced_again(finance: Any, tmp_path: Path) -> None:
    session, wire, _manager, _thread = await _kept(finance, tmp_path)
    try:
        await _say(session, wire, "Continue a discussion")
        said = await _say(session, wire, "Talk to Market Scout with others present")
        assert [who for who, _t in said] == [LEO] and "Market Scout here" not in said[0][1], said
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_a2_drop_one_and_bring_the_others_back(finance: Any) -> None:
    """The table of section 6.5: seats change, the work already done is kept."""
    from tests.test_fix_round11 import at_the_table

    session, wire, manager, _voices = await at_the_table(finance)
    try:
        state = manager.session(session.session_id)
        seats = list(state.floor.seats() or [])
        findings = len(state.record.findings) if hasattr(state.record, "findings") else None
        said = await _say(session, wire, "Drop Victor")
        assert DA not in (state.floor.seats() or []), said
        said = await _say(session, wire, "Bring the others back")
        assert set(state.floor.seats() or []) == set(seats), said
        assert findings is None or len(state.record.findings) == findings
    finally:
        await session.close()


# --- A3: "Shall we start there?" ------------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_a3_start_over_there_gives_the_open_item_to_its_owner(finance: Any, tmp_path: Path) -> None:
    session, wire, _manager, _thread = await _kept(
        finance, tmp_path, open_items=["the costs"], owners={"the costs": FA}
    )
    try:
        said = await _say(session, wire, "Continue a discussion")
        assert any(t.endswith("Shall we start there?") for _w, t in said), said
        said = await _say(session, wire, "Let's start over there")
        assert said and said[0][0] == FA, said
    finally:
        await session.close()


THERE = ["Let's start over there", "Yes, let's begin there", "We can start there", "Let's go there first",
         "Sure, let's begin with that", "Start from there", "Go with that one first", "Okay, let's do that first",
         "Right, let's get into it", "Let's dive in", "That's a good place to start"]  # fmt: skip
AHEAD = ["Yeah, let's move ahead", "Yes, let's go ahead", "Let's carry on with it", "Let's go ahead with that",
         "Yes, let's continue", "Let's get going", "Sure, let's proceed", "Let's move forward", "Let's go for it",
         "We can pick that up", "Okay, let's get back to it", "Let's resume"]  # fmt: skip


@pytest.mark.parametrize(("kind", "words"), [("open_item", w) for w in THERE] + [("pick_thread", w) for w in AHEAD])
def test_a3_a6_the_narrow_read_takes_any_plain_yes(kind: str, words: str) -> None:
    from app.conversation.narrow import read

    assert read(kind, words).choice == "accept", words


@pytest.mark.parametrize(
    ("kind", "words", "choice"),
    [
        ("pick_thread", "Not now", "decline"),
        ("pick_thread", "No, leave it for later", "decline"),
        ("open_item", "Let's start somewhere else", "decline"),
        ("pick_thread", "Something else", "new"),
        ("pick_thread", "Should we hire a CFO?", "new"),
        ("pick_thread", "Let's start over", ""),  # restart, or pick it up? not a guess
        ("pick_thread", "The local customers keep asking", ""),
        ("open_item", "Let's start with the market", ""),  # another item: not a plain yes
        ("pick_thread", "Yes, but what is our runway?", ""),
        ("pick_thread", "Hmm", ""),
    ],
)
def test_the_narrow_read_never_guesses(kind: str, words: str, choice: str) -> None:
    from app.conversation.narrow import read

    assert read(kind, words).choice == choice, words


# --- A4, A5: the owner's words are never the decision ---------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "words",
    ["Local customers are asking for a place to visit", "It's a local office for customers",
     "That one we talked about", "Our clients would love it"],
)  # fmt: skip
async def test_a4_a5_raw_words_are_never_read_back_as_the_decision(finance: Any, words: str) -> None:
    from app.conversation.threads import short_title

    manager, session = _home(finance)
    _at_the_decision_question(session)
    outcome = await manager.turn(session.id, words)
    raw = words.lower().rstrip(".")
    assert raw not in outcome.reply.lower() and "go ahead with" not in outcome.reply.lower(), outcome.reply
    assert outcome.reply.endswith("should we do what?"), outcome.reply
    assert session.floor.pending is None and not manager.threads.all() and not manager.orchestrator.runs
    # then the choice, put plainly, is the decision, with his words kept beside it as context
    outcome = await manager.turn(session.id, "Should we open a small office in Dubai?")
    assert "whether to open a small office in Dubai" in outcome.reply, outcome.reply
    assert session.floor.pending.question == "Should we open a small office in Dubai?"
    assert short_title(session.floor.pending.question) == "Dubai office"
    assert words in session.context, session.context


@pytest.mark.asyncio
async def test_a5_new_office_alone_asks_which_one(finance: Any) -> None:
    manager, session = _home(finance)
    _at_the_decision_question(session)
    outcome = await manager.turn(session.id, "New office")
    assert outcome.reply == "Which office?", outcome.reply
    outcome = await manager.turn(session.id, "The one in Dubai")
    assert "whether to open an office in Dubai" in outcome.reply, outcome.reply


@pytest.mark.parametrize(
    ("words", "question"),
    [
        ("Should we open an office in Dubai?", "Should we open an office in Dubai?"),
        ("I'm thinking of hiring two engineers", "Should we hire two engineers?"),
        ("I'm considering a small office in Dubai", "Should we open a small office in Dubai?"),
        ("whether to raise prices", "Should we raise prices?"),
        ("open an office in Dubai", "Should we open an office in Dubai?"),
        ("Should we sponsor the trade fair?", "Should we sponsor the trade fair?"),
        ("It's a local office for customers", ""),
        ("Should we go ahead with it's a local office for customers?", ""),
        ("Local customers are asking for a place to visit", ""),
        ("Should we local customers are asking for a place?", ""),
        ("Sorry, I didn't follow that", ""),
        ("Should we go ahead with sorry I didn't follow that?", ""),
        ("Should we it running before March?", ""),
        ("Should we do that?", ""),
        ("New office", ""),
        ("I'm thinking about what you said", ""),
    ],
)
def test_the_one_door_gives_a_clean_decision_or_nothing(words: str, question: str) -> None:
    from app.conversation.decision_text import clean

    assert clean(words) == question, words


def test_the_fallback_wrapper_is_gone() -> None:
    from app.conversation import agree

    for words in ("I'm thinking about what you said", "It's a local office for customers", "a thing"):
        assert "go ahead with" not in agree.restate(words).question.lower()


# --- A6: "Shall we pick it up?" -------------------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("words", ["Yeah, let's move ahead", "Yes, let's go ahead with it", "Let's get going"])
async def test_a6_move_ahead_continues_the_thread(finance: Any, tmp_path: Path, words: str) -> None:
    session, wire, manager, _thread = await _kept(finance, tmp_path)
    manager.converse = True
    try:
        assert manager.greeting_thread(session.session_id).endswith("Shall we pick it up?")
        said = await _say(session, wire, words)
        assert any(t.startswith("Back to Dubai office:") for _w, t in said), said
        assert manager.session(session.session_id).counsel is None
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_a6_an_unclear_answer_is_asked_about_once_and_starts_no_interview(finance: Any, tmp_path: Path) -> None:
    """6.3: the two readings offered once; still unclear: the harmless one, said aloud. Nothing changes meanwhile."""
    session, wire, manager, thread = await _kept(finance, tmp_path)
    manager.converse = True
    try:
        manager.greeting_thread(session.session_id)
        state = manager.session(session.session_id)
        first = [t for _w, t in await _say(session, wire, "The local customers keep asking")]
        assert first == ["Shall I pick Dubai office back up, or is this something new?"], first
        assert state.counsel is None and state.asked is not None and state.asked.kind == "pick_thread"
        second = [t for _w, t in await _say(session, wire, "Well, it depends on them")]
        assert second == ["I'll leave Dubai office open. What would you like to look at?"], second
        assert state.asked is None and state.counsel is None and not state.floor.in_meeting
        assert len(manager.threads.all()) == 1 and thread.status == "kept"
    finally:
        await session.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("words", ["Yes", "Yeah, let's move ahead", "Yes, let's go ahead", "Let's get going"])
async def test_a6_reopened_the_same_day_a_plain_yes_goes_to_the_options(finance: Any, words: str) -> None:
    """Within one app run a kept meeting comes back with "Welcome back. … Shall we pick up from the options?"."""
    from tests.test_b3_threads import meeting
    from tests.test_fix_round11 import settled
    from tests.test_meeting_golden import golden

    session, wire, manager, _ = golden(finance)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        await _say(session, wire, "Let's park it")
        await asyncio.sleep(1.0)
        await settled(wire, session)
        said = await _say(session, wire, "Continue a discussion")
        assert said[-1][1].endswith("Shall we pick up from the options?"), said
        said = await _say(session, wire, words)
        assert said and any("option" in t.lower() for _w, t in said), said
        assert manager.session(session.session_id).floor.in_meeting
    finally:
        await session.close()


# --- A7: no chat model ----------------------------------------------------------------------------------------------
TEN_TURNS = ["Should we open an office in Dubai?", "Our clients there keep asking for local support",
             "We'd want it running before March", "Yes", "What do you think about it?", "It is mostly for support",
             "Should we hire a CFO?", "Tell me more", "I think it would help", "So what now?"]  # fmt: skip


def _no_model(manager: Any) -> None:
    from app.conversation.intent import IntentRouter
    from app.conversation.manager import named_in
    from app.llm.base import LLMUnavailable
    from app.llm.fake import FakeProvider

    def gone(*_: Any) -> Any:
        raise LLMUnavailable("connection refused")

    # one model for understanding and for her own lines, as on the founder's PC: none of it answers
    manager.fast = FakeProvider(default=gone)
    manager.router = IntentRouter(lambda: manager.fast, 2.0, find=named_in)


@pytest.mark.asyncio
async def test_a7_ten_turns_with_no_chat_model(finance: Any) -> None:
    from app.conversation.basic_mode import UNAVAILABLE

    manager, session = _home(finance)
    _no_model(manager)
    replies = []
    for words in TEN_TURNS:
        outcome = await manager.turn(session.id, words)
        replies.append(outcome.reply)
        await asyncio.sleep(0.05)
    questions = [q for r in replies for q in r.replace("? ", "?\n").splitlines() if q.strip().endswith("?")]
    assert len(questions) == len(set(questions)), replies
    assert sum(UNAVAILABLE in r for r in replies) == 1, replies
    assert not any("Want a deeper look" in r or "prompting" in r or "good result" in r for r in replies), replies
    assert not manager.orchestrator.runs, "a team ran with no model"
    titles = {t.title for t in manager.threads.all()}
    assert titles == {"Dubai office", "Hire a CFO"}, titles  # both saved for later, in clean words
    # still works: a figure from the books, by code
    outcome = await manager.turn(session.id, "What is our runway?")
    assert outcome.run_id, outcome


@pytest.mark.asyncio
async def test_a7_when_the_model_is_back_she_says_so_once_and_offers_the_saved_thread(finance: Any) -> None:
    from app.conversation.intent import IntentRouter
    from app.conversation.manager import named_in
    from app.llm.fake import FakeProvider

    manager, session = _home(finance)
    _no_model(manager)
    await manager.turn(session.id, "Should we open an office in Dubai?")
    manager.router = IntentRouter(lambda: FakeProvider(), 2.0, find=named_in)
    said: list[str] = []
    manager._say = lambda _s, text, *_a, **_k: said.append(text)  # type: ignore[method-assign]
    manager.model_back()
    manager.model_back()
    assert said == ["My full model is back. Shall we pick up Dubai office?"], said
    assert session.asked is not None and session.asked.kind == "pick_thread" and not session.floor.in_meeting


@pytest.mark.asyncio
async def test_a7_that_the_model_is_back_is_heard_not_only_logged(finance: Any) -> None:
    """Found by the simulator (24 Dec): the line was made, and the voice left it out."""
    from tests.test_fix_round11 import settled
    from tests.test_meeting_golden import golden, says

    session, wire, manager, _ = golden(finance)
    manager.converse = True
    _no_model(manager)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await _say(session, wire, "Should we open an office in Dubai?")
        mark = len(says(wire))
        manager.model_back()
        await asyncio.sleep(0.4)
        await settled(wire, session)
        assert says(wire)[mark:] == [("advisor", "My full model is back. Shall we pick up Dubai office?")]
    finally:
        await session.close()


# --- A8: agent memory -----------------------------------------------------------------------------------------------
def _vault(root: Path) -> Any:
    from types import SimpleNamespace

    return SimpleNamespace(vault=SimpleNamespace(root=root), brains_enabled=True)


def _finding(text: str = "Rent in Dubai is the largest cost.", verified: bool = True) -> Any:
    from types import SimpleNamespace

    return SimpleNamespace(text=text, citations=[], verified=verified, issues=[], status="done")


ECHO_QUESTION = "Should we go ahead with sorry, I didn't follow that?"


def test_a8_an_echo_is_never_an_agents_memory(tmp_path: Path) -> None:
    from app.knowledge import brains

    vault = _vault(tmp_path)
    brains.remember_result(vault, LEO, ECHO_QUESTION, _finding())
    brains.remember_result(vault, LEO, "it's a local office for customers", _finding())
    path = tmp_path / "agents" / LEO / "found.md"
    assert not path.exists() or "## 20" not in path.read_text(encoding="utf-8")


def test_a8_a_clean_decision_is_remembered_with_its_thread_and_turn(tmp_path: Path) -> None:
    from app.knowledge import brains

    vault = _vault(tmp_path)
    memory = brains.Remembered(
        thread_id="thr_0123456789", turn_id="run_1", decision="Should we open an office in Dubai?"
    )
    brains.remember_result(vault, LEO, "local customers are asking", _finding(), memory)
    brains.remember_result(vault, FA, "x", _finding(verified=False), memory)
    text = (tmp_path / "agents" / LEO / "found.md").read_text(encoding="utf-8")
    assert "Should we open an office in Dubai?" in text and "customers are asking" not in text
    assert "thr_0123456789" in text and "run_1" in text
    assert not (tmp_path / "agents" / FA / "found.md").exists()  # not passed by the Verifier
    assert brains.withdraw(vault, "run_1") == 1  # its turn was dropped later: the entry goes with it
    assert "Rent in Dubai" not in (tmp_path / "agents" / LEO / "found.md").read_text(encoding="utf-8")


def _old_brains(vault: Path) -> dict[str, str]:
    """Two agents as on 17 Dec: a good entry, and the echo's; the founder's own notes beside them."""
    texts = {}
    for agent in (LEO, FA):
        folder = vault / "agents" / agent
        folder.mkdir(parents=True)
        texts[agent] = (
            f"---\nagent: {agent}\n---\n# {agent}: what I have found before\n\n"
            "## 2026-12-14 · Should we open an office in Dubai?\nRent is the largest cost.\nSources: the books\n\n"
            f"## 2026-12-17 · {ECHO_QUESTION}\nThe cost of this is not modelled yet.\nSources: the books\n"
        )
        (folder / "found.md").write_text(texts[agent], encoding="utf-8")
        (folder / "notes.md").write_text("my own notes: sorry, I didn't follow that\n", encoding="utf-8")
    return texts


def test_a8_the_clean_up_lists_first_and_moves_only_when_told(tmp_path: Path) -> None:
    from app.knowledge import brain_cleanup

    vault, data = tmp_path / "vault", tmp_path / "data"
    texts = _old_brains(vault)
    found = brain_cleanup.bad_entries(vault, [])
    assert sorted(e.agent for e in found) == sorted([LEO, FA]) and all(ECHO_QUESTION in e.question for e in found)
    for agent, text in texts.items():
        assert (vault / "agents" / agent / "found.md").read_text(encoding="utf-8") == text  # a dry run touches nothing
    done = brain_cleanup.apply(vault, data / "quarantine", found)
    assert done.moved == 2 and not str(done.folder).startswith(str(vault))
    for agent in texts:
        left = (vault / "agents" / agent / "found.md").read_text(encoding="utf-8")
        assert "sorry" not in left and "Rent is the largest cost." in left
        assert "my own notes" in (vault / "agents" / agent / "notes.md").read_text(encoding="utf-8")
    kept = "\n".join(p.read_text(encoding="utf-8") for p in done.folder.rglob("*") if p.is_file())
    assert kept.count("The cost of this is not modelled yet.") >= 2  # the entries, and the whole files as they were
    assert all(any(texts[a] == p.read_text(encoding="utf-8") for p in done.folder.rglob("*.md")) for a in texts)
    assert brain_cleanup.bad_entries(vault, []) == []


def test_a8_the_script_lists_by_default_and_changes_only_the_workspace_named(tmp_path: Path, capsys: Any) -> None:
    import importlib.util

    from app.config import Settings

    path = Path(__file__).resolve().parents[2] / "scripts" / "clean_agent_memory.py"
    spec = importlib.util.spec_from_file_location("clean_agent_memory", path)
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    settings = Settings(_env_file=None, data_dir=tmp_path / "data", vault_path=tmp_path / "vault")
    texts = _old_brains(settings.workspace_vault_dir("acme"))
    _old_brains(settings.workspace_vault_dir("other"))

    def now(name: str) -> str:
        return (settings.workspace_vault_dir(name) / "agents" / LEO / "found.md").read_text(encoding="utf-8")

    assert script.main(["--workspace", "acme"], settings) == 0
    listed = capsys.readouterr().out
    assert ECHO_QUESTION in listed and "nothing was changed" in listed and now("acme") == texts[LEO]
    assert script.main(["--workspace", "acme", "--apply"], settings) == 0
    assert "sorry" not in now("acme") and now("other") == texts[LEO]
    assert (settings.workspace_data_dir("acme") / "quarantine").is_dir()
    capsys.readouterr()
    assert script.main(["--workspace", "acme"], settings) == 0 and "No bad entries" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_a8_a_stopped_team_leaves_nothing_in_its_agents_memory(finance: Any, tmp_path: Path) -> None:
    from types import SimpleNamespace

    from app.knowledge import brains

    manager, _session = _home(finance)
    orchestrator, vault = manager.orchestrator, _vault(tmp_path)
    memory = brains.Remembered(thread_id="thr_1", turn_id="run_x", decision="Should we open an office in Dubai?")
    brains.remember_result(vault, LEO, "", _finding(), memory)
    found = tmp_path / "agents" / LEO / "found.md"
    assert "Rent in Dubai" in found.read_text(encoding="utf-8")
    task = asyncio.create_task(asyncio.sleep(30))
    orchestrator.runs["run_x"] = SimpleNamespace(task=task, cancel_requested=False)
    orchestrator.ctx_factory = lambda *_: SimpleNamespace(vault=vault)
    assert orchestrator.cancel("run_x")
    assert "Rent in Dubai" not in found.read_text(encoding="utf-8")
    orchestrator.runs.pop("run_x")


# --- A9: the opening on the first tap -------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_a9_blocked_sound_shows_the_opening_and_plays_it_once_on_the_first_tap(finance: Any) -> None:
    from tests.test_fix_round11 import settled
    from tests.test_meeting_golden import golden, says

    session, wire, _manager, _ = golden(finance)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        mark = len(says(wire))
        await session.control({"type": "greet", "hour": 9, "place": "home", "sound": False})
        await settled(wire, session)
        shown = [m["text"] for m in wire.of("opening")]
        assert len(shown) == 1 and len(says(wire)) == mark, shown  # text only: nothing spoken into a blocked browser
        assert session.session_id not in session.meeting.greeted
        for _tap in range(2):
            await session.control({"type": "greet", "hour": 9, "place": "home", "sound": True})
            await settled(wire, session)
        said = " ".join(t for _w, t in says(wire)[mark:])  # with the model notice between two sentences
        for sentence in shown[0].replace(". ", ".|").split("|"):
            assert said.count(sentence) == 1, (sentence, said)
        await session.control({"type": "opening_played"})
        assert session.session_id in session.meeting.greeted
    finally:
        await session.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["spoke", "left"])
async def test_a9_not_played_once_the_owner_has_spoken_or_left_home(finance: Any, first: str) -> None:
    from tests.test_fix_round11 import settled
    from tests.test_meeting_golden import golden, says

    session, wire, _manager, _ = golden(finance)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await session.control({"type": "greet", "hour": 9, "place": "home", "sound": False})
        [opening] = [m["text"] for m in wire.of("opening")]
        if first == "spoke":
            await _say(session, wire, "What is our runway?")
        await session.control({"type": "greet", "hour": 9, "place": "home" if first == "spoke" else "boardroom",
                               "sound": True})  # fmt: skip
        await settled(wire, session)
        assert opening not in [t for _w, t in says(wire)]
    finally:
        await session.close()


# --- A10: the thread's date -----------------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_a10_reopen_look_and_close_keeps_the_date(finance: Any, tmp_path: Path) -> None:
    then = "2026-12-14T09:00:00+00:00"
    session, wire, manager, thread = await _kept(finance, tmp_path, updated=then)
    try:
        assert thread.updated == then
        await _say(session, wire, "Continue a discussion")
        await _say(session, wire, "Yes, let's start there.")  # answered from memory
        await _say(session, wire, "Close the meeting")
        await _say(session, wire, "Keep it open")
        thread = manager.threads.get(thread.id)
        assert not manager.session(session.session_id).floor.in_meeting and thread.status == "kept"
        assert thread.updated == then, thread.updated
        thread.of(FA).add("found", "Rent went up.")  # guard: something new does move it
        manager.threads.save(thread)
        assert thread.updated != then
    finally:
        await session.close()


# --- 6.2, 6.3: how sure she must be ---------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("action", "agent", "sure", "text", "acts"),
    [
        ("talk_to", LEO, 0.6, "Can I hear from Market Scout?", True),  # named in the words
        ("talk_to", LEO, 0.8, "What would people there pay?", False),  # nobody named: only a sure model may choose
        ("agree_team", "", 0.99, "It is mostly for support", False),  # never without a clear yes
        ("agree_team", "", 0.6, "Yes, go ahead", True),
        ("close_meeting", "", 0.99, "Our clients keep asking", False),
        ("close_meeting", "", 0.9, "Let's wrap this up", True),
        ("chat", "", 0.55, "Hello there", True),
    ],
)
def test_6_2_costly_actions_need_facts_not_the_models_own_number(
    action: str, agent: str, sure: float, text: str, acts: bool
) -> None:
    from app.conversation.confidence import needed, score
    from app.conversation.intent import Understood
    from app.conversation.manager import named_in

    u = Understood.model_validate({"action": action, "agent": agent, "confidence": sure, "by": "model"})
    assert (score(u, text, named_in) >= needed(action)) is acts


@pytest.mark.asyncio
async def test_6_3_an_unsure_reading_is_named_and_asked_once(finance: Any) -> None:
    from app.conversation.intent import IntentRouter
    from app.conversation.manager import named_in
    from app.llm.fake import FakeProvider

    manager, session = _home(finance)
    guess = '{"action": "talk_to", "agent": "market_scout", "confidence": 0.7, "reply": ""}'
    manager.router = IntentRouter(lambda: FakeProvider(default=lambda *_: guess), 2.0, find=named_in)
    first = await manager.turn(session.id, "People there would maybe pay more")
    assert first.reply == "Do you want to speak to Market Scout?" and session.floor.talking_to is None, first.reply
    again = await manager.turn(session.id, "They would maybe pay a lot more")
    assert "Do you want" not in again.reply and session.floor.talking_to is None, again.reply
    session.meant.clear()
    await manager.turn(session.id, "Perhaps they would pay double")
    yes = await manager.turn(session.id, "Yes, please")
    assert yes.talking_to == LEO, yes


def test_7_6_the_badge_says_basic_mode_and_only_then(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from app.config import Settings
    from app.main import create_app

    settings = Settings(_env_file=None, data_dir=tmp_path, vault_path=tmp_path / "vault", llm_provider="fake",
                        embed_provider="fake", qdrant_url="", voice_stt="fake", voice_tts="fake")  # fmt: skip
    app = create_app(settings)
    with TestClient(app) as client:
        assert client.get("/api/health").json()["mode"] == ""
        app.state.conversation.basic_badge = True
        assert client.get("/api/health").json()["mode"] == "Basic mode · no chat model"


@pytest.mark.asyncio
@pytest.mark.parametrize("said", ["Get the entire team in", "Can you bring everyone back?"])
async def test_a1_the_team_just_agreed_is_never_started_twice(finance: Any, monkeypatch: Any, said: str) -> None:
    """Found by Windows CI: the agreed team has its seats a moment before the round opens. "Bring everyone back" said
    in that moment started the team a second time."""
    from app.conversation.floor import Floor
    from app.voice import boardroom
    from tests.test_meeting_golden import golden, wait_for
    from tests.test_meeting_golden11 import agreed

    session, wire, manager, _voices = golden(finance, "cloud_only")
    await session.start()
    try:
        await asyncio.sleep(0.05)
        floor = manager.session(session.session_id).floor
        monkeypatch.setattr(Floor, "in_meeting", property(lambda self: False))  # the round has not opened yet
        await agreed(session, wire)
        await wait_for(lambda: bool(floor.seats()), 15)
        team, run = floor.seats(), manager.session(session.session_id).run_id
        floor.remove_member(team[0])
        outcome = await manager.turn(session.session_id, said)
        assert manager.session(session.session_id).run_id == run
        assert outcome.reply == boardroom.BACK_AT_TABLE and outcome.seats == team
    finally:
        await session.close()
