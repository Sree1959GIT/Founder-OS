"""MEETING_SPEC §12.9: run the labelled owner phrasings against the understanding step and report its accuracy.

`tests/data/intent_phrasings.json` holds real owner phrasings (the founder's transcripts, plus paraphrases), each with
the state it was said in and the action (and agent) it means. `scripts/intent_eval.py` runs them against the real
model on the PC; the tests run them against the floor's check (a correct understanding is never refused).
"""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.conversation.confidence import needed, score
from app.conversation.intent import IntentRouter, TurnState, check
from app.llm.fake import FakeProvider

SURE = 0.75  # design B4, section 6.2: the confidence at which an action that changes the meeting is taken
DATA = Path(__file__).resolve().parents[2] / "tests" / "data" / "intent_phrasings.json"
ROSTER = [
    "librarian", "financial_analyst", "market_scout", "revenue_customer", "people_ops", "regulatory_tax",
    "prioritiser", "perspective_lens", "devils_advocate", "memo_writer",
]  # fmt: skip


def load(path: Path = DATA) -> list[dict[str, Any]]:
    return list(json.loads(path.read_text(encoding="utf-8"))["phrasings"])


def state_of(row: dict[str, Any]) -> TurnState:
    raw = dict(row.get("state") or {})
    raw.setdefault("roster", ROSTER)
    return TurnState(**raw)


@dataclass
class Report:
    total: int = 0
    correct: int = 0
    unavailable: int = 0
    by_action: Counter[str] = field(default_factory=Counter)
    right_by_action: Counter[str] = field(default_factory=Counter)
    misses: list[tuple[str, str, str]] = field(default_factory=list)  # (text, expected, got)
    old_total: int = 0  # the 99 phrasings of 16 Dec, on which qwen3:8b scored 86 (design B4, section 8.2)
    old_correct: int = 0
    sure: int = 0  # answers with a confidence of at least SURE, and how many of those were wrong
    sure_wrong: int = 0
    acted: int = 0  # B4b: sure enough for what the action costs, so taken
    acted_wrong: int = 0
    asked: int = 0

    @property
    def accuracy(self) -> float:
        return self.correct / self.total if self.total else 0.0

    def lines(self) -> list[str]:
        out = [f"Intent router: {self.correct}/{self.total} right ({self.accuracy:.0%}); model unavailable on "
               f"{self.unavailable}."]  # fmt: skip
        if self.old_total not in (0, self.total):
            out.append(f"  the phrasings of 16 Dec: {self.old_correct}/{self.old_total}")
        if self.sure:
            out.append(f"  confidence {SURE:g} or more: {self.sure} answers, {self.sure_wrong} wrong "
                       f"({self.sure_wrong / self.sure:.0%})")  # fmt: skip
        if self.acted:  # B4b (6.2): what the app would do with these answers
            wrong = f"{self.acted_wrong} of them wrong ({self.acted_wrong / self.acted:.1%}; goal: at most 2%)"
            out.append(f"  in the app: {self.acted} acted on, {wrong}, {self.asked} asked about first")
        for action in sorted(self.by_action):
            out.append(f"  {action}: {self.right_by_action[action]}/{self.by_action[action]}")
        out += [f"  MISS: {text!r}: expected {want}, got {got}" for text, want, got in self.misses]
        return out


async def evaluate(router: IntentRouter, rows: list[dict[str, Any]], pace_s: float = 0.0) -> Report:
    """`pace_s` waits between calls, for a cloud key with a low tokens-per-minute limit (Groq's free tier)."""
    report = Report()
    for i, row in enumerate(rows):
        if pace_s and i:
            await asyncio.sleep(pace_s)
        report.total += 1
        report.by_action[row["action"]] += 1
        old = "b3fix3" not in row  # the ten phrasings added after 16 Dec carry that mark
        report.old_total += old
        u = await router.understand(row["text"], state_of(row))
        if u is None:
            report.unavailable += 1
            report.misses.append((row["text"], row["action"], "unavailable"))
            continue
        agent_ok = not row.get("agent") or u.agent == row["agent"]
        allowed = {row["action"], *row.get("also", [])}  # where the prompt allows either reading
        # F141 (8 Dec): a decision the floor refuses ("no decision stated") is not understood, whatever its label
        refused = u.action in _DECIDING and check(u, state_of(row), _known) is not None
        right = u.action in allowed and agent_ok and not refused
        doubted = router.find is not None and score(u, row["text"], router.find) < needed(u.action)
        report.asked += doubted
        report.acted += not doubted
        report.acted_wrong += not doubted and not right
        report.sure += u.confidence >= SURE
        report.sure_wrong += u.confidence >= SURE and not right
        if right:
            report.correct += 1
            report.old_correct += old
            report.right_by_action[row["action"]] += 1
        else:
            got = u.action + (f" ({u.agent})" if u.agent else "") + (" with no decision: refused" if refused else "")
            report.misses.append((row["text"], row["action"] + (f" ({row['agent']})" if row.get("agent") else ""), got))
    return report


_DECIDING = ("confirm_intent", "new_decision", "propose_team")


def _known(name: str) -> str | None:
    return name if name in ROSTER or name == "advisor" else None


def fake_qwen(rows: list[dict[str, Any]]) -> FakeProvider:
    """The fake qwen: a model that makes the local model's mistakes of 7 Dec (F116, F123): agents left out of talk_to
    and repeat, a named member
    under a proposal read as a talk-to, clarify for the two ambiguous turns, (F141, 8 Dec) a first decision on Home
    read as confirm_intent with no decision, and (F157, 9 Dec) an agreement phrase read as clarify; right on everything
    else. It never fills `decision`."""
    by_text = {r["text"]: r for r in rows}

    def answer(messages: list[Any], tools: Any, schema: Any) -> str:
        said = str(messages[-1].content).split("## The owner just said\n", 1)[-1].split("\n\nReturn", 1)[0].strip()
        row = by_text[said]
        action, agent = row["action"], row.get("agent", "")
        if action in ("talk_to", "repeat"):
            agent = ""
        if action == "change_team" and said.startswith("Just"):
            action = "talk_to"
        if said.startswith("Not quite"):
            action = "new_decision"  # F123 (7 Dec): a correction while she confirms, read as a new decision
        if row.get("f141"):
            action = "confirm_intent"  # F141 (8 Dec): the local model's label, with no decision
        if row.get("f157"):
            action = "clarify"  # F157 (9 Dec 07:14:54): an agreement phrase read as unclear ("I missed that")
        if said in ("Come again?", "Is it time to let the contractors go?"):
            action = "clarify"
        return json.dumps({"action": action, "agent": agent, "reply": "", "confidence": 0.9})

    return FakeProvider(default=answer)
