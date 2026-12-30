"""B4-fix2: the founder's second Windows re-test, 29-30 Dec 2026 (HANDOVER, F6 and F16-F26).

Every test here failed on the code he tested (c91e17e). Fakes only: no model, GPU, network, sound card or Windows."""

from __future__ import annotations

from pathlib import Path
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
async def test_f18_two_unclear_answers_and_his_question_is_still_there(finance: Any, tmp_path: Path) -> None:
    """She asks once more at most; then she says what she does, and his question is a new discussion (never lost)."""
    from tests.test_b4b import _kept

    session, wire, manager, _thread = await _kept(finance, tmp_path)
    manager.converse = True
    try:
        await _asks_about_it(session, wire)
        first = await _said(session, wire, "The local customers keep asking")
        assert first == "Shall I pick Dubai office back up, or is this something new?", first
        second = await _said(session, wire, "Well, it depends on them")
        assert second.startswith("I'll leave Dubai office open. Okay, a new discussion: "), second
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
