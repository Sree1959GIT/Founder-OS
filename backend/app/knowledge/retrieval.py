"""One retrieval interface (MEETING_SPEC §12.11), its vault engine and a fake for tests.

The agents and the Advisor only ever see `Retriever.search(query, k, folder)` returning `Snippet`s with a source and a
date. Today the engine is the vault's hybrid index (BM25 + dense, RRF, `engine/hybrid_rag.py`); another engine (for
example WeKnora, which the founder has considered) can be dropped in by writing one more class with the same method.
Adopting one is a separate decision.
"""

from __future__ import annotations

import re
from typing import Any, Protocol, runtime_checkable

from loguru import logger
from pydantic import BaseModel

_WORD = re.compile(r"[a-z0-9]+")
_STOP = {
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "is", "it", "we", "i", "our", "my", "you", "that",
    "this", "what", "should", "shall", "can", "could", "would", "do", "does", "with", "about", "be", "me", "us", "so",
}  # fmt: skip


def words(text: str) -> set[str]:
    """The content words of a text (lower case, no stop words): what topic matching compares."""
    return {w for w in _WORD.findall(text.lower()) if w not in _STOP and len(w) > 1}


class Snippet(BaseModel):
    """One retrieved piece, with where it came from (the Advisor says so when it matters, §12.10)."""

    text: str
    source: str  # a vault path ("decisions/2026-12-06-dubai.md") or "meeting:<file stem>"
    title: str = ""
    date: str = ""  # as written (YYYY-MM-DD), when known
    layer: str = "knowledge"  # knowledge | memory | agent

    def cite(self) -> str:
        when = f", {self.date}" if self.date else ""
        return f"{self.title or self.source}{when}"


@runtime_checkable
class Retriever(Protocol):
    def search(self, query: str, k: int = 4, folder: str | None = None) -> list[Snippet]: ...


class VaultRetriever:
    """The vault's hybrid index behind the interface. Never raises: no index yet, or a failure, is no snippets."""

    def __init__(self, vault_service: Any, *, mode: str = "bm25") -> None:
        self.vault_service = vault_service
        # BM25 by default: the understanding step has a ~1 s budget (§12.7) and BM25 needs no embedding call.
        self.mode = mode

    def search(self, query: str, k: int = 4, folder: str | None = None) -> list[Snippet]:
        index = getattr(self.vault_service, "index", None)
        if index is None or not query.strip():
            return []
        try:
            found = index.search(query, k=k, mode=self.mode, folder=folder)
        except Exception as exc:  # retrieval helps; it never blocks a turn
            logger.info("Vault retrieval skipped: {}", exc)
            return []
        out: list[Snippet] = []
        for r in found.get("results", []):
            meta = r.get("metadata") or {}
            date = str(meta.get("date") or meta.get("decided") or meta.get("created") or "")
            out.append(
                Snippet(
                    text=str(r.get("snippet") or r.get("text") or "")[:600],
                    source=str(r.get("path", "")),
                    title=str(r.get("title", "")),
                    date=date[:10],
                )
            )
        return out


class FakeRetriever:
    """Word-overlap search over fixed snippets (tests and the fake demo)."""

    def __init__(self, snippets: list[Snippet] | None = None) -> None:
        self.snippets = list(snippets or [])
        self.queries: list[str] = []

    def search(self, query: str, k: int = 4, folder: str | None = None) -> list[Snippet]:
        self.queries.append(query)
        want = words(query)
        scored = [
            (len(want & words(f"{s.title} {s.text}")), i, s)
            for i, s in enumerate(self.snippets)
            if folder is None or s.source.startswith(folder.strip("/") + "/")
        ]
        return [s for score, _, s in sorted(scored, key=lambda x: (-x[0], x[1])) if score > 0][:k]
