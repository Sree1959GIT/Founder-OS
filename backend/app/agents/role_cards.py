"""Role cards (MEETING_SPEC §3): what each agent is for, may and must not speak about, its sources, how it reports,
and when it says "I don't know". Data in `role_cards.json`, read at every agent turn (an edit applies at once) and
by the floor (whose question is it?). An agent with no card gets a neutral one, so a new agent never breaks a run.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from loguru import logger
from pydantic import BaseModel, Field

FILE = Path(__file__).with_name("role_cards.json")


class RoleCard(BaseModel):
    purpose: str = ""
    may_speak_about: list[str] = Field(default_factory=list)
    must_not_speak_about: list[str] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)
    reports: str = "One or two sentences aloud; details on screen."
    dont_know: str = ""
    needs: str = ""
    topics: list[str] = Field(default_factory=list)
    order: int = 50

    def prompt_block(self) -> str:
        """The card as the agent reads it at the top of every turn."""
        lines = ["", "", "## Your role card (stay within it)"]
        if self.purpose:
            lines.append(f"- Purpose: {self.purpose}")
        if self.may_speak_about:
            lines.append(f"- You may speak about: {', '.join(self.may_speak_about)}.")
        if self.must_not_speak_about:
            lines.append(f"- You must not speak about: {', '.join(self.must_not_speak_about)}.")
        if self.sources:
            lines.append(f"- Sources you may use: {', '.join(self.sources)}.")
        lines.append(f"- How you report: {self.reports}")
        # F148 (9 Dec): only its own brain and sources are its own; another agent's brain note is that agent's finding
        lines.append(
            "- Your sources are your own brain (agents/<you>/) and the sources you looked up. A note from another "
            "agent's brain (agents/<other>/) is that agent's finding: attribute it by that agent's name "
            '("<Agent> found …"), never present it as your own source.'
        )
        if self.dont_know:
            need = f" Say \"I don't know; I'd need {self.needs}.\" instead of guessing." if self.needs else ""
            lines.append(f"- When you don't know: {self.dont_know}{need}")
        return "\n".join(lines) + "\n"


def _read(path: Path) -> dict[str, RoleCard]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return {k: RoleCard.model_validate(v) for k, v in raw.items() if not k.startswith("_") and isinstance(v, dict)}
    except (OSError, ValueError) as exc:  # a damaged file must never stop a run: agents keep their prompts
        logger.warning("Role cards unreadable ({}): agents run without them", exc)
        return {}


def cards(path: Path = FILE) -> dict[str, RoleCard]:
    """All cards, read from the file every time (small; edits apply without a restart)."""
    return _read(path)


def card(agent: str, path: Path = FILE) -> RoleCard:
    return cards(path).get(agent) or RoleCard()


def prompt_block(agent: str) -> str:
    return card(agent).prompt_block() + names_block(agent)


def names_block(agent: str) -> str:
    """B4-fix2 F26 (29 Dec: Priya said "I don't have a Priya on my team"): its own first name and who the others are."""
    from app.voice.cast import first_names, name_of  # here: the voice package imports the agents

    names = first_names()
    mine = names.get(agent)
    if not mine:
        return ""
    others = ", ".join(f"{n} ({name_of(a)})" for a, n in names.items() if a != agent)
    return (
        f'- Your name is {mine}. You are {mine}, {name_of(agent)}; speak as "I", never about {mine} as someone else.\n'
        f"- The others: {others}. Give only your own findings; what another of them found is theirs to say.\n"
    )


def as_itself(text: str, agent: str) -> str:
    """F26, F19: an agent's words without the sentences that speak of itself by name as someone else ("George and Emma
    haven't landed yet", "I don't have a Priya on my team"). "I'm Priya." stays."""
    from app.voice.cast import first_names

    mine = first_names().get(agent)
    if not mine or mine not in text:
        return text
    self_named = re.compile(rf"\b(?:I'm|I am|this is|my name is|it's|as)\s+{mine}\b", re.I)
    out = []
    for line in text.split("\n"):
        parts = re.split(r"(?<=[.!?])\s+", line)
        kept = [p for p in parts if not re.search(rf"\b{mine}\b", p) or self_named.search(p.replace("\u2019", "'"))]
        if kept or not line.strip():
            out.append(" ".join(kept))
    return "\n".join(out).strip()


def owner_of(text: str, team: list[str], path: Path = FILE) -> str | None:
    """The agent at the table whose domain `text` is about (by its card's topics), or None. The most specific
    domain wins: tax before money, people before money, in the cards' seat order otherwise."""
    every = cards(path)
    # Narrow domains first, so "the tax cost" is Regulatory & Tax's and "hiring cost" People & Ops'.
    ranked = sorted(team, key=lambda a: (a == "financial_analyst", every.get(a, RoleCard()).order))
    for agent in ranked:
        topics = every.get(agent, RoleCard()).topics
        if topics and re.search(r"\b(?:" + "|".join(topics) + r")\b", text, re.I):
            return agent
    return None


def seat_order(agents: list[str], path: Path = FILE) -> list[str]:
    """The findings round order (§4): Librarian, Financial Analyst, Market Scout, then the others."""
    every = cards(path)
    return sorted(agents, key=lambda a: every.get(a, RoleCard()).order)
