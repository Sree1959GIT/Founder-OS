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
    first: str = ""  # B2 (founder decision, 10 Dec): the first name ("Sarah"); "" for an agent without one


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
            first=str(entry.get("first") or ""),
        )

    def voice(self, speaker: str | None) -> str:
        return self.get(speaker or HOST).voice

    def everyone(self) -> list[Voice]:
        return [self.get(speaker) for speaker in self._entries]


def name_of(speaker: str) -> str:
    spec = REGISTRY.get(speaker)
    return spec.title if spec is not None else speaker.replace("_", " ").title()


def first_name(speaker: str) -> str:
    """B2: the agent's first name from `voices.json` ("Sarah" for the Prioritiser, "Meera" for the Advisor), or ""."""
    try:
        return load_cast().get(speaker).first
    except Exception:  # a missing or broken voices file never breaks a line
        return ""


def first_names() -> dict[str, str]:
    """B2: agent type -> first name, for every agent that has one (the Advisor included)."""
    try:
        cast = load_cast()
        return {v.speaker: v.first for v in cast.everyone() if v.first}
    except Exception:
        return {}


def called(speaker: str) -> str:
    """B2 A1: how the Advisor names an agent joining: "Sarah, the Prioritiser" (the role alone without a first name:
    "the Prioritiser")."""
    from app.conversation.agree import the

    role = the(name_of(speaker))
    first = first_name(speaker)
    return f"{first}, {role}" if first and speaker != HOST else role


@lru_cache(maxsize=1)
def load_cast(path: Path = FILE) -> Cast:
    try:
        return Cast(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):  # a damaged file must not silence the voice: everyone speaks as the Advisor
        return Cast({})
