"""The clean-up of the agents' memory (B4b, design 7.7 and decision 9).

Before the guard in `brains.remember_result`, an echo of her own line could become a "decision" and be kept by every
agent ("Should we go ahead with sorry, I didn't follow that?"). `bad_entries` lists them and changes nothing. `apply`
first copies each file whole, then moves the entries to a folder outside the vault, so that search no longer finds
them. A good finding under a bad question keeps its place, under its thread's decision, when that thread is known.
Only `agents/*/found.md` is read or written; the owner's own notes are never touched.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from app.conversation.agree import apology, broken_decision
from app.conversation.decision_text import clean
from app.conversation.raw_text import raw_inside
from app.conversation.threads import broken_title, short_title

_HEAD = re.compile(r"^(?P<date>\d{4}-\d{2}-\d{2}) · (?P<question>.*)$")
_THREAD = re.compile(r"<!-- (?P<thread>thr_\w+) · ")
_SHOULD_WE = re.compile(r"^\W*(?:should|shall)\s+(?:we|i)\b", re.I)
_REQUEST = re.compile(
    r"^\W*(?:show|give|tell|list|check|compare|find|look|explain|what|how|why|who|when|where)\b", re.I
)


ECHO = "the finding is an echo or holds raw text"


@dataclass(frozen=True)
class Entry:
    agent: str
    date: str
    question: str
    text: str  # the entry whole, without its "## "
    why: str
    decision: str = ""  # its thread's decision: the finding is good and stays, under this question


@dataclass
class Done:
    folder: Path
    moved: int = 0
    renamed: int = 0
    files: list[Path] = field(default_factory=list)


def why_bad(question: str) -> str:
    """Why this is not a question an agent's finding can be kept under; "" when it is fine."""
    said = question.strip()
    if apology(re.sub(r"(?i)^\W*should we (?:go ahead with )?", "", said).rstrip("?")):
        return "an apology or her own line heard back"
    if not said:
        return "no question"
    if _SHOULD_WE.match(said):
        return "" if clean(said) and not broken_decision(said.rstrip("?")) else "not a decision in clean words"
    if said.endswith(("?", "…")) or _REQUEST.match(said) or len(said.split()) <= 4 or clean(said):
        return ""  # a question of the owner's, a request, or a topic in a few words
    return "the owner's words, not a decision"


def _split(path: Path) -> tuple[str, list[str]]:
    head, *entries = path.read_text(encoding="utf-8").split("\n## ")
    return head, entries


def _decision(entry: str, threads: Iterable[Any], agent: str) -> str:
    """The clean decision of the thread this finding belongs to: by its mark, or because the thread has the same
    finding in this agent's memory. "" when it is not known."""
    marked = _THREAD.search(entry)
    flat = " ".join(entry.split())
    for thread in threads:
        theirs = [e.text for e in thread.memory[agent].found] if agent in thread.memory else []
        if (marked and marked["thread"] == thread.id) or any(len(t) > 20 and t in flat for t in theirs):
            decision = str(clean(thread.question))
            # B4-fix1 F7: only a clean decision, under a clean title, may take a finding
            return "" if why_bad(decision) or broken_title(short_title(decision)) else decision
    return ""


def bad_entries(vault: Path, threads: Iterable[Any] = ()) -> list[Entry]:
    """Every bad entry in every agent's `found.md`. Reads only."""
    threads, out = list(threads), []
    for path in sorted((vault / "agents").glob("*/found.md")):
        agent = path.parent.name
        for entry in _split(path)[1]:
            first, _, body = entry.partition("\n")
            head = _HEAD.match(first.strip())
            if head is None:
                continue  # written by hand: the owner's
            why = why_bad(head["question"])
            finding = re.sub(r"(?m)^(?:Sources:|<!--).*$", "", body).strip()
            echo = apology(finding) or raw_inside(finding)  # F20: also inside a finding under a clean question
            if why or echo:
                decision = "" if echo else _decision(entry, threads, agent)
                why = ECHO if echo else why
                out.append(Entry(agent, head["date"], head["question"], entry, why, decision))
    # B4-fix1 F7: findings of one round share its question: they stay together or move out together, whichever agent's
    # copy still names the thread (the 24 Dec entry stayed for one agent and moved out for another)
    rounds: dict[tuple[str, str], set[str]] = {}
    for entry in out:
        if entry.decision:
            rounds.setdefault((entry.date, entry.question), set()).add(entry.decision)
    known = {key: decisions.pop() for key, decisions in rounds.items() if len(decisions) == 1}
    return [replace(e, decision=known.get((e.date, e.question), "")) if e.why != ECHO else e for e in out]


def apply(vault: Path, quarantine: Path, found: list[Entry]) -> Done:
    """Copies each file whole, then moves the listed entries out of it. `quarantine` must be outside the vault."""
    if quarantine.resolve().is_relative_to(vault.resolve()):
        raise ValueError(f"The quarantine folder must be outside the vault: {quarantine}")
    done = Done(folder=quarantine / f"agent-memory-{datetime.now():%Y%m%d-%H%M%S-%f}")
    for agent in sorted({e.agent for e in found}):
        path = vault / "agents" / agent / "found.md"
        whole = path.read_bytes()
        backup = done.folder / "before" / agent / "found.md"
        backup.parent.mkdir(parents=True, exist_ok=True)
        backup.write_bytes(whole)
        head, entries = _split(path)
        listed = {e.text: e for e in found if e.agent == agent}
        kept, moved = [], []
        for text in entries:
            entry = listed.get(text)
            if entry is None:
                kept.append(text)
            elif entry.decision:
                kept.append(f"{entry.date} · {entry.decision}\n{text.partition(chr(10))[2]}")
                done.renamed += 1
            else:
                moved.append(text)
        if moved:
            out = done.folder / "entries" / f"{agent}.md"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(f"# {agent}: entries moved out\n\n## " + "\n## ".join(moved), encoding="utf-8")
        path.write_text("\n## ".join([head, *kept]).rstrip("\n") + "\n", encoding="utf-8")
        done.moved += len(moved)
        done.files.append(path)
    if found:
        rows = [{"agent": e.agent, "date": e.date, "question": e.question, "why": e.why, "kept_as": e.decision}
                for e in found]  # fmt: skip
        listing = json.dumps(rows, ensure_ascii=False, indent=1)
        (done.folder / "list.json").write_text(listing, encoding="utf-8")
    return done
