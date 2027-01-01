"""B4-fix5: the founder's real-model re-test of 1 Jan 2027 (build 58c4ff2), his sentences through the whole turn
pipeline with fake models that answer as his did. Every test here fails on 58c4ff2."""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.test_m7g2b import finance as finance_fixture
from tests.test_meeting_replay import CFO, HOST, Replay, answered_by
from tests.test_meeting_replay import replay as replay_fixture

finance = finance_fixture
replay = replay_fixture
pytestmark = pytest.mark.asyncio
GEORGE, EMMA = "financial_analyst", "librarian"
PILOT = "Travel-led pilot: $3,000.00 a month moves projected runway from 11.23 to 10.99 months."


def understands(table: dict[str, dict[str, Any]], default: dict[str, Any] | None = None) -> Any:
    """An understanding model that reads his sentences as Qwen did on 1 Jan: {words in the sentence: its JSON}."""
    from app.conversation.intent import IntentRouter
    from app.llm.fake import FakeProvider
    from tests.test_fix_round11 import _owner_turn

    def answer(messages: Any, _tools: Any, _schema: Any) -> str:
        said = _owner_turn(messages).lower()
        found = next((v for k, v in table.items() if k.lower() in said), None)
        out = found or default or {"action": "clarify", "reply": "Sorry, I didn't quite catch that. Say it again?"}
        return json.dumps({"confidence": 0.95, "reply": "", **out})

    return IntentRouter(lambda: FakeProvider(default=answer), timeout_s=2.0)


def george_remembers_dubai(replay: Replay, root: Path) -> list[str]:
    """George's own notes hold the Dubai pilot of last week, and his model prices whatever it is asked with it. The
    prompts he was given."""
    from app.knowledge.brains import AgentBrain
    from app.llm.base import ToolCall
    from tests.test_m7g2b import responder

    AgentBrain(root, GEORGE).add_found("Should we open an office in Dubai?", PILOT, [])
    orchestrator = replay.manager.orchestrator
    contexts = orchestrator.ctx_factory

    def with_notes(agent: str) -> Any:
        ctx = contexts(agent)
        ctx.vault = SimpleNamespace(vault=SimpleNamespace(root=root), brains_enabled=True)
        return ctx

    orchestrator.ctx_factory = with_notes
    prompts: list[str] = []

    def answer(messages: Any, tools: Any, schema: Any) -> Any:
        if "You are the Financial Analyst" not in str(messages[0].content):
            return responder(messages, tools, schema)
        prompts.append("\n".join(str(m.content) for m in messages))
        last = messages[-1]
        if last.role == "tool":
            found = re.search(r'"monthly_cost_delta": ?([\d.]+)', str(last.content))
            priced = f"This changes costs by ${float(found[1]):,.2f} a month." if found else "It fits our cash."
            return f"Yes, you can afford it. {priced}"
        return [ToolCall(name="run_scenario", arguments={"spend_change_monthly": 3000})]

    orchestrator.router.local.default = answer
    return prompts


# --- F41: every figure is the open meeting's -------------------------------------------------------------------------
@pytest.mark.parametrize(
    "asked", ["George, can we afford it?", "George, can we afford a part-time CFO?", "George, what would it cost?",
              "George, do we have enough money for that?"]
)  # fmt: skip
async def test_f41_an_unpriced_option_is_never_afforded(replay: Replay, tmp_path: Path, asked: str) -> None:
    await replay.say(*CFO)
    await replay.opened()
    prompts = george_remembers_dubai(replay, tmp_path / "vault")
    lines = await replay.say(asked)
    said = " ".join(t for _w, t in lines)
    assert answered_by(lines) == GEORGE, lines
    assert "not priced yet" in said and "days a week" in said and "monthly fee" in said, lines
    assert not re.search(r"(?i)\byes\b|\bno\b[:,]|thousand|3,000", said), lines
    run = [r for r in replay.manager.orchestrator.runs.values() if r.solo == GEORGE][-1]
    assert "3,000" not in run.result.answer and "afford it" not in run.result.answer, run.result.answer
    assert not any("3,000" in p for p in prompts), "another meeting's figure is in his prompt"


