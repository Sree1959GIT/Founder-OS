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
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from loguru import logger
from pydantic import BaseModel, ConfigDict, Field

from app.conversation.basic_mode import Basic

Place = Literal["home", "meeting", "one_to_one"]
MeetingState = Literal["none", "open", "closing", "closed", "kept"]
LINES_KEPT = 20


class Waiting(BaseModel):
    """Her one open question or offer (was `manager.Asked`). The next owner turn answers it; an `open` question or an
    `offer` lapses after that one turn whatever was said."""

    kind: str  # stop | amendment | queue | number | said | open | offer | team | deeper | close_next | who | …
    ref: str = ""  # the run, amendment, queued question or agent on offer
    text: str = ""  # what yes takes as the owner's words (a number read back, the question an offer hands on)
    said: str = ""  # B4-fix2 F18: his own words before he answered her question (never lost when the answer is "new")
    tries: int = 0  # B4b (6.3): times an unclear answer was asked about (once per subject)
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


@dataclass
class Thread:
    """B1b (part 3): what were the ~30 flags on the manager's session, folded into the record. The handlers read and
    write them as `session.<name>` (the session hands them to the record); nothing else holds "where we are". Kept
    out of `situation.json` (runs, records and the exploring conversation are saved on their own)."""

    run_id: str | None = None  # the run this session's turns are about
    decision_run_id: str | None = None  # the last decision answered: what "that option" refers to
    decide_ask: str | None = None  # the run whose "decide, ask more, or park it?" was the last question
    options_given: str | None = None  # F168: the meeting run whose options and recommendation were given
    thread_new: set[str] = field(default_factory=set)  # B3 A3: topics the owner said are new (asked once)
    thread_offered: str = ""  # B4-fix2 F18: the thread she offered to pick up last (Home's offer): the one meant
    thread_settled: set[str] = field(default_factory=set)  # B4-fix2 F18: threads he was asked about and left: once each
    counsel_rounds: int = 0  # B3-fix item 15: exploring conversations on Home so far (her first line varies)
    left_there_said: int = 0  # B3-fix item 15: "we'll leave it there" lines so far (a second one is worded afresh)
    thread_asked: int = 0  # B3-fix item 15: "Pick that up, or is this new?" questions so far (worded afresh)
    thread_id: str | None = None  # B3 (design part 4): this session's topic thread (was last_record)
    quiet_said: int = 0  # B3 0.8: her answers to "Nobody is speaking." so far (each one says the state afresh)
    more: tuple[str, str, list[str]] | None = None  # founder W3: (run, the offer, what yes says)
    chose_asked: str | None = None  # founder Y2: the run whose either/or question a yes was asked about
    explored: str = ""  # the place or subject the founder explored last ("Dubai")
    exploring: dict[str, str] = field(default_factory=dict)  # run -> the place it explored
    superseded: set[str] = field(default_factory=set)  # F53: lookups a decision took over from
    staying: dict[str, str] = field(default_factory=dict)  # run -> the agent kept in its proposed team
    agreeing: dict[str, str] = field(default_factory=dict)  # run -> the restated decision, while its team waits
    depth: str = "quick"  # §2: Quick or Thorough
    focus_after: dict[str, str] = field(default_factory=dict)  # run -> "Let's stay focused on …" after its answer
    proposed_on: dict[str, str | None] = field(default_factory=dict)  # run -> the thread open when it was proposed
    offering: dict[str, str] = field(default_factory=dict)  # run -> "offer" | "resume" (her offer is to be
    # made), "offered" | "yes" (made; he said yes), until its plan is there
    deeper: dict[str, Any] = field(default_factory=dict)  # run -> its planned team, proposed once the owner says yes
    return_after: dict[str, str] = field(default_factory=dict)  # run -> the paused decision to come back to
    beside: dict[str, str] = field(default_factory=dict)  # agent -> its one-to-one answer beside the team's work
    kept_quietly: bool = False  # §11.19: this turn left the closing question; the meeting was kept open quietly
    in_boardroom: bool = False  # F174: the owner's screen is in the boardroom
    record: Any = None  # §11.20: the meeting record every agent turn in the meeting reads
    scenario_runs: dict[str, str] = field(default_factory=dict)  # run -> the follow-up it answers as a scenario
    counsel: Any = None  # §11.31: the exploring conversation on Home, before any team
    limited_said: bool = False  # §12.3: "my understanding is limited" is said once per session
    recapped: str = ""  # B4b: the run whose "Shall we pick up from the options?" she asked last
    reopened: str = ""  # B4b: the thread this meeting continues: its team is never introduced again
    meant: set[str] = field(default_factory=set)  # B4b (6.3): readings she asked about already (once each)
    meant_under: Any = None  # …and the question that was open under it
    basic: Basic = field(default_factory=Basic)  # B4b (7.6): no chat model at all: what was said and saved
    back_now: bool = False  # …it is back, and this turn's reply says so
    limited_now: bool = False  # …and this turn's reply carries it
    confirmed: set[str] = field(default_factory=set)  # decision runs whose intent was confirmed
    last_team: list[str] = field(default_factory=list)  # §11.27: the team of the last meeting agreed
    preset: dict[str, list[str]] = field(default_factory=dict)  # run -> the team from last time
    team_ran: bool = False  # §11.23: a team has met in this session
    # B1d item 3: the owner's last question (and the turn it was asked in): an agent given the floor answers it
    owner_question: str = ""
    owner_question_turn: int = 0
    # B1d item 10: the four presentation rules' state, which the voice kept for itself (B1c "still in the voice")
    closing_choice: str | None = None  # §5: "Shall I let <speaker> finish the point, or stop now?" asked about them
    close_held: list[Any] = field(default_factory=list)  # the lines paused while she asks it
    finish_or_move: Any = None  # F49: the cut summary, while she asks "Shall I finish the summary, or move on?"
    concur_unheard: str | None = None  # F131: "Do you agree…?" held before it was heard (its run)
    agenda_held: list[Any] = field(default_factory=list)  # §11.5: the agenda paused for the owner, resumed after
    moderating: str | None = None  # §11.10: "Shall we come back to <agent> after?" asked about this agent
    paused: bool = False  # B1d item 7: "talk to you later": no agenda and no prompt until the owner speaks
    # B4b (6.4): what he said about a decision not yet put as a choice, in his own words: context, never the decision
    context: list[str] = field(default_factory=list)
    no_decision: bool = False  # B1d item 2: this turn is a complaint's: the model call may not make it a decision


