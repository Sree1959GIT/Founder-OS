"""Federated brains (MEETING_SPEC §12.11): each agent's own brain inside the vault, and the Advisor's summary of them.

`vault/<ws>/agents/<agent>/` holds four Markdown notes (Obsidian-compatible, so the founder can read and edit them):
- `role.md`: the agent's role card (written from `role_cards.json` the first time);
- `found.md`: what it has found before, newest last, each with its date, the question and its sources;
- `missing.md`: what it is still missing (from "I don't know; I'd need…" and the Verifier's notes);
- `notes.md`: its working notes (free text; the founder may write here too).

An agent reads its own brain first (`prompt_block`), then the shared vault through its tools, and does new research
only for what is missing. The Advisor's brain is the whole vault plus `advisor_summary()`: a few lines per agent.
Writing is off unless the vault service says `brains_enabled` (the app turns it on), so test vaults stay untouched.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from loguru import logger

from app.knowledge.retrieval import Snippet, words

FOLDER = "agents"
FILES = ("role.md", "found.md", "missing.md", "notes.md")
KEEP_FOUND = 40  # entries kept in found.md (the oldest drop off; the meeting records keep the full history)
IN_PROMPT = 5  # past findings shown to the agent at the top of a turn
_MARK = re.compile(r"\n?<!-- .*? -->")
_ENTRY = re.compile(r"^## (?P<date>\d{4}-\d{2}-\d{2}) · (?P<q>.+)$", re.M)
_NEED = re.compile(r"I don't know;? I'?d need (?P<need>[^.]+)", re.I)
_lock = threading.Lock()


_BRAIN_PATH = re.compile(r"(?:^|[/\\])agents[/\\]([a-z_]+)[/\\]")
_CITED = re.compile(r"\[([^\]]+)\]")


# B4-fix2 F24: what makes two questions different although their words are nearly the same: a part-time CFO is not a
# full-time one. Each group is one side of a contrast; a word of a group in one question only, and they differ.
_CONTRAST = (
    re.compile(r"\b(?:part[\s-]time|fractional|half[\s-]time|interim|days?\s+a\s+week)\b", re.I),
    re.compile(r"\b(?:contractors?|freelancers?|outsourc\w*|agency)\b", re.I),
    re.compile(r"\b(?:remote)\b", re.I),
)
_NUMBER = re.compile(r"\b(?:one|two|three|four|five|six|seven|eight|nine|ten|\d+)\b", re.I)
_MONEY = re.compile(r"(?:[$€£₹]\s?|\b(?:USD|EUR|GBP|INR|AED)\s?)\d[\d,]*(?:\.\d+)?\s?(?:k|m|thousand|million)?\b", re.I)


def same_matter(asked: str, charter: str) -> bool:
    """F24: were these findings made for the decision the team works on now? The same topic (most words shared), with
    no contrast between them: part-time or not, contractor or not, another place, another number."""
    from app.conversation.threads import content_words, places_in

    if any(bool(side.search(asked)) != bool(side.search(charter)) for side in _CONTRAST):
        return False
    a, b = content_words(asked), content_words(charter)
    if places_in(a) != places_in(b):
        return False
    counts = {n.lower() for n in _NUMBER.findall(asked)}, {n.lower() for n in _NUMBER.findall(charter)}
    if counts[0] and counts[1] and counts[0] != counts[1]:
        return False
    return bool(a & b) and len(a & b) / min(len(a), len(b)) >= 0.6


def entries_on(body: str, charter: str) -> list[str]:
    """F24: the entries of an agent's `found.md` (or of a passage from it) that were made for this decision (every one
    when there is no charter), without those that hold raw text (F20)."""
    from app.conversation.raw_text import raw_inside

    entries = [e.strip() for e in re.split(r"(?m)^(?=## )", body)]
    return [
        e
        for e in entries
        if (found := _ENTRY.match(e)) is not None
        and not raw_inside(e)
        and (not charter or same_matter(found["q"], charter))
    ]


def without_figures(text: str) -> str:
    """An old finding as background: what was found, without its amounts (they were another question's)."""
    return _MONEY.sub("(an old figure)", text)


def brain_owner(path: str) -> str | None:
    """F148 (9 Dec): the agent whose brain a vault path is in ("agents/regulatory_tax/found.md" → "regulatory_tax")."""
    match = _BRAIN_PATH.search(path or "")
    return match.group(1) if match else None


def borrowed_from(path: str, own: str) -> str | None:
    """F148: the other agent whose brain this path is in, or None (the agent's own brain, or a shared vault note)."""
    owner = brain_owner(path)
    return owner if owner and owner != own else None


def attribute_borrowed(text: str, own: str) -> str:
    """F148: a sentence of `own`'s answer that cites another agent's brain says whose finding it is ("Regulatory & Tax
    found: …"), so an agent never presents another agent's brain as its own source."""
    from app.agents.verifier import split_sentences
    from app.voice.cast import name_of

    pieces = split_sentences(text or "")
    for i, piece in enumerate(pieces):
        others = [o for o in (borrowed_from(p, own) for p in _CITED.findall(piece)) if o]
        if not others or not piece.strip():
            continue
        name = name_of(others[0])
        if name.lower() in piece.lower():
            continue  # already attributed
        stripped = piece.lstrip()
        pieces[i] = piece[: len(piece) - len(stripped)] + f"{name} found: {stripped}"
    return "".join(pieces)


def _root(vault: Any) -> Path | None:
    manager = getattr(vault, "vault", None)
    root = getattr(manager, "root", None)
    return Path(root) if root is not None else None


def enabled(vault: Any) -> bool:
    return bool(getattr(vault, "brains_enabled", False)) and _root(vault) is not None


def _one_line(text: str, limit: int = 240) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1].rsplit(" ", 1)[0] + "…"