async def test_f41_his_tools_take_no_cost_of_another_meeting(replay: Replay, tmp_path: Path) -> None:
    """A question no rule answers: his model still tries the pilot's $3,000; nothing of it is said or shown."""
    await replay.say(*CFO)
    await replay.opened()
    prompts = george_remembers_dubai(replay, tmp_path / "vault")
    lines = await replay.say("George, walk me through the numbers")
    said = " ".join(t for _w, t in lines)
    assert "thousand" not in said and "3,000" not in said, lines
    run = [r for r in replay.manager.orchestrator.runs.values() if r.solo == GEORGE][-1]
    assert not any(c["tool"] == "run_scenario" and not c["error"] for a in run.result.agents for c in a.tool_calls)
    assert prompts and not any("$3,000" in p for p in prompts)


async def test_f41_priced_from_his_words(replay: Replay, tmp_path: Path) -> None:
    """What he is asked for prices it: the days a week, then the answer is a verdict on that cost."""
    await replay.say(*CFO)
    await replay.opened()
    george_remembers_dubai(replay, tmp_path / "vault")
    await replay.say("George, can we afford it?")
    lines = await replay.say("Two days a week")
    said = " ".join(t for who, t in lines if who == GEORGE)
    assert "thousand dollars a month" in said and "not priced" not in said, lines
    assert answered_by(lines) == GEORGE and "3 thousand" not in said, lines


async def test_f41_the_months_that_do_not_move_are_said_once() -> None:
    from app.voice.spoken import spoken_text

    said = spoken_text(
        "This changes costs by $3,000.00 a month, moving projected runway from 11.23 to 10.99 months (-0.24 months)."
    )
    assert said.count("eleven months") == 1 and "from about eleven" not in said, said
    said = spoken_text("Yes, we have the money for it: runway goes from 11.23 to 11.20 months (-0.03).")
    assert said == "Yes, we have the money for it: runway stays at about eleven months.", said
    said = spoken_text("It takes runway from about eleven months to eleven months.")
    assert said.count("eleven months") == 1, said
    assert "from about eleven months to about ten months" in spoken_text("runway goes from 11.2 to 9.9 months.")


# --- F42: a question to a named agent is that agent's ----------------------------------------------------------------
async def heard_after(replay: Replay, words: str, until_s: float = 5.0) -> list[tuple[str, str]]:
    """Everything said after `words`, until `until_s` seconds after the agent's answer: as he hears it at home."""
    import asyncio

    from tests.test_meeting_golden import says
    from tests.test_voice_round2 import wait_for

    at = len(says(replay.wire))
    await replay.session.control({"type": "text", "text": words})
    await wait_for(lambda: len(says(replay.wire)) > at, 15)
    await asyncio.sleep(until_s)
    return says(replay.wire)[at:]


@pytest.mark.parametrize("when", ["the findings are being read", "the meeting is quiet"])
@pytest.mark.parametrize("asked", ["George, can we afford it?", "George, how sure are you of the numbers?"])
async def test_f42_the_named_agent_then_one_line_of_hers(replay: Replay, when: str, asked: str) -> None:
    from app.conversation.floor_back import is_floor_line

    replay.session.config.floor_back_s = 1.8
    await replay.say(*CFO)
    await replay.opened()
    if when == "the meeting is quiet":
        await replay.say("Meera, what are the options?")
    replay.manager.dev_points[EMMA] = "Our notes say we tried this before."  # a raised hand waits for him
    lines = await heard_after(replay, asked)
    speakers = [who for who, _t in lines]
    assert speakers and set(speakers[:-1]) == {GEORGE} and speakers[-1] == HOST, lines
    assert is_floor_line(lines[-1][1]) and len(lines[-1][1].split()) <= 14, lines
    assert EMMA in replay.state.floor.hands, "her hand stays up until he says so"
    lines = await heard_after(replay, "Go ahead, Emma", 1.0)
    assert (EMMA, "Our notes say we tried this before.") in lines, lines
