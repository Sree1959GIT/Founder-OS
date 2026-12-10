"""Context & deliberation, part 1 (B1): the situation record.

One small record per session: what the app believes about "where we are". Everything reads it; only the turn step
(`turn_step.py`) writes it. It is saved to `data/<ws>/situation.json` (one entry per session) and every change is
logged in one line to `data/<ws>/situation.log`, so a bug report shows what the app believed at that minute.

The screen draws its seats exactly from `seats`: there is no seat logic of its own (part 8 b, d).

Fields (design part 1):
- place, seats and floor: Home, a boardroom meeting or a boardroom one-to-one; who is seated; who has the floor
- meeting and thread: the meeting state, the agenda step, the topic and decision line, who has been introduced
- waiting for: her ONE open question or offer and what yes or no does; an open question or offer lapses after one
  owner turn
- intent, model and cost: what, why and limits; cloud or local, with provider and model; the last 20 lines; the cost
"""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from loguru import logger
from pydantic import BaseModel, Field

Place = Literal["home", "meeting", "one_to_one"]
MeetingState = Literal["none", "open", "closing", "closed", "kept"]
LINES_KEPT = 20


class Waiting(BaseModel):
    """Her one open question or offer (was `manager.Asked`). The next owner turn answers it; an `open` question or an
    `offer` lapses after that one turn whatever was said."""

    kind: str  # stop | amendment | queue | number | said | open | offer | team | deeper | close_next | who | …
    ref: str = ""  # the run, amendment, queued question or agent on offer
    text: str = ""  # what yes takes as the owner's words (a number read back, the question an offer hands on)
    opened_turn: int = 0  # the owner turn it was asked on (set by the record)

    def yes_does(self) -> str:
        """What yes does, in a few words (for the log and the model's state block)."""
        return {
            "stop": "stops the team",
            "amendment": "restarts with the change",
            "queue": "asks the queued question now",
            "number": "takes the number as read back",
            "offer": f"hands the question to {self.ref or 'the agent offered'}",
            "open": "answers her question",
            "team": "agrees the team",
            "deeper": "proposes the team",
            "close_next": "writes the memo (no: keeps it open)",
            "who": "names the agent",
        }.get(self.kind, "answers her question")


class Intent(BaseModel):
    what: str = ""
    why: str = ""
    limits: str = ""


class ModelStatus(BaseModel):
    mode: Literal["cloud", "local"] = "local"
    provider: str = ""
    model: str = ""


class Said(BaseModel):
    speaker: str
    text: str


class Situation(BaseModel):
    session_id: str
    workspace: str = "default"
    turn: int = 0  # owner turns taken
    place: Place = "home"
    screen: Literal["home", "boardroom"] = "home"
    seats: list[str] = Field(default_factory=list, description="who sits at the table besides the Advisor")
    floor: str = "advisor"  # who has the floor: "advisor" or an agent type
    meeting: MeetingState = "none"
    agenda: str = ""  # the agenda step: round | agent | closing | waiting:concur | …
    topic: str = ""
    decision: str = ""
    introduced: list[str] = Field(default_factory=list)
    waiting: Waiting | None = None
    intent: Intent = Field(default_factory=Intent)
    model: ModelStatus = Field(default_factory=ModelStatus)
    lines: list[Said] = Field(default_factory=list)
    cost_usd: float = 0.0
    last_rule: str = ""  # the rule that took the last owner turn ("" = the one model call)
    advisor_calls: int = 0  # her model calls in the last owner turn (design: at most one)

    # --- the parts the log compares --------------------------------------------------------------------------------
    def brief(self) -> dict[str, Any]:
        return {
            "place": self.place,
            "screen": self.screen,
            "seats": list(self.seats),
            "floor": self.floor,
            "meeting": self.meeting,
            "agenda": self.agenda,
            "topic": self.topic,
            "decision": self.decision,
            "introduced": list(self.introduced),
            "waiting": f"{self.waiting.kind}:{self.waiting.ref}" if self.waiting is not None else "",
            "model": f"{self.model.mode}:{self.model.provider}:{self.model.model}".rstrip(":"),
            "cost_usd": round(self.cost_usd, 4),
        }

    def summary(self) -> str:
        """The record in a few lines, for the one model call's prompt."""
        waiting = f"{self.waiting.kind} ({self.waiting.yes_does()})" if self.waiting is not None else "nothing"
        return (
            f"Place: {self.place}. Seated: {', '.join(self.seats) or 'nobody'}. Floor: {self.floor}. "
            f"Meeting: {self.meeting}{f' ({self.agenda})' if self.agenda else ''}. Topic: {self.topic or '-'}. "
            f"Waiting for: {waiting}."
        )

    def say(self, speaker: str, text: str) -> None:
        if text.strip():
            self.lines.append(Said(speaker=speaker, text=text.strip()))
            del self.lines[:-LINES_KEPT]


class SituationLog:
    """Saves each session's record to `situation.json` and logs every change in one line to `situation.log`.
    `directory` None: memory only (tests)."""

    def __init__(self, directory: Path | None = None) -> None:
        self.directory = directory
        self._lock = threading.Lock()
        self._last: dict[str, dict[str, Any]] = {}

    def changes(self, situation: Situation) -> dict[str, Any]:
        now, before = situation.brief(), self._last.get(situation.session_id, {})
        return {k: v for k, v in now.items() if before.get(k) != v}

    def write(self, situation: Situation, why: str) -> dict[str, Any]:
        """Saves the record; returns what changed (logged in one line)."""
        changed = self.changes(situation)
        self._last[situation.session_id] = situation.brief()
        if not changed:
            return changed
        line = f"{datetime.now(UTC).isoformat(timespec='seconds')} {situation.session_id} turn {situation.turn} " + (
            f"[{why}] " + " ".join(f"{k}={json.dumps(v, ensure_ascii=False)}" for k, v in changed.items())
        )
        logger.debug("Situation: {}", line)
        if self.directory is None:
            return changed
        try:
            with self._lock:
                self.directory.mkdir(parents=True, exist_ok=True)
                with (self.directory / "situation.log").open("a", encoding="utf-8") as log:
                    log.write(line + "\n")
                path = self.directory / "situation.json"
                saved: dict[str, Any] = {}
                if path.exists():
                    try:
                        saved = json.loads(path.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        saved = {}
                saved[situation.session_id] = situation.model_dump(mode="json")
                path.write_text(json.dumps(saved, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError as exc:  # the record helps a bug report; it never stops a turn
            logger.warning("Situation record not saved: {}", exc)
        return changed
