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

from app.conversation.intent import IntentRouter, TurnState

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

    @property
    def accuracy(self) -> float:
        return self.correct / self.total if self.total else 0.0

    def lines(self) -> list[str]:
        out = [f"Intent router: {self.correct}/{self.total} right ({self.accuracy:.0%}); model unavailable on "
               f"{self.unavailable}."]  # fmt: skip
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
        u = await router.understand(row["text"], state_of(row))
        if u is None:
            report.unavailable += 1
            report.misses.append((row["text"], row["action"], "unavailable"))
            continue
        agent_ok = not row.get("agent") or u.agent == row["agent"]
        allowed = {row["action"], *row.get("also", [])}  # where the prompt allows either reading
        if u.action in allowed and agent_ok:
            report.correct += 1
            report.right_by_action[row["action"]] += 1
        else:
            got = u.action + (f" ({u.agent})" if u.agent else "")
            report.misses.append((row["text"], row["action"] + (f" ({row['agent']})" if row.get("agent") else ""), got))
    return report
