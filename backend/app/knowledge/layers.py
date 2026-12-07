"""The Advisor is the company's brain (MEETING_SPEC §12.10): three layers behind every understanding step and line.

- Knowledge: retrieval over the whole vault (documents, data summaries, past decision records and memos).
- Context: the conversation so far and, in a meeting, the meeting record (§11.20). The caller passes it in.
- Memory: earlier conversations and meetings by topic (`MeetingMemory`), with open questions and the owner's stated
  preferences.
Plus, for the gatekeeper role of §12.11, a short summary of every agent's brain.

Numbers never come from here: snippets help her understand and say where something came from ("From the memo on
6 December…"); figures are still the engine's (PRD §3).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from loguru import logger
from pydantic import BaseModel, Field

from app.knowledge.brains import advisor_summary
from app.knowledge.memory import MeetingMemory
from app.knowledge.retrieval import Retriever, Snippet

T = TypeVar("T")


def _safe(layer: str, read: Callable[[], T], empty: T) -> T:
    """F117: a layer that fails is logged and left out. The brain helps a turn; it never silences one."""
    try:
        return read()
    except Exception as exc:  # any bug or disk problem in one layer
        logger.opt(exception=exc).warning("The {} layer failed; the turn goes on without it: {}", layer, exc)
        return empty


class Layers(BaseModel):
    knowledge: list[Snippet] = Field(default_factory=list)
    context: str = ""
    memory: list[Snippet] = Field(default_factory=list)
    agents: str = ""

    def prompt_block(self) -> str:
        parts: list[str] = []
        if self.knowledge:
            parts.append("Knowledge (the vault; cite as 'From <title>, <date>' when it matters):")
            parts += [f"- [{s.cite()}] {s.text[:400]}" for s in self.knowledge]
        if self.memory:
            parts.append("Memory (earlier meetings and decisions):")
            parts += [f"- [{s.cite()}] {s.text[:400]}" for s in self.memory]
        if self.agents:
            parts.append(f"What each agent's brain holds:\n{self.agents}")
        if self.context:
            parts.append(f"Context (this conversation):\n{self.context}")
        return "\n".join(parts)

    def sources(self) -> list[str]:
        return [s.source for s in [*self.knowledge, *self.memory]]


class AdvisorBrain:
    def __init__(
        self,
        retriever: Retriever | None = None,
        memory: MeetingMemory | None = None,
        vault_root: Path | None = None,
    ) -> None:
        self.retriever = retriever
        self.memory = memory
        self.vault_root = vault_root

    def layers(self, text: str, context: str = "", *, topic: str = "", k: int = 3) -> Layers:
        """`topic`: the decision at hand, so a short or vague turn ("same as yesterday?") still finds its notes."""
        query = f"{text} {topic}".strip()
        retriever, memory_ = self.retriever, self.memory
        knowledge = _safe("knowledge", lambda: retriever.search(query, k=k), []) if retriever is not None else []
        memory = _safe("memory", lambda: memory_.recall(query, k=2), []) if memory_ is not None else []
        agents = _safe("agents' brains", lambda: advisor_summary(self.vault_root), "")
        return Layers(knowledge=knowledge, context=context, memory=memory, agents=agents)
