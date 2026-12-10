"""Context & deliberation, part 2 (B1): ONE turn step.

`TurnStep.turn(session, text)` takes every owner turn, typed or spoken (the voice session hands its turns to the
manager, whose `turn` is this step's front door), and `TurnStep.event(session, kind)` every app event (an agent
finished, the time box, a silence, a model switch). It is the only writer of the situation record
(`situation.py`).

1. Rules first, with no model, each checked against the record: stop; close, memo or keep open; "thank you" or
   "that's all" (ends a one-to-one: the floor goes back to the Advisor, founder decision 3); talk to X (by role, a tap,
   "X, …", or a first name once B2 adds them: `FIRST_NAMES`); add X (anywhere); continue; next steps; switch to local;
   repeat; a yes or no to her open question.
2. Otherwise at most ONE model call understands the turn and words her reply (`ConversationManager._route`). Her
   model calls in the turn are counted (`Situation.advisor_calls`).
3. The record picks the next speaker, never a model: a one-to-one keeps its agent until a rule moves the floor
   (`held`), and the seats the screen draws are the record's (`seats`).
"""

from __future__ import annotations

import contextvars
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from app.agents.registry import REGISTRY
from app.conversation.classifier import by_rules, is_filler, is_noise, plain
from app.conversation.floor import FloorState
from app.conversation.situation import Situation, SituationLog, Waiting
from app.voice import boardroom
from app.voice.meeting import STOP_WORK

if TYPE_CHECKING:
    from app.conversation.manager import ConversationManager, Session, TurnOutcome

# B2 adds the agents' first names (design part 6); the hook is here so talk-to already reads them.
FIRST_NAMES: dict[str, str] = {}

# Founder decision 3 (10 Dec): "Thank you" / "that's all" ends a one-to-one and hands the floor back to the Advisor.
THANKS_END = re.compile(
    r"^(?:(?:ok(?:ay)?|great|good|perfect|right|alright|lovely|brilliant|cool|super)[\s,.!]+)*"
    r"(?:(?:thank\s+you|thanks|cheers)(?:\s+(?:so|very)\s+much)?(?:[\s,.!]+(?:[\w'&]+\s*){0,3}?)?"
    r"(?:[\s,.!]+(?:that'?s\s+all|that\s+is\s+all|that'?ll\s+be\s+all|that'?s\s+it)(?:\s+for\s+now)?)?"
    r"|that'?s\s+all(?:\s+for\s+now)?|that\s+is\s+all|that'?ll\s+be\s+all(?:\s+for\s+now)?)"
    r"[\s.!]*$",
    re.I,
)
# Words after "thank you" that make it something else ("thank you, close the meeting" is a close; "thanks, and what
# about rents?" a question)
_MORE_THAN_THANKS = re.compile(r"\b(close|memo|what|why|how|who|when|where|can|could|tell|and|but|next)\b", re.I)

# The rules, in the order they are checked (design part 2.1). Each name is logged as the record's `last_rule`.
RULES = (
    "stop",
    "close",  # close, memo or keep open
    "thanks",
    "add",
    "talk_to",
    "continue",
    "next_steps",
    "local",
    "repeat",
    "answer",  # a yes or no to her open question
    "held",  # the one-to-one keeps its agent (part 2.3)
)

# The record of the owner turn being taken: her model calls in it are counted by the understanding provider, which
# every Advisor call goes through (the understanding step and generated speech alike).
CURRENT: contextvars.ContextVar[Situation | None] = contextvars.ContextVar("situation", default=None)


def count_advisor_call() -> None:
    sit = CURRENT.get()
    if sit is not None:
        sit.advisor_calls += 1


def thanks_end(text: str) -> bool:
    """ "Thank you.", "Thanks, that's all.", "Okay, thank you Devil's Advocate.", "That's all for now." """
    said = text.strip().replace("\u2019", "'")
    if not THANKS_END.match(said):
        return False
    thanked = re.search(r"\b(?:thank\s+you|thanks|cheers)\b(?P<rest>.*)$", said, flags=re.I)
    rest = re.sub(
        r"\b(?:that'?s|that is|that'?ll be)\s+(?:all|it)(?:\s+for\s+now)?", "", thanked["rest"] if thanked else ""
    )
    return not _MORE_THAN_THANKS.search(rest)


@dataclass
class Rule:
    name: str
    agent: str = ""


