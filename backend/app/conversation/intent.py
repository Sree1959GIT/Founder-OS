"""The intent pipeline (MEETING_SPEC §12): one understanding step per owner turn; the floor decides what is allowed.

§12.1: every owner turn (voice or typed) goes to ONE model call that returns structured JSON
`{action, agent, refers_to, decision, reply, add, remove, confidence}`. It sees the conversation so far, the floor
state, the meeting record, the team and roster, and the Advisor's three layers (knowledge, memory, agents' brains;
§12.10). The actions are a closed list (`ACTIONS`).

§12.2: the model decides what the owner meant; the code decides what is allowed (`check`). An action that does not
fit the state (agree_team with nothing proposed, an agent that does not exist, a scenario outside a meeting) or a
low-confidence answer becomes one short clarifying question instead of a guess.

§12.3: safety commands ("stop", "close the meeting", "voice off", "excuse me") never wait for the model
(`safety`): they are caught by simple matching and always win. If the model is unavailable the turn falls back to the
keyword rules of §1-11, and the Advisor says once that her understanding is limited.

§12.7: the call runs on the fast cloud model when the privacy setting allows (target under about 1 s), otherwise on
the local model; one call per turn. The voice acknowledges at once (§11.1) while it runs.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from loguru import logger
from pydantic import BaseModel, Field, ValidationError, field_validator

from app.conversation import gate
from app.conversation.agree import agrees, decision_in
from app.llm.base import LLMError, LLMUnavailable, Message, parse_json_text

ACTIONS: tuple[str, ...] = (
    "chat",
    "clarify",
    "confirm_intent",
    "offer_deeper_look",
    "propose_team",
    "agree_team",
    "change_team",
    "go_to_boardroom",
    "talk_to",
    "owner_wants_floor",
    "stop_speaking",
    "scenario",
    "new_decision",
    "restart_meeting",
    "close_meeting",
    "memo_or_keep_open",
    "repeat",
    "none",
)
Action = Literal[
    "chat", "clarify", "confirm_intent", "offer_deeper_look", "propose_team", "agree_team", "change_team",
    "go_to_boardroom", "talk_to", "owner_wants_floor", "stop_speaking", "scenario", "new_decision",
    "restart_meeting", "close_meeting", "memo_or_keep_open", "repeat", "none",
]  # fmt: skip
MIN_CONFIDENCE = 0.5
PROMPT = Path(__file__).resolve().parent.parent / "agents" / "prompts" / "intent_router.md"
LIMITED = gate.app_line(
    "Just so you know, I'm on simpler understanding for a moment, so I may ask you to put things plainly."
)

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": list(ACTIONS)},
        "agent": {"type": "string", "description": "agent type for talk_to / repeat, else empty"},
        "refers_to": {"type": "string", "description": "what the owner refers to ('my previous question'), else empty"},
        "decision": {"type": "string", "description": "the decision in clean words of your own, else empty"},
        "reply": {"type": "string", "description": "what the Advisor says now, spoken style, 1-3 sentences"},
        "add": {"type": "array", "items": {"type": "string"}},
        "remove": {"type": "array", "items": {"type": "string"}},
        "keep_only": {"type": "array", "items": {"type": "string"}},
        "memo": {"type": "string", "enum": ["", "memo", "keep"]},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    },
    "required": ["action", "reply", "confidence"],
}

# --- §12.3: the fast path -------------------------------------------------------------------------------------------
_STOP_ONLY = re.compile(
    r"^\W*(?:please\s+)?(?:stop|quiet|be quiet|hush|silence|shush|stop talking|stop it|stop please|"
    r"stop the team|cancel|cancel it|cancel that|abort)[\s.!,]*(?:please|now)?[\s.!]*$",
    re.I,
)
_CLOSE_ANY = re.compile(
    r"\b(?:close|end|stop|finish|wrap(?:\s+up)?|conclude|adjourn)\b(?:\s+\w+){0,3}?\s+"
    r"(?:the|this|our)\s+(?:meeting|discussion|session)\b|^\W*(?:let's\s+)?(?:wrap up|wrap it up|close)\W*$",
    re.I,
)
_VOICE_OFF = re.compile(r"^\W*(?:voice|sound|speech|audio)\s+off\W*$|^\W*(?:turn|switch)\s+(?:the\s+)?voice\s+off\W*$",
                        re.I)  # fmt: skip
_EXCUSE = re.compile(r"^\W*(?:excuse me|sorry to interrupt|hold on a second|one moment)\W*$", re.I)

Safety = Literal["stop", "close", "voice_off", "excuse_me"]


def safety(text: str) -> Safety | None:
    """§12.3: the commands that never wait for the model and always win."""
    said = text.strip().replace("\u2019", "'")
    if _CLOSE_ANY.search(said):
        return "close"
    if _STOP_ONLY.match(said):
        return "stop"
    if _VOICE_OFF.match(said):
        return "voice_off"
    if _EXCUSE.match(said):
        return "excuse_me"
    return None


# --- the state the step sees, and what the floor allows (§12.2) ----------------------------------------------------
@dataclass
class TurnState:
    place: str = "home"  # home | boardroom
    holder: str = "advisor"  # who holds the floor
    pending: str = ""  # the decision whose team is proposed and waiting (or "")
    asked: str = ""  # the question she has open (team, deeper, intent, close_next, …) or ""
    team: list[str] = field(default_factory=list)  # the proposed or seated team (agent types)
    roster: list[str] = field(default_factory=list)  # every agent type that exists
    in_meeting: bool = False
    closing: bool = False  # she asked "memo or keep it open?"
    talking_to: str = ""  # the agent of a one-to-one, or ""
    decision: str = ""  # the decision at hand (confirmed, pending or the meeting's objective)
    # F150 (a): what she is doing, kept in app state and given to whichever model answers next (cloud or local)
    asked_text: str = ""  # her open question in her words (kind "open"), or the owner's question an offer is for
    asked_ref: str = ""  # an offer: the agent she offered
    latest_question: str = ""  # the owner's newest real question
    agenda: str = ""  # where the meeting's agenda stands

    def describe(self) -> str:
        lines = [
            f"Place: {'the boardroom' if self.place == 'boardroom' else 'Home (just the Advisor and the owner)'}.",
            f"Floor: {self.holder}.",
            f"In a meeting: {'yes' if self.in_meeting else 'no'}." + (" She is closing it." if self.closing else ""),
        ]
        if self.decision:
            lines.append(f"Decision at hand: {self.decision}")
        if self.pending:
            lines.append(f"A team is proposed and waiting for the owner's answer: {', '.join(self.team) or '?'}.")
        elif self.team:
            lines.append(f"Seated team: {self._named(self.team)}.")
        if self.talking_to:
            lines.append(f"One-to-one with: {self.talking_to}.")
        if self.agenda:
            lines.append(f"Agenda: {self.agenda}.")
        if self.latest_question:
            lines.append(f"The owner's latest question: {self.latest_question}")
        if self.asked == "offer":
            lines.append(
                f"She offered to bring in {self.asked_ref} for the owner's question ({self.asked_text}); a yes "
                f"answers this offer (talk_to {self.asked_ref}, refers_to that question), never an earlier question."
            )
        elif self.asked == "open":
            lines.append(f'She just asked: "{self.asked_text}". A yes or no answers it, never an earlier question.')
        elif self.asked:
            lines.append(ASKED.get(self.asked, f"Her open question is of kind: {self.asked}."))
        # B4-fix3 F22, F26: by first name too, seated or not ("I don't have anyone named Arjun on the team")
        lines.append(f"Agents that exist: {self._named(self.roster)}.")
        return "\n".join(lines)

    @staticmethod
    def _named(agents: list[str]) -> str:
        from app.voice.cast import first_name

        return ", ".join(f"{a} ({first_name(a)})" if first_name(a) else a for a in agents)


# Her open question, in the words the model needs: a bare kind ("deeper") was misread on the real model (12.9).
ASKED = {
    "intent": "She summed up the decision (yes -> offer_deeper_look).",
    "deeper": 'She asked "Want a deeper look?" (yes -> agree_team; no or not now -> chat).',
    "team": "She proposed a team and asked if it is okay (yes -> agree_team; names -> change_team).",
    "restart_team": "She proposed a team for the restarted meeting (yes -> agree_team; names -> change_team).",
    "close_next": 'She asked "Shall I write the memo, or keep it open?" (memo_or_keep_open).',
    "restart_focus": "She asked what to focus on this time.",
    "new_question": "She asked whether to start a new decision.",
    "number": "She asked him to confirm a number she heard.",
    "stop": "She asked whether to stop the running team.",
    "cost": "She said what has been spent and asked whether to continue.",
    "time": "She offered more time on the meeting.",
    "resume": "She answered his question and asked to return to the proposal.",
    "amendment": "She offered to rerun with a change.",
    "more": "She offered more detail.",
    "queue": "She offered a question he queued earlier.",
}


class Understood(BaseModel):
    action: Action = "none"
    agent: str = ""
    refers_to: str = ""
    decision: str = ""
    reply: str = ""
    add: list[str] = Field(default_factory=list)
    remove: list[str] = Field(default_factory=list)
    keep_only: list[str] = Field(default_factory=list)
    memo: str = ""
    confidence: float = 1.0
    by: str = "model"  # model | safety | rules

    @field_validator("action", mode="before")
    @classmethod
    def _known(cls, value: Any) -> Any:
        return value if value in ACTIONS else "clarify"


def check(u: Understood, state: TurnState, resolve: Any) -> str | None:
    """Why the floor will not carry this action out now, or None when it may (§12.2). `resolve(name)` gives an agent
    type for a spoken name, or None."""
    if u.confidence < MIN_CONFIDENCE and u.action not in ("chat", "clarify", "none"):
        return "low confidence"
    proposal_open = bool(state.pending) or state.asked in ("team", "deeper", "resume", "intent")
    match u.action:
        case "agree_team" if not proposal_open:
            return "nothing is proposed"
        case "change_team" if not (proposal_open or state.in_meeting):
            return "no team to change"
        case "change_team" if not (u.add or u.remove or u.keep_only or u.agent):
            return "no member named"
        case "talk_to" | "repeat" if u.agent and resolve(u.agent) is None:
            return "no such agent"
        case "talk_to" if not u.agent:
            return "no agent named"
        case "scenario" if not state.in_meeting:
            return "no meeting"
        case "memo_or_keep_open" if not (state.closing or state.in_meeting):
            return "no meeting to close"
        case "close_meeting" if not (state.in_meeting or state.closing):
            return "no meeting to close"
        case "confirm_intent" | "propose_team" | "new_decision" if not (u.decision or state.decision):
            return "no decision stated"
    return None


_KEEP_ONLY = re.compile(r"\b(?:just|only|solely)\b", re.I)
_REMOVE = re.compile(r"\b(?:without|drop|remove|leave out|no need for|not the|minus|skip)\b", re.I)


_CORRECTION = re.compile(
    r"^(?:no|nope|not quite|not really|not exactly|actually|rather|sorry|well)\b|\bit'?s (?:about|more about|really)\b"
    r"|\bnot (?:an?|the) \w+[.!]?$",
    re.I,
)


# F157: what a yes to her open question means (the same answers ASKED tells the model)
_YES_MEANS = {"intent": "offer_deeper_look", "deeper": "agree_team", "team": "agree_team", "restart_team": "agree_team"}


def mend(u: Understood, text: str, state: TurnState, find: Callable[[str], str | None]) -> Understood:
    """F116 (local model 59/68): what a smaller model leaves out, filled from the owner's own words.

    - talk_to or repeat with no agent: the agent the turn names (`find`, the fuzzy name matching of 11.28).
    - A team is proposed and not yet agreed: a named agent ("Just the Financial Analyst") changes the team; it is not
      a talk-to. "just/only" keeps that one, "without/drop" removes it, anything else adds it.
    - F123: while she is confirming what the decision is, a correction ("Not quite, it's about two engineers, not an
      office.") is confirm_intent with the corrected words, never a new decision.
    - F141: a first statement of a decision on Home is new_decision, with the decision taken from his words when the
      model left it out ("So I want to start an office over there." -> "start an office in Dubai").
    """
    yes_means = _YES_MEANS.get(state.asked)
    if yes_means is not None and u.action != yes_means and agrees(text):
        # F157 (9 Dec): an agreement phrase ("I'm okay with that.", "That works.") answers her latest question as yes
        return u.model_copy(update={"action": yes_means, "agent": "", "confidence": 1.0})
    confirming = state.asked == "intent" and not state.in_meeting
    if u.action == "new_decision" and confirming and _CORRECTION.search(text.strip()):
        return u.model_copy(update={"action": "confirm_intent", "decision": u.decision or text.strip()})
    if u.action in ("confirm_intent", "new_decision") and confirming and not u.decision:
        # F141: while she confirms, the decision restated in new words is confirmed in those words
        stated = decision_in(text)
        if stated:
            return u.model_copy(update={"decision": stated})
    if u.action in ("confirm_intent", "new_decision") and not state.in_meeting and not confirming:
        # F141 (8 Dec): a first statement of a decision on Home is new_decision, with the decision it states (the
        # local model said confirm_intent with no decision, and the floor asked "not quite with you" six times).
        first = not state.decision
        decision = u.decision or (decision_in(text) if not state.decision else "")
        if first or decision != u.decision:
            return u.model_copy(update={"action": "new_decision" if first else u.action, "decision": decision})
    if u.action not in ("talk_to", "repeat"):
        return u
    agent = u.agent or find(text) or ""
    proposal_open = (bool(state.pending) or state.asked in ("team", "restart_team")) and not state.in_meeting
    if proposal_open and agent:
        key = "keep_only" if _KEEP_ONLY.search(text) else "remove" if _REMOVE.search(text) else "add"
        return u.model_copy(update={"action": "change_team", "agent": "", key: [agent]})
    return u.model_copy(update={"agent": agent}) if agent != u.agent else u


# --- the step -------------------------------------------------------------------------------------------------------
def system_prompt() -> str:
    try:
        return PROMPT.read_text(encoding="utf-8")
    except OSError:
        return "Return the owner's intent as JSON with an action from the closed list."


def no_model(exc: BaseException) -> bool:
    """B4b (7.6): nothing answers at all: not a slow answer, a limit or a refused request."""
    slow = "timed out" in str(exc) or "in time" in str(exc)
    return isinstance(exc, LLMUnavailable) and exc.status != 429 and not slow


class IntentRouter:
    """One model call per owner turn. `pick()` returns the provider to use (fast cloud when privacy allows, else
    local) or None; any failure or a slow answer returns None, and the caller falls back to the §1-11 rules."""

    def __init__(self, pick: Any, timeout_s: float = 4.0, find: Callable[[str], str | None] | None = None) -> None:
        self.pick = pick
        self.timeout_s = timeout_s
        self.find = find  # F116: the agent a turn names, to fill what the model left out (`mend`)
        self.failures = 0
        self.calls = 0
        self.unavailable = False  # B4b (7.6): the last call found no model at all (not a slow or limited one)

    async def reachable(self) -> bool:
        """B4b (7.6): is there a model to ask? True when it cannot tell: only a sure "no" turns basic mode on."""
        check = getattr(self.pick(), "reachable", None)
        return bool(await check()) if check is not None else True

    async def understand(self, text: str, state: TurnState, *, talk: str = "", layers: str = "",
                         record: str = "", situation: str = "") -> Understood | None:  # fmt: skip
        provider = self.pick()
        if provider is None:
            return None
        parts = [f"## State\n{state.describe()}"]
        if situation:
            # B1c item 2: the situation record in short (her open question, the model in use, the last lines), so a
            # follow-up to her own question is answered on the thread
            parts.append(f"## Situation record\n{situation}")
        if record:
            parts.append(f"## Meeting record\n{record}")
        if layers:
            parts.append(f"## What you know (the company's brain)\n{layers}")
        if talk:
            parts.append(f"## Conversation so far (newest last)\n{talk}")
        parts.append(f"## The owner just said\n{text}\n\nReturn the JSON object only.")
        messages = [Message.system(system_prompt()), Message.user("\n\n".join(parts))]
        self.calls += 1
        self.unavailable = False
        try:
            completion = await asyncio.wait_for(provider.complete(messages, json_schema=SCHEMA), self.timeout_s)
            raw = parse_json_text(completion.text or "")
            if not isinstance(raw, dict):
                raise ValueError("not an object")
            understood = Understood.model_validate({**raw, "by": "model"})
            return mend(understood, text, state, self.find) if self.find is not None else understood
        except (TimeoutError, LLMError, ValueError, ValidationError, json.JSONDecodeError) as exc:
            self.failures += 1
            self.unavailable = no_model(exc)
            logger.info("Understanding step unavailable ({}): falling back to the rules", type(exc).__name__)
            return None
        except Exception as exc:  # the conversation never depends on the model
            self.failures += 1
            logger.opt(exception=exc).error("Understanding step failed ({}): falling back to the rules", exc)  # F122
            return None
