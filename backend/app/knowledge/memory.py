"""The memory layer (MEETING_SPEC §12.10): what was discussed and decided before, retrieved by topic.

§8's full cross-day design comes later; this uses what already exists: the meeting records written to
`data/<workspace>/meetings/<date>-<topic>.json` (§11.24) and the decision notes in the vault (through the Retriever).
From a record it takes the objective, the leading option, the options, what is still open, and anything the owner
said about what he prefers ("I'd rather…", "I don't want…").
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from loguru import logger

from app.knowledge.retrieval import Snippet, words

_PREFERS = re.compile(
    r"\b(i(?:'d| would) rather|i prefer|i don't want|i do not want|i'd like to keep|we never|we always|"
    r"i'm not keen|i am not keen|my priority|for me the key)\b",
    re.I,
)
_VAGUE_TIME = re.compile(r"\b(yesterday|last time|earlier|before|same as|again|the \w+ thing)\b", re.I)


def _date(stem: str) -> str:
    match = re.match(r"(\d{4}-\d{2}-\d{2})", stem)
    return match.group(1) if match else ""


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _option(value: Any) -> str:
    """One option as words: a string as it is, a dict by its label or name."""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        return _text(value.get("label") or value.get("name")).strip()
    return ""


class MeetingMemory:
    """Earlier meetings of this workspace, best match first. A missing or damaged file is skipped, never raised."""

    def __init__(self, folder: Path | None) -> None:
        self.folder = folder

    def _records(self) -> list[tuple[str, dict[str, Any]]]:
        if self.folder is None or not self.folder.is_dir():
            return []
        out: list[tuple[str, dict[str, Any]]] = []
        for path in sorted(self.folder.glob("*.json")):
            try:
                rec = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                logger.info("Meeting record {} skipped: {}", path.name, exc)
                continue
            if isinstance(rec, dict):
                out.append((path.stem, rec))
            else:
                logger.info("Meeting record {} skipped: not an object", path.name)
        return out

    def recall(self, query: str, k: int = 2) -> list[Snippet]:
        """Earlier meetings on the topic of `query`. A vague reference ("same as yesterday?", "the Dubai thing")
        with no topic words of its own gets the latest meetings."""
        records = self._records()
        if not records:
            return []
        want = words(query)
        scored = []
        for i, (stem, rec) in enumerate(records):
            topic = words(f"{_text(rec.get('objective'))} {stem.replace('-', ' ')}")
            scored.append((len(want & topic), i, stem, rec))
        best = [s for s in sorted(scored, key=lambda x: (-x[0], -x[1])) if s[0] > 0][:k]
        if not best and (_VAGUE_TIME.search(query) or not want):
            best = sorted(scored, key=lambda x: -x[1])[:k]  # newest first
        return [self._snippet(stem, rec) for _, _, stem, rec in best]

    @staticmethod
    def _snippet(stem: str, rec: dict[str, Any]) -> Snippet:
        """F117: options are plain strings in the records the meeting writes (`MeetingRecord.options`); older or
        hand-made ones may hold {"label": …}. Both are read; anything else in a field is skipped."""
        parts = [f"Meeting: {_text(rec.get('objective')).strip()}"]
        if rec.get("leading"):
            parts.append(f"Leaning towards: {_text(rec['leading'])}.")
        raw = rec.get("options")
        options = [o for o in (_option(x) for x in (raw if isinstance(raw, list) else [])) if o][:3]
        if options:
            parts.append(f"Options: {'; '.join(options)}.")
        raw_talk = rec.get("talk")
        talk = [t for t in (raw_talk if isinstance(raw_talk, list) else []) if isinstance(t, dict)]
        said = [(_text(t.get("speaker")), _text(t.get("text"))) for t in talk]
        open_qs = [text for who, text in said if who != "founder" and text.endswith("?")]
        if open_qs:
            parts.append(f"Last open question: {open_qs[-1]}")
        prefs = [text for who, text in said if who == "founder" and _PREFERS.search(text)]
        if prefs:
            parts.append(f"The owner said: {' / '.join(prefs[-2:])}")
        return Snippet(text=" ".join(parts)[:700], source=f"meeting:{stem}", title="meeting", date=_date(stem),
                       layer="memory")  # fmt: skip
