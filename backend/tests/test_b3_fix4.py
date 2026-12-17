"""B3-fix4: the founder's local test of PR #28 on 17 Dec (Ollama 0.40.21, real qwen3:8b, head e4cf268). Fake providers
only, never a real key. Each test fails on e4cf268 unless it is marked as a guard. Items in HANDOVER ("B3-fix4: Founder
feedback"). The qwen-style fake here returns the understanding step's real answers of that run (`QWEN17_INTENT`, the
same table the simulator's b3_*_qwen17 scripts use).
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.test_m7g2b import finance as finance_fixture

finance = finance_fixture
ROOT = Path(__file__).resolve().parents[2]


def _qwen17() -> dict[str, Any]:
    sys.path.insert(0, str(ROOT / "scripts"))
    import meeting_sim

    return meeting_sim.QWEN17_INTENT


async def _home_with_qwen17(finance: Any, lines: list[str], extra: dict[str, Any] | None = None) -> tuple[Any, Any]:
    """Home turns with the 17 Dec qwen-style understanding step; her offer arrives on its own, so each turn waits."""
    from app.conversation.contexts import GlobalContext
    from app.conversation.intent import IntentRouter
    from app.conversation.manager import named_in
    from app.llm.fake import FakeProvider
    from tests.test_meeting_golden import golden

    _session, _wire, manager, _ = golden(finance)
    table = {**_qwen17(), **(extra or {})}
    qwen = FakeProvider(intent_json=json.dumps({"by_turn": table}))
    manager.router = IntentRouter(lambda: qwen, 4.0, find=named_in)
    manager.converse = True
    manager.global_context = lambda: GlobalContext(latest_month="2026-11", first_month="2025-01")
    sid = None
    replies = []
    for line in lines:
        outcome = await manager.turn(sid, line)
        sid = outcome.session_id
        replies.append(outcome.reply)
        await asyncio.sleep(0.3)  # her "Want a deeper look?" comes once the plan is made
    return manager.session(sid), replies


DUBAI = ["Should we open an office in Dubai?", "Our clients there keep asking for local support",
         "We'd want it running before March"]  # fmt: skip


# --- A1: a context or timing line refines the decision on the table; never his raw words in a template ------------
def test_a1_a_timing_line_is_no_decision_of_its_own() -> None:
    """ "We'd want it running before March" was read as the decision "it running before March" by the rules too."""
    from app.conversation.agree import broken_decision, decision_in

    assert decision_in("We'd want it running before March") == ""
    assert broken_decision("it running before March") and broken_decision("whether to it running before March")
    assert not broken_decision("open an office in Dubai")  # guard
    assert decision_in("We want to hire a CFO") == "hire a CFO"  # guard: a real decision still is one


@pytest.mark.asyncio
async def test_a1_the_17_dec_qwen_answers_refine_the_dubai_decision(finance: Any) -> None:
    """17 Dec (real qwen3:8b): the decision summed up at once; the context line got "Sorry, I didn't follow that.
    Could you say it another way?"; the timing line "Sounds like the real question is whether to it running before
    March." and the thread "Go ahead with it running before". Now the context is heard as the reason (her next
    question), the timing refines the decision, and the title stays "Dubai office"."""
    from app.conversation.threads import short_title

    state, replies = await _home_with_qwen17(finance, DUBAI)
    assert replies[0] == "Sounds like the real question is whether to open an office in Dubai.", replies
    assert replies[1].endswith("?") and "follow" not in replies[1] and "not quite" not in replies[1], replies
    assert replies[2] == "Sounds like the real question is whether to open an office in Dubai before March.", replies
    pending = state.floor.pending
    assert pending is not None and pending.question == "Should we open an office in Dubai before March?", pending
    assert short_title(pending.question) == "Dubai office"


@pytest.mark.asyncio
async def test_a1_a_broken_decision_from_the_model_refines_or_is_dropped(finance: Any) -> None:
    """The model's own broken decision on a line no rule takes ("Can we have it running before March?"): it refines
    the decision on the table, never "whether to it running before March"."""
    asked = "Can we have it running before March?"
    extra = {asked: {"action": "new_decision", "decision": "it running before March", "reply": "", "confidence": 0.9}}
    state, replies = await _home_with_qwen17(finance, [DUBAI[0], asked], extra)
    assert "whether to it" not in replies[1] and "Go ahead with it" not in replies[1], replies
    assert replies[1] == "Sounds like the real question is whether to open an office in Dubai before March.", replies
    assert state.floor.pending is not None and state.floor.pending.question.endswith("in Dubai before March?")