class AgentBrain:
    def __init__(self, root: Path, agent: str) -> None:
        self.agent = agent
        self.folder = root / FOLDER / agent

    @classmethod
    def of(cls, vault: Any, agent: str) -> AgentBrain | None:
        root = _root(vault)
        return cls(root, agent) if root is not None else None

    def _read(self, name: str) -> str:
        try:
            return (self.folder / name).read_text(encoding="utf-8")
        except OSError:
            return ""

    def _write(self, name: str, text: str) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / name).write_text(text, encoding="utf-8")

    # ------------------------------------------------------------------------------------------- writing
    def ensure(self) -> None:
        """The four notes exist; the role card is written from `role_cards.json` once (then it is the founder's)."""
        from app.agents import role_cards
        from app.voice.cast import name_of

        title = name_of(self.agent)
        if not (self.folder / "role.md").exists():
            card = role_cards.card(self.agent)
            body = card.prompt_block().replace("## Your role card (stay within it)", "").strip()
            self._write("role.md", f"---\nagent: {self.agent}\n---\n# {title}: role card\n\n{body}\n")
        heads = {"found.md": "what I have found before", "missing.md": "what I am still missing",
                 "notes.md": "working notes"}  # fmt: skip
        for name, head in heads.items():
            if not (self.folder / name).exists():
                self._write(name, f"---\nagent: {self.agent}\n---\n# {title}: {head}\n\n")

    def add_found(
        self, question: str, finding: str, sources: list[str], when: date | None = None, mark: str = ""
    ) -> None:
        """One finding, dated, with its question and sources. The oldest entries drop off past `KEEP_FOUND`.
        `mark` (B4b): the thread and the turn it came from, as a comment, so the entry can be withdrawn."""
        if not finding.strip():
            return
        when = when or date.today()
        with _lock:
            self.ensure()
            text = self._read("found.md")
            src = ", ".join(f"[[{s.removesuffix('.md')}]]" for s in dict.fromkeys(sources) if s) or "the books"
            entry = f"## {when.isoformat()} · {_one_line(question, 120)}\n{_one_line(finding, 600)}\nSources: {src}\n"
            entry += f"<!-- {mark} -->\n" if mark else ""
            head, *rest = text.split("\n## ")
            entries = [f"## {e.rstrip()}\n" for e in rest if e.strip()][-(KEEP_FOUND - 1) :]
            self._write("found.md", head.rstrip("\n") + "\n\n" + "\n".join([*entries, entry]))

    def note_missing(self, needs: list[str], when: date | None = None) -> None:
        needs = [n.strip() for n in needs if n.strip()]
        if not needs:
            return
        when = when or date.today()
        with _lock:
            self.ensure()
            text = self._read("missing.md")
            new = [n for n in needs if n.lower() not in text.lower()]
            if new:
                self._write("missing.md", text.rstrip("\n") + "\n" + "".join(f"- {when}: {n}\n" for n in new))

    # ------------------------------------------------------------------------------------------- reading
    def found(self) -> list[Snippet]:
        from app.conversation.raw_text import raw_inside

        text = self._read("found.md")
        out = []
        for match in _ENTRY.finditer(text):
            body = _MARK.sub("", text[match.end() :].split("\n## ", 1)[0]).strip()
            if raw_inside(match["q"]) or raw_inside(body):
                continue  # B4-fix2 F20: filed before the guard; the clean-up script moves it out
            out.append(Snippet(text=f"{match['q']}: {body}", source=f"{FOLDER}/{self.agent}/found.md",
                               title=self.agent, date=match["date"], layer="agent"))  # fmt: skip
        return out

    def missing(self) -> list[str]:
        return [ln[2:].strip() for ln in self._read("missing.md").splitlines() if ln.startswith("- ")]

    def notes(self) -> str:
        text = self._read("notes.md")
        return text.split("\n# ", 1)[-1].split("\n", 1)[-1].strip() if text else ""

    def relevant(self, question: str, k: int = IN_PROMPT) -> list[Snippet]:
        """Past findings on this question first, then the newest."""
        found = self.found()
        want = words(question)
        scored = sorted(enumerate(found), key=lambda p: (-len(want & words(p[1].text)), -p[0]))
        return [s for _, s in scored[:k]]

    def prompt_block(self, question: str, charter: str = "") -> str:
        """Read first, before the shared vault: what this agent already knows and still lacks. `charter` (B4-fix5 F41):
        the question of the meeting it is asked in: what it found for another one is background, however the turn is
        worded ("can we afford it?"), and George, whose figures are costs, is not shown it at all."""
        found = self.relevant(f"{question} {charter}".strip())
        missing = self.missing()[-5:]
        notes = self.notes()
        if not (found or missing or notes):
            return ""
        lines = ["", "", "## Your own brain (read this first; research only what is missing)"]
        if found:
            from app.conversation.decision_text import clean  # here: the conversation package imports the agents

            # B4-fix2 F24 (29 Dec: a part-time CFO got the full-time findings of the week before): for a decision, only
            # what was found for that same decision is reused; the rest is background, with no figure to quote
            matter = charter or question
            deciding = bool(charter or clean(question))
            mine = [s for s in found if not deciding or same_matter(s.text.split("?: ", 1)[0], matter)]
            other = [s for s in found if s not in mine and not (charter and self.agent == "financial_analyst")]
            if mine:
                lines.append("What you found before (with dates and sources; reuse it if it still answers the brief):")
                lines += [f"- {s.date}: {_one_line(s.text, 300)}" for s in mine]
            if other:
                lines.append(
                    "Background only: what you found for OTHER questions (each line starts with its question). Never "
                    "give it as an answer to the question you have now, and never a cost or runway effect from it:"
                )
                lines += [f"- {s.date}: {_one_line(without_figures(s.text), 300)}" for s in other]
        if missing:
            lines.append("What you were still missing: " + "; ".join(missing))
        if notes:
            lines.append(f"Your working notes: {_one_line(notes, 400)}")
        return "\n".join(lines) + "\n"

    def summary(self) -> str:
        found = self.found()
        if not found and not self.missing():
            return ""
        latest = found[-1] if found else None
        parts = [f"{len(found)} findings"]
        if latest is not None:
            parts.append(f"latest {latest.date}: {_one_line(latest.text, 140)}")
        if self.missing():
            parts.append(f"missing: {self.missing()[-1]}")
        return "; ".join(parts)


