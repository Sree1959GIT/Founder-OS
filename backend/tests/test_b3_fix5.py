"""B3-fix5: the last B3 record bugs of the founder's live test on 17 Dec (real qwen3:8b, Local only, head 59bf965).
Fake providers only, never a real key. Each test fails on 59bf965 unless it is marked as a guard. Items in HANDOVER
("B3-fix5: Founder feedback").
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from tests.test_m7g2b import finance as finance_fixture

finance = finance_fixture

BROKEN = "Go ahead with sorry I didn't"  # the 17 Dec thread title
MIXUP = "It seems like there was a mix-up in your message. Could you say which discussion you mean?"


def _qwen_mixup(manager: Any) -> None:
    """The local model as on 17 Dec: a line it cannot place gets its own "mix-up" chat reply."""
    from app.conversation.intent import IntentRouter
    from app.conversation.manager import named_in
    from app.llm.fake import FakeProvider

    qwen = FakeProvider(intent_json=json.dumps({"action": "chat", "reply": MIXUP, "decision": "", "confidence": 0.9}))
    manager.router = IntentRouter(lambda: qwen, 4.0, find=named_in)
    manager.converse = True


async def _kept_with_title(finance: Any, folder: Path, title: str) -> str:
    """Day 1: the Dubai meeting kept open, its title then broken (as on 17 Dec), with an open item for George."""
    from app.conversation.threads import ThreadStore
    from tests.test_b3_threads import _kept_dubai

    await _kept_dubai(finance, folder)
    store = ThreadStore(folder)
    [thread] = store.all()
    thread.title = title
    thread.open_items = ["the costs"]
    thread.owners = {"the costs": "financial_analyst"}
    store.save(thread)
    return thread.id


# --- C2: the Home card opens a thread by its id ------------------------------------------------------------------
@pytest.mark.asyncio
async def test_c2_the_card_opens_the_thread_by_its_id_whatever_its_title(finance: Any, tmp_path: Path) -> None:
    """17 Dec: the card sent "Let's continue Go ahead with sorry I didn't" as words; the model answered "It seems like
    there was a mix-up in your message…" three times and the opening never ran. Now the card sends the thread's id:
    the opening is said, the app moves to the boardroom and "Yes, let's start there." goes to the owner."""
    from tests.test_b3_threads import _restarted
    from tests.test_fix_round11 import settled
    from tests.test_meeting_golden import says

    thread_id = await _kept_with_title(finance, tmp_path, BROKEN)
    session, wire, manager = await _restarted(finance, tmp_path)
    _qwen_mixup(manager)
    try:
        mark = len(says(wire))
        await session.control({"type": "open_thread", "id": thread_id})
        await asyncio.sleep(0.5)
        await settled(wire, session)
        said = [t for _w, t in says(wire)[mark:]]
        assert any(t.startswith("Back to ") and t.endswith("Shall we start there?") for t in said), said
        assert not any("mix-up" in t for t in said), said
        turns = [m for m in wire.of("turn")]
        assert any((m.get("outcome") or {}).get("go_to") == "boardroom" for m in turns), turns
        mark = len(says(wire))
        await session.control({"type": "text", "text": "Yes, let's start there."})
        await asyncio.sleep(0.5)
        await settled(wire, session)
        after = says(wire)[mark:]
        assert after and after[0][0] == "financial_analyst", after
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_c2_the_http_card_opens_the_thread_and_goes_to_the_boardroom(finance: Any, tmp_path: Path) -> None:
    """Voice off: `POST /api/threads/{id}/open` (manager.open_thread) gives the opening and go_to boardroom."""
    from tests.test_b3_threads import _restarted

    thread_id = await _kept_with_title(finance, tmp_path, BROKEN)
    session, _wire, manager = await _restarted(finance, tmp_path)
    _qwen_mixup(manager)
    try:
        outcome = await manager.open_thread(None, thread_id)
        assert outcome is not None and outcome.go_to == "boardroom", outcome
        assert outcome.reply.startswith("Back to ") and outcome.reply.endswith("Shall we start there?"), outcome.reply
        assert await manager.open_thread(None, "thr_0000000000") is None  # no such thread: the endpoint's 404
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_c2_continue_with_a_long_title_falls_back_to_the_most_recent_thread(finance: Any, tmp_path: Path) -> None:
    """Voice "Let's continue <a six-word title>" matched no rule (four words at most) and went to the model. Now the
    title said back is that thread, and anything else asked to be continued is the most recent open thread."""
    from tests.test_b3_threads import _restarted

    thread_id = await _kept_with_title(finance, tmp_path, BROKEN)
    session, _wire, manager = await _restarted(finance, tmp_path)
    try:
        state = manager.session(None)
        assert manager.thread_request(state, f"Let's continue {BROKEN}") == ("continue", thread_id)
        assert manager.thread_request(state, "Let's continue the warehouse lease in Leeds") == ("continue", thread_id)
        assert manager.thread_request(state, "Continue, please.") is None  # guard: no topic named
    finally:
        await session.close()
