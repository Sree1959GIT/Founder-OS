"""Who speaks with which voice (M7g-1, founder brief item 4): one Kokoro voice per agent, from `voices.json`.

The voices are data, never agent logic: a voice is changed in the file. The Advisor keeps af_heart. An agent the
file does not know (a perspective lens instance, a future agent) speaks with the Advisor's voice and its own name.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from app.agents.registry import REGISTRY

FILE = Path(__file__).with_name("voices.json")
HOST = "advisor"
HOST_VOICE = "af_heart"


@dataclass(frozen=True)
class Voice:
    speaker: str
    name: str
    voice: str
    accent: str
    intro: str
    hello: str
    role: str = ""  # M7g-2a: the few words in the team proposal ("for the numbers")
    open: str = ""  # M7g-2a: the opening line when the founder asks for this agent alone
    first_name: str = ""  # B2a (design part 6): the agent's fixed first name ("George"); "" for one with none


class Cast:
    def __init__(self, entries: dict[str, dict[str, str]]) -> None:
        self._entries = {k: v for k, v in entries.items() if not k.startswith("_") and isinstance(v, dict)}

    def get(self, speaker: str) -> Voice:
        entry = self._entries.get(speaker) or {}
        host = self._entries.get(HOST) or {}
        return Voice(
            speaker=speaker,
            name=name_of(speaker),
            voice=str(entry.get("voice") or host.get("voice") or HOST_VOICE),
            accent=str(entry.get("accent") or ""),
            intro=str(entry.get("intro") or f"{name_of(speaker)} joins us."),
            hello=str(entry.get("hello") or f"{name_of(speaker)} here."),
            role=str(entry.get("role") or ""),
            open=str(entry.get("open") or f"{name_of(speaker)} here. What would you like to ask me?"),
            first_name=str(entry.get("first_name") or ""),
        )

    def voice(self, speaker: str | None) -> str:
        return self.get(speaker or HOST).voice

    def everyone(self) -> list[Voice]:
        return [self.get(speaker) for speaker in self._entries]


def name_of(speaker: str) -> str:
    spec = REGISTRY.get(speaker)
    return spec.title if spec is not None else speaker.replace("_", " ").title()


def first_name_of(speaker: str) -> str:
    """B2a: the agent's first name ("George"), "" when it has none (the Planner, the Verifier, a lens instance)."""
    return load_cast().get(speaker).first_name


def first_names() -> dict[str, str]:
    """B2a: every agent's first name, the Advisor's (Meera) included: {"financial_analyst": "George", ...}."""
    return {v.speaker: v.first_name for v in load_cast().everyone() if v.first_name}


def named_as(speaker: str) -> str:
    """B2a: how a seat or card names the agent: "George · Financial Analyst"; the Advisor's seat still reads
    "Advisor" (founder decision 2); an agent with no first name: its title."""
    first = first_name_of(speaker)
    return f"{first} \u00b7 {name_of(speaker)}" if first and speaker != HOST else name_of(speaker)


@lru_cache(maxsize=1)
def load_cast(path: Path = FILE) -> Cast:
    try:
        return Cast(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):  # a damaged file must not silence the voice: everyone speaks as the Advisor
        return Cast({})