@dataclass(frozen=True)
class Remembered:
    """B4b (design 7.7): what an agent's finding is kept under: the thread, the turn (run) and the clean decision."""

    thread_id: str = ""
    turn_id: str = ""
    decision: str = ""

    def mark(self) -> str:
        return f"{self.thread_id or 'no thread'} · {self.turn_id}" if self.thread_id or self.turn_id else ""


def withdraw(vault: Any, turn_id: str) -> int:
    """B4b (7.7): the turn was dropped later: what the agents kept from it goes with it. How many entries went."""
    root = _root(vault)
    if not enabled(vault) or root is None or not turn_id or not (root / FOLDER).is_dir():
        return 0
    gone = 0
    for path in sorted((root / FOLDER).glob("*/found.md")):
        with _lock:
            try:
                head, *entries = path.read_text(encoding="utf-8").split("\n## ")
                kept = [e for e in entries if not re.search(rf"<!-- .* · {re.escape(turn_id)} -->", e)]
                if len(kept) < len(entries):
                    gone += len(entries) - len(kept)
                    path.write_text("\n## ".join([head, *kept]).rstrip("\n") + "\n", encoding="utf-8")
            except OSError as exc:
                logger.warning("{} not updated: {}", path, exc)
    if gone:
        logger.info("Agent memory: {} entries of the dropped turn {} withdrawn", gone, turn_id)
    return gone