class TurnStep:
    def __init__(self, manager: ConversationManager) -> None:
        self.manager = manager
        self.log = SituationLog()
        # outside a meeting: who sits at the one-to-one's table (the agent talked to, and members the owner added)
        self.tables: dict[str, list[str]] = {}

    # --- the record ------------------------------------------------------------------------------------------------
    def record(self, session: Session) -> Situation:
        return session.situation

    def seats(self, session: Session) -> list[str]:
        """Who sits at the table besides the Advisor: exactly what the screen draws.

        A meeting at the table: its roster (while the memo is written after the close, the agreed team and the Memo
        Writer). A one-to-one outside a meeting (after a close included, part 8 b): its agent and any member the owner
        added. A team proposed and waiting for the owner's yes: that team. Otherwise the room at rest: every agent."""
        floor = session.floor
        roster = floor.seats()
        if roster is not None:
            return list(roster)
        table = self.tables.get(session.id) or []
        if floor.talking_to and floor.talking_to not in table:
            table = [floor.talking_to]
        if table:
            self.tables[session.id] = table
            return list(table)
        proposed = self.manager.proposed_team(session)
        if proposed:
            return proposed
        return [a for a, spec in REGISTRY.items() if spec.spawnable and a != "planner"]

    def place(self, session: Session) -> str:
        floor = session.floor
        if floor.in_meeting or floor.memo_table is not None:
            return "meeting"
        if floor.talking_to or self.tables.get(session.id):
            return "one_to_one"
        return "home"

    def refresh(self, session: Session) -> Situation:
        """Brings the record up to date with the meeting mechanics (the floor's agenda and roster, the run's cost and
        model) before a rule reads it, or after a handler changed them."""
        sit, floor, m = session.situation, session.floor, self.manager
        over = floor.talking_to is None and not floor.in_meeting and floor.state is not FloorState.AGENT
        if over and session.id in self.tables and not self._added_here(session):
            self.tables.pop(session.id, None)  # the one-to-one is over (back to the Advisor, a close): its table too
        sit.place = self.place(session)  # type: ignore[assignment]
        sit.screen = "boardroom" if session.in_boardroom or sit.place != "home" else "home"
        sit.seats = self.seats(session)
        sit.floor = floor.holder()
        state = floor.state.value
        if floor.in_meeting:
            sit.meeting = "closing" if state == "closing" else "open"
        elif state == "closed":
            sit.meeting = "closed"
        elif session.kept_quietly or (m.kept_meeting is not None and sit.meeting in ("open", "closing", "kept")):
            sit.meeting = "kept"
        elif sit.meeting in ("open", "closing"):
            sit.meeting = "closed"
        sit.agenda = (state + (f":waiting:{floor.waiting[1]}" if floor.waiting else "")) if floor.in_meeting else ""
        sit.topic = m.decision_topic(session.id) or sit.topic
        sit.decision = floor.objective or (floor.pending.question if floor.pending is not None else "") or sit.decision
        router = m.orchestrator.router
        sit.model.mode = "local" if (router.stay_local or not router.cloud_allowed) else "cloud"
        cloud = getattr(router, "cloud", None)
        sit.model.provider = "" if sit.model.mode == "local" else str(getattr(cloud, "name", "") or "")
        sit.model.model = str(getattr(cloud if sit.model.mode == "cloud" else router.local, "model", "") or "")
        sit.cost_usd = float(getattr(router, "spent_usd", 0.0) or 0.0)
        return sit

    def _added_here(self, session: Session) -> bool:
        """A table outside a meeting with more than one member stays while the owner is back with the Advisor."""
        return len(self.tables.get(session.id) or []) > 1 and session.floor.state is not FloorState.CLOSED

    def write(self, session: Session, why: str) -> Situation:
        sit = self.refresh(session)
        self.log.write(sit, why)
        return sit

    # --- rules ----------------------------------------------------------------------------------------------------
    def rule(self, session: Session, text: str) -> Rule | None:
        """The rule that takes this owner turn, by its words and the record; None: the one model call takes it."""
        m, sit = self.manager, self.refresh(session)
        said = text.strip().replace("\u2019", "'")
        words = plain(said)
        if not words:
            return None
        if by_rules(said) == "stop" or STOP_WORK.match(words):
            return Rule("stop")
        if boardroom.meeting_command(said) is not None:
            return Rule("close")
        if (sit.place == "one_to_one" or session.floor.talking_to) and thanks_end(said):
            return Rule("thanks", session.floor.talking_to or "")
        added = m.add_request(said)
        if added is not None:
            return Rule("add", added)
        named = self.first_name(said)
        if named is not None:
            return Rule("talk_to", named)
        request = m.talk_request(said)
        if request is not None:
            return Rule("talk_to", request[0])
        if m.continue_target(session, said) is not None:
            return Rule("continue")
        if m.next_steps_rule(session, said):
            return Rule("next_steps")
        if m.local_rule(session, said):
            return Rule("local")
        if m.repeat_rule(session, said):
            return Rule("repeat")
        if session.asked is not None and m.yes_no_rule(session, said):
            return Rule("answer", session.asked.kind)
        held = self.held(session, said)
        if held is not None:
            return Rule("held", held)  # last: the one-to-one's own record rules (repeat, continue) come first
        return None

    def first_name(self, text: str) -> str | None:
        """B2 hook (design part 6): "George, …" or "talk to George" by an agent's first name."""
        if not FIRST_NAMES:
            return None
        lead = re.match(r"^\W*(?:(?:i want to|can i|let me)\s+(?:talk|speak)\s+(?:to|with)\s+)?(\w+)\b", text, re.I)
        if lead is None:
            return None
        return next((a for a, n in FIRST_NAMES.items() if n.lower() == lead[1].lower()), None)

    def held(self, session: Session, text: str) -> str | None:
        """Part 2.3 (was `manager._held_by`, F178): the agent of the open one-to-one, when this turn is for it. Every
        owner turn goes to that agent until a rule moves the floor: the owner names someone else, asks the Advisor,
        ends the one-to-one ("thank you"), or gives a command of hers (close, memo, a stop). None: not such a turn."""
        m = self.manager
        if not m.spec11:
            return None
        agent = session.situation.floor if session.situation.floor != "advisor" else session.floor.talking_to
        if not agent or agent == "advisor" or agent not in REGISTRY or agent != session.floor.talking_to:
            return None
        said = text.strip().replace("\u2019", "'")
        words = plain(said)
        if not words or is_noise(said) or is_filler(said) or by_rules(said) in ("backchannel", "stop"):
            return None
        if thanks_end(said) or m.not_for_the_agent(session, said):
            return None
        return agent

    # --- the turn -------------------------------------------------------------------------------------------------
    def begin(self, session: Session, text: str) -> Rule | None:
        """An owner turn starts: the rule that takes it (None: the one model call), counted in the record. The voice
        begins its turns here before its own presentation rules (the close choice, the agenda's question), so every
        spoken turn is the step's too."""
        rule = self.rule(session, text)
        sit = session.situation
        sit.turn += 1
        sit.last_rule = rule.name if rule is not None else ""
        sit.advisor_calls = 0
        CURRENT.set(sit)
        session.begun = (text, rule, session.asked)
        return rule

    def end(self, session: Session, why: str = "") -> Situation:
        """The owner turn is taken: her open question or offer lapses after one turn, and the record is written."""
        begun, session.begun = session.begun, None
        prior = begun[2] if begun is not None else None
        if prior is not None and prior.kind in ("open", "offer") and session.asked is prior:
            session.asked = None  # never left open to swallow a later "I agree" meant for the agenda (F150)
        sit = session.situation
        return self.write(session, why or f"owner:{sit.last_rule or 'model'}")

    async def turn(self, session: Session, text: str, spoken: bool) -> TurnOutcome:
        """Every owner turn. Rules first (no model); otherwise the manager's one model call. The record is written
        once the turn is taken, and the outcome carries the record's seats and a brief of it."""
        begun = session.begun
        rule = begun[1] if begun is not None and begun[0] == text else self.begin(session, text)
        if begun is not None and begun[0] != text:
            session.begun = (text, rule, begun[2])
        outcome = await self._take(session, rule, text, spoken)
        sit = self.end(session)
        if outcome.reply:
            sit.say(outcome.talking_to if outcome.talking_to not in (None, "advisor") else "advisor", outcome.reply)
        return outcome.model_copy(update={"seats": list(sit.seats), "situation": self.brief(sit)})

    async def _take(self, session: Session, rule: Rule | None, text: str, spoken: bool) -> TurnOutcome:
        m = self.manager
        name, agent = (rule.name, rule.agent) if rule is not None else ("", "")
        if name == "thanks":
            self.tables.pop(session.id, None)  # the one-to-one's table goes with it
        before = list(self.tables.get(session.id) or ([session.floor.agent] if session.floor.talking_to else []))
        outcome = await m.owner_turn(session, text, spoken, rule=name if name in ("thanks", "add") else "", agent=agent)
        if name == "add" and outcome.talking_to == agent and not session.floor.in_meeting:
            # outside a meeting the added member joins whoever is at the one-to-one's table
            self.tables[session.id] = [*[a for a in before if a and a != agent], agent]
        return outcome

    @staticmethod
    def brief(sit: Situation) -> dict[str, Any]:
        return {**sit.brief(), "turn": sit.turn, "rule": sit.last_rule, "advisor_calls": sit.advisor_calls}

    # --- app events -----------------------------------------------------------------------------------------------
    def event(self, session: Session, kind: str, **data: Any) -> Situation:
        """An app event (agent_done, time_box, silence, model_switch, said, seats), one at a time: the record is
        brought up to date and the change logged. (Synchronous: on the event loop nothing else runs meanwhile.)"""
        sit = session.situation
        if kind == "said" and data.get("text"):
            sit.say(str(data.get("speaker") or "advisor"), str(data["text"]))
            return sit
        if kind == "introduced" and data.get("agent") and data["agent"] not in sit.introduced:
            sit.introduced.append(str(data["agent"]))
        return self.write(session, f"event:{kind}")

    def waiting(self, session: Session) -> Waiting | None:
        return session.situation.waiting