THREAD_FIELDS = frozenset(Thread.__dataclass_fields__)


class Situation(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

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
    # B1b (part 3): the team proposed and waiting for the owner's yes (was the floor's own `pending`), and the rest of
    # "where we are" (was the manager session's flags). Not saved to situation.json.
    pending: Any = Field(default=None, exclude=True)
    thread: Thread = Field(default_factory=Thread, exclude=True)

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
            "pending": str(getattr(self.pending, "question", "") or "") if self.pending is not None else "",
            "model": f"{self.model.mode}:{self.model.provider}:{self.model.model}".rstrip(":"),
            "cost_usd": round(self.cost_usd, 4),
        }

    def summary(self, lines: int = 6) -> str:
        """B1c item 2: the record in a few lines, for the one model call's prompt (so a follow-up to her own question
        stays on the thread): place, seats, floor, meeting and topic, her open question, the model in use, and the
        last few lines said."""
        if self.waiting is None:
            waiting = "nothing"
        else:
            asked = f': "{self.waiting.text}"' if self.waiting.kind == "open" and self.waiting.text else ""
            waiting = f"{self.waiting.kind}{asked} (a yes {self.waiting.yes_does()})"
        model = (
            f"local, {self.model.model or 'the local model'}"
            if self.model.mode == "local"
            else f"cloud, {self.model.provider or 'cloud'}{f' {self.model.model}' if self.model.model else ''}"
        )
        out = [
            f"Place: {self.place}. Seated: {', '.join(self.seats) or 'nobody'}. Floor: {self.floor}.",
            f"Meeting: {self.meeting}{f' ({self.agenda})' if self.agenda else ''}. Topic: {self.topic or '-'}.",
            f"Her open question: {waiting}.",
            f"Model in use: {model} (what the screen's header shows; a question about it is answered with this).",
        ]
        recent = [f"{s.speaker}: {s.text}" for s in self.lines[-lines:]]
        if recent:
            out.append("Last lines (newest last):\n" + "\n".join(recent))
        return "\n".join(out)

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