def remember_result(vault: Any, agent: str, question: str, result: Any, memory: Remembered | None = None) -> None:
    """When an agent's job ends: its finding (with the sources it named) into found.md, and what it said it would need
    into missing.md. Only when brains are on; a disk problem never breaks the run.

    B4b (7.7), the guard: kept under the thread's clean decision (`memory`), never the raw message, and only when
    that decision is one and the Verifier passed the finding. An echo or an apology is nobody's memory."""
    if not enabled(vault) or agent in ("memo_writer", "verifier", "planner"):
        return
    brain = AgentBrain.of(vault, agent)
    if brain is None:
        return
    try:
        from app.conversation.raw_text import without_raw  # here: the conversation package imports the agents

        text = without_raw(str(getattr(result, "text", "") or ""))  # B4-fix2 F20: never her "I didn't follow that"
        # F148: another agent's brain is never recorded as one of this agent's own sources
        sources = [c.path for c in getattr(result, "citations", []) or [] if borrowed_from(c.path, agent) is None]
        needs = [m["need"] for m in _NEED.finditer(text)]
        if len(re.findall(r"[A-Za-z]+", text)) >= 3 and not needs:  # F128: a bare "OK." is not a finding
            memory = memory or Remembered(decision=question)
            from app.conversation.decision_text import clean  # here: the conversation package imports the agents

            decision = clean(memory.decision)
            if not decision:
                logger.info("Agent memory: refused for {} (no clean decision: {!r})", agent, memory.decision[:120])
            elif not getattr(result, "verified", True):
                logger.info("Agent memory: refused for {} (the Verifier did not pass the finding)", agent)
            else:
                brain.add_found(decision, text, sources, mark=memory.mark())
        brain.note_missing(needs)
    except OSError as exc:
        logger.warning("{}'s brain not updated: {}", agent, exc)


def brain_block(vault: Any, agent: str, question: str, charter: str = "") -> str:
    if not enabled(vault):
        return ""
    brain = AgentBrain.of(vault, agent)
    return brain.prompt_block(question, charter) if brain is not None else ""


def advisor_summary(root: Path | None, agents: list[str] | None = None) -> str:
    """A few lines per agent brain: part of the Advisor's brain, so she can brief each agent precisely."""
    if root is None or not (root / FOLDER).is_dir():
        return ""
    names = agents or sorted(p.name for p in (root / FOLDER).iterdir() if p.is_dir())
    lines = []
    for agent in names:
        line = AgentBrain(root, agent).summary()
        if line:
            lines.append(f"- {agent}: {line}")
    return "\n".join(lines)
