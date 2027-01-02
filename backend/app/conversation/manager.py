"""The conversation lane (PRD F3, F5): stays responsive while the inference lane (agents + Verifier) runs.

A turn with nothing running starts a run. A turn during a run is classified: a backchannel gets no reply, a status
question is answered from real events, an amendment offers cancel-and-re-run with the edited request, a new question
joins a first-in-first-out queue and is offered after delivery, and stop cancels.

The lane never states a figure. Numbers belong to the inference lane, where the Verifier checks them. Narration comes
from templates over real events, so it cannot invent progress. The optional fast model only rephrases a status reply
or asks the assumption question, under a short timeout, and any reply with a figure in it is thrown away.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
import uuid
from collections import deque
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from loguru import logger
from pydantic import BaseModel, Field

from app.agents import role_cards
from app.agents.decision_frame import _NUMBER_WORDS as _COUNT_NAMES
from app.agents.decision_frame import (
    NOT_PRICED,
    _place,
    classify_decision,
    inputs_question,
    names_a_price,
    parse_inputs,
    part_time_role,
    units_of,
)
from app.agents.events import AgentEvent, EventBus, EventType
from app.agents.graph import AgentOrchestrator, RunContext, TeamEdit
from app.agents.registry import REGISTRY
from app.agents.runtime import (
    AgentInstance,
    AgentResult,
    Plan,
    _instance,
    hires_in_message,
    provider_label,
    single_metric,
)
from app.agents.specialists import tax_points
from app.agents.verifier import extract_figures, format_money, split_sentences
from app.conversation import agree as meet
from app.conversation import basic_mode, confidence, gate, glossary, narrow, room, spoken_figures, team_voice
from app.conversation import names as team_names
from app.conversation.classifier import (
    Classified,
    TurnClassifier,
    TurnKind,
    addressed,
    ask_words,
    by_rules,
    clear_request,
    intent_of,
    is_filler,
    is_greeting,
    is_leave,
    is_noise,
    plain,
    talk_target,
    thinking_of,
)
from app.conversation.contexts import GlobalContext, LocalContext, RunSnapshot
from app.conversation.counsel import (
    REACTIONS,
    Counsel,
    fallback_turn,
    gives_timing_or_limit,
    home_prompt,
    natural,
    with_fact,
)
from app.conversation.decision_text import PUT_AS_CHOICE, clean, thing_only, which
from app.conversation.floor import COVERED, KEEP_GOING, TIME_OFFER, TO_OPTIONS, Floor, FloorState
from app.conversation.floor import recap as floor_recap
from app.conversation.floor_back import LONG_HOLDS, STILL_HERE, STILL_PLANNING, is_question, is_waiting_line
from app.conversation.handoff import explain_request, named_agents, offered_agent, without_switch_talk
from app.conversation.intent import LIMITED, IntentRouter, TurnState, Understood, check, no_model, safety
from app.conversation.record import MeetingRecord
from app.conversation.situation import THREAD_FIELDS, Situation, Waiting
from app.conversation.speech import Speech, numbers
from app.conversation.threads import (
    MeetingRef,
    ThreadStore,
    TopicThread,
    content_words,
    short_title,
    spoken_day,
    title_key,
)
from app.conversation.threads import match as threads_match
from app.conversation.topic import is_decision_question
from app.conversation.turn_step import CURRENT as TURN_SITUATION
from app.conversation.turn_step import (
    GO_AHEAD,
    Rule,
    TurnStep,
    complaint_rest,
    count_advisor_call,
    local_request,
    owner_question,
    separate,
    status_follow_up,
    without_separate,
)
from app.knowledge.layers import AdvisorBrain
from app.llm.base import LLMError, LLMProvider, LLMUnavailable, LocalChosen, Message, Usage
from app.llm.local_gate import OWNER_TURN
from app.llm.local_health import ANSWERING, LocalModelHealth, LocalState
from app.llm.local_openai import local_badge
from app.llm.router import fallback_reason
from app.llm.spend import symbol
from app.profile import ProfileStore
from app.voice import boardroom
from app.voice.cast import called, first_name, first_names, load_cast
from app.voice.domain import count_reading
from app.voice.music import MUSIC_OFF, MUSIC_ON
from app.voice.spoken import MITIGATION_LEAD, no_cents, same_months, spoken_text, summarise

MAX_SESSIONS = 100
ASSUMPTION_QUESTION = 'While the team works on "{request}": which assumption would change your mind if it were wrong?'
RESTART_OFFER = "That changes the decision. Restart with your change?"
RESTART_REQUEST = "That changes the request. Restart with your change?"
# A change offered while the team worked and not answered by the time the answer was ready (founder re-test S4).
CHANGE_STILL_OPEN = "You asked for a change while the team worked, and this answer does not have it. Restart with it?"
GREETING = "Hello. What would you like to look at?"
LEAVE = "Okay, leaving it as it is."
UNCLEAR = "I'm not sure what you'd like me to look at. Ask it as a question, or name the decision."
# M7g-2a (brief item 4): no routine read-back ("Did you say …? Say yes to look into it").
SAY_AGAIN = "Sorry, I missed that. Could you say it again?"
# B3-fix3 item 3: lines of Home that are never said while a meeting is open (a lookup's "Let me check the numbers.",
# its one question back "Is there a decision behind this…?"), and her line for the floor at the table
HOME_ONLY_KINDS = frozenset(("check", "explore_question"))
MEETING_HERE = "I'm here. What would you like to go over?"
DEEPER = "Want a deeper look? I can have the team work on it."  # §1.2: the team only on the owner's yes
DEEPER_AGAIN = "Shall I have the team dig into that?"  # the offer again, while the first is unanswered
# B4-fix7 F51: his yes came while the plan is still being made: what she says to it, and to a second one
TEAM_COMING = ("Good. I'll put the right people together for that.", "Yes, the team comes next.")
RETURN_TO_PROPOSAL = "Anyway, shall I bring in the team?"  # §5: after a plain question asked during a proposal
LEFT_THERE = "Okay, we'll leave it there."
# B3-fix item 15: a second or third decline is worded afresh (the voice drops a line said word for word again)
LEFT_THERE_AGAIN = ("Alright, we'll set it aside for now.", "Fine, I'll leave that for now.")
# B3-fix item 15: the owner ends her exploring questions on Home
_COUNSEL_DECLINE = re.compile(
    r"^(?:(?:no|nah|ok(?:ay)?|actually|well)[,.!\s]+)*(?:not now|no,? thanks?(?: you)?|not today|never ?mind|forget it|"
    r"leave it|let's leave it|let it go|skip it|drop it)\b(?:[,\s]+(?:thanks|thank you|for now|please))*[\s.!]*$",
    re.I,
)
# §11.25 (F102): "You didn't take me to the boardroom" / "take me to the boardroom" always navigates.
# §11.27 (F105): restart a meeting.
RESTART_MEETING = re.compile(
    r"^(?:(?:ok|okay|so|well|actually|hey|please)[,\s]+)*(?:can|could|may|shall)\s+(?:i|we)\s+"
    r"(?:restart|re-start|start\s+again|start\s+over|redo|re-?open|discuss(?:\s+(?:it|this|that))?\s+again|"
    r"go\s+(?:over|through)\s+(?:it|this|that)\s+again)"
    r"|^(?:(?:ok|okay|so|well|actually)[,\s]+)*(?:let's|let us|i want to|i'd like to)\s+"
    r"(?:restart|start\s+(?:the\s+meeting\s+)?(?:again|over)|discuss(?:\s+(?:it|this|that))?\s+again)"
    r"|^restart\s+the\s+(?:meeting|discussion)",
    re.I,
)
RESTART_CHECK = "Okay, let me check. What should we focus on this time?"
_SAME_TEAM = re.compile(
    r"\b(?:same|last time|from last time|bring (?:them|back|the team)|the team back|those|them again|the old|previous|"
    r"yes|yeah|sure|okay|ok)\b",
    re.I,
)
_OTHER_TEAM = re.compile(r"\b(?:different|new|another|other|fresh|change)\b", re.I)


_CORRECTION = re.compile(
    r"^(?:(?:no|nope|not quite|not really|not exactly|well|actually|sort of|kind of|almost|close|rather)[,.!\s]+)+",
    re.I,
)


def restart_team_question(names: str) -> str:
    return f"Shall we bring back the team from last time ({names}), or a different team for this?"


TO_BOARDROOM_ASK = re.compile(
    r"\b(?:take|bring|move|get)\s+(?:me|us)\s+(?:to|into)\s+the\s+board\s?room\b|"
    r"\b(?:go|move|head)\s+to\s+the\s+board\s?room\b|\bopen\s+the\s+board\s?room\b",
    re.I,
)
# B4-fix2 F25: "Can you restart the discussion on hiring a part-time CFO?"
_RESTART_ON = re.compile(
    r"^\W*(?:(?:ok(?:ay)?|so|well|actually|hey|yes|yeah|please|meera|advisor)[,\s]+)*(?:(?:can|could|may|shall|will|would)\s+"
    r"(?:i|we|you)\s+(?:please\s+)?|let'?s\s+|let\s+us\s+|i\s+(?:want|need|would\s+like)\s+(?:you\s+)?to\s+|i'?d\s+like\s+(?:you\s+)?"
    r"to\s+)?(?:please\s+)?(?:restart|re-start|redo|re-?open|start\s+(?:over|again)(?:\s+with)?|re-?run|run)\s+"
    r"(?:the\s+|our\s+|that\s+|this\s+)?(?:whole\s+)?(?:discussion|meeting|conversation|talk|debate|decision)\s+"
    r"(?:again\s+)?(?:on|about|around|regarding|over|for|of)\s+(?P<about>.+)$",
    re.I,
)
KEEP_DELIBERATING = "Of course. Let's keep going."
OPTIONS_GIVEN = "Those are the options, with my recommendation."  # F168: a next step asked again, never a repeat
# F168 (fix round 10, 10 Dec): in a meeting these go to the options and the recommendation, whoever has the floor.
NEXT_STEPS = re.compile(
    r"\bnext\s+steps?\b|\bmov(?:e|ing)\s+on\b|\bwhat(?:'s|\s+is|\s+do\s+we\s+do)\s+next\b|"
    r"\b(?:look\s+at|see|hear|have|go\s+(?:to|through|over)|move\s+to|get\s+to|on\s+to|onto|turn\s+to)\s+"
    r"(?:the\s+|our\s+|those\s+)?options\b"
    # B3-fix item 2 (15 Dec): "Okay team, what should we conclude?" is for the chair, never the agent with the floor
    r"|\bwhat\s+(?:should|shall|do|can)\s+we\s+conclude\b|\b(?:our|the|your)\s+conclusion\b"
    r"|^\W*(?:(?:ok(?:ay)?|so|right|now|alright)[,\s]+)*(?:team|everyone|everybody|all\s+of\s+you)\b[,\s]+"
    r"(?:so\s+)?what\s+(?:do|would|should)\s+(?:you|we)\s+(?:all\s+)?(?:recommend|suggest|advise|do)\b",
    re.I,
)
NOTHING_KEPT = "There's no meeting kept open to continue."  # §11.13
COST_GO = "Okay, carrying on."  # §11.12
# B1e item 2: "Continue, please." / "Carry on." / "Go ahead." / "Yes, continue." to "Shall I continue?"
COST_CONTINUE = re.compile(
    r"^(?:(?:yes|yeah|yep|ok(?:ay)?|sure|fine|right)[,.!\s]+)*(?:please\s+)?(?:you\s+(?:can|may)\s+)?"
    r"(?:continue|carry on|go on|go ahead|keep going|proceed|resume)(?:\s+(?:please|then|with it|now))?\b"
)
# F176 (fix round 11): "You can change over to the local model", "switch to local", "use the local model".
LOCAL_ASK = re.compile(
    r"\b(?:(?:change|switch|move|go|swap|shift)\s+(?:it\s+)?(?:over\s+|back\s+)?(?:to|on\s?to)\s+(?:the\s+|a\s+)?local"
    r"|use\s+(?:the\s+|a\s+)?local|go\s+local|(?:on|with)\s+(?:the\s+)?local\s+(?:model|mode)|local\s+(?:model|mode))\b",
    re.I,
)
ON_LOCAL = "We're on the local model now."


def wants_local(text: str) -> bool:
    """B2 A3: one meaning, one test. The owner asks for the local model in any words the turn step's `local` rule
    takes ("Let's do local.", "OK. Let's do Local.", "Advisor, let's do the local") as well as `LOCAL_ASK`'s. Before,
    the spend check-in read local with `LOCAL_ASK` only, so "OK. Let's do Local." was its "OK": a yes, on the cloud."""
    return bool(LOCAL_ASK.search(plain(text))) or local_request(text)


# B1e item 5: back to the cloud model, by voice ("switch to the cloud model") or from Settings (Local only / Cloud only)
ON_CLOUD = "We're on the cloud model now."
NO_CLOUD = "There's no cloud model I can use. A key is added in Settings, under AI model."
# B1c item 1 (design part 7): no owner turn is left in silence. A short holding line when no answer is out after
# 3 s; a plain line that keeps the thread when the model gives none within the hard limit, or the turn was taken with
# nothing to say.
# B4-fix3 F27: short and varied, with his name in some of them; the next one each time, so never the same twice running
HOLD_LINES = (
    "One moment{name}.",
    "I'm just coming in.",
    "Just a second{name}.",
    "Bear with me{name}.",
    "Let me think about that for a second.",
)


_FULL_TIME = re.compile(r"\bfull[\s-]time\b|\baverage (?:loaded )?cost per (?:person|head|employee)\b")
# F28: her asking whether to go on; never while the team is still working (the cost check-in is asked before it works)
_GO_ON_ASK = re.compile(
    r"(?i)\b(?:should|shall|do\s+you\s+want|would\s+you\s+like)\s+(?:we|i|us|me)?\s*(?:to\s+)?"
    r"(?:continue|keep\s+going|carry\s+on|go\s+on|proceed)\b[^.!?]*\?"
)


def is_hold(line: str) -> bool:
    """Is `line` one of the holding lines, with or without the owner's name?"""
    lines = (*HOLD_LINES, *LONG_HOLDS)
    return any(re.fullmatch(re.escape(x).replace(r"\{name\}", r"(?:, [\w' -]+)?"), line.strip()) for x in lines)


def hold_lines(name: str, *, hers: bool = True) -> list[str]:
    """Every holding line as it is said to this owner (the voice keeps them ready, B4-fix5 F45; B4-fix6 D1: the longer
    ones for a new question first; B4-fix7 D1: then hers for a wait that goes on)."""
    lines = (*LONG_HOLDS[0 if hers else 1 :], *HOLD_LINES, *((*STILL_HERE, *STILL_PLANNING) if hers else ()))
    return [line.format(name=f", {name}" if name else "") for line in lines]


# B4-fix6 D2: how she gives a raised hand the floor
_GIVE_HAND = (
    "{who}, your hand is up. Briefly, please: your point, your concern, or what you need cleared up.",
    "{who}, you're next. Your point or your concern, in a sentence or two.",
    "Over to you, {who}. Keep it short: a point, a concern, or a question.",
)
_GIVE_REPORT = (
    "{who}, your hand is up. Briefly, please: what did you find.",
    "{who}, you're next. What you found, in a sentence or two.",
    "Over to you, {who}. Your findings, in short.",
)
# F129: everyone seated is heard; one that found nothing has no hand up to speak of
_GIVE_QUIET = ("{who}, anything from you?", "And you, {who}? Anything from you?")
LOST_IT = "Sorry, I lost that. Could you say it once more?"
NOTHING_OPEN = "Okay. What would you like to look at next?"
COST_LOCAL = gate.app_line("Okay, I'll finish on the local model.")
AGENT_TOKENS = (8000, 1200)  # §11.12: what one agent's part of a decision usually takes (input, output tokens)


class CostCheck:
    """§11.12: one meeting's estimate and its one check-in."""

    def __init__(
        self,
        session_id: str | None = None,
        run_id: str | None = None,
        low: float = 0.0,
        high: float = 0.0,
        start: float = 0.0,
    ) -> None:
        self.session_id, self.run_id, self.low, self.high, self.start = session_id, run_id, low, high, start
        self.asked = False
        self.go = False  # the owner said continue: no more asking in this meeting
        self.local = False  # the owner said no: the rest runs on the local model
        self.event = asyncio.Event()
        self.said_usd = 0.0  # B1e: the amount her check-in named


CONTINUE_MEETING = re.compile(
    r"^(?:(?:ok(?:ay)?|so|right)[,\s]+)?(?:(?:let's|let us|can we|could we|shall we|please)\s+)?"
    r"(?:continue|resume|pick up)\s+(?:the|our|this|that)\s+(?:meeting|discussion)\b[\s.!?]*$",
    re.I,
)
# B3 A2 (MEETING_SPEC §11.47): "Continue a discussion", "Let's continue Dubai", "Pick up the Dubai office"; "Start
# something new"
CONTINUE_THREAD = re.compile(
    r"^(?:(?:ok(?:ay)?|so|right|yes|yeah)[,\s]+)*(?:(?:let's|let us|can we|could we|shall we|i'?d like to|i want to|"
    r"please)\s+)?(?:continue|resume|pick\s+up|go\s+back\s+to|get\s+back\s+to)\s+(?:with\s+|on\s+)?"
    r"(?P<what>an?\s+(?:old\s+|earlier\s+|previous\s+)?(?:discussion|meeting|topic|thread)|(?:the|our)\s+"
    r"(?:discussion|meeting|thread)\s+(?:on|about)\s+[\w\s'&-]{2,40}|(?:the\s+|our\s+)?[\w'&-]+(?:\s+[\w'&-]+){0,3}"
    r"(?:\s+(?:discussion|meeting|thread|decision))?)[\s.!?]*$",
    re.I,
)
START_NEW = re.compile(
    r"^(?:(?:ok(?:ay)?|so|no|yes|yeah)[,\s]+)*(?:(?:let's|let us|i'?d like to|i want to)\s+)?(?:start\s+)?"
    r"(?:something|a\s+new\s+(?:one|topic|discussion|thing)|new\s+(?:one|topic|discussion))(?:\s+new)?[\s.!?]*$|"
    r"^(?:(?:ok(?:ay)?|so|no)[,\s]+)*(?:it'?s|this\s+is)\s+(?:something\s+)?(?:new|different)[\s.!?]*$",
    re.I,
)
# B3-fix5 C2: "Let's continue <any title, up to 12 words>" (CONTINUE_THREAD takes up to four words)
CONTINUE_ANY = re.compile(
    r"^(?:(?:ok(?:ay)?|so|right|yes|yeah)[,\s]+)*(?:(?:let's|let us|can we|could we|shall we|i'?d like to|i want to|"
    r"please)\s+)?(?:continue|resume|pick\s+up|go\s+back\s+to|get\s+back\s+to)[:,]?\s+(?:with\s+|on\s+)?"
    r"(?P<what>[\w'&()-]+(?:\s+[\w'&()-]+){0,11})[\s.!?]*$",
    re.I,
)
_NOT_A_TITLE = frozenset(["please", "then", "going", "talking", "there", "here", "now", "again", "later", "thank",
                          "thanks", "where", "left", "off", "story", "point", "conversation", "chat"])  # fmt: skip
_THE_WORDS = re.compile(r"(?i)^(?:the|our)\s+(?:discussion|meeting|thread|decision)\s+(?:on|about)\s+")
PICK_IT_UP = re.compile(
    r"\b(?:(?:pick|take)\s+(?:that|it|this)\s+(?:back\s+)?up|(?:pick|take)\s+up|continue|carry\s+on|same\s+(?:one|thing|topic)|that\s+one|"
    r"the\s+old\s+one|go\s+on\s+with\s+(?:that|it))\b",  # a plain yes to the either/or is asked again (A3)
    re.I,
)
CONCUR_YES = re.compile(
    r"^(?:(?:yes|yeah|yep|ok(?:ay)?|sure|right|fine)[,.!\s]*)*"
    r"(?:i\s+)?(?:agree(?:d)?|i do|that's (?:right|fine|fair)|sounds (?:right|good)|go on|carry on|"
    r"let's (?:see|hear|have) (?:the )?options|(?:the )?options(?: please)?|let's pick up|pick up)?"
    r"(?:\s+with (?:the|those) findings)?[\s.!]*$",
    re.I,
)
# §11.21: a variation said as "… instead" stays on the decision at the table
_INSTEAD = re.compile(r"\binstead\b|\brather than\b", re.I)
_REFERS_BACK = re.compile(r"\b(it|that|this|them|those|these|there)\b", re.I)
# B1d item 2: parked only when the owner asks to park ("switch", "this one" or "new one" alone parked Dubai)
PARK_IT = re.compile(r"\b(?:park|shelve|start\s+(?:this|the\s+new|that)(?:\s+one)?|(?:go|move|switch)\s+(?:on\s+)?to\s+"
                     r"(?:the\s+new|this\s+new)\s+one)\b", re.I)  # fmt: skip
SORRY_NO_MORE = "Sorry about that. I won't ask again."
UNDERSTOOD = "Understood."
LATER_LINE = "Of course. I'll be here when you're ready."
FINISH_FIRST = re.compile(r"\b(finish|first|stay|carry on|keep going|continue)\b", re.I)
HOST_AGENT = "advisor"


LEAVE_DECISION = "I'll leave that decision for now. What would you like to look at?"  # B4b (6.3)
NOT_FOLLOWED = "No problem. Which part shall I go over again?"  # B3-fix5 C1: an apology is never a decision


def new_question(topic: str) -> str:
    """§11.21: a clearly different decision during a meeting."""
    return f"That's a new question. Shall we finish {topic} first, or park it and start this one?"


BUSY = "I'm in the middle of the numbers; give me a moment."  # §5: asked one-to-one while busy in the team's work
NOTHING_TO_STOP = "The team has already finished, so there's nothing to stop."
_CHANGE_WORDS = re.compile(
    r"^(?:(?:actually|also|and|so|wait|ok|okay|please|sorry)[,\s]+)*(?:assume|assuming|make it|change it to|use)\s+",
    re.I,
)


def change_reminder(change: str) -> str:
    """The one spoken reminder after an answer that does not have the founder's change (founder decision
    2026-11-15): "Your change to three hires isn't in this answer yet. Say yes to restart with it." """
    what = change.strip().rstrip(".!? ")
    short = _CHANGE_WORDS.sub("", what)
    named = f"to {short}" if short != what else f'"{what}"'
    return f"Your change {named} isn't in this answer yet. Say yes to restart with it."


def _distance(a: str, b: str) -> int:
    """Edit distance, for an agent's name as the recogniser heard it ("Analyt" for "analyst")."""
    row = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        prev, row[0] = row[0], i
        for j, cb in enumerate(b, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (ca != cb))
    return row[-1]


def fuzzy_agent(said: str) -> tuple[str, str, int, bool] | None:
    """The agent a re-run names, heard imperfectly (founder re-test U3): (kind, alias, words used, sure). Sure: the
    heard words are a prefix of the name ("analyt", "devil") or one letter off; unsure: two letters off."""
    words = re.findall(r"[a-z']+", said.lower().replace("\u2019", "'"))
    best: tuple[int, str, str, int] | None = None
    for kind, names in AGENT_ALIASES.items():
        for alias in names:
            parts = alias.split()
            for n in {1, len(parts)}:
                head = " ".join(words[:n])
                target = " ".join(parts[:n])
                if len(head) < 4:
                    continue
                score = 0 if target.startswith(head) or head.startswith(target) else _distance(head, target)
                if score <= 2 and (best is None or score < best[0]):
                    best = (score, kind, alias, n)
    if best is None:
        return None
    score, kind, alias, n = best
    return kind, alias, n, score <= 1


# A follow-up names its subject only by reference: "and what about churn?", "how about burn?" (founder decision D).
_WHAT_ABOUT = re.compile(
    r"^(?:(?:and|so|ok|okay|then|also|now)[,\s]+)*(?:(?:what|how)\s+about|and)\s+(?:our\s+|the\s+|my\s+)?"
    r"(?P<rest>[^?]+?)\s*\??$",
    re.I,
)
# Founder M6 gate D1: "Record the decision on the Dubai office." writes the memo of the decision on screen.
_RECORD = re.compile(
    r"^(?:(?:please|now|ok|okay|so|and|then|can you|could you|let's|let us)[,\s]+)*"
    r"(?:record|write(?: up)?|draft|log|save|document|create|make|prepare|produce|generate)\b"
    r".{0,60}\b(?:decision|memo)\b",
    re.I,
)
# §11.28 (F101): a talk-to as the recogniser hears it: "speed to Prioritiser", "speech to the Librarian", "peak with
# Market Scout", or the bare imperative "Speak to the Prioritiser". Taken as a talk-to only if the rest names an agent.
_MISHEARD_TALK = re.compile(
    r"\b(?:speed|speech|speek|speach|spee|peak|seek|spike|spoke|spoken|speaks|speaking|sneak|spec|speakt?)\s+"
    r"(?=(?:to|too|two|with)\b)",
    re.I,
)
_TOO = re.compile(r"\b(speak|talk)\s+(?:too|two)\b", re.I)
_BARE_TALK = re.compile(r"^(?:(?:please|ok|okay|now|so|and)[,\s]+)*(?=(?:speak|talk|chat)\s+(?:to|with)\b)", re.I)


# §11.32 (F107): "Can I get response from Financial Analyst?", "Can I have Devil's Advocate comment on that?", "I want
# Financial Analyst to answer my question", "Let the Market Scout answer", "Devil's Advocate, respond to that". Each is
# a talk-to that names the question it refers to ("that", "my previous question", "hiring 3 people").
_R_LEAD = r"^(?:(?:and|so|ok|okay|also|now|then|but|please|hey|right|actually|well|sorry)[,\s]+)*"
_R_VERB = (
    r"(?:respond|answer|reply|comment|weigh in|chime in|react|take (?:this|that|it|over)|"
    # F175 (fix round 11): "I want Regulatory & Tax to counter Devil's Advocate's inputs"
    r"counter|challenge|rebut|push back on|address|"
    r"give (?:us |me )?(?:a |an |their |his |her )?(?:view|take|thoughts?|opinion|answer)|say something)"
)
_R_FROM = re.compile(
    _R_LEAD + r"(?:can|could|may|might)\s+(?:i|we)\s+(?:please\s+)?(?:get|have|hear)\s+(?:a\s+|an\s+|the\s+|some\s+)?"
    r"(?:response|answer|reply|comment|view|take|input|opinion|thoughts?|word)s?\s+(?:from|of|by)\s+(?P<rest>.+)$",
    re.I,
)
_R_HAVE = re.compile(
    _R_LEAD + r"(?:(?:can|could|may|might)\s+(?:i|we)\s+(?:please\s+)?(?:have|get|ask)|"
    r"i(?:'d| would)?\s+(?:just\s+|really\s+)?(?:want|like|need)|let|have|get)\s+(?P<rest>.+)$",
    re.I,
)
_R_SPLIT = re.compile(r"^(?P<who>.+?)\s+(?:to\s+)?" + _R_VERB + r"\b(?P<ref>.*)$", re.I)
_R_ADDRESS = re.compile(r"^(?P<who>[^,:;.!?]{3,40})\s*[,:;]\s*(?:please\s+)?" + _R_VERB + r"\b(?P<ref>.*)$", re.I)
_COMMENT_VERB = re.compile(r"\b(?:comment|weigh in|chime in|react|view|take|thoughts?|opinion)\b", re.I)
# "this", "that", "my previous question", "the last question", "what I asked": the question asked before.
_REFERS_EARLIER = re.compile(
    r"^(?:(?:to|on|about|for|regarding)\s+)?(?:this|that|it|(?:my|the|our)\s+(?:(?:previous|last|earlier|first|"
    r"original|other)\s+)?(?:question|point|query)|what\s+i\s+(?:just\s+)?(?:said|asked)|what\s+was\s+(?:just\s+)?"
    r"(?:said|asked)|(?:what|the point)\s+\w+\s+(?:just\s+)?(?:said|made))?(?:\s+(?:please|too|as well|now))?$",
    re.I,
)
# B1f item 2: when the owner's question is set ("in January, 2027", "next March", "by Q2 2027"), and money asked about
_WHEN = re.compile(
    r"\b(?:(?:jan|febr)uary|march|april|may|june|july|august|(?:septem|octo|novem|decem)ber)(?:,?\s+(?:19|20)\d\d)?\b"
    r"|\bq[1-4](?:\s+(?:19|20)\d\d)?\b|\b(?:19|20)\d\d\b",
    re.I,
)
# B2b item 1: what makes a finding a related risk to an answer, and words too common to say two lines share a subject
_POINT_RISK = re.compile(
    r"\b(?:risk\w*|worr\w+|unproven|uncertain\w*|danger\w*|exposure|downside|catch|delay\w*|slow\w*|limit\w*|"
    r"rising|rise[sn]?|more than planned|takes about|takes? (?:a|about|up to)|unless|only if|depends? on|but\b|however|"
    r"nobody|no one|not yet|before any)\b",
    re.I,
)
_POINT_FILLER = frozenset(("would", "could", "should", "about", "there", "their", "what", "which", "have", "has",
                           "will", "need", "one", "two", "first", "start", "think", "say"))  # fmt: skip
_NOT_A_POINT = re.compile(r"^(?:to find|to check|sources?|note)\b|(?:;[^;]*){2,}", re.I)  # a to-do list is no point


def _said_already(sentence: str, heard: list[str]) -> bool:
    """B2b item 1: a point already made at the table: the same words, most of ITS content words in one line heard
    (a short answer inside a longer point does not make the point said), or only figures someone already gave."""
    key = boardroom._content(sentence)
    for line in heard:
        theirs = boardroom._content(line)
        if line == sentence or (key and len(key & theirs) / len(key) >= 0.75):
            return True
    figures = boardroom._values(sentence)
    return bool(figures) and figures <= {v for line in heard for v in boardroom._values(line)}


# B2b item 2: "whatever Prioritiser mentioned", "what the Financial Analyst said", and "enough" (money)
_MENTIONED = re.compile(
    r"\bwhat(?:ever)?\s+(?:the\s+)?(?P<who>[\w&' ]{3,30}?)\s+(?:just\s+)?(?:mentioned|said|suggested|proposed|"
    r"brought\s+up|talked\s+about|spoke\s+(?:about|of))\b",
    re.I,
)
# B2b-fix item 1: "Keep runway above 12 months" -> 12 (the goal's own figure, as the goal check reads it)
_RUNWAY_TARGET = re.compile(
    r"runway\b.*?\b(?:past|above|over|beyond|to|at least|more than)\s+(\d+(?:\.\d+)?)\s*months", re.I
)
_ENOUGH = re.compile(r"\benough\b|\bafford\b|\bfunds?\b|\bpay\s+for\b", re.I)
_GEORGES = "The money is {george}'s part: he has the figures. Ask him, or I can go on with mine."
# B4-fix5 F41: what an option costs, or whether there is money for it (never a figure of the books: "what's our cash?")
_AFFORDED = re.compile(
    r"\bafford\b|\b(?:cost|costs|price|priced|expensive|cheap)\b|\bpay\s+for\b|\bbudget\s+for\b|"
    r"\b(?:enough|the)\s+(?:money|cash|funds?|budget)\b.*\b(?:for|to)\b",
    re.I,
)
_AFFORD_ONLY = re.compile(r"\bafford\b|\bpay\s+for\b|\bbudget\s+for\b|\b(?:enough|the)\s+(?:money|funds?)\b", re.I)
_PRICE_WORDS = frozenset(
    [
        "afford",
        "cost",
        "costs",
        "price",
        "priced",
        "expensive",
        "cheap",
        "pay",
        "budget",
        "enough",
        "money",
        "cash",
        "funds",
        "fund",
        "runway",
        "much",
        "many",
        "really",
        "actually",
        "right",
        "now",
        "then",
        "there",
        "here",
        "still",
        "one",
        "ones",
        "that",
        "this",
        "these",
        "those",
        "them",
        "option",
        "options",
        "idea",
        "plan",
        "decision",
        "hire",
        "hiring",
        "person",
        "someone",
        "someone's",
        "month",
        "monthly",
        "week",
        "weekly",
        "year",
        "day",
        "days",
        "two",
        "three",
        "four",
        "part",
        "time",
        "give",
        "tell",
        "think",
        "say",
        "know",
        "get",
        "going",
        "make",
        "want",
        "need",
        "also",
        "just",
        "okay",
        "please",
        "sure",
        "yes",
        "will",
        "would",
        "could",
        "should",
        "can",
        "does",
        "did",
        "have",
        "has",
        "been",
        "what's",
        "it's",
        "let's",
        "we're",
    ]
)
_PART_TIME_NEEDS = "Tell me how many days a week, or the monthly fee."
_PRICE_NEEDS = "Tell me what it costs up front or each month, and I'll work out what it does to the runway."
_QUOTE_NEEDS = "Tell me the monthly fee they quote, and I'll work out what it does to the runway."
_MONEY_ASKED = re.compile(r"\b(?:money|cost|costs|afford|spend|budget|cash|runway|price|expensive|cheap)\b", re.I)
# §11.40 (F115): "Can I get the Prioritiser for this meeting?", "Add the Prioritiser", "Bring in the Prioritiser",
# "Bring the Prioritiser in", "I want the Prioritiser in this meeting".
_PLACE = r"(?:meeting|discussion|table|boardroom|board\s+room|room|call|conversation|team)"
_ADD_MEMBER = re.compile(
    _R_LEAD + r"(?:(?:can|could|may)\s+(?:i|we|you)\s+(?:please\s+)?(?:get|have|bring\s+in|add|invite|call\s+in)|"
    r"(?:please\s+)?(?:add|bring\s+in|invite|call\s+in|get\s+in)|i(?:'d| would)?\s+(?:just\s+|really\s+)?"
    r"(?:want|like|need)|let'?s\s+(?:get|have|add|bring\s+in))\s+(?:the\s+|our\s+|an?\s+)?(?P<who>.+?)"
    r"(?:\s+(?:in|into|inside|to|for|at|on|join(?:ing)?)(?:\s+(?:this|the|our))?\s+"
    + _PLACE
    + r"|\s+(?:to\s+)?join(?:\s+us)?)"
    r"[\s.!?]*$",
    re.I,
)
# B2b item 4 (14 Dec): "I want to get People & Ops into the boardroom.", "Get People & Ops into the room.", "Call
# Priya in to the meeting.": get/bring/call X in/into the meeting/boardroom/room
_ADD_INTO = re.compile(
    _R_LEAD + r"(?:(?:can|could|may)\s+(?:i|we|you)\s+(?:please\s+)?|"
    r"i(?:'d| would)?\s+(?:just\s+|really\s+)?(?:want|like|need)\s+to\s+|(?:please\s+)?|let'?s\s+)"
    # B4-fix1 F13: "Get me Devil's Advocate into this meeting", "Get Market Scout in here"
    r"(?:get|bring|call|have|add|invite)\s+(?:me\s+|us\s+)?(?:the\s+|our\s+|an?\s+)?(?P<who>[^.!?,]+?)"
    r"\s+(?:(?:in(?:to)?|in\s+to|inside|to|at|for)\s+(?:this\s+|the\s+|our\s+)?"
    + _PLACE
    + r"|(?:(?:in|over|back)\s+)?here)(?:\s+(?:now|please|too|as\s+well))*[\s.!?]*$",
    re.I,
)
# B2b-fix item 5 (14 Dec): "I wanted the People & Scout to be part of this discussion.", "Can we have Priya join this
# meeting?": X to be part of / join / sit in on the discussion
_ADD_PART = re.compile(
    _R_LEAD
    + r"(?:(?:can|could|may)\s+(?:i|we|you)\s+(?:please\s+)?(?:have|get)\s+|i(?:'d| would)?\s+(?:just\s+|really\s+)?"
    r"(?:want(?:ed)?|like|need(?:ed)?)\s+)(?:the\s+|our\s+|an?\s+)?(?P<who>[^.!?,]+?)\s+(?:to\s+)?"
    r"(?:be\s+(?:a\s+)?part\s+of|join|be\s+in(?:cluded\s+in)?|sit\s+in\s+on)\s+(?:this\s+|the\s+|our\s+)?"
    + _PLACE
    + r"[\s.!?]*$",
    re.I,
)
_ADD_BARE = re.compile(
    _R_LEAD
    + r"(?:please\s+)?(?:add|bring\s+in|invite|call\s+in)\s+(?:the\s+|our\s+|an?\s+)?(?P<who>[^.!?,]+?)[\s.!?]*$"
    r"|" + _R_LEAD + r"(?:(?:can|could|may)\s+(?:i|we|you)\s+|let'?s\s+)?(?:please\s+)?(?:bring|get|call)\s+"
    r"(?:the\s+|our\s+|an?\s+)?(?P<who2>[^.!?,]+?)\s+in[\s.!?]*$"
    # B1f item 1 (13 Dec): "I want to get Prioritiser.", "I'd like to bring in the Prioritiser", "Get me Prioritiser."
    r"|" + _R_LEAD + r"(?:i(?:'d| would)?\s+(?:just\s+|really\s+)?(?:want|like|need)\s+to\s+(?:get|have|bring\s+in|add|"
    r"call\s+in)|(?:please\s+)?get\s+me)\s+(?:the\s+|our\s+|an?\s+)?(?P<who3>[^.!?,]+?)[\s.!?]*$"
    # B3-fix item 4 (15 Dec): "Meera, can we get People & Ops?", "Could you bring in Priya?", "Can you get me Leo?",
    # "Can we call in the Market Scout?": a name or role alone after the verb (never "Leo's view": no "'s")
    r"|" + _R_LEAD + r"(?:(?:can|could|may)\s+(?:i|we|you)\s+(?:please\s+)?(?:get(?:\s+me)?|have|bring\s+in|add|invite|"
    r"call\s+in))\s+(?:the\s+|our\s+|an?\s+)?(?P<who4>[\w&]+(?:\s+[\w&]+){0,3}?)(?:\s+(?:here|now|too|as\s+well|please))?"
    r"[\s.!?]*$",
    re.I,
)


# B4-fix1 F5: "Get him here", "Bring her in": the member last spoken of. F4: "Can we get more people in this boardroom"
_BRING = r"(?:get|bring|call|have|add|invite)"
_ADD_THEM = re.compile(
    _R_LEAD + r"(?:(?:can|could|may)\s+(?:i|we|you)\s+(?:please\s+)?|i(?:'d| would)?\s+(?:want|like|need)\s+to\s+|"
    r"let'?s\s+|(?:please\s+)?)" + _BRING + r"\s+(?:him|her|them)\s+(?:back\s+)?(?:in|here|over|to|into|at)\b"
    r"(?:\s+(?:in|here|this|the|our|" + _PLACE + r"|now|please|too|as\s+well))*[\s.!?]*$",
    re.I,
)
_MORE_PEOPLE = re.compile(
    r"\b" + _BRING + r"\s+(?:in\s+)?(?:(?:some|a\s+few|any)\s+)?(?:more|other|extra|additional)\s+"
    r"(?:people|persons?|agents|members|advisors|advisers|experts|colleagues)\b",
    re.I,
)


# B1f item 1 (13 Dec): agent to agent. "Financial Analyst, what's your take on that?" (what the other agent just
# said), "I want Devil's Advocate's input on Financial Analyst points.", "Devil's Advocate to speak about this whatever
# financial analyst spoke now." (the other agent's points).
_TAKE_ON_THAT = re.compile(
    r"^(?P<who>[^,:;.!?]{3,40})\s*[,:;]\s*(?:so\s+|and\s+|now\s+)?(?:what(?:'s| is)\s+your|what\s+are\s+your|your|"
    r"any|do\s+you\s+have\s+(?:a|any))\s+(?:take|view|thoughts?|opinion|input|reaction|comments?)"
    r"(?:\s+(?:on|about|of|to|regarding)\s+(?P<ref>[^?!.]+?))?(?:\s+(?:now|then|please))?$"
    r"|^(?P<who2>[^,:;.!?]{3,40})\s*[,:;]\s*(?:what\s+do\s+you\s+(?:think|make|say)(?:\s+(?:of|about|to)\s+"
    r"(?P<ref2>[^?!.]+?))?|do\s+you\s+agree(?:\s+with\s+(?P<ref3>[^?!.]+?))?)(?:\s+(?:now|then|please))?$",
    re.I,
)
_INPUT_ON = re.compile(
    r"^(?P<who>.+?)'s?\s+(?:input|view|take|thoughts?|opinion|response|reaction|comments?)\s+"
    r"(?:on|about|to|regarding)\s+(?P<ref>.+)$"
    r"|^(?P<who2>.+?)\s+to\s+(?:speak|talk|respond|comment|react|answer|reply|weigh\s+in)\s+(?:about|on|to)\s+"
    r"(?P<ref2>.+)$",
    re.I,
)


def agent_on_agent(text: str) -> tuple[str, str, bool] | None:
    """B1f item 1: (who, the reference, comment) when the owner asks one agent to respond to another agent (or to
    what was just said). Read per sentence; the last sentence that is such a request wins. None: not one."""
    said = text.strip().replace("\u2019", "'")
    for sentence in reversed([x.strip(" ,") for x in re.split(r"(?<=[.!?])\s+", said) if x.strip(" ,.?!")]):
        t = sentence.rstrip(" ?.!")
        take = _TAKE_ON_THAT.match(t)
        if take is not None:
            who = take["who"] or take["who2"] or ""
            ref = take["ref"] or take["ref2"] or take["ref3"] or ""
            return who.strip(" ,"), ref.strip(), True
        on = _INPUT_ON.match(t)
        if on is None:
            continue
        who, ref = (on["who"], on["ref"]) if on["who"] else (on["who2"], on["ref2"])
        asked = named_agents(who)
        about = named_agents(ref)
        if not asked or (about and about[-1] == asked[-1]):
            continue
        if about or re.match(r"(?i)^(?:this|that|it|what)\b", ref.strip()):
            return asked[-1], ref.strip(), True
    return None


def respond_words(text: str) -> tuple[str, str, bool] | None:
    """§11.32: (who, the reference, comment) from a respond request; "comment": a view on what was just said was
    asked for ("comment on that"). None: not that form. The agent is resolved by the manager."""
    t = text.strip().replace("\u2019", "'").rstrip(" ?.!")
    match = _R_FROM.match(t)
    if match is not None:
        rest = match["rest"].strip()
        split = re.match(r"^(?P<who>.+?)\s+(?P<ref>(?:on|about|to|regarding|for)\b.*)$", rest, re.I)
        who, ref = (split["who"], split["ref"]) if split else (rest, "")
        comment = bool(re.search(r"\b(?:comment|view|take|input|opinion|thoughts?)\b", t[: match.start("rest")], re.I))
        return who.strip(" ,"), ref.strip(), comment
    for form in (_R_HAVE, _R_ADDRESS):
        found = form.match(t)
        if found is None:
            continue
        if form is _R_ADDRESS:
            who, ref, verb = found["who"], found["ref"], t[found.end("who") : found.start("ref")]
        else:
            split = _R_SPLIT.match(found["rest"].strip())
            if split is None:
                continue
            who, ref = split["who"], split["ref"]
            verb = found["rest"][split.end("who") : split.start("ref")]
        return who.strip(" ,"), ref.strip(), bool(_COMMENT_VERB.search(verb))
    return None


def _vocative_off(text: str) -> str:
    """B2b item 4: "Can we get People & Ops in the meeting, Neera?" -> "Can we get People & Ops in the meeting?": a
    name the owner addresses (the Advisor, or any agent's first name as heard) at the start or the end is not part of
    the request."""
    names = r"(?:advisor|adviser|" + "|".join(sorted(map(re.escape, heard_first_names()), key=len, reverse=True)) + r")"
    t = re.sub(rf"^\W*{names}\s*[,:]\s*", "", text, flags=re.I)
    return re.sub(rf"\s*,\s*{names}\s*(?=[.!?]*$)", "", t, flags=re.I)


def _advisor_asked(text: str) -> str:
    """B2b-fix item 5: the Advisor named inside the request ("I want Meera to get …", "Can you ask Meera to bring …")
    is who is asked, not part of who is added: "I want to get …"."""
    names = [w for w, a in heard_first_names().items() if a == "advisor"] + ["advisor", "adviser", "the advisor"]
    who = "(?:" + "|".join(sorted(map(re.escape, names), key=len, reverse=True)) + ")"
    lead = r"(?:i\s+want|i'?d\s+like|i\s+would\s+like|(?:can|could)\s+(?:you|we)\s+ask|please\s+ask|let)"
    return re.sub(rf"\b{lead}\s+{who}\s+(?:to\s+)?", "I want to ", text, count=1, flags=re.I)


def add_words(text: str) -> str | None:
    """§11.40: the member an add request names ("the Prioritiser for this meeting" -> "Prioritiser"), or None."""
    t = _vocative_off(text.strip().replace("\u2019", "'"))
    t = _advisor_asked(t)  # B2b-fix item 5: "Now I want Meera to get X in the boardroom." -> "Now I want to get X …"
    into = _ADD_INTO.match(t) or _ADD_PART.match(t)
    if into is not None:
        return into["who"].strip(" ,")
    match = _ADD_MEMBER.match(t)
    if match is not None:
        return match["who"].strip(" ,")
    bare = _ADD_BARE.match(t)
    if bare is not None:
        return (bare["who"] or bare["who2"] or bare["who3"] or bare["who4"] or "").strip(" ,") or None
    return None


def heard_talk(text: str) -> str:
    """ "speed to Prioritiser" -> "I want to speak to Prioritiser" (the words, mended; not yet checked for an agent)."""
    mended = _TOO.sub(r"\1 to", _MISHEARD_TALK.sub("speak ", text.strip()))
    return _BARE_TALK.sub("I want to ", mended, count=1)


_WHAT_IF = re.compile(r"^(?:(?:and|so|ok|okay|then|also|now|but)[,\s]+)*what if\b", re.I)
# "Why that option?", "why this one?", "why not the full office?": answered from the open decision, by code.
_WHY_OPTION = re.compile(
    r"^(?:(?:and|but|so|ok|okay)[,\s]+)*why\b(?:\s*\??$|.*\b(?:that|this|the)\s+(?:option|one|proposal|choice|pick)\b|"
    r"\s+(?:that|this|it)\s*\??$|\s+not\b)",
    re.I,
)
# "Re-run the analyst, assume three hires", "redo the Devil's Advocate" (founder decision E).
_RERUN = re.compile(
    r"^(?:please\s+|can you\s+|could you\s+)?(?:re-?\s?run|re-?\s?ran|redo|re-do)\s+(?:the\s+)?(?P<rest>.+)$", re.I
)
AGENT_ALIASES: dict[str, tuple[str, ...]] = {
    "financial_analyst": ("financial analyst", "finance analyst", "analyst", "financials", "finance"),
    "librarian": ("librarian",),
    "market_scout": ("market scout", "scout"),
    "revenue_customer": ("revenue and customer", "revenue & customer", "revenue"),
    "people_ops": ("people and ops", "people & ops", "people and operations", "people ops"),
    "regulatory_tax": ("regulatory and tax", "regulatory & tax", "regulatory", "tax"),
    "prioritiser": ("prioritiser", "prioritizer"),
    "perspective_lens": ("perspective lens", "lens"),
    "devils_advocate": ("devil's advocate", "devils advocate", "advocate"),
    "memo_writer": ("memo writer", "memo"),
}


def _first_sentence(text: str) -> str:
    """The first sentence of a line, with its end mark."""
    first = re.split(r"(?<=[.!?])\s+", text.strip(), maxsplit=1)[0].strip()
    return first if first.endswith((".", "!", "?")) else f"{first}."


# B3-fix3 item 2: "are you there?" / "are the people still in this meeting?", said to her
_HER_PRESENCE = re.compile(
    r"^(?:are\s+you\s+(?:still\s+)?(?:there|here|with\s+(?:me|us))|can\s+you\s+hear\s+me|you\s+there)\W*$", re.I
)
_WHO_IS_HERE = re.compile(
    r"\b(?:(?:are|is)\s+(?:the\s+)?(?:people|everyone|everybody|team|others|they|the\s+rest)\s+(?:still\s+)?"
    r"(?:here|there|in\s+(?:this|the)\s+(?:meeting|room)|at\s+the\s+table|with\s+us)|who(?:'s|\s+is)\s+"
    r"(?:still\s+)?(?:here|in\s+(?:this|the)\s+(?:meeting|room)|at\s+the\s+table))\b",
    re.I,
)
_NOT_SEATED = frozenset(("advisor", "planner", "verifier"))


# B2b item 4 (14 Dec): how the recogniser hears some first names. Exact words only, as for the names themselves.
HEARD_AS: dict[str, tuple[str, ...]] = {
    "advisor": ("mira", "neera", "meara", "mera", "meerah", "vira", "miro"),  # B3-fix item 4: "Vira", "Miro"
    "financial_analyst": ("josh", "georg", "jorge", "georgie", "judge"),  # B3-fix2 item 21: "Judge"
}


def heard_first_names() -> dict[str, str]:
    """B2b: every word that names an agent by first name (lower case) -> agent type: the names in voices.json and the
    ways the recogniser hears them."""
    out = {n.lower(): a for a, n in first_names().items()}
    for agent, heard in HEARD_AS.items():
        for word in heard:
            out.setdefault(word, agent)
    return out


def first_named(word: str) -> str | None:
    """B2 Part C: the agent a first name names ("sarah" -> prioritiser, "meera" -> advisor), from voices.json; exact
    words only (never a fuzzy match: "victory" is not Victor). B2b: also as the recogniser hears it ("Neera",
    "Josh")."""
    return heard_first_names().get(word.strip().lower())


# F116: single words that also mean other things ("the memo", "our finance"): a name only as part of a longer alias.
_PLAIN_WORDS = {"finance", "financials", "tax", "memo", "people", "revenue", "lens", "analyst", "advocate", "market"}


ASK_WHO = "Sure. Who would you like to hear from?"  # §11.44, §12.11
UNNAMED = frozenset(
    ("the", "a", "an", "our", "my", "your", "someone", "somebody", "anyone", "anybody", "one", "um", "uh")
)


def _finding(text: str) -> str:
    """A brain entry's own words: without its "<agent>: " label and its "Sources: …" tail."""
    words = re.split(r"\s*\bSources?:", text, maxsplit=1)[0]
    return words.split(": ", 1)[-1].strip()


_COMMON_LEAD = frozenset(
    ("one", "two", "three", "four", "a", "an", "the", "full", "small", "smaller", "partner", "remote", "local",
     "travel", "travel-led", "pilot", "hire", "hiring", "wait", "delay", "no", "do", "keep", "stay", "open", "start")
)  # fmt: skip


def _in_a_sentence(name: str) -> str:
    """An option's name inside a sentence: "One remote rep" -> "one remote rep"; a proper name ("Dubai office") as
    it is."""
    first = name.split(" ", 1)[0]
    return f"{name[:1].lower()}{name[1:]}" if first.lower() in _COMMON_LEAD and not first.isupper() else name


def _past_finding(text: str, question: str) -> str:
    """B2b item 5: a brain entry said the way every spoken finding is: tables as prose, People & Ops' labelled fields
    ("Owner: You Trade-off: … First steps: 1. …") as natural sentences (`field_sentences`), through the output gate and
    the word limit. The sentence that best fits the question (with the next one when it is a short "You would own
    this."), whole: never a label, never cut mid-word. "": nothing sayable."""
    from app.voice.spoken import field_sentences

    raw = gate.prose(_finding(text))
    pieces = field_sentences(raw) or [p.strip() for p in split_sentences(raw) if p.strip()]
    sentences = [gate.clean(p.strip()) for p in pieces]
    sentences = [
        s for s in sentences if len(s) >= 12 and not s.endswith(("?", ":")) and len(s.split()) <= boardroom.MAX_WORDS
    ]
    if not sentences:
        return ""
    want = set(re.findall(r"[a-z]{4,}", question.lower()))
    best = max(range(len(sentences)), key=lambda i: len(want & set(re.findall(r"[a-z]{4,}", sentences[i].lower()))))
    said = [sentences[best]]
    if len(said[0].split()) < 6 and best + 1 < len(sentences):
        said.append(sentences[best + 1])
    out = " ".join(said)
    return out if re.search(r"[.!]$", out) else f"{out}."


def unnamed_talk(text: str) -> bool:
    """§11.44 (F126): a talk-to request that names nobody ("I want to speak to the", "Can I talk to someone")."""
    who = talk_target(text.strip().replace("\u2019", "'"))
    if who is None:
        return False
    words = [w for w in re.findall(r"[a-z']+", who.lower()) if w not in UNNAMED]
    return not words


def named_in(text: str) -> str | None:
    """F116: the agent a turn names anywhere in it ("Just the Financial Analyst", "Speed to Prioritiser", "What did
    devils advocat say?"): the longest exact alias first, then a sure fuzzy match (11.28) of two or three words."""
    words = re.findall(r"[a-z&']+", text.lower().replace("\u2019", "'"))
    for word in words:
        named = first_named(word)
        if named is not None and named != "advisor":
            return named  # B2 Part C: an agent's first name, anywhere in the turn
    for n in (4, 3, 2, 1):
        for i in range(len(words) - n + 1):
            chunk = " ".join(words[i : i + n])
            if n == 1 and chunk in _PLAIN_WORDS:
                continue
            for kind, names in AGENT_ALIASES.items():
                if chunk in names or (chunk.endswith("s") and chunk[:-1] in names and chunk[:-1] not in _PLAIN_WORDS):
                    return kind
    for n in (3, 2, 1):
        for i in range(len(words) - n + 1):
            if len(words[i]) < 5:
                continue  # "the", "did", "what": never the start of a heard name
            fuzzy = fuzzy_agent(" ".join(words[i : i + n]))
            if fuzzy is None or not fuzzy[3]:
                continue
            kind, alias, used, _sure = fuzzy
            if " ".join(alias.split()[:used]) not in _PLAIN_WORDS:
                return kind
    return None


STOP_QUESTION = "Just to check: shall I stop the team?"  # M7g-2a (brief item 4): natural, no routine "say yes"
# Answers to the one yes/no question the lane has open (founder re-test R1, R3, R8). Naming the action again counts
# as yes ("stop", "restart"); "keep going" counts as no.
_YES = re.compile(
    r"^(?:(?:yes|yeah|yep|yup|sure|ok|okay|correct|right|exactly|that's right|that is right|do it|go ahead|"
    # §11.22 (F88): the founder's agreement phrases
    r"(?:i'm |i am |we're |we are |all )?good to go|sounds good|let's do it|let's go|"
    r"please do|confirm|i did|i do)\b[\s.!,]*)+"
    # M6a carry-over: "Yes, thank you." and "Yes sir." are a yes too.
    r"(?:please|thanks|thank you|sir|stop(?: it| the team)?|restart(?: it)?|ask it|i did)?"
    r"[\s.!]*$",
    re.I,
)
_NO = re.compile(
    r"^(?:(?:no|nope|nah|no thanks|no thank you|don't|do not|leave it|keep (?:it )?going|carry on|not that|"
    r"that's wrong|wrong)\b[\s.!,]*)+(?:keep (?:it )?going|carry on|drop it|don't stop)?[\s.!]*$",
    re.I,
)
# a thread's title that is an action ("Hire a part-time CFO"), said inside a sentence
_ACTION_TITLE = re.compile(r"(?i)^(?:hire|raise|cut|open|launch|buy|sell|move|start|stop|close|add|change|keep)\b")
_YES_BY_KIND = {
    "stop": re.compile(r"^(?:please\s+)?(?:stop|cancel|halt)(?:\s+(?:it|the team|now|please))*[\s.!]*$", re.I),
    "amendment": re.compile(
        r"^(?:(?:yes|yeah|yep|ok|okay|sure|please)\s+)?restart(?: it| with (?:it|my change|the change|that))?"
        r"(?:\s+please)?$",
        re.I,
    ),
    "queue": re.compile(r"^ask it(?: now)?[\s.!]*$", re.I),
    "more": re.compile(
        r"^(?:(?:yes|yeah|ok|okay|sure|please)\s+)?(?:go through|tell me|what are|give me)?\s*(?:the|them)?\s*"
        r"risks?(?:\s+please)?$",
        re.I,
    ),
}
_YES_BY_KIND["intent"] = re.compile(
    r"^(?:(?:yes|yeah|yep|yup|exactly|spot on|precisely|correct|right|that's it|that's right|pretty much|"
    r"more or less|basically|i think so)\b[\s.!,]*){1,3}(?:that's it|that's right|it is)?[\s.!]*$",
    re.I,
)
# B3 A2: "Back to Dubai office: … Still open: the costs. Shall we start there?" -> "Yes, let's start there."
_YES_BY_KIND["offer"] = re.compile(
    r"^(?:(?:yes|yeah|yep|sure|ok(?:ay)?|right)[\s.,!]+)*(?:let'?s |let us |we can )?(?:start|begin) "
    r"(?:there|with (?:that|it|those|them))(?:\s+please)?[\s.!]*$",
    re.I,
)
_YES_BY_KIND["open_item"] = _YES_BY_KIND["offer"]
_YES_BY_KIND["deeper"] = narrow.TAKE_UP  # B4-fix3 F18: "Take that up."
# B3-fix4 A3: the points of a continued meeting to start from, by who is seated
_POINTS = (
    ("financial_analyst", "the costs"),
    ("market_scout", "the market"),
    ("regulatory_tax", "the licences and tax"),
    ("people_ops", "the hiring"),
    ("devils_advocate", "the risks"),
    ("librarian", "what you decided before"),
)
_NO_BY_KIND = {"queue": re.compile(r"^(?:drop|skip) it[\s.!]*$", re.I)}


def _advisor_called() -> bool:
    """B3-fix item 18: her one model call in this owner turn has been made (design part 2: at most one)."""
    sit = TURN_SITUATION.get()
    return sit is not None and sit.advisor_calls >= 1


# B3-fix items 11, 12: a memory answer is spoken, never the card read out: the date, the figures rounded, the verdict
_MEMORY_SAID = re.compile(r"^(?:(?:still the same|nothing has changed)\s*:\s*)?on \d{1,2} \w+ I said\b", re.I)


def _memory_entry(entries: list[Any], topic: str, item: str = "") -> Any:
    """The remembered line that answers: about the open item asked for (its words), else the newest figure for a
    money question, else the newest line about the topic."""
    if item:
        asked = content_words(item)
        scored = [(len(asked & content_words(e.text)), room.has_figure(e.text), n) for n, e in enumerate(entries)]
        best = max(scored, default=None)
        if best is not None and best[0] > 0:
            return entries[best[2]]
        topic = topic or item
    figures = [e for e in reversed(entries) if room.has_figure(e.text)] if room.money_topic(topic) else []
    return next(iter(figures), None) or next((e for e in reversed(entries) if room.about(topic, e.text)), None)


def _memory_words(text: str) -> str:
    """ "A full Dubai office is modelled at $30,000.00 up front … (assumption, confirm), moving runway from 11.23 to
    9.16 months (-2.07 months); from -1.06 months in the low case…" -> its first clause, the figures said rounded."""
    words = re.sub(r"\s*\([^)]*\)", "", text).split(";")[0].strip()
    first = re.split(r"(?<=[.!?])\s+", words)[0].rstrip(" .!?:")
    first = boardroom.spoken_point(first).rstrip(".")  # B3-fix3 item 4d: no figure with cents is said
    first = first[:1].lower() + first[1:] if first[1:2].islower() or re.match(r"(?:A|An|The) ", first) else first
    return f"{first}."


def _verdict(thread: TopicThread) -> str:
    """Where the thread stands, in one sentence ("The team leaned towards Travel-led pilot.")."""
    if thread.decision:
        return f"We decided: {thread.decision.rstrip('.')}."
    stands = thread.stands.split(";")[0].strip().rstrip(".")
    return f"{stands[:1].upper()}{stands[1:]}." if stands else ""


FAST_SYSTEM = (
    "You are the quick voice of FounderOS, speaking while a team of agents works. Reply in one short sentence, to "
    '"you", the founder. Use only what you are given. Never state a number, amount or date.'
)


# F135/F136 (8 Dec): the meeting goes on when the owner says so, without a model too.
RESUME = re.compile(
    r"^(?:(?:ok(?:ay)?|yes|yep|yeah|sure|right|alright|fine|good|great|thanks|thank you|please)[\s,.!]+)*"
    r"(?:(?:can|could|shall|should) (?:we|you) |(?:let'?s|let us|we can|you can|please|i want to|i'd like to|"
    r"i would like to) )?(?:go on|carry on|continue|keep going|proceed|resume|move on|get back to (?:it|the team)|"
    r"back to the (?:team|meeting|agenda|discussion))\b(?:\s+(?:with|our|the|this|a|team|meeting|agenda|discussion|"
    r"discussing|please|now|then|on|it|where|we|left|off|were|from|there|talking))*[\s.!?]*$",
    re.I,
)
# B3-fix2 item 3: understanding actions that start a team run (never from a bare "Yes." with nothing asked)
_RUN_ACTIONS = ("propose_team", "offer_deeper_look", "agree_team", "new_decision", "confirm_intent", "go_to_boardroom")
BARE_YES = re.compile(r"^(?:yes|yep|yeah|yup|ok(?:ay)?|sure|right|alright|fine|go|go ahead)[\s.!]*$", re.I)
WHAT_WERE_WE = re.compile(
    r"\bwhat (?:were|was|are) (?:we|you|i) (?:discussing|talking about|on|doing|saying|looking at)\b"
    r"|\bwhere (?:were|was|are) we\b",
    re.I,
)
RESUMING = "Sure, let's carry on."
# F163 (fix round 9): "I want Devil's Advocate to continue", "Devil's Advocate, go on", or a plain "continue" while
# talking to an agent: that agent goes on, never the Advisor's agenda.
CONTINUE_WORDS = re.compile(
    r"\b(?:continue|go on|carry on|keep going|finish(?: (?:your|the) (?:point|answer|thought))?)\b", re.I
)
CONTINUE_ASK = "Please go on with what you were saying."
# B2b-fix item 3 (14 Dec): while a hand waits, these give it the floor ("Keep hashing out things.", "Yes, let's
# continue."); and the owner pointing at the hand: "Devil's Advocate had a point. He had raised his hands."
HAND_CONTINUE = re.compile(
    r"\b(?:continue|go\s+on|carry\s+on|keep\s+going|keep\s+(?:hashing|thrashing|talking|discussing|at\s+it)|"
    r"hash\w*\s+(?:it|this|things)\s+out|move\s+on)\b",
    re.I,
)
HAND_POINTED = re.compile(
    r"\b(?:had|has|have|got)\s+a\s+point\b|\braised\s+(?:his|her|their|a|the|its)\s+hands?\b|"
    r"\bhands?\s+(?:is\s+|was\s+|are\s+|were\s+)?(?:up|raised)\b|"
    r"\blet\s+(?:the\s+)?[\w'& ]{3,30}?\s+(?:speak|talk|say\s+(?:it|that|something)|"
    r"make\s+(?:his|her|their|the)\s+point)\b|"
    r"\bwant(?:s|ed)?\s+to\s+say\s+something\b",
    re.I,
)
# B1c item 3: a bare request to speak to an agent ("I want to speak to Prioritiser.", "Can I talk to the Prioritiser?")
BARE_TALK = re.compile(
    r"^\W*(?:(?:i'?m\s+sorry|sorry|ok(?:ay)?|so|now|and|right|please)[,.!\s]+)*(?:i\s+(?:just\s+)?(?:want|would\s+like|'d\s+"
    r"like|need)\s+to|can\s+i|could\s+i|may\s+i|let\s+me)\s+(?:talk|speak|have\s+a\s+word)\s+(?:to|with)\s+"
    r"(?P<who>[^.!?,]+?)(?:\s+(?:please|now|again))?[\s.!?]*$",
    re.I,
)
MEETING_WORDS = re.compile(r"\b(?:meeting|team|agenda|discussion|discussing|advisor|everyone|all of you)\b", re.I)
NOTHING_YET = "We haven't started on anything yet. What's on your mind?"
# F146 (9 Dec, §11.39 and M7h-lite item 7 as replaced): only a fall back to the local model is said, once per meeting.
LIMIT_SWITCH = gate.app_line("I'm switching to local mode for now.")
LOCAL_AGENT_S = 120.0  # F166: how long the header names an agent that fell to the local model
# F146: a move to the next row (same provider or another) is shown, never said: a badge by the Advisor's face (~4 s)
SWITCHING_TO = "Switching to {to}"
WARMING_UP = gate.app_line("My full model is still warming up; I can start with the basics.")  # B4a, said once
CLOUD_BUSY = gate.app_line("The cloud model is busy; answers may be slower.")  # B1f item 3, once per meeting
# B3-fix2 item 5: notices said at most once per meeting (once on Home), whichever path sends them
ONCE_A_MEETING = frozenset({CLOUD_BUSY, TIME_OFFER, LIMIT_SWITCH})
SWITCH_BADGE_S = 4.0
# §11.39 (F121): "How is it going?" in a meeting with no team at work is answered, never taken as a new question.
MEETING_GOING = "Going well. The team has reported on {topic}; would you like to decide, ask more, or park it?"
MEETING_WORKING = "The team is still working on {topic}."
NOTHING_RUNNING = "Nothing is running right now."
LIMIT_BACK = "{provider} is available again. Shall I switch back?"
# §11.46 (founder, 8 Dec): an open decision can be dropped from Home, by its card or by voice
DROP_IT = re.compile(
    r"^(?:no,?\s+|ok(?:ay)?,?\s+)?(?:(?:let'?s|just)\s+)?"
    r"(?:drop (?:it|that(?: one)?|the decision)|forget (?:that(?: one)?|about (?:it|that)|that decision))\b[\s.!,]*$",
    re.I,
)
DROP_ASK = "Drop the {topic} decision? You can still find it in Decisions."
# Fix round 3 (founder, 8 Dec): at "Would you like to decide, ask more, or park it?" a plain agreement is the decision
# on the leading option (§4 step 7), never "Sorry, I missed that."
DECIDE_YES = re.compile(
    r"^(?:(?:yes|yeah|yep|ok(?:ay)?|right|fine|sure|good)[,.!\s]+)*"
    r"(?:i\s+agree(?:\s+with\s+(?:that|it|you|this|the\s+recommendation|your\s+recommendation))?"
    r"|(?:let's\s+|let\s+us\s+|we(?:'ll)?\s+)?go\s+with\s+(?:it|that|this|the\s+recommendation|your\s+recommendation)"
    r"|agreed|i'm\s+happy\s+with\s+that|sounds\s+good|let's\s+do\s+(?:it|that)|do\s+it|decide(?:\s+it)?"
    r"|yes|yeah|yep)"
    r"(?:\s+(?:then|please))?[\s.!]*$",
    re.I,
)
DECIDED = "Decided: {option}."
_SENTENCES = re.compile(r"(?<=[.!?])\s+")


def with_notice(reply: str, notice: str) -> str:
    """F132: a notice after her answer; when the reply ends with a question to the owner, just before that question."""
    sentences = _SENTENCES.split(reply.strip())
    if sentences[-1].endswith("?") and len(sentences) > 1:
        return " ".join([*sentences[:-1], notice, sentences[-1]])
    return f"{reply.strip()} {notice}"


_PLACE_THING = re.compile(
    r"\b(?:an?|the|our)\s+(?:new\s+)?(office|shop|store|branch|hub|warehouse|factory|team)\s+in\s+([A-Z][\w-]+)"
)


def decision_name(message: str) -> str:
    """§11.46: a decision named in a few words: "Should we open an office in Dubai?" -> "Dubai office"."""
    found = _PLACE_THING.search(message)
    if found:
        return f"{found[2]} {found[1]}"
    return boardroom.topic_words(message) or "open"


DROPPED = "Done, I've dropped it. It stays in Decisions if you need it."
NOT_DROPPED = "Okay, I'll keep it open."
LIMIT_CLEAR_S = 60.0  # a per-minute limit has cleared after about a minute
MEETING_TURN = (
    "This is your turn in the meeting, said aloud to the owner: answer in 1 to 3 short natural sentences. No headings, "
    "labels, lists, emoji or memo sections. Give a figure only if it comes from the numbers above, and say it plainly. "
    "A yes/no question (do we / can we / is it / should we) gets its answer first, in one sentence: yes, no, or only "
    "if …; then the one or two figures from the record behind it (runway, the option's runway change, the goal "
    "check); then stop. Never open with a status report."
)


def not_at_table(agent: str) -> str:
    """B2 A1 (replaces §11.36's "The Prioritiser isn't at the table yet. I'll bring them in."): the Advisor says the
    agent is joining; "has joined" follows when it is ready (`joined_line`). Never "not at the table"."""
    name = meet.the(meet.name_of(agent))
    return f"{name[0].upper()}{name[1:]} is joining us."


NOT_INVITED = ("advisor", "planner", "memo_writer", "verifier")  # B4-fix1 F4: they have their own part in a meeting
ALL_HERE = "Everyone is at the table already. Who shall speak first?"
WHERE_TO_START = "Good. Tell me where to start, and I'll get on with it."


def joined_line(agent: str) -> str:
    """B2 A1: the Advisor's "Sarah, the Prioritiser, has joined.": the newcomer's seat lights as this is heard."""
    who = called(agent)
    who = f"{who[0].upper()}{who[1:]}"
    return f"{who}, has joined." if "," in who else f"{who} has joined."  # "Sarah, the Prioritiser, has joined."


def bring_in(agent: str) -> str:
    """§11.40: the owner asked to add a member: "Sure, I'll bring in the Prioritiser." """
    return f"Sure, I'll bring in {meet.the(meet.name_of(agent))}."


# Founder decision 3: "Thank you" ends a one-to-one inside a meeting; the agenda goes on.
THANKS_BACK = "You're welcome. Let's carry on."
NO_MEETING_OPEN = "There's no meeting open. What shall we look at?"  # B1b item 6
LISTENING = "Yes, I'm here. Go ahead."  # B1b: an agent already at the table takes the floor again (never re-introduced)
# "Shall I write the memo, or keep this open for later?": the words that answer it (as `_close_next` reads them)
CLOSE_NEXT_WORDS = re.compile(
    r"\b(?:memo|write|record|draft|yes|yeah|yep|please do|keep|later|open|no|nope|not now|leave it|hold)\b", re.I
)


def _words(text: str) -> str:
    """B1e item 8: a question as its words, for "is this the question already being answered?"."""
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def here_line(agent: str, still: bool = False) -> str:
    """B1b item 6: a member asked for who is already seated: "People & Ops is here." (and they have the floor); asked
    again while they hold it: "People & Ops is still here." (never the same line twice, which the loop guard drops)."""
    name = meet.the(meet.name_of(agent))
    return f"{name[:1].upper()}{name[1:]} is {'still ' if still else ''}here. Go ahead."


def status_line(sit: Situation) -> str:
    """B1b item 3: the model status as the record (and the header) has it."""
    model = sit.model
    if model.mode == "local":
        return gate.app_line(f"We're on the local model{f', {model.model}' if model.model else ''}.")
    provider = (model.provider or "the cloud").replace("_", " ")
    provider = provider[:1].upper() + provider[1:]
    return gate.app_line(f"We're on the cloud model: {provider}{f', {model.model}' if model.model else ''}.")


def app_line(text: str) -> str:
    """B1b item 4: one plain line for a request about the app itself; never a decision (an app line: the gate lets it
    through)."""
    return gate.app_line(_app_line(text))


def _app_line(text: str) -> str:
    words = text.lower().replace("\u2019", "'")
    if re.search(r"\bspeak\s+up\b|\bcan'?t\s+hear\s+you\b|\bcannot\s+hear\s+you\b", words):
        # B1c item 1: "Please speak up." after a turn that got no answer: she is there, and says where the sound is
        return "Sorry, I'm here. If I'm too quiet, the volume is on the bar at the bottom of the screen."
    if re.search(r"\bkeys?\b", words):
        return "API keys are added in Settings, under AI model. I can't change them from here."
    if re.search(r"\b(?:mic|microphone|mute|unmute|volume)\b", words):
        return "The mic and the sound are on the bar at the bottom of the screen."
    if re.search(r"\bvoice\b|\bspeak\s+(?:slower|faster|louder|softer)\b", words):
        return "The voice settings are in Settings, under Voice."
    return "That's in Settings. It's a setting of the app, not something for the team."


def arrival(agent: str) -> str:
    """§11.36: the one line a member says as it sits down (no full introduction): "Prioritiser here." """
    return f"{meet.name_of(agent)} here."


class Amendment(BaseModel):
    id: str
    run_id: str
    text: str
    edited_message: str
    status: str = "offered"


class QueuedQuestion(BaseModel):
    id: str
    text: str
    status: str = "queued"


# B1 (design part 1): her one open question or offer lives in the situation record (`Situation.waiting`); `Asked` is
# its old name, kept for the handlers that open one.
Asked = Waiting


class TurnOutcome(BaseModel):
    session_id: str
    kind: TurnKind | None = Field(default=None, description="Empty when the turn started a run with nothing running")
    resume: bool = Field(default=False, description="F135: the owner asked the meeting to go on (the agenda resumes)")
    classified_by: str | None = None
    reply: str = ""
    run_id: str | None = Field(default=None, description="The run this turn started, or the one still running")
    amendment_id: str | None = None
    queue_id: str | None = None
    started_run: bool = Field(default=False, description="This turn started the run in `run_id`")
    answered: dict[str, Any] | None = Field(
        default=None,
        description='This turn answered an offer on screen: {"what": "amendment" | "queue", "id": ..., "accept": ...}',
    )
    go_to: str | None = Field(default=None, description='M7g-2a: "boardroom" once a discussion is agreed')
    give_line: str = Field(
        default="", description='B2b-fix item 3: the Advisor\'s "Victor has a point. Victor?" said before the point'
    )
    talking_to: str | None = Field(
        default=None, description='M7g-2a: the agent the founder asked for alone ("advisor": back to the Advisor)'
    )
    selected: str | None = Field(
        default=None,
        description='B4-fix4 F36: the seat the owner\'s next words go to ("advisor": no seat selected); null: not said',
    )
    spoken: str = Field(
        default="", description="M7g-2b: the reply is code's closing summary; these are its words said aloud"
    )
    meeting: str | None = Field(default=None, description='M7g-2b: "closed" once the meeting ends (the team leaves)')
    opening: str = Field(
        default="", description='§11.36: the agent\'s own first line when it joins the table ("Prioritiser here.")'
    )
    joined: str = Field(
        default="",
        description='B2 A1: the Advisor\'s "Sarah, the Prioritiser, has joined." (the new seat lights with it)',
    )
    point_by: str = Field(
        default="", description='B2 Part B: the agent whose raised hand the owner gave the floor ("Go ahead, Victor")'
    )
    voices: list[tuple[str, str]] = Field(
        default_factory=list, description="B4-fix2 F23: the agents' own lines after the reply: (agent, line)"
    )
    dropped: str | None = Field(default=None, description="§11.46: the run of a decision the owner just dropped")
    topic: str | None = Field(
        default=None, description="F179: the decision a one-to-one carries (the table's topic); null: not said"
    )
    open_meeting: dict[str, str] | None = Field(
        default=None,
        description="B4-fix3 F32: the meeting at the table (run_id, topic, question): the screen shows its table, "
        "options and costs and no other; null: no meeting is open",
    )
    seats: list[str] | None = Field(
        default=None,
        description="§11.15: the meeting's roster (agent types) seated at the table, from the floor; null outside a "
        "meeting (the boardroom shows the full roster)",
    )
    situation: dict[str, Any] | None = Field(
        default=None, description="B1: a brief of the situation record once the turn step has taken the turn"
    )
    seated_already: bool = Field(
        default=False, description="B1b: the agent was already at the table: it says no opening line again"
    )


_DUMP = re.compile(
    r"^\W*(?:owner|you|trade-?off|options?|risk|cost|key person|first steps|source|figure|status)\s*:\s", re.I
)


def _norm(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def _already(sentence: str, said: set[str]) -> bool:
    """The sentence was said before: as a line, or inside a longer line (a sentence of five words or more)."""
    return bool(sentence) and (sentence in said or (len(sentence.split()) >= 5 and any(sentence in y for y in said)))


def addressed_to(said: str, agent: str) -> bool:
    """B1d item 4: the turn is put to `agent` ("Prioritiser, …", "What does the Prioritiser think?", "Ask Prioritiser",
    "the Prioritiser's view"), not only mentions it ("Are you okay with our priorities as set by Prioritiser?")."""
    words = said.lower().replace("\u2019", "'")
    for alias in sorted({*AGENT_ALIASES.get(agent, ()), meet.name_of(agent).lower()}, key=len, reverse=True):
        name = rf"(?:the\s+)?{re.escape(alias)}"
        if re.search(
            rf"^\W*(?:(?:okay|ok|so|now|and|right)[,\s]+)*{name}\b|\b(?:what\s+(?:does|do|did|would|will)|ask|hear\s+from|"
            rf"get|bring\s+in|over\s+to|let|have|want|need|drop|remove|excuse|dismiss|add|seat|invite|swap|"
            rf"replace)\s+{name}\b|\b{name}'?s?\s+(?:view|take|opinion|"
            rf"thoughts|answer|response|input|comment)\b|\b{name}\s*,\s*(?:what|do|can|could|would|how|why|is|are)\b",
            words,
        ):
            return True
    return False


class Session:
    """A conversation's plumbing (its local talk, the runs' narration, the offers on screen) and its situation record.
    B1b (part 3): "where we are" is the record's: her one open question (`asked`), the team proposed and waiting
    (`floor.pending`) and what were ~30 flags here (`decide_ask`, `options_given`, `staying`, `deeper`, …) live in
    `situation.thread`; `session.<flag>` reads and writes them there."""

    def __init__(self, session_id: str, quiet: bool) -> None:
        # B1 (design part 1): the situation record; only the turn step writes it (first: the flags below live in it)
        object.__setattr__(self, "situation", Situation(session_id=session_id))
        self.id = session_id
        self.quiet = quiet
        self.waited_s = 0.0  # B4-fix5 F45: how long ago his sentence ended when its turn began (the voice sets it)
        self.asked_once: str | None = None  # B4-fix5 F43: an agent he only put one question to by name: no seat chosen
        self.away = False  # B4-fix4 F36: he left the boardroom with the meeting still open
        self.local = LocalContext()
        self.queue: list[QueuedQuestion] = []
        self.amendments: dict[str, Amendment] = {}
        self.narration: list[str] = []
        self.narrators: set[asyncio.Task[None]] = set()
        self.finished: dict[str, list[tuple[str, bool]]] = {}
        self.last_wave: list[dict[str, Any]] = []  # the stage the last grouped line reported, for the voice
        self.begun: tuple[str, Any, Waiting | None] | None = None  # B1: the owner turn the turn step has begun
        self.shown_seats: list[str] | None = None  # B1: the seats the voice has shown (None: no voice, the record's)
        # MEETING_SPEC §5: ONE state machine owns who holds the floor; its proposal waiting for a yes is the record's
        self.floor = Floor(record=self.situation)
        self.turn_source = ""  # B3-fix5 C5: "button" for a turn the Home card made (else voice / typed)
        self.understood_as = ""  # B3-fix5 C5: the model's action for this turn, when no rule took it
        self.voiced = False  # a voice session says this session's lines (and notes them in the record as said)

    def __getattr__(self, name: str) -> Any:
        if name in THREAD_FIELDS:  # B1b: a flag of "where we are": the record's
            return getattr(self.situation.thread, name)
        raise AttributeError(name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name in THREAD_FIELDS:
            setattr(self.situation.thread, name, value)
        else:
            object.__setattr__(self, name, value)

    @property
    def talking_to(self) -> str | None:
        """AGENT(x): x. Read-only: only the floor's transitions change it."""
        return self.floor.talking_to

    @property
    def asked(self) -> Waiting | None:
        """B1: her one open question or offer, held in the situation record."""
        return self.situation.waiting

    @asked.setter
    def asked(self, value: Waiting | None) -> None:
        if value is not None and value is not self.situation.waiting:
            value.opened_turn = self.situation.turn
        self.situation.waiting = value


_LEFT_IN_WORDS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight"}


def _same(a: str, b: str) -> bool:
    """The same question, whatever its case, spacing or end mark."""

    def key(t: str) -> str:
        return re.sub(r"[\s?.!]+", " ", t).strip().lower()

    return key(a) == key(b)


def _in_words(count: int) -> str:
    """The lane never states a figure, and a count of agents is no exception: it would fail the same check."""
    return _LEFT_IN_WORDS.get(count, "more")


def _topic(request: str) -> str:
    first = request.strip().splitlines()[0] if request.strip() else "this"
    first = re.split(r"(?<=[.!?])\s+", first)[0].rstrip("?.! ")
    return first if len(first) <= 60 else first[:57].rstrip() + "..."


def _ready_line(data: dict[str, Any]) -> str:
    if data.get("team_ran") is False:
        return ""  # founder re-test T4: no team ran, so there is nothing to call verified or unverified
    if data.get("assumptions"):
        return "The answer is ready. It rests on assumptions you should confirm."
    return "The answer is ready." if data.get("verified") else "The answer is ready, but some of it is unverified."


YES_TO_WHAT = "Yes to what? You can ask me about the risks or the other options."
_EITHER_OR = re.compile(r"[:,]\s*(?P<choice>[^:,?]{2,80}?\s+or\s+[^:,?]{2,80}?)\s*\?\s*$", re.I)


def either_or(answer: str) -> str:
    """The two choices of the Advisor's closing either/or question ("What's your priority: extending runway or
    expanding sales reach?" -> "extending runway or expanding sales reach"), or "". Never one with a figure in it."""
    sentences = [s.strip() for s in split_sentences(answer.strip()) if s.strip()]
    last = sentences[-1] if sentences else ""
    match = _EITHER_OR.search(last) if last.endswith("?") else None
    if match is None or extract_figures(match["choice"]) or re.search(r"\d", match["choice"]):
        return ""
    return match["choice"].strip()


_Q_STOP = frozenset(
    [
        "a",
        "an",
        "and",
        "the",
        "or",
        "to",
        "of",
        "in",
        "on",
        "for",
        "with",
        "you",
        "your",
        "we",
        "our",
        "i",
        "me",
        "my",
        "do",
        "does",
        "did",
        "would",
        "could",
        "should",
        "shall",
        "will",
        "can",
        "want",
        "like",
        "first",
        "now",
        "just",
        "get",
        "go",
        "into",
        "this",
        "that",
        "it",
        "is",
        "are",
        "be",
        "there",
        "here",
        "what",
        "which",
        "how",
        "so",
    ]
)


def _question_words(line: str) -> set[str]:
    asked = " ".join(q for q in split_sentences(line) if q.strip().endswith("?"))
    return {w for w in re.findall(r"[a-z']+", asked.lower()) if w not in _Q_STOP and len(w) > 2}


def same_question(line: str, earlier: str) -> bool:
    """B3-fix2 item 5: does `line` ask the question `earlier` already asked, in other words? (At least three content
    words of its question shared, and half of the smaller question's.)"""
    a, b = _question_words(line), _question_words(earlier)
    if not a or not b:
        return False
    shared = len(a & b)
    return shared >= 3 and shared * 2 >= min(len(a), len(b))


def keeps_figures(reply: str, known: str) -> bool:
    """§12.6 / PRD §3: a model's line may only say a figure it was given, word for word."""
    have = set(numbers(known))
    return all(n in have for n in numbers(reply))


def speakable_reply(line: str) -> str:
    return " ".join(line.split())


class _UnderstandingModel(LLMProvider):
    """§12.7: the understanding step's model, chosen per call: the fast cloud model through the router when privacy
    allows (privacy filter and local fallback included), else the local fast model, else the local model."""

    name = "understanding"
    supports_tools = False

    def __init__(self, manager: ConversationManager) -> None:
        self.manager = manager

    async def reachable(self) -> bool:
        """B4b (7.6): False only when no cloud model may be used and nothing answers where the local one should be."""
        if self.manager._cloud_for_understanding():
            return True
        local = self.manager.fast or self.manager.orchestrator.router.local
        health = getattr(local, "health", None)
        if isinstance(health, LocalModelHealth):
            return not health.gone()
        alive = getattr(local, "alive", None)
        return bool(await alive()) if alive is not None else True

    async def _complete(self, messages, tools, json_schema):  # type: ignore[no-untyped-def]
        """M7h-lite items 5, 6, 9 (F138): the cloud rows in order; if none answers in time, the local model gets the
        very same messages (the Advisor's brain, the agents' brains, the thread, the meeting state) and goes first
        on it, ahead of the agents. The rules (keywords) are used only when no model at all answers."""
        router = self.manager.orchestrator.router
        count_advisor_call()  # B1: at most one Advisor call per owner turn (design part 2)
        token = OWNER_TURN.set(True)
        try:
            cold = False
            if self.manager._cloud_for_understanding():
                # B2 A5: in Cloud mode a cold local model (Ollama unloaded it) is no fallback for her short reply: the
                # cloud gets the whole time instead of 4 s, and the rules take the turn if it gives nothing
                cold = await router.local_cold()
                wait = self.manager.fast_timeout_s + (self.manager.local_understanding_s if cold else 0.0)
                try:
                    return await asyncio.wait_for(
                        router.complete(
                            "cloud", messages, json_schema=json_schema, agent_type="advisor", include_local=False
                        ),
                        wait,
                    )
                except (LLMError, TimeoutError) as exc:
                    if cold:
                        logger.info("Understanding: no cloud model answered ({}); the local model is not loaded", exc)
                        raise LLMUnavailable("no cloud answer, and the local model is not loaded") from exc
                    logger.info("Understanding: no cloud model answered ({}); the local model takes the turn", exc)
                    if isinstance(exc, LLMError) and fallback_reason(exc) == "rate_limit":
                        # F166: her own calls moved to local: the badge and the one line now agree with the header
                        self.manager._usage_limit(
                            getattr(router.cloud, "name", "cloud"), to=router.local, agent="advisor"
                        )
            local = self.manager.fast or router.local
            self.manager._local_warming(local)
            return await asyncio.wait_for(
                router.local_call(local, messages, json_schema), self.manager.local_understanding_s
            )
        finally:
            OWNER_TURN.reset(token)


class ConversationError(ValueError):
    """The founder acted on something that is gone or not on offer (the API answers 409)."""


_RECAP = re.compile(r"^(?:I covered that earlier|I agree with (?:the )?[A-Z][\w&' ]{2,40}|As I said(?: earlier)?):\s+")


# B1f (Windows CI): a hand-over or arrival line ("Financial Analyst here. Which numbers shall we look at?", "People &
# Ops is still here. Go ahead.", "Yes, I'm here. Go ahead."): no point of the agent's, never quoted as one
_GREETING = re.compile(
    r"^(?:Yes, I'm here|(?:The )?[A-Z][\w&']*(?: (?:&|[A-Z][\w&']*))* (?:is (?:still )?)?here)\."
    r"(?:\s+(?:[^.?!]{0,60}\?|Go ahead\.))?$"
)


def _point(line: str) -> bool:
    """B1f: does an agent's line say something another agent can respond to (not a greeting)?"""
    return not _GREETING.match(line.strip())


def _substance(line: str) -> str:
    """B1f: an agent's line without the floor's recap wording ("I covered that earlier: …", "I agree with the
    Prioritiser: …"): what was actually said, for another agent to respond to."""
    return _RECAP.sub("", line.strip()).strip() or line.strip()


# B4-fix4 F18: her questions that take his answer before "this is another subject" is read
_HIS_ANSWER_FIRST = ("close_next", "stop", "cost", "delete")
# B4-fix5 F43: a decision of its own said inside a meeting ("Can we do a pop-up store …?"), never a question about the
# meeting itself ("Can we start next month?", "Should we go over the numbers again?")
_STARTS_A_THING = re.compile(
    r"^should\s+we\s+(?:do|open|launch|start|build|buy|acquire|raise|expand|enter|hire|move|relocate|sell|run|set\s+up|"
    r"create|rebrand|outsource|partner|sponsor|invest|cut|drop|close|sign|introduce|develop|merge|attend|join|rent|"
    r"lease|have)\s+(?P<what>.+)$",
    re.I,
)
_NO_THING = {
    "next", "this", "week", "month", "quarter", "year", "today", "tomorrow", "now", "soon", "later", "again", "meeting",
    "discussion", "option", "options", "finding", "findings", "number", "numbers", "memo", "team", "one", "them",
    "part", "time", "same", "first", "second", "right",
}  # fmt: skip
# the meeting itself ("I would like to close the meeting right now", "Can we have a break?"): never another subject
_THE_MEETING = {
    "meeting", "discussion", "boardroom", "agenda", "break", "pause", "memo", "option", "options", "finding",
    "findings", "numbers", "figures", "minutes", "topic", "question", "questions",
}  # fmt: skip
# how the thing at the table is done ("Can we start with a trial?"): about this decision, whatever it is
_HOW_TO_DO_IT = {
    "trial", "pilot", "test", "contract", "probation", "interview", "interviews", "candidate", "candidates", "agency",
    "freelancer", "contractor", "consultant", "salary", "salaries", "pay", "rate", "budget", "cost", "costs", "notice",
    "review", "agreement", "deadline", "date", "call", "check", "hours", "days", "months", "phase", "phases", "small",
}  # fmt: skip


class ConversationManager:
    # F117/F118: said by the Advisor when a turn fails, so the room is never silent.
    RECOVERY = "Sorry, I lost my thread for a moment. Could you say that again?"

    def __init__(
        self,
        orchestrator: AgentOrchestrator,
        *,
        classifier: TurnClassifier | None = None,
        fast: LLMProvider | None = None,
        fast_timeout_s: float = 4.0,
        global_context: Callable[[], GlobalContext] = GlobalContext,
        quiet: bool = False,
        agree_team: bool = False,
        offer_deeper: bool = True,
        spec11: bool = False,
        converse: bool = False,
        intent: bool = False,
        natural_speech: bool = False,
        speech_timeout_s: float | None = None,
        brain: AdvisorBrain | None = None,
        local_understanding_s: float = 20.0,
        hold_s: float = 6.0,
        turn_limit_local_s: float = 25.0,
        turn_limit_cloud_s: float = 10.0,
    ) -> None:
        self.orchestrator = orchestrator
        # B1c item 1: the turn step's watchdog (a holding line after `hold_s`; the fallback line at the hard limit)
        self.hold_s = hold_s
        # B1e item 4: the holding line is rare: the owner turn (situation.turn) that already had one, per session
        self._hold_turns: dict[str, int] = {}
        self._hold_next: dict[str, int] = {}  # B4-fix3 F27: which holding line comes next, per session
        self._long_next: dict[str, int] = {}  # B4-fix6 D1: the same for the longer lines of a new question
        self._asks_now: dict[str, bool] = {}  # is what he just said a question?
        self.turn_limit_local_s = turn_limit_local_s
        self.turn_limit_cloud_s = turn_limit_cloud_s
        # F138: how long the local model may take over an owner turn when no cloud model answered (it goes first on
        # the local model, ahead of the agents); the rules read the turn only when no model answers at all.
        self.local_understanding_s = local_understanding_s
        # MEETING_SPEC §12.1-12.3: every owner turn goes through ONE understanding step (a model call returning JSON);
        # the floor validates and carries it out. Off: the keyword rules of §1-11 read every turn (older suites).
        self.router: IntentRouter | None = (
            IntentRouter(self._understanding_provider, fast_timeout_s + local_understanding_s, find=named_in)
            if intent
            else None
        )
        # §12.12: the Advisor's lines are said in the moment from a style guide, not read from templates.
        self.speech: Speech | None = (
            Speech(
                self._understanding_provider,
                timeout_s=speech_timeout_s or fast_timeout_s,
                names=[s.title for s in REGISTRY.values()],
            )
            if natural_speech
            else None
        )
        if self.speech is not None:
            self.speech.name_of = lambda: self.owner_name()  # F137: the name is read as lines are said
            self.speech.busy = self._team_on_local
        # §12.10: knowledge (the vault), memory (earlier meetings) and the agents' brains behind every turn.
        self.brain = brain
        # MEETING_SPEC §11 (founder re-test 5 Dec): the proposal names the members only, talk-to from Home goes to the
        # boardroom, a tap in a meeting is announced by the Advisor, the close runs in its new order and a kept-open
        # meeting can be continued. Off: the §1-7 behaviour the older suites test.
        self.spec11 = spec11
        # §11.31 (F106): on Home the Advisor explores and confirms the real decision before "Want a deeper look?".
        # Off: a decision is restated and offered at once (the §1-§11.30 journey the older goldens test).
        self.converse = converse
        self.profiles: ProfileStore | None = None  # B4-fix1 F16: where "No music" is remembered
        self.team_seconds: deque[float] = deque(maxlen=12)  # F16: how long the last agents' work took
        self.owner_name: Callable[[], str] = lambda: ""  # the member's first name (the voice sets it from the profile)
        # §11.13: the last meeting kept open in this workspace: (run, objective, depth), to continue it
        self.kept_meeting: tuple[str, str, str] | None = None
        # §11.12: the meeting's cost check-in; every cloud call passes its gate first
        self.cost = CostCheck()
        # B1e item 2: (session, agent, question) asked while the check-in waits
        self.cost_held: tuple[str, str, str] | None = None
        orchestrator.router.cloud_gate = self._cost_gate
        self.agree_team = agree_team  # M7g-2a: a decision's team is agreed with the founder before it starts
        # MEETING_SPEC §1.2-1.3: "Want a deeper look?" comes first; only on a yes is the team proposed. (Suites that
        # test the proposal step itself turn it off; the golden conversations run the whole journey.)
        self.offer_deeper = offer_deeper
        self.bus: EventBus = orchestrator.bus
        self.classifier = classifier or TurnClassifier(orchestrator.decisions, fast_timeout_s)
        self.fast = fast
        self._basic_until = 0.0  # B4b (7.6): basic mode: no chat model answers (believed until then)
        self._model_seen = -1e9  # when the model's server was last seen
        self.basic_badge = False  # "Basic mode · no chat model"
        self.fast_timeout_s = fast_timeout_s
        self.global_context = global_context
        self.default_quiet = quiet
        self.sessions: dict[str, Session] = {}
        # B1 (design part 2): ONE turn step takes every owner turn and app event, and writes the situation record
        self.turn_step = TurnStep(self)
        self.dev_points: dict[str, str] = {}  # B2 Part B: agent -> what it raises a hand to say (fake models only)
        self._hand_points: dict[str, set[str]] = {}  # B2b item 1: points raised, per session
        # §11.24: data/<workspace>/meetings, where each meeting's record and transcript are written (None: memory only)
        self.meetings_dir: Path | None = None
        self.dropped: set[str] = set()  # §11.46: decision runs the owner dropped (never offered again)
        self.records: dict[str, MeetingRecord] = {}  # meeting run -> its record once closed or parked (to continue it)
        # B3 Part A (design part 4): one thread per topic over days, data/<workspace>/threads (memory only in tests)
        self.threads = ThreadStore()
        # §11.39 (F114): a usage or rate limit in a meeting moves the team to the local model, announced once; after
        # `limit_clear_s` she may offer once to switch back. (provider label, when it started)
        self.local_since: tuple[str, float] | None = None
        self.limit_clear_s = LIMIT_CLEAR_S
        self.dev_fault = False  # the simulator's "the next owner turn fails inside" (fake models only)
        self._prices: dict[str, str] = {}  # B4-fix5 F41: meeting run -> his words that price its part-time hire
        self._own_said: dict[tuple[str, str], set[str]] = {}  # F128: findings an agent has given as its own answer
        self.limit_announced: set[str] = set()  # meetings told of the switch (once each)
        self.owner_local = False  # B1b item 2: the owner asked for the local model outside a meeting: it holds
        self.switch_shown: dict[str, tuple[str, float]] = {}  # F146: the last badge per session, and when
        self.limit_offered: set[str] = set()  # meetings offered the switch back (once each)
        self.clock: Callable[[], float] = time.monotonic
        orchestrator.router.on_limit = self._usage_limit
        # B1f item 3: the cloud model busy at its per-minute limit (said once per meeting), and the badge for any switch
        orchestrator.router.on_busy = self._cloud_busy
        orchestrator.router.on_switch = self._model_switched
        self.busy_announced: set[str] = set()
        self.warming_said = False  # B4a: "My full model is still warming up", once per warm-up
        # B1f: per session, (the agent asked to answer another's points, that other agent): "X, respond." answers it
        self.points_asked: dict[str, tuple[str, str]] = {}
        # F151: a "not checked yet" row is tried once, quietly, before Local only while a meeting is on
        orchestrator.router.in_meeting = lambda: any(s.floor.in_meeting for s in self.sessions.values())

    # --- sessions --------------------------------------------------------------------------------------------------
    def session(self, session_id: str | None = None) -> Session:
        sid = session_id or f"ses_{uuid.uuid4().hex[:10]}"
        if sid not in self.sessions:
            idle = [s for s in self.sessions.values() if not self._active(s)]
            for old in idle[: max(0, len(self.sessions) - MAX_SESSIONS + 1)]:
                del self.sessions[old.id]
            self.sessions[sid] = Session(sid, self.default_quiet)
        return self.sessions[sid]

    def _running(self, session: Session) -> RunContext | None:
        run = self.orchestrator.runs.get(session.run_id) if session.run_id else None
        if run is not None and run.approval.is_set() and run.approved is False:
            return None  # F55: held back, paused or replaced: nothing of it runs, it is only winding down
        return run if run is not None and run.task is not None and not run.task.done() else None

    def _active(self, session: Session) -> bool:
        return self._running(session) is not None

    def state(self, session_id: str) -> dict[str, Any] | None:
        session = self.sessions.get(session_id)
        if session is None:
            return None
        run = self.orchestrator.runs.get(session.run_id) if session.run_id else None
        return {
            "session_id": session.id,
            "quiet": session.quiet,
            "run_id": session.run_id,
            "running": self._active(session),
            "snapshot": run.context.model_dump(mode="json") if run is not None and run.context is not None else None,
            "queue": [q.model_dump() for q in session.queue],
            "amendments": [a.model_dump() for a in session.amendments.values()],
            "narration": session.narration[-20:],
            "recent_turns": [t.model_dump() for t in session.local.recent()],
        }

    def _emit(self, session: Session, type_: EventType, **data: Any) -> None:
        # §11.15: every lane event carries who is seated, from the floor's roster (never from the run speaking).
        # B1: the record's seats; with the voice on, the seats it has shown (a new seat shows with its announcement)
        shown = session.shown_seats if session.voiced else None
        data.setdefault("seats", shown if shown is not None else self.turn_step.seats(session))
        self.bus.emit(type_, session.run_id or session.id, session_id=session.id, **data)

    def _seated(self, session: Session, outcome: TurnOutcome) -> TurnOutcome:
        """§11.15, B1: the outcome says who is seated, from the situation record."""
        return outcome.model_copy(update={"seats": self.turn_step.seats(session)})

    def _say(self, session: Session, text: str, type_: EventType = "narration", **extra: Any) -> None:
        """Narration, unless the founder asked for quiet. `extra` says what kind of line it is (the voice speaks a
        team line and one line a stage, not every step)."""
        if session.quiet:
            return
        if extra.get("kind") in HOME_ONLY_KINDS and session.floor.in_meeting:
            return  # B3-fix3 item 3: "Let me check the numbers." / "Is there a decision behind this…?" are Home's
        if not extra.get("chatter") and not (self.spec11 and self._status_line(type_, text, extra)):
            text = gate.line(text)  # fix round 8: a line said or shown in the conversation passes the output gate
            if not text:
                return
        else:
            # Gate coverage (fix round 9): the team's status lines are the app's (they may name a provider), but no
            # citation mark, restated caveat or "Got it" reaches the Agents window either.
            text = gate.clean(text, model_talk=False)
            if not text:
                return
        if self.spec11 and self._status_line(type_, text, extra):
            # §11.38 (F113): status chatter belongs in the Agents window only: never spoken, never in the conversation.
            extra = {**extra, "chatter": True}
        elif extra.get("kind") == "limit":
            pass  # F150: a model notice is said, but it is not a turn of the thread: the next model never answers it
        else:
            session.local.add("lane", text)
        session.narration.append(text)
        self._emit(session, type_, text=text, **extra)

    @staticmethod
    def _status_line(type_: str, text: str, extra: dict[str, Any]) -> bool:
        """§11.38: "Team: …", "… is waiting for a cloud model.", "Groq hit its per-minute limit…", "The Verifier sent …
        back…", "… are done; three to go.", "The answer is ready…": the team's progress, not conversation."""
        kind = extra.get("kind")
        if type_ == "narration" and kind in ("team", "approval", "step", "wave"):
            return True
        return type_ == "recap" and text.startswith("The answer is ready")

    # --- runs ------------------------------------------------------------------------------------------------------
    def _same_decision(self, run_id: str) -> Plan | None:
        """A change to a decision re-runs that decision: the same type and team, with fresh agents. The frame is
        rebuilt from the edited request in code, so "make it a two person team" sets local hires to 2."""
        run = self.orchestrator.runs.get(run_id)
        old = run.plan if run is not None else None
        if old is None or not self._is_decision(run_id):
            return None
        team = [i.model_copy(update={"id": f"agt_{uuid.uuid4().hex[:8]}"}) for i in old.team]
        frame = None if old.intent == "decision" else old.frame
        return old.model_copy(update={"team": team, "frame": frame})

    def _start_run(
        self,
        session: Session,
        message: str,
        amendment_of: str | None = None,
        plan_override: Plan | None = None,
        reuse: dict[str, Any] | None = None,
        *,
        agree: bool = False,
        solo: str | None = None,
        include: list[str] | None = None,
        lookup: bool = False,
        meeting: str = "",
        by_code: str = "",
    ) -> RunContext:
        session.asked = None  # a new run: whatever was being asked about the old one is over
        session.more = None
        if session.begun is not None:
            # B1f item 1: a new question of the owner's put to someone (an agent, the team, the Advisor)
            session.floor.owner_moved(solo or HOST_AGENT)
        snapshot = RunSnapshot(
            session_id=session.id,
            message=message,
            workspace=self.global_context(),
            recent_turns=session.local.recent(),
            amendment_of=amendment_of,
            meeting=meeting,
            by_code=by_code,
            # B4-fix5 F41: an agent asked alone in a meeting works on that meeting's question and options only
            charter=self._table_question(session) if solo else "",
            table=self._table_frame(session) if solo else None,
        )
        if agree or solo or lookup:
            run = self.orchestrator.start(
                message,
                context=snapshot,
                plan_override=plan_override,
                reuse=reuse,
                agree=agree,
                solo=solo,
                include=include,
                lookup=lookup,
            )
        else:
            run = self.orchestrator.start(message, context=snapshot, plan_override=plan_override, reuse=reuse)
        # B4b (7.7): what the agents' memory of this run is kept under: its thread and that thread's clean decision
        run.decision = clean(message, session.explored)
        topic = self.thread_of(session) if (solo or not run.decision) else None
        if topic is not None:
            run.thread_id, run.decision = topic.id, topic.question or run.decision
        session.run_id = run.run_id
        task = asyncio.create_task(self._narrate(session, run.run_id))
        session.narrators.add(task)
        task.add_done_callback(session.narrators.discard)
        return run

    async def _narrate(self, session: Session, run_id: str) -> None:
        """Follows one run's real events until it finishes."""
        asked = False
        said_waiting: set[str] = set()
        run = self.orchestrator.runs.get(run_id)
        # Founder RZ re-test S6: a re-run of one agent was announced like a new team ("Team: …", the inputs question,
        # "Financial Analyst is done; writing your answer now."). Its reply already said who redoes what.
        redo = run is not None and bool(run.reuse)
        try:
            async for event in self.bus.subscribe(run_id):
                if event.type == "run.finished":
                    self._finished(session, run_id, event)
                    return
                team_run = run is not None and bool(getattr(run, "agree", False)) and not run.solo
                if event.type == "team.approved" and team_run:
                    session.team_ran = session.team_ran or getattr(run, "approved", True) is not False
                if event.type == "team.approved" and not asked:
                    asked = True
                    # A metric lookup rests on no assumption to question (founder review 9): only a decision is asked.
                    if self._is_decision(run_id) and not redo and not self.spec11:
                        # §11.38: not under the floor: the long "While the team works, … tell me what … would cost"
                        # request is never said (the owner asks for exact figures when they want them).
                        self._say(session, await self._assumption_question(session, run_id), kind="question")
                if event.type == "agent.slow":
                    self._slow_offer(session, run_id, event)
                    continue
                if run_id in session.exploring:
                    # F52 (brief 2a item 2): an exploring question never announces a team. The lookup behind it
                    # stays silent but for one "Let me check the numbers."; then the short answer and one question.
                    if event.type == "team.proposed":
                        self._say(session, meet.CHECKING, kind="check")
                    continue
                if run_id in session.superseded and event.type in ("team.proposed", "team.rejected", "agent.status"):
                    continue  # F55: a proposal paused or replaced before it was said ends without a word
                if self.spec11 and run is not None and run.solo and event.type in ("team.proposed", "agent.done"):
                    # §11.20: a one-to-one answer is a turn of the conversation, never a run with a team of its own:
                    # no "Team: Devil's Advocate.", no "Devil's Advocate is done; writing your answer now."
                    continue
                if event.type == "team.proposed" and event.data.get("agree"):
                    self._propose_team(session, run_id, event)
                    continue
                if event.type == "team.approved" and run_id in session.agreeing:
                    # A clear yes (or the panel): the meeting's one approval (§9), and the boardroom opens: ROUND.
                    session.floor.agreed()
                    agreed_run = self.orchestrator.runs[run_id]
                    roster = [i.type for i in agreed_run.plan.team] if agreed_run.plan is not None else None
                    session.floor.open_round(run_id, objective=agreed_run.message, depth=session.depth, roster=roster)
                    self._open_record(session, agreed_run)
                    session.agreeing.pop(run_id, None)
                    if session.asked is not None and session.asked.kind == "team" and session.asked.ref == run_id:
                        session.asked = None  # agreed on its panel: the spoken question is over
                    self._agreed_team_line(session, run_id)
                session.last_wave = []
                text = self._grouped_line(session, run_id, event) or self._line_for(run_id, event)
                if redo and (event.type == "team.proposed" or session.last_wave):
                    continue
                waiting = event.type == "agent.status" and event.data.get("status") == "waiting_cloud"
                if waiting and text.strip():
                    # Founder F17: one line per agent, said once and updated in place (each model call of the agent
                    # used to add "… is waiting for a cloud model." again).
                    key = f"{run_id}:{event.agent_id}:waiting"
                    if key in said_waiting:
                        continue
                    said_waiting.add(key)
                    self._say(session, text, line_key=key, **self._line_kind(session, run_id, event))
                    continue
                if text.strip():
                    self._say(session, text, **self._line_kind(session, run_id, event))
        except Exception:  # the lane must never disturb the run it is describing
            logger.exception("Narration of {} stopped", run_id)

    def _slow_offer(self, session: Session, run_id: str, event: AgentEvent) -> None:
        """Founder F8: a cloud agent well past its usual time is said and shown, with the choice. Nothing switches
        until the member says so ("Continue on Qwen on our server" / "Keep waiting" on the card)."""
        name = self._agent_name(run_id, event.agent_id)
        reason = str(event.data.get("reason") or "the cloud model is slow")
        text = gate.app_line(
            f"{name} is taking longer than usual: {reason}. "
            "I can continue it on Qwen on our server, or we keep waiting. Your choice."
        )
        self._say(session, text, "slow.offered", kind="slow", run=run_id, agent=event.agent_id, reason=reason)

    def _spend(self, session: Session, run_id: str) -> None:
        """Founder F12: at the end of each decision, what it cost, in the member's currency (counted in code)."""
        run = self.orchestrator.runs.get(run_id)
        result = run.result if run is not None else None
        if result is None or not result.agents or not (result.spend.cloud_used or self._is_decision(run_id)):
            return
        in_meeting = session.floor.in_meeting or run_id == session.floor.meeting
        if self.spec11 and run is not None and (getattr(run, "solo", None) or in_meeting):
            # §11.37, §11.38 (F112, F113): a turn in the meeting is not a run with its own cost line; the meeting's cost
            # line on screen is enough (never "This decision cost about ₹…" after each answer).
            return
        currency, rate = self.orchestrator.currency_rate()
        if session.quiet:
            return
        # Its own event, not narration: the answer's "ready" line stays the last thing the lane said.
        self._emit(
            session,
            "spend",
            text=result.spend.sentence(currency, rate),
            kind="spend",
            usd=result.spend.usd,
            currency=currency,
            calls=result.spend.cloud_calls,
            spoken=result.spend.cloud_used and not self.spec11,  # all on Qwen: shown, not said
            chatter=self.spec11,  # §11.38: never "This decision cost about ₹…" in the conversation after an answer
        )

    def _grouped_line(self, session: Session, run_id: str, event: AgentEvent) -> str:
        """Agents that work together are reported together, when the last of them ends. No figures."""
        ended = event.type == "agent.done" or (event.type == "agent.status" and event.data.get("status") == "cancelled")
        run = self.orchestrator.runs.get(run_id)
        team = run.plan.team if run is not None and run.plan is not None else []
        inst = next((i for i in team if i.id == event.agent_id), None)
        if not ended or inst is None:
            return ""
        # Founder note 60: a held-back team's agents are "cancelled" without ever starting. That is not "done".
        if not any(e.type == "agent.spawned" and e.agent_id == inst.id for e in self.bus.history(run_id)):
            return " "
        verified = bool(event.data.get("verified")) and event.data.get("status", "done") == "done"
        ended_so_far = session.finished.setdefault(run_id, [])
        ended_so_far.append((inst.id, verified))
        ids = {agent_id for agent_id, _ in ended_so_far}
        stage = REGISTRY[inst.type].stage
        wave = [i for i in team if REGISTRY[i.type].stage == stage]
        if any(i.id not in ids for i in wave):
            return " "  # held until the rest of its wave ends
        names = [i.name for i in wave]
        joined = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
        left = sum(i.id not in ids for i in team)
        next_step = "writing your answer now" if not left else f"{_in_words(left)} to go"
        verb = "is" if len(names) == 1 else "are"
        doubts = [i.name for i in wave if not dict(ended_so_far).get(i.id)]
        outcome = {e.agent_id: e.data.get("status", "done") for e in self.bus.history(run_id) if e.type == "agent.done"}
        session.last_wave = [
            {
                "type": i.type,
                "name": i.name,
                "status": outcome.get(i.id, "cancelled"),
                "verified": bool(dict(ended_so_far).get(i.id)),
            }
            for i in wave
        ]
        caveat = f" Something from {' and '.join(doubts)} is unverified." if doubts else ""
        return f"{joined} {verb} done; {next_step}.{caveat}"

    def _line_kind(self, session: Session, run_id: str, event: AgentEvent) -> dict[str, Any]:
        """What a narration line is about, for a listener that says less than the screen shows."""
        run = self.orchestrator.runs.get(run_id)
        size = len(run.plan.team) if run is not None and run.plan is not None else 0
        if session.last_wave:
            return {"kind": "wave", "wave": session.last_wave, "team_size": size}
        if event.type == "team.proposed" and run is not None and run.reuse:
            return {"kind": "step"}  # one agent is redoing its part: the team was introduced the first time
        if event.type == "team.proposed":
            # §11.45 (F127): the question in plain words ("opening an office in Dubai"), never an option name
            topic = boardroom.topic_words(run.message) if run is not None else ""
            team = [{"type": i.get("type"), "name": i.get("name")} for i in event.data.get("team", [])]
            return {"kind": "approval" if event.data.get("needs_approval") else "team", "team": team, "topic": topic}
        if event.type == "team.rejected":
            return {"kind": "held"}
        return {"kind": "step"}

    def _agent_name(self, run_id: str, agent_id: str | None) -> str:
        run = self.orchestrator.runs.get(run_id)
        team = run.plan.team if run is not None and run.plan is not None else []
        return next((i.name for i in team if i.id == agent_id), "An agent")

    def _line_for(self, run_id: str, event: AgentEvent) -> str:
        """One template per real event, none with a figure in it."""
        data = event.data
        if event.type == "team.proposed":
            names = ", ".join(i["name"] for i in data.get("team", []))
            if not names:
                return ""
            return (
                f"Waiting for your approval of this team: {names}." if data.get("needs_approval") else f"Team: {names}."
            )
        if event.type == "team.rejected":
            # §11.26 (F99): with the floor in charge a team that was not agreed ends without a word.
            return "" if self.spec11 else "I held the team back: no agent ran."
        name = self._agent_name(run_id, event.agent_id)
        if event.type == "agent.status" and data.get("status") == "waiting_cloud":
            return gate.app_line(f"{name} is waiting for a cloud model.")
        if event.type == "agent.step" and "sent back by the Verifier" in str(data.get("step", "")):
            return f"The Verifier sent {name} back to check a figure."
        if event.type == "agent.rerun":
            return f"{name} restarted with your edited brief."
        if event.type == "agent.fallback":  # founder F19: a switch to Qwen is said, never silent
            return gate.app_line(str(data.get("text") or f"{name} finished on Qwen on our server."))
        return ""

    def _finished(self, session: Session, run_id: str, event: AgentEvent) -> None:
        self.turn_step.event(session, "agent_done", run=run_id)  # B1: an app event goes through the turn step
        status = event.data.get("status")
        if run_id in session.superseded:
            session.superseded.discard(run_id)
            session.exploring.pop(run_id, None)
            return  # F53: an exploring lookup a decision took over from ends without "That run was cancelled."
        if self.spec11 and str(status) == "rejected":
            # §11.26 (F99): a team that was not agreed ends without a word: no "The team was not approved", no "I held
            # the team back because it was not approved." (its answer is not said either: see VoiceSession).
            session.agreeing.pop(run_id, None)
            session.staying.pop(run_id, None)
            return
        recap = {
            "cancelled": "That run was cancelled.",
            "failed": "That run failed.",
            "rejected": "The team was not approved, so nothing ran.",
        }.get(
            str(status),
            _ready_line(event.data),
        )
        self._remember_answer(session, run_id)
        self._record_finished(session, run_id, status)
        # §11.23: no "Want me to go on?" / "Want me to go through the risks?" after every answer.
        offer = self._more_offer(session, run_id) if status in (None, "done") and recap and not self.spec11 else ""
        if recap:
            self._say(session, f"{recap} {offer}".strip(), "recap", status=str(status or "done"), offer=offer)
        if status in (None, "done"):
            self._spend(session, run_id)
            self._maybe_switch_back(session)
        session.agreeing.pop(run_id, None)
        session.staying.pop(run_id, None)
        place = session.exploring.pop(run_id, None)
        focus = session.focus_after.pop(run_id, None)
        paused = session.return_after.pop(run_id, None)
        pending = session.floor.pending
        returning = not (self.spec11 and session.team_ran)  # §11.23: never once a team has met in this session
        if paused and returning and pending is not None and pending.paused and pending.question == paused:
            # §5: the plain question has been answered; she returns to the proposal once.
            self._say(session, RETURN_TO_PROPOSAL, kind="resume")  # spoken after the answer, never before it
            session.asked = Asked(kind="resume", text=paused)
            place = None
        finished_run = self.orchestrator.runs.get(run_id)
        one_to_one = finished_run is not None and bool(finished_run.solo) and run_id != session.floor.meeting
        # §2: only after a one-to-one answer during the meeting, never when the meeting's own research finishes.
        if self.basic_badge:
            focus = place = None  # B4-fix1 F9: no steering and no question back while no model answers
        elif (
            status in (None, "done") and one_to_one and not self.work_state(session) and session.floor.time_offer_due()
        ):
            # §2: near the end of the time box she offers once; the box is a guide, never a limit.
            self._say(session, TIME_OFFER, kind="time")
            session.asked = Asked(kind="time", ref=session.floor.meeting or run_id)
            self.turn_step.event(session, "time_box")  # B1: the time box is an app event of the turn step
            focus = None  # one steer at a time: the time offer already brings the talk back to the decision
        if focus and status in (None, "done"):
            # M7g-2b (brief item 2): after about four one-to-one turns, or an off-topic one, she steers back.
            self._say(session, focus, kind="focus")
            place = None  # the one question back about the other subject is not asked: the meeting comes first
        if place is not None and status in (None, "done"):
            # M7g-2a (brief item 2): an exploring question gets ONE helpful question back, after its short answer.
            self._say(session, meet.explore_question(place), kind="explore_question")
        # Founder re-test S4: a change the founder asked for while the team worked, and never answered, is not lost
        # when the answer arrives without it. Its offer stays open on this finished run: "yes" still restarts, and
        # its card still works. Founder re-test T3: one change, one offer, one card, so the lane adds no second
        # line here (the voice asks again only if its offer was never said aloud).
        unanswered = next(
            (
                a
                for a in session.amendments.values()
                if a.status == "offered" and a.run_id == run_id == session.run_id and status in (None, "done")
            ),
            None,
        )
        if unanswered is not None:
            session.asked = Asked(kind="amendment", ref=unanswered.id)
            session.more = None
        elif session.more is not None and session.more[0] == run_id and session.asked is None:
            session.asked = Asked(kind="more", ref=run_id)
        # Founder re-test 56: every queued question is offered, one at a time, once nothing is running, whichever run
        # ended (the session may have moved on to a restarted run that has already finished).
        if session.run_id == run_id or not self._active(session):
            self._offer_next(session)
        keep = run_id if unanswered is not None else (session.run_id if session.run_id != run_id else None)
        self._close_offers(session, keep=keep)

    def _record_finished(self, session: Session, run_id: str, status: Any) -> None:
        """§11.20: the meeting's own research goes on the record (findings, options, leading option); a one-to-one
        answer typed with voice off is noted as said (with voice on, the voice notes it as it is heard)."""
        record = self.meeting_record(session.id)
        run = self.orchestrator.runs.get(run_id)
        if run is not None and run.result is not None and status in (None, "done"):
            self._thread_memo(session, run)  # B3 A4: a memo decides its thread and is linked from it
        if run is not None and run.result is not None and status in (None, "done") and run.agree:
            own = self.threads.get(run.thread_id)
            if own is not None and self.finished_elsewhere(session, run):
                self._thread_found(own, run.result)  # B4b hardening: kept on its own discussion
                self.threads.save(own)
        if record is None or run is None or run.result is None or status not in (None, "done"):
            return
        if run_id == record.meeting_id:
            record.take_result(run.result)
            thread = self.thread_of(session)
            if thread is not None:
                self._thread_found(thread, run.result)
                self.threads.save(thread)
        elif run.solo and run_id in session.scenario_runs:
            record.scenario(run.solo, session.scenario_runs.pop(run_id), run.result.answer)
        if run.solo and not session.voiced and run.result.answer.strip():
            record.note(run.solo, run.result.answer, floor=session.floor.holder_state(), run=run_id)

    def _more_offer(self, session: Session, run_id: str) -> str:
        """Founder W3: a decision answer ends on ONE offer ("Want me to go through the risks?"), shown and said once.
        None when a change is still open (yes means the restart) or a queued question waits (its offer comes first)."""
        session.more = None
        run = self.orchestrator.runs.get(run_id)
        result = run.result if run is not None else None
        if result is None or result.status != "done" or result.decision_frame is None or session.run_id != run_id:
            return ""
        if any(a.status == "offered" and a.run_id == run_id for a in session.amendments.values()):
            return ""
        if any(q.status in ("queued", "offered") for q in session.queue):
            return ""
        try:
            more = summarise(result).more
        except Exception:  # the offer is a courtesy: never let it break the end of a run
            logger.exception("No offer of more for {}", run_id)
            return ""
        if not more or not more[0].lines:
            return ""
        session.more = (run_id, more[0].offer, list(more[0].lines))
        return more[0].offer

    def more_taken(self, session_id: str) -> None:
        """The voice answered the offer of more itself: the lane's question is over."""
        session = self.sessions.get(session_id)
        if session is not None:
            session.more = None
            if session.asked is not None and session.asked.kind == "more":
                session.asked = None

    def _remember_answer(self, session: Session, run_id: str) -> None:
        """Founder decision D: a follow-up is answered in context, so the session keeps what was answered (its first
        sentences; the figures stay checked text, and the Advisor is told to restate none of them unsourced)."""
        run = self.orchestrator.runs.get(run_id)
        result = run.result if run is not None else None
        if result is None or result.status != "done" or not result.answer.strip():
            return
        first = [p.strip() for p in split_sentences(result.answer) if p.strip()][:2]
        session.local.add("advisor", " ".join(first)[:500])
        # Founder F28: only a real decision question (or a change or memo of one) becomes the open decision; small talk
        # and questions about the team never do, even if a frame came back.
        amended = getattr(getattr(run, "context", None), "amendment_of", None)
        if result.decision_frame is not None and (amended or is_decision_question(run.message if run else "")):
            session.decision_run_id = run_id

    @staticmethod
    def _close_offers(session: Session, keep: str | None = None) -> None:
        """An amendment changes one run. Once that run has ended or been replaced, the offer is over."""
        for amendment in session.amendments.values():
            if amendment.status == "offered" and amendment.run_id != keep:
                amendment.status = "expired"

    def _offer_next(self, session: Session) -> None:
        head = next((q for q in session.queue if q.status in ("queued", "offered")), None)
        if head is None or head.status == "offered":
            return
        head.status = "offered"
        if session.asked is None:
            session.asked = Asked(kind="queue", ref=head.id)
        self._emit(session, "queue.offered", queue_id=head.id, text=head.text)

    async def _fast_line(self, instruction: str, fallback: str, session: Session) -> str:
        """The small model's wording, or the template when it is absent, slow, down, or states a figure."""
        if self.fast is None:
            return fallback
        recent = "\n".join(f"{t.role}: {t.text}" for t in session.local.recent()[-6:])
        messages = [Message.system(FAST_SYSTEM), Message.user(f"{recent}\n\n{instruction}")]
        try:
            completion = await asyncio.wait_for(self.fast.complete(messages), timeout=self.fast_timeout_s)
        except (TimeoutError, LLMError) as exc:
            logger.info("Fast lane using its template: {}", type(exc).__name__)
            return fallback
        text = (completion.text or "").strip()
        return text if text and not extract_figures(text) else fallback

    def _is_decision(self, run_id: str) -> bool:
        run = self.orchestrator.runs.get(run_id)
        plan = run.plan if run is not None else None
        return plan is not None and (plan.intent == "decision" or plan.frame is not None)

    async def _assumption_question(self, session: Session, run_id: str) -> str:
        run = self.orchestrator.runs.get(run_id)
        request = run.message if run is not None else ""
        frame = run.plan.frame if run is not None and run.plan is not None else None
        specific = inputs_question(frame) if frame is not None else ""
        if specific:
            return specific
        return await self._fast_line(
            f"The founder asked: {request}\nAsk one question about an assumption this depends on.",
            ASSUMPTION_QUESTION.format(request=_topic(request)),
            session,
        )

    def _status_text(self, run: RunContext) -> str:
        if run.plan is None:
            return "The team is still being chosen."
        if not run.approval.is_set() and self.orchestrator.needs_approval(run.plan.team):
            return "The team is waiting for your approval."
        finished = {e.agent_id for e in self.bus.history(run.run_id) if e.type == "agent.done"}
        done = [i.name for i in run.plan.team if i.id in finished]
        working = [i.name for i in run.plan.team if i.id in run.agent_tasks]
        waiting = [i.name for i in run.plan.team if i.id not in finished and i.id not in run.agent_tasks]
        if not working and not waiting:
            return f"Finished: {', '.join(done)}. The answer is being written."
        parts = [f"Working: {', '.join(working)}." if working else ""]
        parts.append(f"Finished: {', '.join(done)}." if done else "")
        parts.append(f"Still to start: {', '.join(waiting)}." if waiting else "")
        return " ".join(p for p in parts if p)

    # --- turns -----------------------------------------------------------------------------------------------------
    async def turn(self, session_id: str | None, text: str, *, spoken: bool = False) -> TurnOutcome:
        """`spoken`: the words came from the recogniser, not the keyboard. Only that changes how "stop" is taken
        (founder decision 2026-11-14): a typed "stop" stops the team at once, a spoken one is asked about first,
        because a recogniser can hear "stop" in a noise.

        F117/F118: whatever goes wrong inside a turn, the owner hears the Advisor say one short line; a bug never
        leaves the room silent. The error is logged with its trace."""
        session = self.session(session_id)
        try:
            return await self.turn_step.turn(session, text, spoken)
        except Exception as exc:
            logger.opt(exception=exc).error("Owner turn failed ({}): the Advisor says the recovery line", exc)
            session.local.add("lane", self.RECOVERY)
            # B4b hardening: the meeting is still open and the same seat is selected; the table never goes empty
            return TurnOutcome(session_id=session.id, kind="answerable_now", classified_by="rules",
                               reply=self.RECOVERY, run_id=session.run_id, open_meeting=self.open_meeting(session),
                               selected=self.turn_step.selected(session))  # fmt: skip

    async def owner_turn(self, session: Session, text: str, spoken: bool, rule: Rule | None = None) -> TurnOutcome:
        """Called by the turn step only. `rule`: the rule it named, taken here by that rule's handler with no model
        call (B1b: the step dispatches every rule; the chain below holds none of them). With no rule (or a rule that
        does not fit after all), the one model call understands the turn."""
        if self.dev_fault:
            self.dev_fault = False
            raise RuntimeError("simulated fault (dev_fail_turn)")
        heard = text  # F149: the transcript keeps the turn as heard (before any mend)
        router = self.orchestrator.router
        if router.stay_local and not self.owner_local and not any(s.floor.in_meeting for s in self.sessions.values()):
            self._back_to_cloud()  # §11.39: a switch for a meeting (a limit, the cost check) was for that meeting only
        if self.spec11 and talk_target(text) is None:
            mended = heard_talk(text)
            who = talk_target(mended) if mended != text else None
            if who and self.agent_named(who) not in (None, "advisor"):
                text = mended  # §11.28 (F101): "speed to Prioritiser" is "speak to the Prioritiser"
        session.local.add("founder", text)
        session.kept_quietly = False
        if session.record is not None and session.floor.state is FloorState.CLOSED:
            self._shelve_record(session)  # the meeting is over: what the owner says next is not its talk
        if not session.voiced:  # F149: with the voice on, the voice notes every owner turn as it is heard
            self.note_owner(session.id, heard, via="voice" if spoken else "typed")
        taken = None
        if rule is not None:
            blocked = await self.no_model() and self._needs_the_model(session, rule)
            taken = await self._basic_turn(session, text, spoken) if blocked else await self.rule_turn(
                session, rule, text, spoken)  # fmt: skip
        if taken is not None:
            outcome = taken
        else:
            if rule is not None:
                session.situation.last_rule = ""  # the rule did not fit the record: the one model call takes it
            outcome = await self._model_turn(session, text, spoken)
        if self.basic_badge:
            outcome = self._nothing_asked(session, outcome, heard)
        if session.kept_quietly and outcome.meeting is None:
            outcome = outcome.model_copy(update={"meeting": "kept"})  # §11.19: kept open on the way out
        if taken is None:
            outcome = await self._spoken_naturally(session, outcome, text)  # a rule's line is never reworded (B1b)
        record = self.meeting_record(session.id)
        if record is not None and not session.voiced and outcome.reply:
            # Voice off: the reply is what is "said"; with voice on the voice notes each line as it is heard.
            record.note(outcome.talking_to or session.floor.holder(), outcome.reply, floor=session.floor.holder_state())
        return self._topic(session, self._seated(session, outcome))

    async def _model_turn(self, session: Session, text: str, spoken: bool) -> TurnOutcome:
        """No rule took the turn: the one model call (`_route`, inside `_turn`), and the few keyword handlers of
        what is not a rule (dropping or deciding a decision, a definition)."""
        addressed = boardroom.to_advisor(text) if session.talking_to else None
        if addressed == "":
            return self.talk_to(session.id, "advisor")  # "Back to the Advisor", or her name alone
        if addressed:
            # F56 (c): "Advisor, …" while talking to one agent: back to her, and she takes the rest of the turn.
            session.floor.back()
            outcome = await self._turn(session, addressed, spoken)
            return outcome if outcome.talking_to else outcome.model_copy(update={"talking_to": "advisor"})
        return (
            self._drop_turn(session, text)
            or self._decide_turn(session, text)
            or self._define(session, text)
            or await self._turn(session, text, spoken)
        )

    # --- B4b (7.6): basic mode: no chat model answers at all --------------------------------------------------------
    @property
    def basic(self) -> bool:
        """No chat model answered just now (believed for a short while, then tried again)."""
        return time.monotonic() < self._basic_until

    def _basic_on(self) -> None:
        if not self.basic:
            logger.warning("Basic mode: no chat model answers")
        self._basic_until, self.basic_badge = time.monotonic() + basic_mode.RETRY_S, True

    async def no_model(self) -> bool:
        if self.basic:
            return True
        if self.router is None or not self.spec11:
            return False
        now = time.monotonic()
        if now - self._model_seen < basic_mode.RETRY_S:
            return False
        if await self.router.reachable():
            self._model_seen = now
            return False
        self._basic_on()
        return True

    @staticmethod
    def _needs_the_model(session: Session, rule: Rule) -> bool:
        """Rules whose work is a model's: an agent's own answer, or a yes that starts a team."""
        if rule.name == "answer":
            return session.asked is not None and session.asked.kind in ("team", "deeper", "resume", "intent", "offer")
        return rule.name in ("held", "rerun", "team_edit")

    async def _basic_turn(self, session: Session, text: str, spoken: bool) -> TurnOutcome:
        """A turn that would have gone to the model: what code can answer is answered, the rest is `basic_mode.turn`."""
        asked = session.asked.kind if session.asked is not None else ""
        figure = basic_mode.figure_asked(text) if safety(text) is None else ""
        if figure:
            return self._basic_figure(session, figure)  # B4-fix1 F9: any number from the books, by code
        if session.floor.in_meeting and is_leave(text):
            return self._close(session)  # closed whole: `_nothing_asked` leaves out her closing question
        by_code = safety(text) is not None or is_leave(text) or is_noise(text)
        if by_code or asked not in ("", "team", "deeper", "resume", "intent", "offer", "open"):
            outcome = await self._turn(session, text, spoken, routed=True)
            if outcome.reply.strip() and not session.basic.said:
                session.basic.said = True
                reply = with_notice(outcome.reply, basic_mode.UNAVAILABLE)
                return outcome.model_copy(update={"reply": reply})
            return outcome
        return basic_mode.turn(self, session, text)

    def _basic_figure(self, session: Session, question: str) -> TurnOutcome:
        """The checked routine answers; in a meeting the Financial Analyst says it (its member), never a model."""
        running = self._running(session)
        if running is not None and running.solo:
            self.orchestrator.cancel(running.run_id)
        solo = None
        if session.floor.in_meeting:
            solo = "financial_analyst"
            session.floor.talk_to(solo, handed=True)
        session.asked = None
        run = self._start_run(session, question, solo=solo, lookup=True)
        reply = "" if session.basic.said else basic_mode.UNAVAILABLE
        session.basic.said = True
        if reply:
            session.local.add("lane", reply)
        return TurnOutcome(
            session_id=session.id, reply=reply, run_id=run.run_id, started_run=True, talking_to=solo or "advisor"
        )

    def _nothing_asked(self, session: Session, outcome: TurnOutcome, text: str) -> TurnOutcome:
        """B4-fix1 F9 (a): no question at all in basic mode, whichever path wrote the line (his safety comes first)."""
        if safety(text) is not None:
            return outcome
        parts = {name: basic_mode.statements(getattr(outcome, name) or "") for name in ("reply", "spoken", "opening")}
        if parts["reply"] != outcome.reply.strip():
            if session.asked is not None and session.asked.kind == "close_next":
                return self._basic_close(session, outcome, session.asked)
            if session.asked is not None:
                session.asked = None  # it was not asked, so nothing he says next is its answer
            parts["reply"] = parts["reply"] or basic_mode.WHAT_WORKS
        return outcome.model_copy(update=parts)

    def _basic_close(self, session: Session, outcome: TurnOutcome, asked: Asked) -> TurnOutcome:
        """Closed in one line and kept open for later: no sum-up, and no "memo, or keep this open?"."""
        kept = self._close_next(session, asked, "keep it open") or outcome
        session.asked = None
        decided = re.match(r"Decided: [^.!?]+[.!?]", outcome.reply)
        reply = f"{decided.group(0)} {basic_mode.CLOSED_DECIDED}" if decided else basic_mode.CLOSED
        return kept.model_copy(update={"reply": reply, "spoken": "", "opening": ""})

    def decision_notes(self) -> list[Any]:
        """The decision notes of the vault (code reads them; basic mode answers from them)."""
        with contextlib.suppress(Exception):  # no vault, or not indexed yet: the threads are still there
            index = self.orchestrator.ctx_factory("").vault.index
            return list(index.past_decisions("decisions", limit=50))
        return []

    def _basic_over(self, session: Session) -> None:
        """The understanding step answered again: this turn's reply says so, and the saved thread is offered."""
        self._basic_until, self.basic_badge = 0.0, False
        self._model_seen = time.monotonic()
        if session.basic.said:
            session.back_now = True

    async def watch_model(self, every_s: float = 3.0) -> None:
        """B4-fix1 F10: in basic mode the model is looked for without a spoken line, so the header changes as soon as
        it answers. No request while a model is there."""
        while True:
            await asyncio.sleep(every_s)
            if not self.basic_badge or self.router is None:
                continue
            health = getattr(self.fast or self.orchestrator.router.local, "health", None)
            if isinstance(health, LocalModelHealth) and health.state not in ANSWERING:
                continue  # loaded is not answering
            try:
                if await self.router.reachable() and self.basic_badge:
                    self.model_back()
            except Exception as exc:  # the watch must never stop (PRD R3)
                logger.warning("Looking for the chat model failed: {}", exc)

    def model_back(self) -> None:
        """The local model answers again, ready or slow (B4a's health, or `watch_model`): said once in each
        conversation that was told it was gone.
        A meeting is never restarted by itself."""
        self._basic_until, self.basic_badge = 0.0, False
        for session in self.sessions.values():
            if not session.basic.said:
                continue
            busy = session.asked is not None or self._running(session) is not None
            line, thread = basic_mode.back_line(self, session)
            if thread is None or busy:
                self._say(session, basic_mode.BACK, kind="model_back")
                continue
            session.asked = Asked(kind="pick_thread", ref=thread.id, text=thread.title)
            session.thread_offered = thread.id
            self._say(session, line, kind="model_back")

    # --- B1b: the handler of each rule the turn step names (design part 2.1; no model) -----------------------------
    async def rule_turn(self, session: Session, rule: Rule, text: str, spoken: bool) -> TurnOutcome | None:
        """The turn step's dispatch. None: the rule does not fit the record after all (an add while a team proposal
        waits is a team edit; "repeat" with nothing to repeat), and the one model call takes the turn."""
        name, agent = rule.name, rule.agent
        if name == "music":
            return self._music_turn(session, agent == "on")
        if name == "stop":
            # nothing running: the keyword handlers take it, still with no model (her speech is the voice's to stop)
            return self._stop_rule(session, text, spoken) or await self._turn(session, text, spoken, routed=True)
        if name == "close":
            return await self._close_rule(session, text, spoken)
        if name == "thanks":
            return self.end_one_to_one(session)
        if name == "status":
            return await self._status_turn(session, text, spoken)
        if name == "local":
            return await self._local_rule_turn(session, text, spoken)
        if name == "cloud":
            return await self._cloud_rule_turn(session, text)
        if name == "app":
            return self._app_rule(session, text)
        if name == "cost":
            return self.cost_rule(session, text)
        if name == "cost_wait":
            return self.cost_wait(session, text)
        if name == "complaint":
            return await self._complaint_rule(session, text, spoken)
        if name == "ack":
            return await self._complaint_rule(session, text, spoken, bare=UNDERSTOOD)
        if name == "later":
            return self._later_rule(session)
        if name == "no_such":
            return self.no_such_member(session, agent)
        if name == "still":
            return self.still_turn(session, agent)
        if name == "new_question":
            return self.new_question_turn(session, text)
        if name == "price":
            return self.price_turn(session, text)
        if name == "member":
            return self.member_turn(session, *agent.split(":", 1))
        if name == "asking":
            return self.asking_turn(session, agent, text)
        if name == "new_topic":
            return self.new_topic_turn(session, text)
        if name == "more_people":
            return self.more_people(session, text)
        if name == "where_is":
            return self.where_turn(session, agent)
        if name == "progress":
            rules = Classified(kind="answerable_now", by="rules")
            return self._reply(session, rules, self.progress_line(session, text), session.run_id)
        if name == "quiet":
            return self.silence_turn(session)
        if name == "switch_ask":
            return self.switch_ask(session, agent)
        if name == "boardroom":
            return await self.boardroom_turn(session, text, spoken)
        if name == "team_edit":
            running = self._running(session)
            if running is not None and self._pending_agreement(running):
                session.asked = None
                return self._team_answered(session, Asked(kind="team", ref=running.run_id), text)
        if name in ("options", "summary"):
            line = self.options_line(session) if name == "options" else self.meeting_summary(session)
            if line:
                return self._reply(session, Classified(kind="answerable_now", by="rules"), line, session.run_id)
        if name == "meera":
            return await self.meera_turn(session, text, spoken)
        if name == "start_there":
            owner = self.start_there_owner(session, text)
            if owner is not None:
                item = owner[1]
                return self.last_time_turn(session, "said", owner[0], item, item=item)
            points = self.start_points(session, text)
            if points:
                return self._reply(session, Classified(kind="answerable_now", by="rules"), points, session.run_id)
        if name == "last_time":
            kind, who, topic = [*agent.split("|"), "", "", ""][:3]
            return self.last_time_turn(session, kind, who, topic)
        if name == "not_followed":  # B3-fix5 C1: an apology is never a decision, and needs no model
            return self._reply(session, Classified(kind="answerable_now", by="rules"), NOT_FOLLOWED, session.run_id)
        if name == "thread":
            kind, _sep, thread_id = agent.partition(":")
            return self.thread_turn(session, kind, thread_id)
        if name == "hear_team":
            return await self.hear_team_turn(session, text, spoken)
        if name == "restart":
            return self.restart_turn(session, text)
        if name == "who_are_you":
            rules = Classified(kind="answerable_now", by="rules")
            line = f"I'm {first_name(agent) or meet.name_of(agent)}, {meet.the(meet.name_of(agent))}."
            return self._reply(session, rules, line, session.run_id).model_copy(update={"point_by": agent})
        if name == "entire_team":
            return await self.entire_team_turn(session, text, spoken)
        if name == "narrow":
            if session.asked is not None and session.asked.kind == "meant":
                return await self._meant_turn(session, agent, spoken)
            return self.narrow_turn(session, agent, text)
        if name == "unclear":
            return self.unclear_turn(session, text)
        if name == "add" and "|" in agent:
            first, second = agent.split("|", 1)
            return self.add_either(session, (first, second))
        if name == "add":
            session.asked = None if session.asked is not None and session.asked.kind == "add_which" else session.asked
            return self.add_anywhere(session, agent)
        if name == "rerun":
            # the meeting's own re-run of one member (its findings again), else that agent answers again
            return self._rerun(session, text) or self._rerun_agent(session, agent)
        if name == "hand":
            return self._hand_turn(session, agent, chair=GO_AHEAD.search(text) is None)
        if name == "talk_to":
            alone = team_voice.without_others(text)
            return (self._respond(session, text) if alone == text else None) or self._talk_to(session, alone, agent)
        if name == "continue":
            return self.continue_meeting(session.id) if agent == "meeting" else self._continue_agent(session, text)
        if name == "next_steps":
            return self._next_steps(session, text)
        if name == "repeat":
            return self._recall(session, text)
        if name == "answer":
            return await self._answer_rule(session, text, spoken)
        if name == "held":
            return await self._held_turn(session, text, spoken)
        if name == "meet_team":
            return None  # the voice introduces the team; typed, the one model call answers
        return None

    # --- B4b: the pending question, and team by voice (design 6.1, 6.3, 6.5) ----------------------------------------
    def narrow_answer(self, session: Session, text: str) -> Rule | None:
        """6.1: her pending question read against its declared answers. A clear answer is a rule; another thread named
        instead is that thread; None: not an answer (the other rules, then `unclear_answer`)."""
        asked = session.asked
        if asked is not None and asked.kind == "meant":  # 6.3: "Do you want to speak to Leo?"
            yes = self._yes_no(asked, text)
            return None if yes is None else Rule("narrow", "accept" if yes else "decline")
        if asked is not None and asked.kind in ("pick_thread", "thread") and not session.floor.in_meeting:
            read = self._pick_or_new(session, asked, text)
            if read is not None:
                return read  # B4-fix2 F18: the same two answers, whichever way she asked
        if asked is None or asked.kind not in narrow.KINDS:
            return None
        if asked.kind == "pick_thread" and not text.rstrip().endswith("?") and len(text.split()) <= 8:
            here = self.threads.get(asked.ref)
            mine = here.words() if here is not None else set()
            said = content_words(text)
            others = [x for x in self.threads.all() if x.status in ("open", "kept", "proposed") and x.id != asked.ref]
            named = [x for x in others if said & (content_words(x.title) - mine) and not said & (mine - x.words())]
            if len(named) == 1 and clean(text) == "" and not narrow.read(asked.kind, text, asked.text).choice:
                return Rule("thread", f"continue:{named[0].id}")
        reading = narrow.read(asked.kind, text, asked.text)
        if reading.confidence < narrow.CHANGES:  # each of these changes the thread or who speaks
            return None
        if reading.choice == "new" and clean(text):
            return None  # a new decision: taken as itself (the question lapses, answered)
        return Rule("narrow", reading.choice)

    def _pick_or_new(self, session: Session, asked: Asked, text: str) -> Rule | None:
        """B4-fix2 F18: "Okay. Pick Dubai office.", "Pick that.", "You picked it back up", "That one": that thread;
        "Dubai office (4)", "number three": the thread with that number; "something which came up to my mind": new.
        None: neither (a plain yes or no, another thread, a turn of its own)."""
        thread = self.threads.get(asked.ref.partition("|")[0])
        if thread is None:
            return None
        base, mine = narrow.numbered(thread.title)
        choice = narrow.pick_or_new(text, thread.title)
        number = narrow.number_named(text, thread.title)
        if choice == "accept" and number not in (None, mine):
            waiting = [x for x in self.threads.all() if x.status in ("open", "kept", "proposed")]
            other = next((x for x in waiting if narrow.numbered(x.title) == (base, number)), None)
            if other is not None:
                return Rule("thread", f"continue:{other.id}")
            # B4-fix3 F18: no thread has that number: he still said "pick … up": the one she named
        if choice == "accept":
            others = [x for x in self.threads.all() if x.status in ("open", "kept", "proposed") and x.id != thread.id]
            said = content_words(text)
            if any(said & (content_words(x.title) - thread.words()) and not said & content_words(base) for x in others):
                return None  # "Pick up the hiring": another thread is named, never this one
        if choice == "new" and asked.kind == "pick_thread" and clean(text):
            self._settle_thread(session, thread, text)
            return None  # his new decision, said with it: taken as itself, and she does not ask again
        return Rule("narrow", choice) if choice else None

    def _settle_thread(self, session: Session, thread: TopicThread, question: str) -> None:
        """F18: he was asked once whether this is `thread`, and it is not: she never asks again about it, nor about
        another thread on the same topic ("Dubai office (3)" after "(4)")."""
        base = narrow.numbered(thread.title)[0]
        for x in self.threads.all():
            if x.id == thread.id or narrow.numbered(x.title)[0] == base or threads_match([x], question) is not None:
                session.thread_settled.add(x.id)

    def _new_with(self, session: Session, question: str, flags: list[str], lead: str = "") -> TurnOutcome:
        """A new discussion with the question he asked, named at once by its own title; the offer follows (B3-fix5
        C4). `lead`: what she says first ("I'll leave Dubai office open.")."""
        session.thread_new.add(_words(question))
        outcome = self._agree(session, question, accepted="accepted" in flags)
        if "summed" in flags and outcome.run_id:
            session.confirmed.add(outcome.run_id)  # summed up a turn ago: only the offer, never restated
        run = self.orchestrator.runs.get(outcome.run_id or "")
        if not outcome.reply.strip() and run is not None:
            # B3-fix5 C4 (17 Dec, qwen3:8b): "It's new." had no line of its own; her offer waited for the plan (long on
            # the local model), so the turn went unanswered and the offer came after he had moved on. Now she says at
            # once which new discussion this is (its distinct title); the offer follows.
            twin = self.threads.open_twin(run.message)
            title = twin.title if twin is not None else self.threads.distinct_title(run.message)
            logger.info("New discussion on a kept topic: {!r} (thread made when the meeting opens)", title)
            line = f"{lead} Okay, a new discussion: {title}.".strip()
            if twin is not None:  # B4-fix3 F18: never a second thread with the same title: a fresh look, kept there
                line = f"Okay, a fresh look. I'll keep it in {title}, so there's only one of them."
            rules = Classified(kind="answerable_now", by="rules")
            outcome = outcome.model_copy(update={"reply": self._reply(session, rules, line, outcome.run_id).reply})
        return outcome

    def narrow_turn(self, session: Session, choice: str, text: str) -> TurnOutcome | None:
        asked, session.asked = session.asked, None
        rules = Classified(kind="answerable_now", by="rules")
        if asked is None:
            return None
        if asked.kind == "thread":
            thread = self.threads.get(asked.ref.partition("|")[0])
            if choice == "accept" and thread is not None:
                return self.continue_thread(session, thread)
            if thread is not None:
                self._settle_thread(session, thread, asked.text)
            return self._new_with(session, clean(text) or asked.text, asked.ref.split("|")[1:])
        if asked.kind == "pick_thread" and choice == "new" and asked.said:
            # F18: what he said before "it's something new" is the new subject, never "What's on your mind?" again
            thread = self.threads.get(asked.ref)
            if thread is not None:
                self._settle_thread(session, thread, asked.said)
            question = clean(asked.said) or clean(f"What about {asked.said[:1].lower()}{asked.said[1:]}")
            if question:
                return self._new_with(session, question, [])
            return self._ask_choice(session, asked.said)
        if asked.kind == "pick_thread":
            if choice == "accept":
                return self.thread_turn(session, "continue", asked.ref)
            return self._reply(session, rules, "Sure. What's on your mind?", session.run_id)
        if choice != "accept":
            return self._reply(session, rules, "Okay. Where would you like to start?", session.run_id)
        # B3-fix item 11: the open item's owner answers about that item, from its memory
        return self.last_time_turn(session, "said", asked.ref, asked.text, item=asked.text)

    def unclear_answer(self, session: Session, text: str) -> bool:
        """6.1, 6.3: a line on Home that answers "Shall we pick it up?" with neither yes nor no, and is no request,
        question, figure or decision of its own."""
        asked = session.asked
        if asked is None or asked.kind not in ("pick_thread", "thread") or session.floor.in_meeting:
            return False
        if session.talking_to or is_noise(text) or is_filler(text) or is_greeting(text) or text.rstrip().endswith("?"):
            return False
        either = START_NEW.match(text) or PICK_IT_UP.search(text) or self._yes_no(asked, text) is not None
        if asked.kind == "thread" and (either or re.search(r"(?i)\b(?:new|different|else|another)\b", text)):
            return False
        if single_metric(text) or clear_request(text) or extract_figures(text) or intent_of(text) is not None:
            return False
        return not clean(text) and not meet.apology(text) and not is_leave(text)

    def unclear_turn(self, session: Session, text: str) -> TurnOutcome | None:
        """6.3: she offers the likely readings once; still unclear, she takes the harmless one and says so. Until he
        answers, nothing changes: no thread, no team, no interview."""
        asked = session.asked
        thread = self.threads.get(asked.ref.partition("|")[0]) if asked is not None else None
        if asked is None or thread is None:
            return None
        rules = Classified(kind="answerable_now", by="rules")
        if asked.kind == "thread" and asked.text:
            # B4-fix3 F18 (founder rule, 31 Dec: "ask once at most"): asked once, never again. The same topic is picked
            # up where it was left; anything else is a new discussion, and his question is never lost
            session.asked = None
            if self.threads.open_twin(asked.text) is not None:
                return self.continue_thread(session, thread)
            self._settle_thread(session, thread, asked.text)
            lead = f"I'll leave {thread.title} open."
            return self._new_with(session, asked.text, asked.ref.split("|")[1:], lead)
        if asked.tries:
            session.asked = None
            line = f"I'll leave {thread.title} open. What would you like to look at?"
            return self._reply(session, rules, line, session.run_id)
        session.asked = asked.model_copy(update={"tries": 1, "said": text.strip()})
        line = f"Shall I pick {thread.title} back up, or is this something new?"
        return self._reply(session, rules, line, session.run_id)

    async def hear_team_turn(self, session: Session, text: str, spoken: bool) -> TurnOutcome | None:
        """B4-fix2 F23, F19 (29 Dec: "I need to hear from the people" got People & Ops alone; "I would like to hear from
        the team" got Meera reading MRR and burn): every seat at the table says its own finding in one line, or why it
        has none. The team still at work: where it stands. No meeting yet: the team is brought in."""
        floor = session.floor
        running = self._running(session)
        if running is not None and not self._pending_agreement(running) and running.result is None:
            line = self.progress_line(session, text)
            return self._reply(session, Classified(kind="answerable_now", by="rules"), line, session.run_id)
        result = self._meeting_result(session) if floor.in_meeting else None
        seated = [a for a in (floor.seats() or []) if a in REGISTRY and a not in _NOT_SEATED]
        if result is None or not seated:
            return await self.entire_team_turn(session, text, spoken)
        currency = boardroom._currency(result)
        agents = {a.type: a for a in result.agents}
        voices: list[tuple[str, str]] = []
        for kind in role_cards.seat_order(seated):
            agent = agents.get(kind)
            said = boardroom.finding(agent, currency) if agent is not None and agent.status == "done" else []
            line = said[0] if said else boardroom.nothing_because(agent or SimpleNamespace(type=kind, status="done"))
            same = next((who for who, x in voices if x == gate.line(line)), None)
            if same is not None:  # F37: nobody at the table is left out, and nobody says another's words
                line = f"I found the same as {first_name(same) or meet.name_of(same)}; nothing to add."
            voices.append((kind, gate.line(line)))
        was = floor.talking_to
        if was:
            floor.back()
        session.asked = None
        rules = Classified(kind="answerable_now", by="rules")
        outcome = self._reply(session, rules, "Here's everyone, one line each.", session.run_id)
        # B4-fix4 F37: then she sums up, so the round has an end and the floor is hers
        voices.append((HOST_AGENT, gate.line(self._heard_everyone(session, len(voices)))))
        for kind, line in voices:
            session.situation.say(kind, line)
        return outcome.model_copy(update={"voices": voices, **({"talking_to": "advisor"} if was else {})})

    def _heard_everyone(self, session: Session, spoke: int) -> str:
        """Her sum-up after the whole team has spoken (F37): the topic, the option that leads with its price from the
        books, and what he can do next. Code's words and figures, no model."""
        record, result = self.meeting_record(session.id), self._meeting_result(session)
        topic = self._topic_said(session, record) if record is not None else "this"
        lead = boardroom.leading_option(result) if result is not None else None
        if lead is None or result is None:
            return f"So that's everyone on {topic}. No option is costed yet. Who would you like to ask more?"
        name = boardroom._lead_name(lead.name)
        cost = boardroom.price_said(lead, boardroom._currency(result))
        heard = "all of that" if spoke > 1 else "that"
        return f"So, on {topic}, {heard} points to this for now: {name[0].lower()}{name[1:]}, {cost}. Shall we decide?"

    def restart_on(self, session: Session, text: str) -> str:
        """B4-fix2 F25: the decision that "Can you restart the discussion on hiring a part-time CFO?" names (its
        thread's own question when it has one, else the words through the one door), or "" when it names none."""
        found = _RESTART_ON.match(text.strip().replace("\u2019", "'"))
        if found is None:
            return ""
        about = found["about"].strip().rstrip(".?! ")
        thread = self._thread_named(about)
        return (thread.question if thread is not None else "") or clean(about) or clean(f"What about {about}?")

    def _thread_named(self, about: str) -> TopicThread | None:
        """The newest thread whose title or question has every content word of `about` ("the Dubai office")."""
        words = content_words(about)
        if not words:
            return None
        return next((t for t in self.threads.all() if t.question and words <= content_words(f"{t.title} {t.question}")),
                    None)  # fmt: skip

    def restart_turn(self, session: Session, text: str) -> TurnOutcome:
        """B4-fix2 F25 (29 Dec: "Can you restart the discussion on hiring a part-time CFO?" got "Do you want to run the
        meeting again?", then nothing): the same question, with the team it had; his yes to the team starts it."""
        question = self.restart_on(session, text)
        thread = next((t for t in self.threads.all() if t.question == question), None)
        team = [a for a in (thread.team if thread is not None else []) if a in REGISTRY]
        if session.floor.talking_to:
            session.floor.back()
        session.asked = session.counsel = None
        outcome = self._restart_with(session, question, team or None)
        if thread is not None and outcome.run_id:
            session.thread_id = thread.id  # the same discussion, on its own thread
        return outcome

    async def entire_team_turn(self, session: Session, text: str, spoken: bool) -> TurnOutcome | None:
        """6.5: "Bring the entire team". The thread's agreed team is seated, with no run; with none agreed she proposes
        one for the decision at hand (his yes starts it); with no decision either she asks for the choice."""
        rules = Classified(kind="answerable_now", by="rules")
        floor = session.floor
        if self._pending_agreement(self._running(session)) or (
            session.asked is not None and session.asked.kind in ("team", "deeper", "resume")
        ):
            return await self.boardroom_turn(session, text, spoken)  # the proposal (or her offer) is what he answers
        # the agreed team has its seats a moment before the round opens: that is a table too, never a second run
        opening = floor.state is not FloorState.CLOSED and self._running(session) is not None
        if (floor.in_meeting or opening) and floor.seats() is not None:
            thread = self.thread_of(session)
            agreed = [a for a in (thread.team if thread is not None else []) if a in REGISTRY]
            back = floor.restore()
            joined = [a for a in agreed if floor.add_member(a)]
            was = floor.talking_to
            if was:
                floor.back()
            if back and not joined and not was:
                return self._reply(session, rules, boardroom.BACK_AT_TABLE, session.run_id)  # §11.15, as before
            seated = room.names(list(floor.seats() or []))
            line = f"Everyone's at the table: {seated}." if back or joined else f"The whole team is here: {seated}."
            outcome = self._reply(session, rules, f"{line} Who would you like to hear from?", session.run_id)
            return outcome.model_copy(update={"talking_to": "advisor"}) if was else outcome
        waiting = session.asked.ref if session.asked is not None and session.asked.kind == "pick_thread" else ""
        thread = self.threads.get(waiting or session.thread_id)
        question = floor.pending.question if floor.pending is not None else ""
        if not question and session.counsel is not None:
            question = session.counsel.decision()
        if thread is not None and thread.team and not question and thread.status not in ("decided", "dropped"):
            return self.continue_thread(session, thread)
        question = question or (thread.question if thread is not None else "")
        if question:
            session.counsel = session.asked = None
            if floor.talking_to:
                floor.back()
            outcome = self._agree(session, question, accepted=True)
            if outcome.run_id:
                session.confirmed.add(outcome.run_id)
            return outcome
        return self._ask_choice(session, "")

    async def _answer_rule(self, session: Session, text: str, spoken: bool) -> TurnOutcome | None:
        """A yes or no to her one open question, in the order the old handlers took it: dropping a decision, the
        "decide, ask more or park it?" question, the agenda's own question (F135), then the question in the record."""
        taken = self._drop_turn(session, text) or self._decide_turn(session, text)
        if taken is not None:
            return taken
        if self.spec11 and session.floor.waiting is not None:
            concluded = self._conclude_typed(session, text)
            if concluded is not None:
                return concluded
        return await self._answer_asked(session, text, spoken)

    def _stop_rule(self, session: Session, text: str, spoken: bool) -> TurnOutcome | None:
        """ "Stop" with a team at work: typed (or "stop the team") stops it at once; a spoken "stop" is asked about
        first (founder re-test R1). Nothing running: not this rule (her speech is stopped by the voice)."""
        running = self._running(session)
        if running is None:
            return None
        if not spoken:
            self.orchestrator.cancel(running.run_id)
            return self._reply(session, Classified(kind="stop", by="rules"), "Stopping the team.", running.run_id)
        session.asked = Asked(kind="stop", ref=running.run_id)
        return self._reply(session, Classified(kind="confirm", by="rules"), STOP_QUESTION, running.run_id)

    async def _close_rule(self, session: Session, text: str, spoken: bool) -> TurnOutcome:
        """Close, memo or keep open, said to whoever: the Advisor takes it (F57). Close pressed again while she waits
        for "memo or keep open" says nothing (F58); her question takes its answer; with no meeting open, one plain
        line (B1b item 6)."""
        command = boardroom.meeting_command(text) or "close"
        rules = Classified(kind="answerable_now", by="rules")
        waiting_close = session.asked is not None and session.asked.kind == "close_next"
        closed = session.floor.state is FloorState.CLOSED and not self.spec11
        if command == "close" and waiting_close and self.spec11 and self.turn_step.selected_agent(session):
            # B4-fix5 F40: he talked to somebody after her question: she sums up and asks again, never silence
            session.asked, waiting_close = None, False
        if command == "close" and (session.floor.state is FloorState.CLOSING or waiting_close or closed):
            return self._reply(session, Classified(kind="backchannel", by="rules"), "", session.run_id)
        if session.asked is not None and (command != "close" or session.asked.kind in ("close_next", "new_question")):
            # her question takes its answer first ("Park it and start this one", "Keep it open")
            answered = await self._answer_asked(session, text, spoken)
            if answered is not None:
                return answered
        elif session.asked is not None:
            # B1d item 6: "Let's close this meeting." is the close, never an answer to "Want a deeper look?" or to her
            # intent question ("Fair enough. What's making you decide now?")
            session.asked = None
        if self.spec11 and command == "close" and not session.floor.in_meeting:
            sit = self.turn_step.refresh(session)
            if sit.screen == "boardroom" or sit.place != "home":
                # B3 0.2: the boardroom is open (a team proposed, a one-to-one, or the room itself): never "There's no
                # meeting open"; what is open there ends, and the floor is hers
                running = self._running(session)
                proposal = self._pending_agreement(running)
                undecided = self._undecided(session) if session.floor.state is not FloorState.CLOSED else ""
                if not proposal and (closing := self._close_discussion(session, running)) is not None:
                    return closing
                if proposal:
                    assert running is not None
                    self.orchestrator.approve(running.run_id, approved=False)
                    self._drop_proposal(session, running)
                if session.floor.talking_to:
                    session.floor.back()
                self.turn_step.tables.pop(session.id, None)
                self.turn_step.intros.pop(session.id, None)
                session.asked = None
                if undecided:
                    return self._close_undecided(session, undecided)
                outcome = self._reply(session, rules, self._left_there(session), session.run_id)
                return outcome.model_copy(update={"talking_to": "advisor"})
            outcome = self._reply(session, rules, NO_MEETING_OPEN, session.run_id)
            return outcome.model_copy(update={"talking_to": "advisor"}) if session.floor.talking_to else outcome
        before = await self._answer_before_close(session) if self.spec11 and command == "close" else ""
        outcome = self._command(session, command)
        if before and outcome.reply.startswith(boardroom.CLOSE_OPEN):
            # B3-fix item 10: the answer the owner was waiting for comes first in the close, never lost
            rest = outcome.reply[len(boardroom.CLOSE_OPEN) :].strip()
            text = f"{boardroom.CLOSE_OPEN} {before} {rest}".strip()
            session.local.add("lane", text)
            return outcome.model_copy(update={"reply": text, "spoken": text})
        return outcome

    def _close_undecided(self, session: Session, question: str, ref: str = "") -> TurnOutcome:
        """B4-fix5 F40 (1 Jan: "Close the meeting" after Priya got only "Okay, we'll leave it there."): the team has
        found nothing on it yet. Still the short sum-up and her question; "keep it open" keeps it on Home."""
        session.floor.pending = None
        session.asked = Asked(kind="close_next", ref=ref, text=question)
        line = f"{boardroom.CLOSE_OPEN} {self._nothing_decided(question)} {boardroom.CLOSE_ASK}"
        outcome = self._reply(session, Classified(kind="answerable_now", by="rules"), line, session.run_id)
        return outcome.model_copy(update={"spoken": line, "talking_to": "advisor"})

    @staticmethod
    def _nothing_decided(question: str) -> str:
        about = boardroom.topic_words(question)
        return f"On {about}, nothing is decided yet." if about else "Nothing is decided yet."

    def _keep_undecided(self, session: Session, question: str) -> None:
        """He keeps a decision open that no team has worked on: it is on Home, and starts from her team proposal."""
        thread, _new = basic_mode.save_decision(self, session, question)
        if thread.status not in ("kept", "decided", "dropped"):
            thread.status = "kept"
            self.threads.save(thread)

    def _close_discussion(self, session: Session, running: RunContext | None) -> TurnOutcome | None:
        """B4-fix4 F40 (31 Dec evening: "Close the meeting" got only "Okay, we'll leave it there."): the round is not
        open, but a discussion is on the table (its team still at work, or its thread picked up again and talked about
        with an agent). It closes like every meeting: the short sum-up and "Shall I write the memo, or keep this open?".
        None: there is nothing to sum up."""
        if running is not None and not running.solo and not session.floor.talking_to:
            return self._close(session)
        thread = self.thread_of(session)
        if thread is None or thread.status in ("decided", "dropped") or not thread.meetings:
            return None
        if session.floor.state is FloorState.CLOSED:
            return None  # it has just been closed, and nothing was said since
        run = self._thread_run(thread) or self._run_from_memory(thread)
        if run is None:
            session.floor.back()
            session.asked = Asked(kind="close_next", ref=thread.last_meeting().run_id if thread.last_meeting() else "")
            stands = f" On {thread.title}, {thread.stands.rstrip('.')}." if thread.stands else ""
            line = f"{boardroom.CLOSE_OPEN}{stands} {boardroom.CLOSE_ASK}"
            rules = Classified(kind="answerable_now", by="rules")
            outcome = self._reply(session, rules, line, session.run_id)
            return outcome.model_copy(update={"spoken": line, "talking_to": "advisor"})
        roster = [a for a in thread.team if a in REGISTRY] or ([i.type for i in run.plan.team] if run.plan else [])
        session.floor.open_round(run.run_id, run.message, session.depth, roster=roster)
        self._open_record(session, run)
        session.run_id = session.decision_run_id = run.run_id
        if self.kept_meeting is not None and self.kept_meeting[0] == run.run_id:
            self.kept_meeting = None
        return self._close(session).model_copy(update={"talking_to": "advisor"})

    async def _answer_before_close(self, session: Session) -> str:
        """B3-fix item 10 (15 Dec): "George, what would one remote rep cost us?" then "Close the meeting": George's
        answer was cancelled by the close and never said. Now the close waits for it (within the turn's limit), it goes
        on his thread memory as said, and the close says it first ("First, George's answer: …"). "" when nothing waits
        (or it did not come in time: then it is stopped, as before)."""
        agent = session.floor.talking_to
        if not session.floor.in_meeting or agent in (None, HOST_AGENT):
            return ""
        run = self._answer_coming(agent)
        if run is None:
            for beside in session.beside.values():
                other = self.orchestrator.runs.get(beside)
                if other is not None and other.task is not None and not other.task.done():
                    run = other
        if run is None or run.task is None or run.run_id in session.superseded:
            return ""
        wait = max(1.0, self.turn_step.limit(session) - 4.0)
        with contextlib.suppress(Exception):
            await asyncio.wait({run.task}, timeout=wait)
        result = run.result if run.task.done() and not run.task.cancelled() else None
        answer = gate.line(str(getattr(result, "answer", "") or ""), replying=True) if result is not None else ""
        sentences = [x for x in split_sentences(answer) if x.strip()][:2]
        if not sentences:
            return ""
        said = " ".join(sentences)
        session.superseded.add(run.run_id)  # said here, in the close: the voice does not say it again
        self._thread_note(session, agent, "said", said)  # on his thread memory, as said
        name = first_name(agent) or meet.name_of(agent)
        return f"First, {name}'s answer. {said}"

    def _music_turn(self, session: Session, on: bool) -> TurnOutcome:
        """B4-fix1 F16: "No music" / "Play the music again": remembered (the profile), and the meeting goes on."""
        if self.profiles is not None:
            self.profiles.update(music=on)
        rules = Classified(kind="answerable_now", by="rules")
        outcome = self._reply(session, rules, MUSIC_ON if on else MUSIC_OFF, session.run_id)
        return outcome.model_copy(update={"resume": session.floor.in_meeting})

    async def _status_turn(self, session: Session, text: str, spoken: bool) -> TurnOutcome:
        """B1d item 9: "Yeah. Are we on the local model now?": the yes answers her open question (never asked again),
        and the status is said from the record."""
        said = text.strip().replace("\u2019", "'")
        first = re.split(r"(?<=[.!?])\s+", said, maxsplit=1)
        asked = session.asked
        if asked is not None and len(first) > 1 and _YES.match(plain(first[0])) and not status_follow_up(asked, said):
            answered = await self._answer_asked(session, first[0], spoken)
            if session.asked is asked:
                session.asked = None
            status = self._status_rule(session)
            if answered is not None and answered.reply.strip():
                return status.model_copy(update={"reply": f"{answered.reply.strip()} {status.reply}"})
            return status
        return self._status_rule(session)

    def _status_rule(self, session: Session) -> TurnOutcome:
        """B1b item 3: "Are you on local model now?" is answered from the record's model status (what the header
        shows), never from a model's guess."""
        sit = self.turn_step.refresh(session)
        line = status_line(sit)
        rest = line.removeprefix("We're on ")
        # asked again (B1c: "I asked you, are you on ...?", "Did you switch?", "Which model now?"): the same status in
        # other words, never the same line twice
        last = {x.text: i for i, x in enumerate(sit.lines)}  # when each line was last said
        variants = [
            line,
            f"We're still on {rest}",
            f"Yes, it's {rest}",
            f"It's {rest.rstrip('.')}, as the header shows.",
        ]
        line = gate.app_line(min(variants, key=lambda v: last.get(v, -1)))  # never said, else said longest ago
        return self._reply(session, Classified(kind="answerable_now", by="rules"), line, session.run_id)

    async def _local_rule_turn(self, session: Session, text: str, spoken: bool) -> TurnOutcome:
        """B1b item 2 (F176 everywhere): the owner asks for the local model, in any words, at any time (Home, a
        meeting, a one-to-one): the switch is made by rule, with no model call, no re-confirm, no team offer and no
        table topic; the badge, and once per meeting "I'm switching to local mode for now.". The cost check's own
        answer stays its own (`_cost_answered`)."""
        if self.cost_waiting(session) or (session.asked is not None and session.asked.kind == "cost"):
            return self.cost_rule(session, text)  # B1e item 2: the gate's waiting call goes on, on the local model
        session.asked = None
        rules = Classified(kind="answerable_now", by="rules")
        if not session.floor.in_meeting:
            self.owner_local = True  # the owner's choice outside a meeting holds until they ask for the cloud
        line = self._go_local(session) or ON_LOCAL
        outcome = self._reply(session, rules, line, session.run_id)
        return outcome.model_copy(update={"talking_to": "advisor"}) if session.floor.talking_to else outcome

    async def _cloud_rule_turn(self, session: Session, text: str) -> TurnOutcome:
        """B1e item 5: "Switch to the cloud model" (Groq heard as Grok, Grokki, growth, draw): the switch back is made
        by rule, at once, as the Settings choice "Cloud only" makes it; the header follows."""
        rules = Classified(kind="answerable_now", by="rules")
        ok, line = self.set_model_mode("cloud")
        if ok:
            self._switch_badge(session, self.cloud_label())  # the badge; the header reads the model in use again
        if self.cost_waiting(session):
            return self.cost_rule(session, "continue")  # the gate's waiting call goes on, on the cloud model
        session.asked = None
        outcome = self._reply(session, rules, gate.app_line(line), session.run_id)
        return outcome.model_copy(update={"talking_to": "advisor"}) if session.floor.talking_to else outcome

    @property
    def model_mode(self) -> str:
        """B1e item 5: the owner's model choice as it is now: "local" (asked for, or no cloud allowed) or "cloud"."""
        router = self.orchestrator.router
        return "local" if (router.stay_local or not router.cloud_allowed) else "cloud"

    def cloud_label(self) -> str:
        """The cloud model the Advisor's calls go to now, for the switch badge ("Groq · openai/gpt-oss-120b")."""
        router = self.orchestrator.router
        chain = [p for p in router.chain("cloud", agent_type="advisor") if p.is_cloud]
        first = chain[0] if chain else router.cloud
        if first is None:
            return "the cloud model"
        label = provider_label(first.name)
        return f"{label} · {first.model}" if getattr(first, "model", "") else label

    def cloud_possible(self) -> bool:
        """A cloud model could take calls if the owner chose it (allowed, with a usable key or row)."""
        router = self.orchestrator.router
        if not router.cloud_allowed:
            return False
        if router.pool is not None:
            return bool(router.pool.chain() or router.pool.trials())
        return router.cloud is not None

    def set_model_mode(self, mode: str) -> tuple[bool, str]:
        """B1e item 5: the owner's choice, applied at once with no restart: "local" keeps every call on the local model
        until the owner chooses the cloud again; "cloud" clears any switch to local (the owner's, a limit's or the
        cost check's) when a cloud model can be used. (applied, the line to say)."""
        router = self.orchestrator.router
        if mode == "local":
            router.stay_local = True
            self.owner_local = True
            self.local_since = None
            return True, ON_LOCAL
        if not self.cloud_possible():
            return False, NO_CLOUD
        router.stay_local = False
        router.local_agents = {}
        self.owner_local = False
        self.local_since = None
        self.cost.local = False
        return True, ON_CLOUD

    def _app_rule(self, session: Session, text: str) -> TurnOutcome:
        """B1b item 4: a request about the app itself (keys, the mic, the voice, settings) is never a decision, a
        team or the table's topic: one plain line, by rule."""
        rules = Classified(kind="answerable_now", by="rules")
        return self._reply(session, rules, app_line(text), session.run_id)

    def _rerun_agent(self, session: Session, agent: str) -> TurnOutcome:
        """B1d item 5: "Re-run the Financial Analyst.": the agent answers again, at the table: the owner's pending
        question, else the last question it was asked."""
        question = self.turn_step.pending_question(session)
        if not question:
            asked = [r for r in self.orchestrator.runs.values() if getattr(r, "solo", None) == agent and r.message]
            question = str(asked[-1].message) if asked else ""
        if session.floor.talking_to == agent:
            return self._held_answer(session, question or CONTINUE_ASK)
        return self.talk_to(session.id, agent, question=question)

    def _later_rule(self, session: Session) -> TurnOutcome:
        """B1d item 7: "I want to talk to you later. Not now.": one line, then a pause: her open question is dropped,
        the agenda waits and no prompt is said until the owner speaks again (the meeting stays as it is)."""
        session.asked = None
        session.paused = True
        return self._reply(session, Classified(kind="answerable_now", by="rules"), LATER_LINE, session.run_id)

    async def _complaint_rule(self, session: Session, text: str, spoken: bool, bare: str = "") -> TurnOutcome:
        """B1d item 2: a complaint, correction or instruction ("Don't ask me that question again… tell me whether we
        have money or not.") is never a new decision and never parks anything. Her open question is dropped (never
        asked again); what the owner still asks for is answered by whoever has the floor (the agent, or in a meeting
        the agent whose part it is, at the table); with nothing else asked, one short line."""
        rest = complaint_rest(text)
        session.asked = None
        if session.counsel is not None:
            session.counsel.confirming = False
        rules = Classified(kind="answerable_now", by="rules")
        if not rest:
            return self._reply(session, rules, bare or SORRY_NO_MORE, session.run_id)
        sub = self.turn_step.rule(session, rest)
        if sub is not None and sub.name != "complaint":
            taken = await self.rule_turn(session, sub, rest, spoken)
            if taken is not None:
                return taken
        floor = session.floor
        agent = floor.talking_to if floor.talking_to not in (None, "advisor") else None
        if floor.in_meeting and self.meeting_record(session.id) is not None:
            return self._scenario_turn(session, rest, agent)  # answered at the table
        if agent is not None and agent in REGISTRY:
            return self._held_answer(session, rest)  # the agent with the floor answers it
        session.no_decision = True
        try:
            return await self._model_turn(session, rest, spoken)
        finally:
            session.no_decision = False

    async def _held_turn(self, session: Session, text: str, spoken: bool) -> TurnOutcome | None:
        """F178 (part 2.3): the one-to-one keeps its agent: it answers in substance, never the Advisor in its place,
        never a hand-over line or a re-introduction. Its own record rules come first: "repeat what you said" (G28), a
        scenario inside the meeting (G29). Not while the meeting closes or a team proposal waits for its yes."""
        if self._closing(session) or self._pending_agreement(self._running(session)):
            return None
        if self.spec11 and session.floor.waiting is not None:
            concluded = self._conclude_typed(session, text)
            if concluded is not None:
                return concluded
        if session.asked is not None and session.asked.kind not in ("open", "offer"):
            answered = await self._answer_asked(session, text, spoken)
            if answered is not None:
                return answered
            if self.turn_step.held(session, text) is None:
                return None
        whole = self.turn_step.joined_question(session, text)
        if whole != text:
            # B1f item 2: the rest of the question before ("to appoint a remote rep in Dubai?"): the whole question is
            # asked once (the answer to its first half is replaced by the answer to all of it)
            count = session.floor.one_to_one
            outcome = self._held_answer(session, whole)
            session.floor.one_to_one = count  # not a one-to-one turn of its own: the drift count is not moved
            session.focus_after.pop(outcome.run_id or "", None)
            return outcome
        return self._recall(session, text) or self._meeting_follow_up(session, text) or self._held_answer(session, text)

    async def _canonical(self, session: Session, text: str, spoken: bool) -> TurnOutcome:
        """The understanding step's action, in a rule's canonical words ("Close the meeting.", "I want to speak to the
        Prioritiser."): the step's rule takes it; otherwise the keyword handlers."""
        rule = self.turn_step.rule(session, text)
        if rule is not None:
            taken = await self.rule_turn(session, rule, text, spoken)
            if taken is not None:
                return taken
        return await self._turn(session, text, spoken, routed=True)

    async def _turn(self, session: Session, text: str, spoken: bool, *, routed: bool = False) -> TurnOutcome:
        if self.router is not None and not routed and await self.no_model():
            return await self._basic_turn(session, text, spoken)  # B4b (7.6)
        if (
            self.router is not None
            and not routed
            and (self._open_decision_at_home(session, text) or self._counsel_open(session, text))
        ):
            # B2b-fix item 2 (14 Dec): "I'm thinking of starting Dubai office." is an open decision: she deliberates
            # it (one question at a time), never "So you'd like to … Is that right?" from the understanding step
            counselled = await self._counsel(session, text, "decision")
            if self.basic:
                return await self._basic_turn(session, text, spoken)  # B4b (7.6): she began, and no model answered
            if counselled is not None:
                return counselled
        if self.router is not None and not routed:
            refined = self._refine_at_home(session, text)
            if refined is not None:
                return refined
        if self.router is not None and not routed:
            understood = await self._route(session, text, spoken)
            if understood is not None:
                return understood
            if self.basic:
                return await self._basic_turn(session, text, spoken)
        running = self._running(session)
        command = boardroom.meeting_command(text)
        if self.spec11 and command is None and unnamed_talk(text):
            # §11.44 (F126): "I want to speak to the…" with no clear name: she asks who, never guesses.
            outcome = self._reply(session, Classified(kind="answerable_now", by="rules"), ASK_WHO, session.run_id)
            session.asked = Asked(kind="who")
            return outcome
        if command is None and not self._closing(session):
            # §11.32: who speaks next is the owner's choice, from any state (mid-answer, mid-question). (Continue,
            # respond, talk-to and add are the turn step's rules.)
            chosen = self._explain(session, text)
            if chosen is not None:
                return chosen
        if self.spec11 and session.floor.waiting is not None:
            concluded = self._conclude_typed(session, text)
            if concluded is not None:
                return concluded
        answered = await self._answer_asked(session, text, spoken)
        if answered is not None:
            return answered
        if self.spec11:
            # F135, F136 (8 Dec): "go on", "carry on", "continue our discussion with the team", a plain "yep" in a
            # meeting, and "what were we discussing?" are understood without a model too.
            resumed = self._resume_turn(session, text)
            if resumed is not None:
                return resumed
        if self.spec11 and RESTART_MEETING.search(plain(text).replace("\u2019", "'")):
            # §11.27 (F105): never restated as a decision question; she asks what to focus on this time.
            session.asked = Asked(kind="restart_focus")
            rules = Classified(kind="answerable_now", by="rules")
            return self._reply(session, rules, RESTART_CHECK, session.run_id)
        if self.spec11 and TO_BOARDROOM_ASK.search(text):
            # §11.25 (F102): always navigates; the floor and the meeting are unchanged.
            rules = Classified(kind="answerable_now", by="rules")
            outcome = self._reply(session, rules, meet.TO_BOARDROOM, session.run_id)
            return outcome.model_copy(update={"go_to": "boardroom"})
        if command is not None:
            # F57: close, memo and "keep it open" are the Advisor's (the turn step's close rule); here only as the
            # understanding step's action in canonical words.
            return await self._close_rule(session, text, spoken)
        seated = self._seat_turn(session, text)
        if seated is not None:
            return seated
        follow = self._meeting_follow_up(session, text)
        if follow is not None:
            return follow
        if is_leave(text):
            return self._leave(session, running)
        if self._pending_agreement(running) and intent_of(text) == "decision" and talk_target(text) is None:
            # F55, §5: the newest decision wins: the team still waiting to be agreed is replaced, never run. (A talk
            # request pauses it in `talk_to`, which the face tap uses too; a plain question is answered now, below.)
            assert running is not None
            self._drop_proposal(session, running)
            return self._agree(session, text)
        if self._pending_agreement(running) and self._aside(text):
            # §5 newest request wins: a plain question during a proposal is answered now, then she returns once:
            # "Anyway, shall I bring in the team?". Nothing counts as agreement except a clear yes.
            assert running is not None
            return await self._answer_aside(session, running, text, spoken)
        unclear = self._unclear_number(session, running, text)
        if unclear is not None:
            return unclear
        rerun = self._rerun(session, text)
        if rerun is not None:
            return rerun
        busy = running is not None and (running.solo or running.run_id in session.exploring)
        if session.talking_to and busy and running is not None and self._for_the_agent(text):
            # F56: while the founder talks to one agent, that agent answers every question itself. Its own earlier
            # answer (or a lookup) still going is replaced: the newest question wins. A team at work is left alone.
            session.superseded.add(running.run_id)
            self.orchestrator.cancel(running.run_id)
            running = None
        if (
            session.talking_to
            and running is not None
            and not busy
            and self._for_the_agent(text)
            and not (self._gives_inputs(running, text))
        ):
            # §5: while the team works, a one-to-one question is answered at once by that agent (beside the team, which
            # carries on), or, if that agent is busy in the team's work, "I'm in the middle of the numbers; …".
            return self._beside_team(session, running, text)
        exploring = running is not None and running.run_id in session.exploring and self.agree_team
        if running is not None and exploring and (intent_of(text) == "decision" or is_decision_question(text)):
            # F53: a decision said while an exploring lookup is still answering takes over at once (the lookup is
            # dropped quietly) and its team is proposed; it is never queued behind the lookup.
            session.superseded.add(running.run_id)
            self.orchestrator.cancel(running.run_id)
            return self._agree(session, text)
        if running is None:
            return await self._turn_when_idle(session, text, spoken)
        if self._gives_inputs(running, text):
            return self._offer_amendment(session, Classified(kind="amendment", by="rules"), running, text)
        classified = await self.classifier.classify(text, running.message)
        running = self._running(session)  # the run may have ended while the classifier was thinking
        if running is None:
            return await self._turn_when_idle(session, text, spoken)
        self._emit(session, "turn.classified", kind=classified.kind, by=classified.by, text=text)
        match classified.kind:
            case "backchannel":
                outcome = self._reply(session, classified, "", running.run_id)
            case "answerable_now":
                reply = await self._fast_line(
                    f"The founder asked: {text}\nThe status is: {self._status_text(running)}",
                    self._status_text(running),
                    session,
                )
                outcome = self._reply(session, classified, reply, running.run_id)
            case "stop" if not spoken:
                # Founder decision 2026-11-14: typed words are what the founder meant, so a typed "stop" stops at
                # once, like the Cancel button.
                self.orchestrator.cancel(running.run_id)
                outcome = self._reply(session, classified, "Stopping the team.", running.run_id)
            case "stop":
                # Founder re-test R1: a team is never cancelled on one hearing of one word. Ask, then stop on yes.
                session.asked = Asked(kind="stop", ref=running.run_id)
                asking = Classified(kind="confirm", by=classified.by)
                outcome = self._reply(session, asking, STOP_QUESTION, running.run_id)
            case "amendment":
                outcome = self._offer_amendment(session, classified, running, text)
            case _:
                outcome = self._enqueue(session, classified, running, text)
        return outcome

    # --- MEETING_SPEC §12: the intent pipeline ---------------------------------------------------------------------
    def _understanding_provider(self) -> LLMProvider | None:
        """§12.7: the fast cloud model when the privacy setting allows (through the router, so the privacy filter and
        the fallback apply), otherwise the local fast model, else the local model. Never a cloud call while the
        meeting's cost check-in is due or waiting (§11.12)."""
        return _UnderstandingModel(self) if self.orchestrator.router is not None else None

    def _team_on_local(self) -> bool:
        """Live turn first: the one local model is at work for the team and would word her line too."""
        router = self.orchestrator.router
        shared = (self.fast or router.local).cuttable if router is not None else False
        return shared and router.gate.working and not self._cloud_for_understanding()

    def _cloud_for_understanding(self) -> bool:
        router = self.orchestrator.router
        if not router.cloud_allowed or router.stay_local:
            return False
        if router.pool is not None:
            if not router.cloud_ready("advisor"):
                return False  # every cloud row is off, cooling or failed: the local model takes the turn (F138)
        elif router.cloud is None:
            return False
        cost = self.cost
        due = cost.asked or cost.local or router.spent_usd - cost.start >= cost.high > 0
        return not (cost.run_id is not None and not cost.go and due)

    def _turn_state(self, session: Session) -> TurnState:
        floor = session.floor
        running = self._running(session)
        pending = floor.pending.question if floor.pending is not None else ""
        team: list[str] = list(floor.seats() or [])
        if not team and running is not None and running.plan is not None and self._pending_agreement(running):
            team = [i.type for i in running.plan.team]
        record = self.meeting_record(session.id)
        decision = pending or (record.objective if record is not None else "")
        if not decision and session.counsel is not None:
            decision = session.counsel.question
        return TurnState(
            place="boardroom" if floor.in_meeting or session.talking_to else "home",
            holder=floor.holder(),
            pending=pending if self._pending_agreement(running) or session.asked is not None else "",
            asked=session.asked.kind if session.asked is not None else "",
            team=team,
            roster=[a for a in REGISTRY if a != "planner"],
            in_meeting=floor.in_meeting,
            closing=self._closing(session),
            talking_to=session.talking_to or "",
            decision=decision,
            asked_text=session.asked.text if session.asked is not None else "",
            asked_ref=session.asked.ref if session.asked is not None else "",
            latest_question=self._latest_question(session, before_this=True),
            agenda=self._agenda_point(session),
        )

    def _latest_question(self, session: Session, *, before_this: bool = False) -> str:
        """F150 (a): the owner's newest real question (app state, so any model that answers next sees it).
        `before_this`: not the turn being understood now (the model reads that one on its own)."""
        turns = list(session.local.recent())
        if before_this:
            last = next((i for i in range(len(turns) - 1, -1, -1) if turns[i].role == "founder"), None)
            turns = turns[:last] if last is not None else turns
        for turn in reversed(turns):
            if turn.role == "founder" and turn.text.strip().endswith("?") and len(turn.text.split()) > 2:
                return turn.text.strip()
        return ""

    @staticmethod
    def _agenda_point(session: Session) -> str:
        """F150 (a): where the meeting's agenda stands (app state, never a model's memory)."""
        floor = session.floor
        if not floor.in_meeting:
            return ""
        point = {"round": "the findings round", "agent": "one agent has the floor", "closing": "closing"}.get(
            floor.state.value, floor.state.value
        )
        if floor.waiting is not None:
            point += f"; the agenda waits for the owner ({floor.waiting[1]})"
        return point

    async def _route(self, session: Session, text: str, spoken: bool) -> TurnOutcome | None:
        """§12.1-12.3: one understanding step, validated by the floor, carried out by the existing handlers. None: the
        turn goes to the keyword rules (a safety command they own, a direct answer to a narrow question, or the model
        was unavailable)."""
        assert self.router is not None
        kind = safety(text)
        if kind is not None:
            # §12.3: never waits for the model, always wins. "I would like to close the meeting right now" and "Stop
            # the meeting" close it like "Close the meeting".
            if (
                kind == "close"
                and boardroom.meeting_command(text) is None
                and (session.floor.in_meeting or self._closing(session) or session.record is not None)
            ):
                return await self._canonical(session, "Close the meeting.", spoken)
            return None
        if self._explain_owner(session, text) is not None:
            return None  # F150 (b): "Can somebody explain X?" goes to X's agent by rule, never to a model's guess
        if self._continue_target(session, text) is not None:
            return None  # F163 (fix round 9): "continue" goes to the agent being talked to (or named), by rule
        if self.turn_step.held(session, text) is not None and (
            session.asked is None or session.asked.kind in ("open", "offer")
        ):
            return None  # F178 (fix round 11): a turn of the open one-to-one goes to that agent, by rule
        offer = session.asked is not None and session.asked.kind == "offer"
        if offer and session.asked is not None and self._yes_no(session.asked, text) is not None:
            return None  # F150 (c): a yes or no to her offer is answered by rule, whichever model is up now
        team_ask = session.asked or self._open_team(session, text)
        if team_ask is not None and team_ask.kind in ("team", "deeper", "resume") and _YES.match(plain(text)):
            return None  # F161 (fix round 9): a plain yes to "Want a deeper look?" or the team card, by rule
        if session.asked is not None and session.asked.kind not in (
            "team", "deeper", "resume", "intent", "close_next", "open", "offer", "meant"
        ):  # fmt: skip
            return None  # a narrow question of her own (cost, stop, a number, park-or-finish …) takes a direct answer
        if is_noise(text) and session.asked is None:
            return None
        state = self._turn_state(session)
        talk = "\n".join(f"{t.role}: {t.text}" for t in session.local.recent()[-10:])
        record = self.meeting_record(session.id)
        try:
            layers = self.brain.layers(text, topic=state.decision) if self.brain is not None else None
        except Exception as exc:  # F117: the brain helps a turn, it never silences one
            logger.opt(exception=exc).warning("The Advisor's brain failed; the turn goes on without it: {}", exc)
            layers = None
        understood = await self.router.understand(
            text,
            state,
            talk=talk,
            layers=layers.prompt_block() if layers is not None else "",
            record=record.prompt_block() if record is not None else "",
            situation=self.turn_step.refresh(session).summary(),
        )
        if understood is None and self.router.unavailable and self.spec11:
            self._basic_on()  # B4b (7.6): nothing answers at all (slow or limited: LIMITED, as before)
            return None
        if understood is not None:
            self._basic_over(session)
        if understood is None:
            if (refined := self._refine_unplaced(session, text)) is not None:
                return refined  # B3-fix4 A1: no model answer (slow, down) and his context still refines the decision
            if (yes := self._yes_to_open(session, text)) is not None:
                return yes
            if not session.limited_said:
                session.limited_said = True
                session.limited_now = True
            return None
        session.understood_as = understood.action  # B3-fix5 C5: the turn's log line says where it went
        self._emit(session, "turn.understood", action=understood.action, agent=understood.agent, text=text,
                   confidence=understood.confidence)  # fmt: skip
        doubted = self._doubt(session, understood, text)
        if doubted is not None:
            return doubted
        reason = check(understood, state, self.agent_named)
        if reason == "no decision stated" and understood.action in ("confirm_intent", "new_decision"):
            # F141 (8 Dec): the turn states a decision the model left out: take it as a new decision, never "not
            # quite with you" (six times on Home with the local model).
            stated = meet.decision_in(text, earlier=talk)
            if stated:
                logger.info("Understood {} with no decision; the turn states one: new_decision", understood.action)
                understood = understood.model_copy(update={"action": "new_decision", "decision": stated})
                reason = check(understood, state, self.agent_named)
        if reason is not None:
            logger.info("Understood {} but the floor says no ({}): asking", understood.action, reason)
            return self._refine_unplaced(session, text) or self._clarify(session, understood, reason)
        known = (
            f"{text}\n{layers.prompt_block() if layers is not None else ''}\n{record.prompt_block() if record else ''}"
        )
        return await self._carry_out(session, understood, text, spoken, known)

    def _doubt(self, session: Session, u: Understood, text: str) -> TurnOutcome | None:
        """B4b (6.2, 6.3): not sure enough for what this action costs: she names her best reading and asks once
        ("Do you want to speak to Leo?"); asked about already, she leaves it. None: sure enough, or nothing to name."""
        sure = confidence.score(u, text, self.agent_named)
        if sure >= confidence.needed(u.action):
            return None
        agent = self.agent_named(u.agent) if u.agent else None
        line, means = confidence.reading(u, meet.the(meet.name_of(agent)) if agent else "")
        if not line:
            return None
        logger.info("Understood {} at {:.2f} (needs {:.2f}): asking", u.action, sure, confidence.needed(u.action))
        rules = Classified(kind="answerable_now", by="rules")
        if means in session.meant:
            return self._reply(session, rules, "Okay, I'll leave that. What would you like to do?", session.run_id)
        session.meant.add(means)
        session.meant_under = session.asked
        session.asked = Asked(kind="meant", ref=u.action, text=means)
        return self._reply(session, rules, line, session.run_id)

    async def _meant_turn(self, session: Session, choice: str, spoken: bool) -> TurnOutcome | None:
        """His yes or no to "Do you want to speak to Leo?": a yes is the plain request itself, and may be asked again
        another time; the question that was open under it is open again."""
        asked, session.asked, session.meant_under = session.asked, session.meant_under, None
        if asked is None:
            return None
        if choice == "accept":
            session.meant.discard(asked.text)
            return await self._canonical(session, asked.text, spoken)
        rules = Classified(kind="answerable_now", by="rules")
        return self._reply(session, rules, "Okay. What would you like to do?", session.run_id)

    def _clarify(self, session: Session, u: Understood, reason: str = "") -> TurnOutcome:
        rules = Classified(kind="answerable_now", by="model")
        line = u.reply if u.action == "clarify" and u.reply.strip().endswith("?") else ""
        if line:
            return self._reply(session, rules, self._generated(line), session.run_id)
        if not line:
            if reason in ("no agent named", "no such agent"):
                line = ASK_WHO
            else:
                line = "Sorry, I'm not quite with you. Could you put that another way?"
        return self._reply(session, rules, speakable_reply(line), session.run_id)

    @staticmethod
    def _said_before(session: Session, u: Understood) -> bool:
        """B3-fix item 15: the understanding step's chat line is one she already said in this conversation."""
        line = gate.line(speakable_reply(without_switch_talk(u.reply))).strip()
        if not line:
            return False
        recent = [t.text.strip() for t in session.local.recent() if t.role == "lane"]
        # B3-fix2 item 5 (15 Dec evening): "Do you want to meet the team first, or jump straight into the analysis?"
        # was asked 4 times in different words: a question she already asked is not asked again, however worded
        return line in recent or any(same_question(line, earlier) for earlier in recent[-6:])

    def _generated(self, line: str) -> str:
        """A line the understanding step already wrote in her words (§12.12): spoken as it is, not generated twice."""
        said = speakable_reply(gate.line(without_switch_talk(line)))  # F146: no switch line of a model's own
        if self.speech is not None and said:
            self.speech.rendered.append(said)
        return said

    def _member_words(self, agents: list[str]) -> str:
        names = [meet.the(meet.name_of(a)) for a in (self.agent_named(x) for x in agents) if a and a != "advisor"]
        return meet.team_names([self.agent_named(x) or x for x in agents]) if names else ""

    async def _carry_out(self, session: Session, u: Understood, text: str, spoken: bool, known: str) -> TurnOutcome:
        """The floor carries out what the owner meant. Where a §1-11 handler already does it, the action is handed to
        that handler in its own canonical words, so every rule of who speaks and who is seated still holds."""
        rules = Classified(kind="answerable_now", by="model")

        async def say(canonical: str) -> TurnOutcome:
            return await self._canonical(session, canonical, spoken)

        if u.reply and not keeps_figures(u.reply, known):
            u = u.model_copy(update={"reply": ""})  # PRD §3: a figure she was not given is never said
        agent = self.agent_named(u.agent) if u.agent else None
        name = meet.the(meet.name_of(agent)) if agent and agent != "advisor" else ""
        if u.action in _RUN_ACTIONS and self._yes_to_nothing(session, text):
            return self._yes_nothing_asked(session)
        if (u.action == "new_decision" and meet.starts_no_decision(text)) or (
            u.action in ("confirm_intent", "propose_team") and meet.apology(text)
        ):
            # B3-fix5 C1 (17 Dec): "Sorry, I didn't follow that." (her own line heard back, or his) became a new
            # decision and a thread "Go ahead with sorry I didn't". An apology or a short line never starts one.
            logger.info("Understood {} from {!r}: an apology or a short line starts no decision", u.action, text)
            return self._reply(session, rules, NOT_FOLLOWED, session.run_id)
        if u.action in ("confirm_intent", "new_decision") and u.decision.strip() and meet.broken_decision(u.decision):
            # B3-fix4 A1: the model's "decision" is his words referring back ("it running before March"): it refines
            # the decision on the table, or is no decision; never pasted into her sum-up or a thread title
            question = self._offered_question(session)
            if question and not session.no_decision:
                return self._refine_with(session, question, text)
            u = u.model_copy(update={"decision": ""})
        if u.action in ("clarify", "chat") and (refined := self._refine_unplaced(session, text)) is not None:
            return refined
        match u.action:
            case "chat":
                if single_metric(text) or intent_of(text) == "fact" or not without_switch_talk(u.reply).strip():
                    return await say(text)  # §12.6: a figure the owner asks for comes from the engine
                home = not session.talking_to and not session.floor.in_meeting
                declined_or_new = _COUNSEL_DECLINE.match(text.strip()) or is_decision_question(text)
                if (home and declined_or_new) or self._said_before(session, u):
                    # B3-fix item 15 (local qwen3:8b): its own chat line ("Can you tell me more…?") took every line,
                    # the voice dropped the repeat and he heard nothing. On Home a decline or a new decision question,
                    # and anywhere a chat line she already said, go to the rules instead.
                    return await say(text)
                outcome = self._reply(session, rules, self._generated(u.reply), session.run_id)
                self._her_question(session, u.reply, text)
                return outcome
            case "clarify":
                return self._clarify(session, u)
            case "confirm_intent" | "new_decision" if session.no_decision:
                # B1d item 2: a complaint's turn is never a decision (nor "So the question is: Don't ask me…")
                line = u.reply if u.reply.strip() and not u.reply.strip().endswith("Is that right?") else ""
                return self._reply(session, rules, self._generated(line) if line else UNDERSTOOD, session.run_id)
            case "new_decision" if not session.floor.in_meeting and single_metric(text) and not clean(text):
                return await say(text)  # B4-fix3: "Meera, what's our runway?" is a figure, whatever the model called it
            case "confirm_intent" | "new_decision" if not session.floor.in_meeting:
                return self._confirm_intent(session, u, text)
            case "new_decision":
                chosen = session.floor.talking_to or self.turn_step.chosen(session)
                if chosen and chosen in REGISTRY:
                    # B4-fix3 F26: a question to a seated agent is never a new thread and never parks the meeting
                    return self.talk_to(session.id, chosen, question=text)
                if not clean(text) and not is_decision_question(text):
                    return await say(text)  # a question about this meeting, whatever the model called it
                record = self.meeting_record(session.id)
                topic = self._short_topic(session, record) if record is not None else "this"
                stated = clean(u.decision) or clean(text) or text
                session.asked = Asked(kind="new_question", ref=session.floor.meeting or "", text=stated)
                return self._reply(session, rules, new_question(topic), session.run_id)
            case "offer_deeper_look" | "agree_team":
                if session.asked is not None or self._pending_agreement(self._running(session)):
                    return await say("Yes.")
                question = self._question_of(session, u, text)
                return self._agree(session, question) if question else self._ask_choice(session, text)
            case "propose_team" if session.asked is not None and session.asked.kind == "deeper":
                return await say("Yes.")  # B3 0.4: "I'd like a discussion with the team" after the summed-up offer
            case "propose_team":
                question = self._question_of(session, u, text)
                if not question:
                    return self._ask_choice(session, text)
                running = self._running(session)
                if running is not None and self._pending_agreement(running):
                    self._drop_proposal(session, running)
                session.counsel = None
                include = [a for a in (self.agent_named(x) for x in u.add) if a and a != "advisor"]
                outcome = self._agree(session, question, accepted=True, include=include or None)
                if outcome.run_id:
                    session.confirmed.add(outcome.run_id)
                return outcome
            case "change_team":
                parts = []
                if u.keep_only:
                    parts.append(f"Just {self._member_words(u.keep_only)}")
                if u.add or (agent and not u.remove and not u.keep_only):
                    parts.append(f"Add {self._member_words(u.add or [u.agent])}")
                if u.remove:
                    parts.append(f"Without {self._member_words(u.remove)}")
                return await say(", ".join(p for p in parts if p.split(maxsplit=1)[-1]) + ".")
            case "go_to_boardroom":
                return await say("Take me to the boardroom.")
            case "talk_to":
                if agent is not None and agent == session.floor.talking_to:
                    return await say(text)  # F173: already with that agent: it answers the turn, no hand-over line
                if u.refers_to.strip():
                    return await say(f"Can I have {name} respond to {u.refers_to.strip().rstrip('?.')}?")
                return await say(f"I want to speak to {name}.")
            case "owner_wants_floor":
                session.floor.back() if session.floor.state is FloorState.AGENT else None
                return self._reply(session, rules, "Of course. Go ahead, I'm listening.", session.run_id)
            case "stop_speaking" | "none":
                return self._reply(session, Classified(kind="backchannel", by="model"), "", session.run_id)
            case "scenario":
                return self._scenario_turn(session, text, agent if agent and agent != "advisor" else None)
            case "restart_meeting":
                return await say("Can I restart the meeting?")
            case "close_meeting":
                return await say("Close the meeting.")
            case "memo_or_keep_open":
                return await say("Keep it open." if u.memo == "keep" else "Write the memo.")
            case "repeat":
                return await say(f"What did {name} say?" if name else "Repeat what you said.")
        return await say(text)  # pragma: no cover - every action is matched above

    def _yes_to_nothing(self, session: Session, text: str) -> bool:
        """B3-fix2 item 3: a bare "Yes." on Home with nothing asked, no team proposed and no counsel under way."""
        if not BARE_YES.match(plain(text).strip() or text.strip()):
            return False
        if session.asked is not None or session.floor.in_meeting or session.counsel is not None:
            return False
        return self._running(session) is None

    def _yes_nothing_asked(self, session: Session) -> TurnOutcome:
        """B3-fix2 item 3 (15 Dec evening): "Yes." to the old Home banner was read by the model as "start the team" and
        began a run nobody saw or heard (seats "thinking…" for minutes). A run started by voice is seen and said, or
        it does not start: a bare yes with nothing asked starts nothing; with a discussion kept open she asks once
        whether to pick it up ("yes" then continues it, visibly, "Back to …"), else "Yes to what?"."""
        rules = Classified(kind="answerable_now", by="rules")
        live = [t for t in self.threads.all() if t.status in ("open", "kept", "proposed")]
        if live:
            thread = live[0]
            session.asked = Asked(kind="pick_thread", ref=thread.id, text=thread.title)
            session.thread_offered = thread.id
            return self._reply(session, rules, f"Shall we pick up {thread.title} where we left it?", session.run_id)
        return self._reply(session, rules, YES_TO_WHAT, session.run_id)

    def _question_of(self, session: Session, u: Understood, text: str) -> str:
        """The decision as a question, in clean words: the model's own wording, else what was confirmed."""
        decision = (u.decision or "").strip()
        if meet.broken_decision(decision):
            decision = ""  # B3-fix4 A1: never "Should we it running before March?"
        if not decision and session.counsel is not None and session.counsel.question:
            return str(session.counsel.decision())
        return clean(decision, session.explored)  # B4b (6.4): the one door; "" asks him for the choice

    def _confirm_intent(self, session: Session, u: Understood, text: str) -> TurnOutcome:
        """§12.4, B3 0.4 / C2 (founder rule: no re-confirm, on every path, cloud and local): the decision summed up in
        her own words ("Sounds like the real question is whether to open an office in Dubai.") and the offer follows;
        never "So you want to … Is that right?", whatever the model wrote."""
        question = self._question_of(session, u, text)
        if not question and (stated := clean(text, session.explored)):
            # B3 Part D (simulator f141_home_decision, local model with no decision): the turn states one itself, also
            # with a deeper look already on offer ("So I want to start an office over there.", "We are planning to
            # open a branch in Riyadh."): summed up, never "not quite with you"
            question = stated
        if not question:
            return self._ask_choice(session, text)
        counsel = session.counsel or Counsel(first=text)
        counsel.said.append(text)
        counsel.question, counsel.when, counsel.confirming = question, "", False
        return self._sum_up(session, counsel, text)

    async def _spoken_naturally(self, session: Session, outcome: TurnOutcome, text: str) -> TurnOutcome:
        """§12.12: her reply said in the moment; §12.3: the one "understanding is limited" note."""
        reply = outcome.reply
        # B4-fix6 F28: "Let's go to the boardroom." is said at once, as written: a model takes its time over it while
        # the team starts, and the piano came in that wait ("Let's head to the boardroom.")
        on_the_way = reply.endswith(meet.TO_BOARDROOM)
        hers = outcome.talking_to in (None, "advisor") and not on_the_way
        if self.speech is not None and reply and not outcome.spoken and hers:
            self.speech.owner_name = self.owner_name()
            reply = await self.speech.render(reply, situation=f"The owner just said: {text}")
        if session.back_now and outcome.talking_to in (None, "advisor") and reply.strip():
            session.back_now = False
            line, thread = basic_mode.back_line(self, session)
            asks = reply.rstrip().endswith("?") or session.asked is not None or outcome.started_run
            if thread is not None and not asks:
                session.asked = Asked(kind="pick_thread", ref=thread.id, text=thread.title)
                session.thread_offered = thread.id
                reply = f"{reply.strip()} {line}"
            else:
                reply = with_notice(reply, basic_mode.BACK)
        if session.limited_now and self._notice_fits(outcome, reply):
            # F132 (8 Dec): the note comes after her answer, never in its place, and never after a question to the
            # owner (it goes just before that question).
            session.limited_now = False
            reply = with_notice(reply, LIMITED)
        elif session.limited_now and not reply.strip():
            # The answer comes from elsewhere (a run, an agent, the voice's own line): the note is said at the next
            # pause, after that answer.
            session.limited_now = False
            self._say(session, LIMITED, kind="limit")
        # (only a question back to the owner: the note waits for her next answer)
        return outcome if reply == outcome.reply else outcome.model_copy(update={"reply": reply})

    @staticmethod
    def _notice_fits(outcome: TurnOutcome, reply: str) -> bool:
        """A model notice may go with this reply: hers, with an answer in it (not only a question back)."""
        if not reply.strip() or outcome.talking_to not in (None, "advisor"):
            return False
        sentences = _SENTENCES.split(reply.strip())
        return not (len(sentences) == 1 and sentences[0].endswith("?"))

    def _leave(self, session: Session, running: RunContext | None) -> TurnOutcome:
        """Founder W4: "Ok, I will leave it as it is." keeps things as they are: a change still on its card is
        declined (as its "Keep going" button does), nothing is read back and no team starts."""
        change = next(
            (a for a in session.amendments.values() if a.status == "offered" and a.run_id == session.run_id), None
        )
        if change is not None:
            declined = self._accept(session, "amendment", change.id, False)
            if declined is not None:
                return declined
        rules = Classified(kind="backchannel", by="rules")
        return self._reply(session, rules, LEAVE, running.run_id if running is not None else session.run_id)

    # --- the lane's own yes/no questions (founder re-test R1, R3, R8) ----------------------------------------------
    def has_question(self, session_id: str, text: str) -> bool:
        """True when `text` answers the question the lane has open, so no other listener should take it."""
        session = self.sessions.get(session_id)
        asked = (
            (session.asked or self._open_change(session, text) or self._open_team(session, text))
            if session is not None
            else None
        )
        if asked is not None and asked.kind == "more":
            return False  # the voice says the risks itself, with their figures (the lane never states one)
        if asked is not None and asked.kind == "team":
            return meet.team_answer(text, self.agent_named) is not None
        return asked is not None and self._yes_no(asked, text) is not None

    def _open_team(self, session: Session, text: str) -> Asked | None:
        """F161 (fix round 9): "Want a deeper look?" or the team card is still on screen after a line in between
        closed the lane's question (a model notice, a switch line): a plain yes answers it, never "Sorry, I missed
        that", and the team card's yes approves the team."""
        if not _YES.match(plain(text)):
            return None
        for run_id in reversed([*session.deeper, *session.offering]):
            run = self.orchestrator.runs.get(run_id)
            if run is not None and self._pending_agreement(run) and run_id not in session.superseded:
                return Asked(kind="deeper", ref=run_id)
        run = self.orchestrator.runs.get(session.run_id) if session.run_id else None
        if run is not None and self._pending_agreement(run) and run.run_id not in session.superseded:
            pending = session.floor.pending
            if pending is not None and pending.run_id == run.run_id and run.plan is not None:
                return Asked(kind="team", ref=run.run_id)
        return None

    def _open_change(self, session: Session, text: str) -> Asked | None:
        """Founder RZ re-test S3: a change still on its card after the answer is the open question, even when a
        turn in between (a sound the recogniser wrote as a word) closed the lane's question. A plain yes or no
        answers it; nothing else does."""
        if self._active(session):
            return None
        change = next(
            (a for a in session.amendments.values() if a.status == "offered" and a.run_id == session.run_id), None
        )
        if change is None:
            return None
        asked = Asked(kind="amendment", ref=change.id)
        return asked if self._yes_no(asked, text) is not None else None

    @staticmethod
    def _yes_no(asked: Asked, text: str) -> bool | None:
        # Founder re-test T2: Whisper wrote a spoken "yes" as "Yes?", and it ran as a new question. An answer is the
        # same answer whatever its case and its marks: "Yes?", "yes.", "Yeah!", "okay?".
        words = plain(text)
        if asked.kind in narrow.KINDS:
            choice = narrow.read(asked.kind, text, asked.text).choice
            if choice in ("accept", "decline"):
                return choice == "accept"
        yes_too, no_too = _YES_BY_KIND.get(asked.kind), _NO_BY_KIND.get(asked.kind)
        agreed = meet.agrees(text) and not is_leave(text)  # W4: "That's fine." after an answer still leaves it
        if _YES.match(words) or (yes_too is not None and yes_too.match(words)) or agreed:
            return True  # F157: an agreement phrase answers her latest question as yes
        if _NO.match(words) or (no_too is not None and no_too.match(words)):
            return False
        return None

    async def _answer_asked(self, session: Session, text: str, spoken: bool = False) -> TurnOutcome | None:
        """Yes or no to what the lane asked. Any other turn is taken as itself: a stop or a number that was not
        confirmed lapses (nothing changed), while an offer with a card on screen stays on its card."""
        asked, session.asked = session.asked or self._open_change(session, text) or self._open_team(session, text), None
        if asked is None:
            return None
        if asked.kind == "team":
            return self._team_answered(session, asked, text)
        if asked.kind == "intent":
            return self._intent_answered(session, asked, text)
        if asked.kind in ("restart_focus", "restart_team"):
            return self._restart_answered(session, asked, text)
        if asked.kind == "close_next":
            return self._close_next(session, asked, text)
        if asked.kind == "time":
            return self._time_answered(session, asked, text)
        if asked.kind in ("deeper", "resume"):
            return self._deeper_answered(session, asked, text)
        if asked.kind == "cost":
            return self._cost_answered(session, asked, text)
        if asked.kind == "new_question":
            return self._new_question_answered(session, asked, text)
        if asked.kind == "switch_back":
            return self._switch_back_answered(session, asked, text)
        if asked.kind == "switch_to":
            return await self._switch_to_answered(session, asked, text, spoken)
        if asked.kind == "thread":
            return self._thread_answered(session, asked, text)
        if asked.kind == "mark_decided":  # B3-fix2 item 6
            return self._mark_decided_answered(session, asked, text)
        if asked.kind == "meant":
            session.asked, session.meant_under = session.meant_under, None
            return None  # not an answer: the turn is taken as itself
        if asked.kind in narrow.KINDS:  # B3-fix2 item 3, B4b: the pending question's declared answers
            yes = self._yes_no(asked, text)
            if yes is None:
                return None  # the owner starts somewhere else: the turn is taken as itself
            session.asked = asked
            return self.narrow_turn(session, "accept" if yes else "decline", text)
        # B4-fix3: "Shall I bring Arjun in?" "No." got silence; B4b hardening: any other words are taken as themselves
        if asked.kind == "add_which" and self._yes_no(asked, text) is False:
            return self._reply(session, Classified(kind="confirm", by="rules"), "Okay, we'll leave it.", session.run_id)
        if asked.kind == "offer":
            return self._offer_answered(session, asked, text)
        if asked.kind == "open":
            return None  # her question was for the understanding step; without it the turn is taken as itself
        if asked.kind == "who":
            # §11.44 (F126): the answer to "Who would you like to hear from?": the agent named takes the floor.
            named = self._named_first(plain(text).strip()) or self._named_first(text.strip())
            if named is not None and named[0] != "advisor":
                return self.talk_to(session.id, named[0], question=named[1] if len(named[1].split()) > 2 else "")
            return None
        yes = self._yes_no(asked, text)
        if yes is None:
            if is_noise(text):
                # Founder re-test U2: a listening noise ("Ugh.", "mm") is never an answer, neither yes nor no:
                # whatever was asked is still the open question.
                session.asked = asked
            return None
        by = Classified(kind="answerable_now", by="rules")
        if asked.kind == "more":
            # Founder W3: yes walks through the risks briefly; no does nothing.
            more, session.more = session.more, None
            if yes and (more is None or more[0] != asked.ref):
                return self._bare_yes(session)  # founder Y2: a yes is never met with silence
            if not yes:
                return self._reply(session, Classified(kind="backchannel", by="rules"), "", session.run_id)
            return self._reply(session, by, " ".join(more[2]), session.run_id)
        if asked.kind == "stop":
            running = self._running(session)
            if running is None or running.run_id != asked.ref:
                return None
            if not yes:
                return self._reply(session, by, "Okay, the team carries on.", running.run_id)
            self.orchestrator.cancel(running.run_id)
            return self._reply(session, Classified(kind="stop", by="rules"), "Stopping the team.", running.run_id)
        if asked.kind == "said":
            # Founder rule U0: an unclear turn was read back ("Did you say …?"). Yes runs it as it was said.
            if not yes:
                return self._reply(session, by, "Okay. Say it again.", session.run_id)
            run = self._start_run(session, asked.text)
            return TurnOutcome(session_id=session.id, reply="", run_id=run.run_id, started_run=True)
        if asked.kind == "number":
            if not yes:
                reply = "Okay, nothing has changed. Say the number with what it counts, for example three hires."
                return self._reply(session, by, reply, session.run_id)
            outcome = await self.turn(session.id, asked.text, spoken=spoken)
            if outcome.amendment_id:  # already confirmed once: the change is applied without a second question
                return self._accept(session, "amendment", outcome.amendment_id, True) or outcome
            return outcome
        return self._accept(session, asked.kind, asked.ref, yes)

    def _resume_turn(self, session: Session, text: str) -> TurnOutcome | None:
        """F135/F136: the owner wants the meeting to go on, or asks where we were. In a meeting the reply goes with the
        Advisor (`talking_to` "advisor"), so the voice resumes the held agenda right after it."""
        words = plain(text).replace("\u2019", "'")
        rules = Classified(kind="answerable_now", by="rules")
        floor = session.floor
        if WHAT_WERE_WE.search(words):
            run = self._meeting_run(session)
            message = run.message if run is not None else (session.counsel.question if session.counsel else "")
            if not message and self.kept_meeting is not None:
                message = self.kept_meeting[1]
            if not message:
                return self._reply(session, rules, NOTHING_YET, session.run_id)
            topic = boardroom.topic_words(message) or message.rstrip("?.!")
            line = f"We were discussing {topic}."
            if floor.in_meeting and floor.waiting is not None and floor.waiting[1] == "concur":
                line += f" The team has reported. {boardroom.CONCUR_ASK}"
            elif floor.in_meeting and floor.waiting is not None and floor.waiting[1] == "decide":
                line += f" {boardroom.DECIDE_ASK}"
            outcome = self._reply(session, rules, line, session.run_id)
            return outcome.model_copy(update={"talking_to": "advisor"}) if floor.in_meeting else outcome
        if not floor.in_meeting or self._closing(session):
            return None
        if not (RESUME.match(words) or (BARE_YES.match(words) and session.asked is None)):
            return None
        if floor.state is FloorState.AGENT:
            floor.back()
        outcome = self._reply(session, rules, RESUMING, session.run_id)
        return outcome.model_copy(update={"talking_to": "advisor", "resume": True})

    def _bare_yes(self, session: Session) -> TurnOutcome:
        """Founder Y2 (M6a, 2026-11-17): "Yeah." with no offer open got silence, twice. With the Advisor's either/or
        question still open, the founder is asked which one (once per answer); otherwise what the yes is for."""
        rules = Classified(kind="answerable_now", by="rules")
        run_id = session.decision_run_id
        if run_id is not None and session.chose_asked != run_id:
            choice = either_or(self._answer_text(run_id))
            if choice:
                session.chose_asked = run_id
                return self._reply(session, rules, f"Which comes first: {choice}?", session.run_id)
        return self._reply(session, rules, YES_TO_WHAT, session.run_id)

    def _answer_text(self, run_id: str) -> str:
        run = self.orchestrator.runs.get(run_id)
        result = run.result if run is not None else None
        return str(getattr(result, "answer", "") or "") if result is not None else ""

    def answer_offer(self, session_id: str, what: str, ref: str, accept: bool) -> TurnOutcome | None:
        """For a listener that heard the answer itself (the voice: "restart", "ask it"). None: the offer has gone."""
        session = self.sessions.get(session_id)
        return self._accept(session, what, ref, accept) if session is not None else None

    def _accept(self, session: Session, what: str, ref: str, accept: bool) -> TurnOutcome | None:
        """An offer answered in words, typed or spoken: the same paths as its buttons, and the screen is told."""
        try:
            if what == "amendment":
                answer = self.answer_amendment(session.id, ref, accept)
                reply = "Restarting with your change." if accept else LEAVE
            else:
                answer = self.answer_queue(session.id, ref, accept)
                reply = ("" if answer.get("agree") else "Running it now.") if accept else "Dropped."
        except ConversationError:
            return None  # the offer has closed: the turn is taken as itself
        kind: TurnKind = "amendment" if what == "amendment" else "new_question"
        outcome = self._reply(session, Classified(kind=kind, by="rules"), reply, answer.get("run_id"))
        return outcome.model_copy(
            update={"started_run": accept, "answered": {"what": what, "id": ref, "accept": accept}}
        )

    def _unclear_number(self, session: Session, running: RunContext | None, text: str) -> TurnOutcome | None:
        """Founder re-test R3: "2%" where the decision counts people, or "two" with no unit, is asked about before
        it changes anything ("Did you mean two people?")."""
        run = running or (self.orchestrator.runs.get(session.run_id) if session.run_id else None)
        frame = run.plan.frame if run is not None and run.plan is not None else None
        if run is None or frame is None:
            return None
        counts, percents = units_of(frame.type)
        reading = count_reading(text, counts=counts, percents=percents)
        if reading is None:
            return None
        question, meant = reading
        session.asked = Asked(kind="number", text=meant)
        return self._reply(session, Classified(kind="confirm", by="rules"), question, run.run_id)

    @staticmethod
    def _gives_inputs(run: RunContext | None, text: str) -> bool:
        """The founder answering the question the lane asked: figures for this decision's own cost inputs."""
        frame = run.plan.frame if run is not None and run.plan is not None else None
        if frame is None or not frame.questions or text.rstrip().endswith("?"):
            return False
        return bool(parse_inputs(text, frame.type))

    async def _turn_when_idle(self, session: Session, text: str, spoken: bool = False) -> TurnOutcome:
        """Rules only. With nothing to protect, an unclear turn is simply a request: no model call before the run."""
        last = self.orchestrator.runs.get(session.run_id) if session.run_id else None
        why = self._why_reply(session, text)
        if why:
            return self._reply(session, Classified(kind="answerable_now", by="rules"), why, session.run_id)
        text = self._in_context(text)
        kind = by_rules(text)
        # A decision is still open on screen: a follow-up ("also…", "make it…", "what if…") changes that decision,
        # once the founder says yes (founder re-test 40). Plain figures in reply to the lane's question re-run at once.
        if kind == "amendment" and last is not None and self._is_decision(last.run_id):
            return self._offer_amendment(session, Classified(kind=kind, by="rules"), last, text)
        recorded = self._record(session, text)
        if recorded is not None:
            return recorded
        if self._gives_inputs(last, text) and last is not None:
            edited = f"{last.message}\nThe founder then added: {text}"
            run = self._start_run(
                session, edited, amendment_of=last.run_id, plan_override=self._same_decision(last.run_id)
            )
            return TurnOutcome(
                session_id=session.id,
                kind="amendment",
                classified_by="rules",
                reply="Running it again with your figures.",
                run_id=run.run_id,
                started_run=True,
            )
        rules = Classified(kind="answerable_now", by="rules")
        if is_greeting(text):
            # Founder re-test U4: "Hello? Yes?" got the earlier answer's text back. A greeting gets a greeting.
            return self._reply(session, rules, GREETING, session.run_id)
        if kind == "answerable_now" and self.spec11:
            return self._reply(session, rules, self._going(session), session.run_id)  # F121: a status question
        if _YES.match(plain(text)):
            return self._bare_yes(session)  # founder Y2: nothing is on offer, but a yes is never ignored
        if kind == "backchannel" or is_filler(text):
            return self._reply(session, Classified(kind="backchannel", by="rules"), "", session.run_id)
        if kind == "stop":
            # Founder M6 gate D3: "Wait, stop there." said over the spoken summary stops the voice and listens; it is
            # never a change. Typed, it says nothing is running.
            reply = "" if spoken else NOTHING_TO_STOP
            return self._reply(session, Classified(kind=kind, by="rules"), reply, session.run_id)
        intent = intent_of(text)
        home = not session.talking_to and not session.floor.in_meeting
        if self.converse and self.spec11 and self.agree_team and home:
            counselled = await self._counsel(session, text, intent)
            if counselled is not None:
                return counselled
        handed = self._hand_over(session, text, intent)
        if handed is not None:
            return handed
        if session.talking_to:
            if not (thinking_of(text) or is_decision_question(text)):
                # The one agent the founder asked for answers, as itself ("What should I watch this quarter?" too).
                return self._ask_one(session, text)
            # Founder answer (3 Dec): a decision is a team matter and the Advisor chairs it, so it goes to her; the
            # agent the founder was talking to stays at the table and is in her proposed team.
            staying = session.floor.agent
            session.floor.back()
            outcome = self._turn_when_idle_decision(session, text, staying=staying)
            return outcome.model_copy(update={"talking_to": "advisor"})
        if intent == "decision" and self.agree_team:
            # "I'm thinking of a small office" is not a question, but it is a decision on the founder's mind.
            return self._agree(session, text)
        if not (clear_request(text) or single_metric(text) or intent == "explore"):
            # Founder rule U0: an unclear, very short or unrecognised turn never starts a team. It is read back,
            # and only a yes runs it.
            if extract_figures(text):
                return self._reply(session, rules, UNCLEAR, session.run_id)
            # M7g-2a (brief item 4): no routine read-back. The founder is simply asked to say it again.
            return self._reply(session, rules, SAY_AGAIN, session.run_id)
        if intent == "explore":
            outcome = self._explore(session, text)
            topic = self._meeting_topic(session)
            if topic and outcome.run_id and not self._on_topic(text, topic):
                session.focus_after[outcome.run_id] = boardroom.focus_line(topic, None)  # an off-topic turn
            return outcome
        if self.spec11 and self.agree_team and not single_metric(text):
            # §11.25 (F98): no team is ever started (or introduced) on Home except through the agreed proposal. A
            # plain request gets a direct answer from the numbers and the notes, like an exploring question.
            return self._explore(session, text)
        run = self._start_run(session, text)
        return TurnOutcome(session_id=session.id, reply="", run_id=run.run_id, started_run=True)

    def _turn_when_idle_decision(self, session: Session, text: str, staying: str | None = None) -> TurnOutcome:
        """A decision asked while the founder was talking to one agent: agreed with the team, or run as before."""
        if self.agree_team:
            return self._agree(session, text, staying=staying)
        run = self._start_run(session, text)
        return TurnOutcome(session_id=session.id, reply="", run_id=run.run_id, started_run=True)

    # --- M7g-2a: explore, then intent, then agree the team; talk to one agent (brief items 2, 3) ----------------------
    @staticmethod
    def agent_named(said: str) -> str | None:
        """The agent the founder named ("the Financial Analyst", "Devil's Advocate", "advisor"), or None."""
        words = re.sub(r"^(?:the|our|my|your)\s+", "", said.strip().lower().replace("\u2019", "'")).strip(" .!?,")
        if not words or words in UNNAMED:
            return None  # §11.44 (F126): "the", "someone": no name, so no agent is guessed
        if re.fullmatch(r"(?:the\s+)?(?:advisor|adviser|host|chair)(?:\s+again)?", words):
            return "advisor"
        named = first_named(words)
        if named is not None:
            return named  # B2 Part C: "Sarah", "Victor", "Meera"
        for kind, names in AGENT_ALIASES.items():
            if any(words == alias or words == f"{alias}s" for alias in names):
                return kind
        fuzzy = fuzzy_agent(words)
        if fuzzy is not None and fuzzy[3] and fuzzy[2] >= len(words.split()):
            return fuzzy[0]
        return None

    def _named_first(self, words: str) -> tuple[str, str] | None:
        """ "Market Scout about rents" -> ("market_scout", "about rents"): the agent its first few words name."""
        parts = words.split()
        for n in range(min(4, len(parts)), 0, -1):
            agent = self.agent_named(" ".join(parts[:n]).strip(",:;"))
            if agent is not None:
                return agent, " ".join(parts[n:]).strip(" ,:;")
        return None

    def talk_request(self, text: str) -> tuple[str, str] | None:
        """§11.16 (F80): a talk-to request in any phrasing: (agent, the question for it or ""). "I want to talk to…",
        "Can I speak to…", "Let me ask Market Scout about rents", "Market Scout, what about rents?". None: not one."""
        who = talk_target(text)
        if who:
            agent = self.agent_named(who)
            return (agent, "") if agent is not None else None
        mended = heard_talk(text) if self.spec11 else text
        who = talk_target(mended) if mended != text else None
        agent = self.agent_named(who) if who else None
        if agent is not None:
            return agent, ""  # §11.28: a misheard talk-to never becomes a decision question
        ask = ask_words(text)
        if ask:
            named = self._named_first(ask)
            if named is not None and named[0] != "advisor":
                return named[0], text.strip() if named[1] else ""
        to = addressed(text)
        if to is not None:
            agent = self.agent_named(to[0])
            if agent is not None and agent != "advisor":
                return agent, to[1]
        return None

    def respond_request(self, text: str) -> tuple[str, str, bool] | None:
        """§11.32 (F107): (agent, the reference, comment) for "I want <agent> to answer", "Can I have <agent> respond to
        this", "<agent>, respond to that", "Let <agent> answer", "Can I get response from <agent>". None: not one."""
        words = respond_words(text) or agent_on_agent(text)
        if words is None:
            return None
        who, ref, comment = words
        agent = who if who in REGISTRY else self.agent_named(who)
        if agent is None:
            named = self._named_first(who)
            agent = named[0] if named is not None and not named[1] else None
        if agent is None or agent == "advisor":
            return None
        return agent, ref, comment

    def add_pair(self, text: str) -> tuple[str, str] | None:
        """B2b-fix item 5: an add request whose name is two agents at once, as heard ("People & Scout", "people and
        scout": People & Ops or Market Scout). The two agents, or None."""
        who = add_words(text)
        if not who or self.agent_named(who) is not None:
            return None
        parts = [w for w in re.split(r"\s*(?:&|\band\b|\bor\b|/)\s*", who.lower()) if w.strip()]
        if len(parts) != 2:
            return None
        found: list[str] = []
        for part in parts:
            word = re.sub(r"^(?:the|our)\s+", "", part.strip())
            hits = [
                a for a, names in AGENT_ALIASES.items() if any(re.search(rf"\b{re.escape(word)}\b", n) for n in names)
            ]
            hits = [a for a in dict.fromkeys(hits) if a in REGISTRY and REGISTRY[a].spawnable and a != "advisor"]
            if len(hits) != 1:
                return None
            found.append(hits[0])
        return (found[0], found[1]) if found[0] != found[1] else None

    def add_either(self, session: Session, pair: tuple[str, str]) -> TurnOutcome | None:
        """B2b-fix item 5: "Can we get people and scout inside the boardroom?": one of them already at the table brings
        the other ("Market Scout is here; bringing in People & Ops."), then the B2 hand-in; neither seated, one short
        question ("People & Ops or Market Scout?")."""
        floor = session.floor
        seats = set(floor.seats() or []) | ({floor.talking_to} if floor.talking_to else set())
        here = [a for a in pair if a in seats]
        rules = Classified(kind="answerable_now", by="rules")
        if len(here) == 1:
            other = next(a for a in pair if a not in seats)
            added = self.add_anywhere(session, other)
            line = f"{meet.name_of(here[0])} is here; bringing in {meet.name_of(other)}."
            if added is None:
                return None
            return added.model_copy(update={"reply": line})
        if len(here) == 2:
            line = f"{meet.name_of(pair[0])} and {meet.name_of(pair[1])} are both here."
            if any(said.text == line for said in session.situation.lines[-14:]):
                line = f"Both are at the table already: {meet.name_of(pair[0])} and {meet.name_of(pair[1])}."
            if any(said.text == line for said in session.situation.lines[-14:]):
                line = "They're both with us. Who would you like to hear from?"
            return self._reply(session, rules, line, session.run_id)
        session.asked = Asked(kind="add_which", text="|".join(pair))
        return self._reply(session, rules, f"{meet.name_of(pair[0])} or {meet.name_of(pair[1])}?", session.run_id)

    def add_which(self, session: Session, text: str) -> str | None:
        """B2b-fix item 5: the answer to "People & Ops or Market Scout?": the one named, or None."""
        asked = session.asked
        if asked is None or asked.kind != "add_which":
            return None
        pair = (asked.text or "").split("|")
        said = re.sub(r"\b(?:the|please|just|one|i mean|yes|ok(?:ay)?)\b", " ", text, flags=re.I).strip(" ,.!?")
        named = self.agent_named(said) or next((a for a in named_agents(text) if a in pair), None)
        if named is None and len(pair) == 1 and self._yes_no(asked, text):
            named = pair[0]  # B4-fix3 F22: "Shall I bring Arjun in?" "Yes."
        return named if named in pair else None

    def add_them(self, session: Session, text: str) -> str | None:
        """B4-fix1 F5: "Get him here": the member last spoken of (by the owner or by her), one not seated first."""
        if not _ADD_THEM.match(text.strip().replace("\u2019", "'")):
            return None
        seats = session.floor.seats() or []
        spoken = [t.text for t in reversed(session.local.recent()[-8:]) if t.text.strip() != text.strip()]
        found = [a for line in spoken if (a := named_in(line)) is not None and REGISTRY[a].spawnable]
        return next((a for a in found if a not in seats), found[0] if found else None)

    @staticmethod
    def asks_for_more(text: str) -> bool:
        return _MORE_PEOPLE.search(text) is not None

    def more_people(self, session: Session, text: str) -> TurnOutcome | None:
        """B4-fix1 F4: "Can we get more people in this boardroom": who can come, by name, with no model; the answer to
        it is `add_which`."""
        seats = set(session.floor.seats() or [])
        free = [a for a, card in REGISTRY.items() if card.spawnable and a not in seats and a not in NOT_INVITED]
        if not free:
            return self._reply(session, Classified(kind="answerable_now", by="rules"), ALL_HERE, session.run_id)
        session.asked = Asked(kind="add_which", text="|".join(free))
        names = [meet.name_of(a) for a in free[:4]]
        who = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} or {names[-1]}"
        line = f"Sure. Who would you like: {who}?"
        return self._reply(session, Classified(kind="answerable_now", by="rules"), line, session.run_id)

    def _yes_to_open(self, session: Session, text: str) -> TurnOutcome | None:
        """B4-fix1 F4: "Yes, please" to her open question, with no model to read it in time: the member whose topic it
        is takes it up; nobody's topic: he says where to start. Never "Sorry, I didn't follow that"."""
        asked = session.asked
        if not self.spec11 or asked is None or asked.kind != "open" or not session.floor.in_meeting:
            return None
        if not _YES.match(plain(text)):
            return None
        session.asked = None
        question = re.split(r"(?<=[.!])\s+", asked.text.strip())[-1]
        agent = role_cards.owner_of(question, list(session.floor.seats() or []))
        if agent is not None:
            return self.talk_to(session.id, agent, question=question)
        rules = Classified(kind="answerable_now", by="rules")
        return self._reply(session, rules, WHERE_TO_START, session.run_id)

    def add_request(self, text: str) -> str | None:
        """§11.40 (F115): the member an add request names ("Can I get the Prioritiser for this meeting?"), or None."""
        who = add_words(text)
        if not who:
            return None
        agent = self.agent_named(who)
        return agent if agent not in (None, "advisor") and agent in REGISTRY and REGISTRY[agent].spawnable else None

    def _earlier_question(self, session: Session) -> str:
        """The owner's last real question in the conversation (never a talk-to, a respond request, a command or a
        short reply): what "my previous question", "this" and "that" refer to (§11.32)."""
        record = self.meeting_record(session.id)
        turns = [s.text for s in record.talk if s.speaker == "founder"] if record is not None else []
        if not turns:
            turns = [t.text for t in session.local.recent() if t.role == "founder"]
        for said in reversed(turns[:-1] if turns else []):
            if len(said.split()) < 3 or self.respond_request(said) or self.add_request(said) or talk_target(said):
                continue
            if self.talk_request(said) is not None or boardroom.meeting_command(said) is not None:
                continue
            if _YES.match(plain(said)) or _NO.match(plain(said)) or by_rules(said) in ("backchannel", "stop"):
                continue
            return said
        return ""

    def _referred(self, session: Session, ref: str, comment: bool, agent: str | None = None) -> str:
        """§11.32: the question a respond request refers to, for the new agent to answer from the meeting record.
        B1f item 1: "what's your take on that?" is what ANOTHER agent just said (never the agent's own last line)."""
        ref = re.sub(r"^(?:to|on|about|regarding|for)\s+", "", ref.strip(" ,.?!"), flags=re.I).strip()
        # B1d item 3: the owner's question still pending (this turn or the one before) is the one to answer
        earlier = self.turn_step.pending_question(session) or self._earlier_question(session)
        points = self._points_of(session, ref)
        if points:
            named = [a for a in named_agents(ref) if a in REGISTRY and REGISTRY[a].spawnable]
            if agent and named:
                self.points_asked[session.id] = (agent, named[0])  # B1f: who was asked to answer whose points
            return points  # F175: "counter Devil's Advocate's inputs": that agent's points, to answer in substance
        if ref and not _REFERS_EARLIER.match(ref):
            return ref if ref.endswith("?") else f"{ref[0].upper()}{ref[1:]}?"  # "hiring 3 people"
        last = next(
            (s for s in reversed(session.floor.said) if s[0] not in (HOST_AGENT, "advisor", agent) and _point(s[1])),
            None,
        )
        if last is not None:
            last = (last[0], _substance(last[1]))  # B1f: what was said, never the recap's own words around it
        if comment and last is not None:
            what = meet.the(meet.name_of(last[0]))
            point = f'What do you make of what {what} just said: "{last[1]}"?'
            # B1f: the owner's question first, the point to answer last (what the agent responds to)
            return f"The question was: {earlier} {point}" if earlier else point
        if last is not None and agent and self.points_asked.get(session.id) == (last[0], agent):
            # B1f (13 Dec): "I want Financial Analyst to respond." right after the Devil's Advocate was asked for its
            # input on his points: he responds to that input (G38: otherwise the owner's earlier question, as before)
            what = meet.the(meet.name_of(last[0]))
            return f'Respond to what {what} just said on your points: "{last[1]}"'
        return earlier or (f'What do you make of "{last[1]}"?' if last is not None else "What is your view?")

    def _points_of(self, session: Session, ref: str) -> str:
        """F175 (fix round 11): a reference to another agent's points ("Devil's Advocate's inputs", "what the Financial
        Analyst said"): the question, with those points as they were said in the meeting. "": not such a reference."""
        named = [a for a in named_agents(ref) if a in REGISTRY and REGISTRY[a].spawnable]
        if len(named) != 1:
            return ""
        agent = named[0]
        record = session.record or self._thread_record(session)
        said = [x for x in (record.said_by(agent) if record is not None else []) if _point(x)]
        said = said or [t for who, t in session.floor.said if who == agent and _point(t)]
        name = meet.the(meet.name_of(agent))
        if not said:
            return f"Respond to {name}'s points in this meeting, in substance."
        quoted = " ".join(dict.fromkeys(_substance(x) for x in said[-2:]))
        return f'Respond to {name}\'s points, in substance: "{quoted}"'

    # --- F150: what she is doing lives in app state ------------------------------------------------------------------
    def _explain_owner(self, session: Session, text: str) -> tuple[str, str] | None:
        """(agent, topic) for "Can somebody explain more about the runway?" in the boardroom: the agent whose role
        card owns the topic, seated or not (§11.36 brings an absent one in). None: not such a request."""
        if not self.spec11:
            return None
        topic = explain_request(text)
        if topic is None:
            return None
        floor = session.floor
        if not (floor.in_meeting or session.talking_to):
            return None
        seats = list(floor.seats() or [])
        roster = [a for a in REGISTRY if a not in ("planner", "advisor") and REGISTRY[a].spawnable]
        agent = role_cards.owner_of(topic, seats) or role_cards.owner_of(topic, roster)
        return (agent, topic) if agent is not None else None

    def _continue_target(self, session: Session, text: str) -> str | None:
        """F163: the agent a "continue" or "go on" is for: the one named with it, else the one being talked to.
        None: not such a turn (a plain "continue" with the Advisor resumes her agenda, as before)."""
        if not self.spec11:
            return None
        said = text.strip().replace("\u2019", "'")
        if not CONTINUE_WORDS.search(said) or len(said.split()) > 12:
            return None
        named = [a for a in named_agents(said) if a in REGISTRY and REGISTRY[a].spawnable]
        if len(named) == 1:
            return named[0]
        if named:
            return None
        agent = session.talking_to
        if MEETING_WORDS.search(said):
            return None  # "go on with the meeting", "back to the team": the Advisor's agenda resumes (F135)
        if agent and agent != "advisor" and agent in REGISTRY and RESUME.match(plain(said).replace("\u2019", "'")):
            return agent
        return None

    def _continue_agent(self, session: Session, text: str) -> TurnOutcome | None:
        agent = self._continue_target(session, text)
        if agent is None:
            return None
        session.asked = None
        earlier = self._latest_question(session, before_this=True)
        question = f"{CONTINUE_ASK} {earlier}".strip() if earlier else CONTINUE_ASK
        logger.info("Continue: {} goes on", agent)
        if session.talking_to == agent:
            return self._ask_one(session, question)  # already with that agent: no hand-over line again
        return self.talk_to(session.id, agent, question=question)

    def _explain(self, session: Session, text: str) -> TurnOutcome | None:
        """F150 (b): the topic goes straight to its agent, with no "Does that sound good?" in between."""
        found = self._explain_owner(session, text)
        if found is None:
            return None
        agent, topic = found
        session.asked = None  # the owner chose what happens next: an older question of hers is over
        logger.info("Explain request: {} goes to {}", topic, agent)
        return self.talk_to(session.id, agent, question=f"Can you explain more about {topic}?")

    def _her_question(self, session: Session, reply: str, text: str) -> None:
        """F150 (a, c): a reply of hers that asks the owner something becomes her one open question, replacing any
        earlier one, so a yes answers it, whichever model takes the next turn. An offer of one agent is kept with the
        owner's question, so the yes hands that question to that agent."""
        if "?" not in reply:
            return
        agent = offered_agent(reply)
        if agent is not None and agent in REGISTRY and REGISTRY[agent].spawnable:
            question = text.strip() if len(text.split()) > 2 else self._latest_question(session)
            session.asked = Asked(kind="offer", ref=agent, text=question)
        else:
            session.asked = Asked(kind="open", text=reply.strip())

    def _offer_answered(self, session: Session, asked: Asked, text: str) -> TurnOutcome | None:
        yes = self._yes_no(asked, text)
        if yes is None:
            return None  # not an answer: the turn is taken as itself
        if not yes:
            return self._reply(session, Classified(kind="answerable_now", by="rules"), "Okay.", session.run_id)
        return self.talk_to(session.id, asked.ref, question=asked.text)

    def _agent_task(self, session: Session, text: str) -> TurnOutcome | None:
        """F175: a sentence of the turn that gives one agent a task ("I want Regulatory & Tax to counter Devil's
        Advocate's inputs"): that agent answers it (no hand-over line if it already has the floor). None: none."""
        for sentence in _SENTENCES.split(text.strip()):
            request = self.respond_request(sentence)
            if request is None:
                continue
            agent, ref, comment = request
            question = self._referred(session, ref, comment, agent)
            session.asked = None
            if session.floor.talking_to == agent:
                return self._ask_one(session, question)
            return self.talk_to(session.id, agent, question=question)
        return None

    def _respond(self, session: Session, text: str) -> TurnOutcome | None:
        """§11.32: a hand-over to answer an earlier question, from any state: the current agent stops at once, the
        Advisor says "Sure, I'll hand over to <agent>.", and the new agent answers the question referred to."""
        if not self.spec11:
            return None
        request = self.respond_request(text)
        if request is None:
            return None
        agent, ref, comment = request
        question = self._referred(session, ref, comment, agent)
        if not (self._pending_agreement(self._running(session)) and not separate(text)):
            session.asked = None  # whatever was being asked is over: the owner chose who speaks
        return self.talk_to(session.id, agent, question=question, apart=separate(text))

    def _add_member_now(self, session: Session, agent: str) -> TurnOutcome:
        """§11.40 in an open meeting: the member joins the table with one line, and has the floor."""
        floor = session.floor
        seats = floor.seats() or []
        running = self._running(session)
        self._drop_previous(session, running, agent)
        session.asked = None
        rules = Classified(kind="answerable_now", by="rules")
        if agent in seats:
            # B3 0.3: seated already: never "Sure, I'll hand over to <role>."; they are here and have the floor
            still = floor.talking_to == agent
            floor.tap(agent)
            outcome = self._reply(session, rules, here_line(agent, still), session.run_id)
            return outcome.model_copy(update={"talking_to": agent})
        floor.add_member(agent)
        floor.tap(agent)
        return self._hand_in(session, agent, self.turn_step.pending_question(session) if self.spec11 else "")

    def _hand_in(self, session: Session, agent: str, question: str, paused: bool = False) -> TurnOutcome:
        """B2 A1 (founder rule, 13 Dec): one synchronised hand-in, from the floor's roster (the agent is seated and
        has the floor before this is called). The Advisor says the agent is joining; the voice says "<Name>, the
        <role>, has joined." when it is ready, and the new seat lights with that line; the owner's pending question
        is answered by the agent, never asked again. Never "not at the table" for an agent seated or joining."""
        rules = Classified(kind="answerable_now", by="rules")
        reply = not_at_table(agent)
        reply = f"{reply} {boardroom.PAUSED}" if paused else reply
        joined = joined_line(agent)
        # B4-fix1 F13 (founder, 26 Dec: "I want to speak to Market Scout with others present" brought Leo in, and Emma
        # spoke next): with no question waiting, the newcomer speaks as they sit down
        opening = "" if question else meet.talk_opening(agent)
        update: dict[str, Any] = {"talking_to": agent, "go_to": None, "opening": opening, "joined": joined}
        if question:
            asked = self._ask_one(session, question)
            session.local.add("lane", reply)
            self._say(session, joined, kind="talk", speaker=HOST_AGENT)
            return asked.model_copy(update={**update, "reply": reply, "kind": "answerable_now"})
        outcome = self._reply(session, rules, reply, session.run_id)
        self._say(session, joined, kind="talk", speaker=HOST_AGENT)
        self._say(session, opening, kind="talk", speaker=agent)
        return outcome.model_copy(update=update)

    def _add_member(self, session: Session, text: str) -> TurnOutcome | None:
        """§11.40: "Can I get the Prioritiser for this meeting?" during the discussion: the current speaker stops at the
        end of the sentence, the member joins the table with one line, and has the floor. Outside a meeting it is not
        this (before the meeting, "Add the Prioritiser" answers "Anyone else, or fewer?")."""
        if not self.spec11:
            return None
        agent = self.add_request(text)
        if agent is None:
            return None
        return self.add_anywhere(session, agent)

    def _talk_to(self, session: Session, text: str, named: str = "") -> TurnOutcome | None:
        """ "I just want to speak to the Financial Analyst" (brief item 3): only that agent comes, says hello in its
        own role, and answers what the founder asks next, as itself. A talk request is never a decision. §11.16: any
        phrasing, from any state (a one-to-one included); a question in the same breath is answered by that agent."""
        request = self.talk_request(without_separate(text)) if self.spec11 else None
        if request is None and named and named in REGISTRY:
            request = (named, "")  # a first name (B2) or a tap: the step named the agent
        if request is None:
            who = talk_target(text)
            agent = self.agent_named(who) if who else None
            request = (agent, "") if agent is not None else None
        if request is None:
            return None
        agent, question = request
        apart = separate(text)
        bare = BARE_TALK.match(text.strip().replace("\u2019", "'"))
        same = bare is not None and self.agent_named(bare["who"]) == agent
        if self.spec11 and agent == session.floor.talking_to and not question and same:
            # B1c item 3: "I want to speak to Prioritiser." right after "Prioritiser here.": it already has the floor;
            # one short line gives it to the owner (never silence, never a second hand-over)
            return self._listening(session, agent)
        if self.spec11 and agent == session.floor.talking_to and not question:
            # F178: "Now I want Devil's Advocate to give me an input on that." while talking to it: it answers the turn
            question = text if not talk_target(text) else CONTINUE_ASK
        if self.spec11 and not question and not apart and session.floor.in_meeting and self.turn_step.name_alone(text):
            # B3-fix item 6 (15 Dec): "Victor." alone in an open meeting: he answers the question that is open (the
            # owner's own pending one is taken first in `_talk_to_agent`), never with a question of his own
            question = self.turn_step.pending_question(session) or self._open_question(session)
        return self.talk_to(session.id, agent, question=question, apart=apart)

    def _listening(self, session: Session, agent: str) -> TurnOutcome:
        """B1c item 3: the owner asks for the agent who already has the floor: one short line, the floor stays with it
        (never the same line twice in a row)."""
        name = meet.name_of(agent)
        line = f"Go ahead, {name}'s listening."
        if any(said.text == line for said in session.situation.lines[-4:]):
            line = f"{name} is still with you. Go ahead."
        outcome = self._reply(session, Classified(kind="answerable_now", by="rules"), line, session.run_id)
        return outcome.model_copy(update={"talking_to": agent, "seated_already": True})

    def _seat_turn(self, session: Session, text: str) -> TurnOutcome | None:
        """§11.15: "Bring the others back" (and its other phrasings) restores the members missing from the table, with
        no re-introductions; "add X" / "drop X" during a meeting change the seats. Nothing else changes them."""
        if not self.spec11:
            return None
        floor = session.floor
        rules = Classified(kind="answerable_now", by="rules")
        if boardroom.BRING_BACK.search(text) and not thinking_of(text) and talk_target(text) is None:
            was = floor.talking_to
            if floor.seats() is None:
                outcome = self._reply(session, rules, boardroom.ALL_SEATED, session.run_id)
            else:
                floor.restore()
                floor.back()  # the one-to-one ends: everyone is in the conversation again
                outcome = self._reply(session, rules, boardroom.BACK_AT_TABLE, session.run_id)
            return outcome.model_copy(update={"talking_to": "advisor"}) if was else outcome
        change = boardroom.SEAT_CHANGE.match(text.strip()) if floor.seats() is not None else None
        agent = self.agent_named(change["who"]) if change else None
        if change is None or agent is None or agent == "advisor":
            return None
        name = meet.the(meet.name_of(agent))
        if change["act"].lower() in ("add", "bring in", "invite"):
            floor.add_member(agent)
            reply = f"Okay, {name} joins the table."
        else:
            floor.remove_member(agent)
            reply = f"Okay, {name} leaves the table."
        return self._reply(session, rules, reply[0:1].upper() + reply[1:], session.run_id)

    def talk_to(self, session_id: str, agent: str, *, question: str = "", apart: bool = False) -> TurnOutcome:
        """Talk to one agent (a face tapped, or its name said). "advisor": back to the Advisor and the whole team.
        `apart`: the owner asked for a separate one-to-one ("separately", "privately", "in another room")."""
        session = self.session(session_id)
        outcome = self._topic(session, self._seated(session, self._talk_to_agent(session, agent, question, apart)))
        if session.begun is not None:
            return outcome  # inside an owner turn: the turn step writes the record when the turn is taken
        sit = self.turn_step.write(session, f"tap:{agent}")  # B1: a face tapped is a talk-to rule of the turn step
        update = {"seats": list(sit.seats), "situation": self.turn_step.brief(sit)}
        return outcome.model_copy(update={**update, "selected": self.turn_step.selected(session)})

    def _topic(self, session: Session, outcome: TurnOutcome) -> TurnOutcome:
        """F179: a one-to-one outcome names the decision it carries, so the table's topic is that decision (never
        "Your next decision" right after the meeting on it)."""
        if not self.spec11 or outcome.talking_to in (None, "advisor") or outcome.topic:
            return outcome
        topic = self.decision_topic(session.id)
        return outcome.model_copy(update={"topic": topic}) if topic else outcome

    def _talk_to_agent(self, session: Session, agent: str, question: str, apart: bool = False) -> TurnOutcome:
        rules = Classified(kind="answerable_now", by="rules")
        # B1f item 1: the owner's own move (a face tapped, a name said): an answer still coming from someone else is
        # for nobody now (the agent named gets the floor; "advisor": back to her)
        session.floor.owner_moved(agent if agent in REGISTRY and REGISTRY[agent].spawnable else HOST_AGENT)
        if agent == "advisor" or agent not in REGISTRY or not REGISTRY[agent].spawnable:
            session.floor.back()
            pending = session.floor.pending
            if pending is not None and pending.paused and not self._active(session):
                # F55: back with her, the paused decision's team is proposed again, and again waits for a yes.
                outcome = self._agree(session, pending.question, accepted=pending.accepted, back=True)
                reply = "Sure, I'm back. Let's pick up the decision." if pending.accepted else "Sure, I'm back."
                outcome = outcome.model_copy(update={"reply": reply})
                session.local.add("lane", outcome.reply)
                return outcome.model_copy(update={"talking_to": "advisor", "kind": "answerable_now"})
            if session.floor.in_meeting:
                # B3-fix3 item 3: in an open meeting her floor is the table's, never Home's "Sure, I'm back."
                return self._reply(session, rules, MEETING_HERE, session.run_id)
            outcome = self._reply(session, rules, meet.BACK_TO_ADVISOR, session.run_id)
            return outcome.model_copy(update={"talking_to": "advisor"})
        running = self._running(session)
        paused = self._pending_agreement(running)
        own_question = question  # the question said in this turn ("" when the owner only gave the floor)
        if self.spec11 and not question and session.begun is not None:
            # B1d item 3: given the floor with the owner's question pending, the agent answers it (never "<Agent> here.
            # Which numbers shall we look at?")
            question = self.turn_step.pending_question(session)
        coming = self._answer_coming(agent) if self.spec11 and not apart else None
        if coming is not None and own_question and _words(own_question) != _words(str(coming.message or "")):
            coming = None  # a new question of the owner's: asked as itself
        if coming is not None:
            # B1e item 8: "I want Financial Analyst to respond" while his answer to the owner's question is still being
            # made: he has the floor and that answer follows (never "Financial Analyst here. Which numbers shall we
            # look at?" with the question still open; no second run)
            if session.floor.talking_to != agent:
                session.floor.talk_to(agent, handed=session.floor.pending is not None)
            return self._reply(session, rules, "", session.run_id).model_copy(update={"talking_to": agent})
        if self.spec11 and paused and not apart and (session.floor.in_meeting or session.in_boardroom):
            # B1d item 1: naming an agent at the table gives it the floor THERE: it answers at the table, the team
            # proposed stays proposed (never "I'll hold the decision until you're back with me", never a one-to-one)
            return self._at_the_table(session, agent, question, running)
        if self.spec11 and not paused and session.floor.talking_to == agent:
            # F173, F178 (fix round 11): the agent already has the floor: no hand-over line, no re-introduction, no
            # "Let's go to the boardroom"; the agent answers (a face tapped again with no question: nothing to say).
            if question:
                return self._held_answer(session, question)
            return self._reply(session, rules, "", session.run_id).model_copy(update={"talking_to": agent})
        table = session.floor.seats() or []
        if self.spec11 and question and not paused and not apart and session.floor.in_meeting and agent in table:
            # B1e item 1: in an open meeting a seated agent named with a question (or with the owner's question
            # pending) answers it AT THE TABLE: the Advisor chairs and gives the floor without a hand-over line, never
            # a one-to-one; the meeting stays open around it
            self._drop_previous(session, running, agent)
            # the owner's own choice (not her hand-over): the agent keeps the floor for a follow-up and the agenda waits
            # for the quiet after its answer (F135); "handed" only keeps a proposal waiting from being paused
            session.floor.talk_to(agent, handed=session.floor.pending is not None)
            answered = self._held_answer(session, question)
            return answered.model_copy(update={"talking_to": agent, "reply": "", "kind": "answerable_now"})
        if paused:
            assert running is not None
            self._drop_proposal(session, running, keep=True)  # F55: the face tapped (or the name said) pauses it
        if self.spec11:
            rejoin = not session.floor.in_meeting and agent in (self.turn_step.tables.get(session.id) or [])
            self._drop_previous(session, running, agent)
            meeting = session.floor.in_meeting
            # B4b (A2): on a continued thread the seated agents were introduced before: no "Market Scout here. …" again
            again = meeting and bool(session.reopened) and session.reopened == session.thread_id
            rejoin = rejoin or (again and agent in (session.floor.seats() or []))
            # §11.36 (F111): an agent who is not at the table is brought in: its seat appears, it says one line, and it
            # answers in its own voice. Never the Advisor speaking as that agent.
            seats = session.floor.seats()
            shown = self.shown_seated(session, agent)  # B3 0.3: as the screen shows it before the floor moves
            absent = meeting and seats is not None and agent not in seats and session.floor.add_member(agent)
            # §11.5: the owner's choice always wins, even over raised hands. §11.3: the boardroom is the meeting room.
            # §11.16: whatever the phrasing and whoever held the floor, "Sure, I'll hand over to <agent>." first.
            session.floor.tap(agent)
            # F174: a team at the table, or the owner's screen already in the boardroom: no "Let's go to the boardroom"
            seated = (seats is not None and bool(session.floor.team)) or session.in_boardroom
            if absent:
                return self._hand_in(session, agent, question, paused=paused)  # B2 A1: one hand-in
            if not meeting and session.in_boardroom and not shown:
                # B3 0.3: in the boardroom an agent who is not seated joins through the B2 hand-in ("<Name>, the
                # <role>, is joining us." / "has joined."), never "Sure, I'll hand over to <role>."
                table = [a for a in (self.turn_step.tables.get(session.id) or []) if a != agent]
                self.turn_step.tables[session.id] = [*table, agent]
                return self._hand_in(session, agent, question, paused=paused)
            if meeting or session.in_boardroom:
                reply = ""  # B3 0.3: seated in the boardroom: the agent just answers, no hand-over line
            elif seated:
                reply = boardroom.hand_over_to(agent)
            else:
                reply = f"{boardroom.hand_over_to(agent)} {meet.to_boardroom(agent)}"
            reply = f"{reply} {boardroom.PAUSED}".strip() if paused else reply
            opening = arrival(agent) if absent else ""
            update: dict[str, Any] = {
                "talking_to": agent,
                "go_to": None if meeting or seated else "boardroom",
                "opening": opening,
            }
            if question:
                # The question said in the same breath: that agent answers it, after the hand-over line.
                asked = self._ask_one(session, question)
                session.local.add("lane", reply)
                if opening:
                    self._say(session, opening, kind="talk", speaker=agent)
                return asked.model_copy(update={**update, "reply": reply, "kind": "answerable_now"})
            outcome = self._reply(session, rules, reply, session.run_id)
            if rejoin:  # B1b: back to an agent already at the one-to-one's table: no re-introduction, one short line
                return outcome.model_copy(update={**update, "seated_already": True, "opening": LISTENING})
            self._say(session, opening or meet.talk_opening(agent), kind="talk", speaker=agent)
            if not reply:  # B3 0.3: no hand-over line: the seated agent itself opens, in its own voice
                update["opening"] = opening or meet.talk_opening(agent)
            return outcome.model_copy(update=update)
        session.floor.talk_to(agent)  # AGENT(x); a pending proposal is paused by the floor itself
        reply = f"{meet.talk_reply(agent)} {boardroom.PAUSED}" if paused else meet.talk_reply(agent)
        outcome = self._reply(session, rules, reply, session.run_id)
        self._say(session, meet.talk_opening(agent), kind="talk", speaker=agent)
        return outcome.model_copy(update={"talking_to": agent})

    def _open_question(self, session: Session) -> str:
        """B3-fix item 6: the question open in the meeting (its objective), when no question of the owner's waits."""
        objective = (session.floor.objective or "").strip().rstrip("?.")
        return f"What's your view on this: {objective}?" if objective else "What's your view?"

    def _at_the_table(self, session: Session, agent: str, question: str, running: RunContext | None) -> TurnOutcome:
        """B1d item 1: the agent named answers at the table while a team proposed waits for the owner's yes: the
        proposal is kept (its question still open), the floor is the agent's, and its answer runs beside it."""
        rules = Classified(kind="answerable_now", by="rules")
        shown = self.shown_seated(session, agent)
        session.floor.talk_to(agent, handed=True)  # handed: the proposal waiting is not paused
        reply = "" if session.floor.in_meeting else boardroom.hand_over_to(agent)
        if session.in_boardroom and not session.floor.in_meeting:
            # B3 0.3: in the boardroom a seated agent just answers; one not seated joins (the B2 hand-in lines)
            reply = "" if shown else not_at_table(agent)
            if not shown:
                self._say(session, joined_line(agent), kind="talk", speaker=HOST_AGENT)
        if question and running is not None:
            outcome = self._beside_team(session, running, question)
            return outcome.model_copy(update={"reply": reply, "talking_to": agent, "kind": "answerable_now"})
        if not reply and not session.in_boardroom:
            reply = boardroom.hand_over_to(agent)
        outcome = self._reply(session, rules, reply, session.run_id)
        self._say(session, meet.talk_opening(agent), kind="talk", speaker=agent)
        if not reply:  # B3 0.3: no hand-over line: the agent itself opens, in its own voice
            return outcome.model_copy(update={"talking_to": agent, "opening": meet.talk_opening(agent)})
        return outcome.model_copy(update={"talking_to": agent})

    def shown_seated(self, session: Session, agent: str) -> bool:
        """B3 0.3: the agent sits at the table as the screen shows it: the meeting's roster, else the team proposed,
        else the one-to-one's table; the room at rest seats everyone."""
        roster = session.floor.seats()
        if roster is not None:
            return agent in roster
        proposed = self.proposed_team(session)
        if proposed:
            return agent in proposed
        table = self.turn_step.tables.get(session.id) or ([session.floor.agent] if session.floor.talking_to else [])
        return agent in table if table else True

    def _answer_coming(self, agent: str) -> RunContext | None:
        """B1e item 8: the agent's own answer to an owner's question, still being made (its latest one-to-one run)."""
        runs = [r for r in self.orchestrator.runs.values() if getattr(r, "solo", None) == agent and r.message]
        latest = runs[-1] if runs else None
        if latest is None or latest.task is None or latest.task.done() or getattr(latest, "cancel_requested", False):
            return None
        return latest

    def _drop_previous(self, session: Session, running: RunContext | None, agent: str) -> None:
        """§11.16: "Never the previous agent." The answer the agent who held the floor is still preparing (a
        one-to-one run, or one beside the team) ends without a word when the owner turns to someone else."""
        previous = session.floor.talking_to
        task = running.task if running is not None else None
        if running is not None and running.solo and running.solo != agent and task is not None and not task.done():
            session.superseded.add(running.run_id)
            self.orchestrator.cancel(running.run_id)
        if previous and previous != agent:
            beside = session.beside.pop(previous, None)
            run = self.orchestrator.runs.get(beside) if beside else None
            if run is not None and run.task is not None and not run.task.done():
                session.superseded.add(run.run_id)
                self.orchestrator.cancel(run.run_id)

    def _working_in(self, run: RunContext) -> set[str]:
        """The agent types of `run`'s team that have started and not yet finished."""
        kinds = {i.id: i.type for i in (run.plan.team if run.plan is not None else [])}
        history = self.bus.history(run.run_id)
        started = {e.agent_id for e in history if e.type == "agent.spawned"}
        ended = {e.agent_id for e in history if e.type == "agent.done"}
        return {kinds.get(a or "", "") for a in started - ended} - {""}

    def _beside_team(self, session: Session, team: RunContext, text: str) -> TurnOutcome:
        """§5: the one agent answers now, beside the team's run, which stays the session's run (the queue, the
        stop question and the team's own answer are unchanged). Its earlier answer still going is replaced."""
        agent = session.floor.agent or "advisor"
        rules = Classified(kind="answerable_now", by="rules")
        if agent in self._working_in(team):
            self._say(session, BUSY, kind="busy", speaker=agent)
            outcome = self._reply(session, rules, "", team.run_id)
            return outcome.model_copy(update={"talking_to": agent})
        earlier = session.beside.pop(agent, None)
        run = self.orchestrator.runs.get(earlier) if earlier else None
        if run is not None and run.task is not None and not run.task.done():
            session.superseded.add(run.run_id)
            self.orchestrator.cancel(run.run_id)
        asked, more = session.asked, session.more
        outcome = self._ask_one(session, text)
        session.run_id, session.asked, session.more = team.run_id, asked, more  # the team's run stays the session's
        if outcome.run_id:
            session.beside[agent] = outcome.run_id
        return outcome

    def not_for_the_agent(self, session: Session, said: str) -> bool:
        """F178, B1: a turn in a one-to-one that a rule gives to someone else: the Advisor (her name, a command of hers,
        a safety word, leaving, "bring the others back", an unnamed talk-to, a plain yes or "go on"), another agent
        named, or an explanation whose topic another agent owns (F150)."""
        words = plain(said)
        if boardroom.to_advisor(said) is not None or boardroom.meeting_command(said) is not None:
            return True
        if safety(said) is not None or is_leave(said) or boardroom.BRING_BACK.search(said) or unnamed_talk(said):
            return True
        if session.floor.handed and glossary.term_asked(said) is not None:
            return True  # F135: "What does runway mean?" to an agent the agenda gave the floor: hers (`_define`)
        if _YES.match(words) or BARE_YES.match(words) or RESUME.match(words):
            return True  # a plain yes or "go on" has its own rules (her question, F163's continue)
        agent = session.floor.talking_to
        named = [a for a in named_agents(said) if a in REGISTRY and REGISTRY[a].spawnable]
        if any(a != agent and addressed_to(said, a) for a in named):
            return True  # the owner turns to someone else (B1d item 4: a name only mentioned keeps the floor)
        found = self._explain_owner(session, said) if not named else None
        return found is not None and found[0] != agent  # F150: "Explain the runway" goes to the agent who owns it

    # --- B1c item 1: no owner turn left in silence (the turn step's watchdog) ---------------------------------------
    def hold_line(self, session: Session) -> str:
        """No answer out after `hold_s` (6 s): one short holding line, said at once (a lane event; the voice says it
        only into silence, B1e item 4). Never the same one as just said; at most one per owner turn."""
        if self.for_an_agent(session) is not None:
            return ""  # B2 A2: never hers for a question addressed to an agent; it says its own (`_agent_watch`)
        if not self.may_hold(session):
            return ""
        line = self.hold_text(session)
        if not session.quiet:
            self._emit(session, "narration", text=line, kind="hold")
            session.situation.say("advisor", line)
        return line

    def for_an_agent(self, session: Session) -> str | None:
        """B2 A2 (founder rule, 13 Dec): the agent this owner turn is addressed to (named in it, or holding the floor),
        or None when it is the Advisor's. The Advisor says no holding line over an agent's turn."""
        begun = session.begun
        rule = begun[1] if begun is not None else None
        named = rule.agent if rule is not None and rule.name in ("talk_to", "add", "rerun") else ""
        agent = named or session.floor.talking_to or ""
        return agent if agent in REGISTRY and REGISTRY[agent].spawnable else None

    def may_hold(self, session: Session) -> bool:
        """B1e item 4 (founder rule, 12 Dec): the holding line is rare: at most once per owner turn, whichever
        watchdog would say it ("One moment.", "Let me look at that…"). True takes this turn's one holding line."""
        turn = session.situation.turn
        if self._hold_turns.get(session.id) == turn:
            return False
        self._hold_turns[session.id] = turn
        return True

    def hold_text(self, session: Session) -> str:
        """The next holding line (B4-fix3 F27: varied, never the same one twice in a row). B4-fix6 D1: for a new
        question a longer one (about 3 s of speech); hers, or any but the first when an agent waits with him."""
        if self._asks_now.get(session.id):
            at = self._long_next.get(session.id, 0) % len(LONG_HOLDS)
            if at == 0 and self.for_an_agent(session) is not None:
                at = 1  # the first one speaks of "the team's view": hers alone
            self._long_next[session.id] = at + 1
            name = self.profiles.load().first_name if self.profiles is not None else ""
            return LONG_HOLDS[at].format(name=f", {name}" if name else "")
        at = self._hold_next.get(session.id, 0)
        self._hold_next[session.id] = at + 1
        name = self.profiles.load().first_name if self.profiles is not None else ""
        return HOLD_LINES[at % len(HOLD_LINES)].format(name=f", {name}" if name else "")

    def agent_limit_s(self, session: Session) -> float:
        """B1d item 5: how long an agent's own answer may take before it says it is still working on it."""
        local = session.situation.model.mode == "local" or not self._cloud_for_understanding()
        return self.turn_limit_local_s if local else self.turn_limit_cloud_s

    def new_answer(self, session_id: str, agent: str, question: str, lines: list[str]) -> list[str]:
        """B1d item 5: a new question gets a new answer, never a findings dump: table residue ("Owner: You Trade-off
        …") is never said, and the agent's findings already presented are left out when the answer has something new
        besides them. An answer that is only residue gets its own short answer (`own_answer`)."""
        session = self.session(session_id)
        decision = self.orchestrator.runs.get(session.floor.meeting or "") or self._open_decision(session)
        result = decision.result if decision is not None else None
        mine = next((a for a in getattr(result, "agents", []) or [] if a.type == agent and a.status == "done"), None)
        # its findings (what the findings round presented), never its own earlier answers to the owner: the same words
        # for a new question are its answer (B1c item 4)
        said: set[str] = {_norm(x) for x in (boardroom.statements(mine) if mine is not None else [])}
        kept: list[str] = []
        plain: list[str] = []
        for line in lines:
            parts = [x for x in re.split(r"(?<=[.!?])\s+", line.strip()) if x.strip() and not _DUMP.match(x)]
            parts = [x for x in parts if not is_waiting_line(x)]  # B4-fix7 F53: he has had his one waiting line
            fresh = [x for x in parts if not _already(_norm(x), said)]
            if fresh:
                kept.append(" ".join(fresh))
            if parts:
                plain.append(" ".join(parts))
        # the findings already said are left out when there is something new; an answer that is only a finding is
        # still the answer (never emptied); only table residue gets its own short answer
        return kept or plain or [self.own_answer(session_id, agent, question)]

    def lost_turn(self, session: Session) -> TurnOutcome:
        """The model gave no answer within the hard limit: a short plain line that keeps the thread (by rule; the
        floor, her open question and the meeting are left as they were)."""
        rules = Classified(kind="answerable_now", by="rules")
        outcome = self._reply(session, rules, self._fallback_line(session, LOST_IT), session.run_id)
        return self._seated(session, outcome)

    def kept_thread(self, session: Session, text: str, outcome: TurnOutcome) -> TurnOutcome:
        """The turn was taken with nothing to say (an empty model reply, a "none" action, a rule with no line): a plain
        yes or okay with nothing open gets "Okay. What would you like to look at next?"; anything else her plain
        line asking for it once more."""
        line = NOTHING_OPEN if by_rules(text) == "backchannel" else LOST_IT
        reply = self._reply(session, Classified(kind="answerable_now", by="rules"), self._fallback_line(session, line),
                            session.run_id)  # fmt: skip
        return outcome.model_copy(update={"reply": reply.reply, "kind": reply.kind, "classified_by": "rules"})

    @staticmethod
    def _fallback_line(session: Session, line: str) -> str:
        said = {s.text for s in session.situation.lines[-4:]}
        if line in said:
            line = {LOST_IT: "Sorry, that got lost on my side. Once more?",
                    NOTHING_OPEN: "Sure. What shall we look at?"}.get(line, line)  # fmt: skip
        return line

    def begin_turn(self, session_id: str, text: str) -> Rule | None:
        """B1: the voice begins every spoken turn in the turn step: the rule it names (the voice presents the ones that
        are the voice's to say: next steps' options, meeting the team, the close choice) and the record's turn count."""
        self._asks_now[session_id] = is_question(text)  # B4-fix6 D1: which waiting line this turn gets
        return self.turn_step.begin(self.session(session_id), text)

    def end_turn(self, session_id: str) -> dict[str, Any]:
        """B1: the voice's turn is over: the record is written; a brief of it for the screen and the simulator."""
        session = self.session(session_id)
        self._offer_now(session)
        return self.turn_step.brief(self.turn_step.end(session) if session.begun else self.turn_step.write(session, ""))

    # --- B1: the turn step's rules (design part 2.1) ---------------------------------------------------------------
    def continue_target(self, session: Session, text: str) -> str | None:
        return self._continue_target(session, text)

    def continue_meeting_rule(self, text: str) -> bool:
        return bool(self.spec11 and CONTINUE_MEETING.match(plain(text).replace("\u2019", "'")))

    def next_steps_rule(self, session: Session, text: str) -> bool:
        """F168: what `next_steps_run` takes (no side effects here): "next steps", "move on", "the options", or a yes
        to "Shall we move to options, or keep deliberating?"."""
        floor = session.floor
        if not self.spec11 or not floor.in_meeting or self._closing(session):
            return False
        asked = session.asked
        timed = asked is not None and asked.kind == "time"
        words = plain(text).replace("\u2019", "'")
        if timed and KEEP_GOING.search(words):
            return False
        yes = _YES.match(words) or BARE_YES.match(words) or meet.agrees(text)
        return bool(NEXT_STEPS.search(words) or (timed and (TO_OPTIONS.search(words) or yes)))

    def local_rule(self, session: Session, text: str) -> bool:
        return bool(self.spec11 and wants_local(text))

    def repeat_rule(self, session: Session, text: str) -> bool:
        record = self.meeting_record(session.id)
        return bool(
            self.spec11
            and record is not None
            and record.recall(text, session.floor.talking_to, self.agent_named) is not None
        )

    def yes_no_rule(self, session: Session, text: str) -> bool:
        """A yes or no her open question takes by rule. "Shall I write the memo, or keep this open?" (B1b item 7:
        answered first, by rule, on any model), an offer of one agent (F150), a plain yes to the deeper look or the
        team card (F161), and her narrow questions (stop, a number, the cost check, …). Her paraphrase of the
        decision ("Is that right?") and a question her own words asked are the understanding call's (F138)."""
        asked = session.asked
        if asked is None:
            return False
        words = plain(text)
        if asked.kind == "close_next":
            return bool(CLOSE_NEXT_WORDS.search(words))
        if asked.kind == "offer":
            return self._yes_no(asked, text) is not None
        if asked.kind in ("team", "deeper", "resume"):
            pick_up = asked.kind == "deeper" and narrow.TAKE_UP.match(
                text.strip().replace("\u2019", "'")
            )  # B4-fix3 F18
            # B4-fix7 F51: "That's fine." too: his consent never hangs on a model's reading of it
            return bool(_YES.match(words) or pick_up or meet.consents(text, self.agent_named))
        if asked.kind in ("intent", "open"):
            return False
        return self._yes_no(asked, text) is not None or meet.agrees(text) or bool(DROP_IT.match(words))

    def proposed_team(self, session: Session) -> list[str]:
        """B1: the team proposed and waiting for the owner's yes (the record seats it; the screen draws it)."""
        running = self._running(session)
        if running is None or running.plan is None or not self._pending_agreement(running):
            return []
        team = [i.type for i in running.plan.team if i.type != "planner"]
        return team if len(team) >= 2 else []

    # --- B3 Part 0 (founder retests of PR #27, 14 Dec evening) ----------------------------------------------------
    def no_such_member(self, session: Session, role: str) -> TurnOutcome:
        """0.1: "Is there a political analyst in Dubai who can also participate?": no such agent. One line, the closest
        agents by role card, and "Leo" (or "Arjun") then brings that one in (`add_which`). Never "Who would you like to
        hear from?", never an amendment, never "didn't follow"."""
        pair = room.closest(role)
        again = session.asked is not None and session.asked.kind == "add_which" and session.asked.ref == role
        session.asked = Asked(kind="add_which", ref=role, text="|".join(pair))
        line = room.no_such_line(role, again=again)  # asked again: said differently, never the same line twice
        return self._reply(session, Classified(kind="answerable_now", by="rules"), line, None)

    # --- B4-fix3 F22, F26: who is on the team, and who his question is for ----------------------------------------
    def member_question(self, session: Session, text: str) -> str | None:
        """ "Is Arjun around?", "Who is Priya?", "Where is Emma?": "<agent>:<here|who>" for a member of the team,
        seated or not. None: not such a question, nobody of ours, or "Where is Priya?" with Priya seated."""
        asked = team_names.member_asked(text)
        if asked is None:
            return None
        said, how = asked
        if said.lower() in _PLAIN_WORDS:
            return None
        agent = first_named(said) or self.agent_named(said)
        if agent is None or (agent != HOST_AGENT and not (agent in REGISTRY and REGISTRY[agent].spawnable)):
            return None
        seated = agent in (session.floor.seats() or [])
        if seated and how == "here" and room.where_is(text):
            return None
        return f"{agent}:{how}"

    def member_line(self, session: Session, agent: str, how: str = "here") -> str:
        """Who a member is and where, from the team list and the seats: "Arjun covers rules and tax; not at the table
        yet. Shall I bring Arjun in?"."""
        if agent == HOST_AGENT:
            me = first_name(HOST_AGENT)
            return f"That's me: {me}, your Advisor." if how == "who" and me else "Yes, I'm here."
        first = first_name(agent) or meet.name_of(agent)
        role = meet.the(meet.name_of(agent))
        does = room.COVERS.get(agent, "")
        is_ = f"{first}, {role}, covers {does}" if does else f"{first} is {role}"
        seats = session.floor.seats()
        if agent in (seats or []) or session.floor.talking_to == agent:
            return f"{is_}, and is at the table with us." if how == "who" else f"Yes, {first} is at the table with us."
        lead = "" if how == "who" else "Yes. "
        return f"{lead}{is_}. {first} isn't at the table yet; shall I bring {first} in?"

    def member_turn(self, session: Session, agent: str, how: str) -> TurnOutcome:
        line = self.member_line(session, agent, how)
        if line.endswith("in?"):
            session.asked = Asked(kind="add_which", text=agent)  # "Yes" (or the name) brings that one in
        return self._reply(session, Classified(kind="answerable_now", by="rules"), line, session.run_id)

    def right_names(self, session_id: str, speaker: str, line: str, *, exact: bool = False) -> str:
        """The last check of a line before it is said (F22, F26): never "I don't have anyone named Arjun on the team" or
        "I'm not sure who Priya is", and a point credited to the one who made it."""
        session = self.sessions.get(session_id)
        if session is None or not self.spec11 or not line.strip():
            return line
        denied = team_names.denied_member(line)
        if denied is not None and (denied[1] == "team" or denied[0] in self.turn_step.seats(session)):
            logger.info("Not said (a member of the team denied): {!r}", line)
            return self.member_line(session, denied[0], "who") if speaker == HOST_AGENT else ""
        if speaker == HOST_AGENT and _GO_ON_ASK.search(line) and "We've used about" not in line:
            state = self.work_state(session)  # F28 (31 Dec): "This is going to take a while, should we continue?"
            if state:
                logger.info("Not said (the team is still working): {!r}", line)
                return state
        line = line if exact else same_months(no_cents(line))  # F24, B4-fix5 F41
        record = self.meeting_record(session.id)
        if record is None:
            return line
        role = part_time_role(record.objective)
        if role and not re.search(r"(?i)part[\s-]time|fractional", line):
            # F24: her recap called it "a full-time CFO"; the question is about a part-time one
            line = re.sub(
                rf"(?i)\bfull[\s-]time(?=\s+{re.escape(role.split(' ', 1)[-1])}\b)",
                lambda m: "Part-time" if m.group(0)[0].isupper() else "part-time",
                line,
            )
        talk = [(t.speaker, t.text) for t in record.talk] + list(record.challenge)
        talk += [(a, f.text) for a, found in record.findings.items() for f in found]
        return team_names.right_credit(line, talk)

    def asking(self, session: Session, text: str) -> str | None:
        """F26: "Park it and start this one. I'm asking Priya.": the agent his question was meant for, or None."""
        who = team_names.asked_of(text)
        named = self._named_first(who) if who else None
        if named is None or named[0] == HOST_AGENT or named[1].lower().startswith("to "):
            return None  # "I asked Priya to send it" is no question of his to her
        agent = named[0]
        return agent if agent in REGISTRY and REGISTRY[agent].spawnable else None

    def asking_turn(self, session: Session, agent: str, text: str) -> TurnOutcome:
        """The question that went elsewhere is put to the agent he meant. Nothing is parked and no thread is made."""
        asked, session.asked = session.asked, None
        own = next((s.strip() for s in _SENTENCES.split(text) if s.strip().endswith("?")), "")
        question = own or (asked.text if asked is not None and asked.kind in ("new_question", "thread") else "")
        question = question or str(session.owner_question or "") or self._latest_question(session, before_this=True)
        return self.talk_to(session.id, agent, question=question)

    def new_topic(self, session: Session, text: str) -> bool:
        """F18, a fixed rule (B4-fix4: on Home, in a one-to-one, and with a question of hers still open too): "This is
        something which came up to my mind now", "It's a new idea", "I have a different question. Should we …?": another
        subject. In a meeting "Take that up" is also the decision he has just raised beside it."""
        said = text.strip().replace("\u2019", "'")
        kind = session.asked.kind if session.asked is not None else ""
        if kind in _HIS_ANSWER_FIRST or (kind in ("pick_thread", "thread") and not session.floor.in_meeting):
            return False  # "Pick that up, or is this new?" reads "new" itself (`narrow_answer`)
        if session.floor.in_meeting and narrow.TAKE_UP.match(said):
            # with her "Shall we start there?" still open, only a decision raised after it (his turn just before)
            return bool(self._raised_beside(session, last=1 if kind == "open_item" else 4))
        lead, own = self._new_with_question(said)
        return narrow.new_subject(lead if own else said)

    @staticmethod
    def _new_with_question(said: str) -> tuple[str, str]:
        """ "I have a different question. Should we raise our prices?" -> (its lead, the decision), or ("", "")."""
        lead, _, own = said.partition(". ")
        return (lead, clean(own)) if own and clean(own) else ("", "")

    def _raised_beside(self, session: Session, last: int = 4) -> str:
        """The decision he raised in his `last` few turns, when it is not the one at the table ("": none)."""
        founder = [t.text.strip() for t in session.local.recent() if t.role == "founder"]
        founder = [q for q in founder if not (narrow.new_subject(q) or narrow.TAKE_UP.match(q))]  # this turn itself
        question = next((q for q in reversed(founder[-last:]) if q.endswith("?") and len(q.split()) > 2), "")
        question = clean(question) if question else ""
        record = self.meeting_record(session.id)
        if question and record is not None and self._same_topic(question, record.objective):
            return ""
        return question

    @staticmethod
    def _same_topic(question: str, other: str) -> bool:
        return title_key(short_title(question)) == title_key(short_title(other))

    def new_topic_turn(self, session: Session, text: str) -> TurnOutcome | None:
        """The question he just asked was a new discussion: the meeting is kept open and the new one starts on its own
        thread. With no question of his before it, she asks what it is."""
        asked = session.asked if session.asked is not None and session.asked.kind == "new_question" else None
        _lead, own = self._new_with_question(text.strip().replace("\u2019", "'"))
        question = own or (asked.text if asked is not None else self._raised_beside(session))
        rules = Classified(kind="answerable_now", by="rules")
        before, session.asked = session.asked, None
        if not question:
            return self._reply(session, rules, "Sure. What's on your mind?", session.run_id)
        if not session.floor.in_meeting:
            running = self._running(session)
            proposed = running.message if running is not None and self._pending_agreement(running) else ""
            if proposed and self._same_topic(proposed, question):
                session.asked = before  # already its own discussion: her offer of the team stands
                line = "Yes, that's its own discussion. Shall I bring the team in on it?"
                return self._reply(session, rules, line, session.run_id)
            if session.floor.talking_to:
                session.floor.back()
            return self._new_with(session, question, [])
        session.thread_new.add(_words(question))  # he said it is new: she doesn't ask "pick that up, or is this new?"
        asked = Asked(kind="new_question", ref=session.floor.meeting or "", text=question)
        return self._new_question_answered(session, asked, "Park it and start this one")

    def her_view(self, session: Session) -> str:
        """F26: "Meera, what do you think?": her view on the topic at the table, from the meeting's record and the
        code's figures, never a new thread and never "pick up or new?". "": nothing on record to have a view on."""
        record = self.meeting_record(session.id) if session.floor.in_meeting else None
        if record is None:
            thread = self.thread_of(session)
            if thread is None or not thread.stands or thread.status in ("decided", "dropped"):
                return ""
            about = boardroom.topic_words(thread.question) if thread.question else ""
            line = f"On {about or thread.title}, my view is the same: {thread.stands}."
            items = [self._open_item_said(thread, raw) for raw in thread.open_items[:1]]
            return line + (f" I'd settle one thing first: {items[0]}." if items else "")
        result = self._meeting_result(session)
        topic = self._topic_said(session, record)
        lead = boardroom.leading_option(result) if result is not None else None
        if lead is None:
            found = [a for a in record.findings if record.findings[a]]
            if not found:
                state = self.work_state(session) or "The team hasn't reported yet."
                return f"On {topic}, it's too early for a firm view. {state}"
            who = room.names(found)
            return f"On {topic}, I wouldn't commit yet: I've heard {who}, but no option is costed."
        name = boardroom._lead_name(lead.name)
        name = f"{name[0].lower()}{name[1:]}"
        cost = boardroom.price_said(lead, boardroom._currency(result))
        parts = [f"On {topic}, my pick for now is: {name}, {cost}."]
        challenge = next((line for who, line in record.challenge if who == "devils_advocate"), "")
        challenge = _first_sentence(challenge) if challenge and not room.has_figure(challenge) else ""
        if challenge:
            victor = first_name("devils_advocate") or "The Devil's Advocate"
            parts.append(f"What gives me pause is {victor}'s point: {challenge[0].lower()}{challenge[1:]}")
        parts.append("I'd confirm the costs before you decide.")
        return " ".join(parts)

    def _topic_said(self, session: Session, record: MeetingRecord) -> str:
        """The topic of the meeting at the table inside a sentence: "hiring a part-time CFO" / "the Dubai office"."""
        topic = boardroom.topic_words(record.objective)
        if topic:
            return topic
        return self._short_topic(session, record)

    def working_agents(self, run: RunContext | None) -> list[str]:
        """The agents of a run still at work (their task not done), in the team's order."""
        if run is None or run.plan is None:
            return []
        busy = {i for i, task in run.agent_tasks.items() if not task.done()}
        out = [i.type for i in run.plan.team if i.id in busy and i.type not in ("planner", "verifier")]
        return list(dict.fromkeys(out))

    def still_turn(self, session: Session, agent: str) -> TurnOutcome:
        """0.3: "Leo, are you still thinking?" is a status question: while Leo works, the seat status in one line; once
        he has finished, his own answer. Never a new question for him, never "It depends", and the answer he is
        preparing is not dropped (the floor does not move)."""
        rules = Classified(kind="answerable_now", by="rules")
        first = first_name(agent) or meet.name_of(agent)
        if self._answer_coming(agent) is not None or agent in self.working_agents(self._running(session)):
            return self._reply(session, rules, f"{first} is still working on it; nearly there.", session.run_id)
        # finished: the seat status in one line (his answer has been said, or is on its way in the agenda)
        outcome = self._reply(session, rules, f"{first} has finished.", session.run_id)
        if session.floor.in_meeting and session.floor.talking_to != agent:
            return outcome.model_copy(update={"resume": True})
        return outcome

    def _thread_about(self, session: Session, topic: str) -> TopicThread | None:
        """B3: the thread a "last time" question is about: named by its topic (any status), else this session's, else
        the newest one."""
        threads = self.threads.all()
        if topic:
            asked = content_words(topic)
            named = next((x for x in threads if asked & x.words()), None)
            if named is not None:
                return named
        return self.thread_of(session) or (threads[0] if threads else None)

    def last_time_ready(self, session: Session, kind: str, topic: str, who: str = "") -> bool:
        """Whether a "last time" question is answered from a thread: an earlier meeting exists on it, and "What did
        we decide…" asked in a one-to-one with nobody named stays that agent's (its prompt carries its memory). An
        agent named ("George, what did we decide last time?") answers from the record (B3-fix item 14)."""
        named = self._decided_by(who)
        if (
            kind == "decided"
            and named is None
            and session.floor.talking_to not in (None, "advisor")
            and not session.floor.in_meeting
        ):
            return False  # a one-to-one apart from a meeting; at the table the chair answers it
        thread = self._thread_about(session, topic if kind == "decided" else "")
        return thread is not None and any(m.ended for m in thread.meetings)

    def last_time_turn(self, session: Session, kind: str, who: str, topic: str, item: str = "") -> TurnOutcome:
        """B3 Part B: "What did we decide last time about Dubai?" and "George, what did you say about the money last
        time?" are answered from the thread, with the date; never from a model's memory."""
        rules = Classified(kind="answerable_now", by="rules")
        session.asked = None
        thread = self._thread_about(session, topic if kind == "decided" else "")
        if thread is None:
            return self._reply(session, rules, "We haven't discussed that in a meeting yet.", session.run_id)
        last = thread.last_meeting()
        day = spoken_day(last.on if last is not None else thread.updated)
        if kind == "decided":
            if thread.decision:
                decision = thread.decision.rstrip(".")
                line = (
                    f"On {day} we decided to go with {decision.removeprefix('Go with ')}."
                    if decision.startswith("Go with ")
                    else f"On {day} we decided: {decision}."
                )
            else:
                how = "kept" if self._kept_last(thread) else "left"
                stands = f" {thread.stands[:1].upper()}{thread.stands[1:]}." if thread.stands else ""
                # B3-fix item 12: one or two sentences (the date and verdict, then where it stands)
                line = f"We haven't decided yet: on {day} we {how} {thread.title} open.{stands}"
            named = self._decided_by(who)
            if named is None:
                return self._reply(session, rules, line, session.run_id)
            # B3-fix item 14: the agent asked answers, quoting Emma's record of the thread
            self._thread_note(session, named, "asked", "what we decided last time")
            outcome = self._reply(session, rules, f"Emma's record says {line[:1].lower()}{line[1:]}", session.run_id)
            return outcome.model_copy(update={"point_by": named})
        agent = (who if who in REGISTRY else self.agent_named(who) if who else None) or session.floor.talking_to
        if not agent or agent in ("advisor", HOST_AGENT) or agent not in REGISTRY:
            return self._reply(session, rules, "Who would you like to hear that from?", session.run_id)
        memory = thread.memory.get(agent)
        everything = [*(memory.said if memory else []), *(memory.found if memory else [])]
        entries = [e for e in everything if not _MEMORY_SAID.match(e.text)]  # its own "On 15 Dec I said…" is no memory
        chosen = _memory_entry(entries, topic, item)
        if chosen is None:
            line = f"I didn't say anything about that on {thread.title}."
        else:
            # B3-fix item 12: date, verdict, rounded figures: one or two sentences, never the card read out. Figures
            # lead with the leading option (item 8); the full office is said only as the costliest.
            figures = self._memory_figures(thread) if room.has_figure(chosen.text) else ""
            if figures:
                said_on = f"on {spoken_day(chosen.on)} I said {figures}"
            else:
                said_on = f"on {spoken_day(chosen.on)} I said {_memory_words(chosen.text)}"
                verdict = _verdict(thread)
                said_on += f" {verdict}" if verdict and verdict.lower() not in said_on.lower() else ""
            recent = {said.text for said in session.situation.lines[-20:]}
            # asked again (after a switch of model too): the same figure and date, never the same line (a loop)
            variants = [f"O{said_on[1:]}", f"Still the same: {said_on}", f"Nothing has changed: {said_on}"]
            line = next((v for v in variants if v not in recent), variants[-1])
        self._thread_note(session, agent, "asked", f"what it said last time{f' about {topic}' if topic else ''}")
        outcome = self._reply(session, rules, line, session.run_id)
        return outcome.model_copy(update={"point_by": agent})

    def _memory_figures(self, thread: TopicThread) -> str:
        """The thread's costed options, said for a memory answer (`boardroom.memory_figures`); "" when none."""
        run = self._thread_run(thread)
        return boardroom.memory_figures(run.result) if run is not None and run.result is not None else ""

    def start_there_owner(self, session: Session, text: str) -> tuple[str, str] | None:
        """B3-fix item 17: "Yes, let's start there." in a continued meeting with her question no longer pending (the
        local model's second call took the turn on 15 Dec): (the open item's owner, the item); None otherwise."""
        if (
            narrow.read("open_item", text).choice != "accept"
            or "there" not in plain(text)
            or not session.floor.in_meeting
        ):
            return None
        thread = self.thread_of(session)
        if thread is None or not thread.open_items:
            return None
        raw = thread.open_items[0]
        item = raw.rstrip(". ")
        item = item[:1].lower() + item[1:] if item[1:2].islower() else item
        owner = thread.owners.get(raw) or room.owner_of(item, session.floor.seats() or thread.team)
        return (owner, item) if owner is not None else None

    def start_points(self, session: Session, text: str) -> str:
        """B3-fix4 A3 (17 Dec): a continued thread with nothing left open, then "Yes, let's start there." got "Sorry, I
        didn't catch that" (and on Home an unrelated memory line). A vague yes there gets the points of the record to
        choose from: "We could start with the costs, the market or the risks. Which one?" ("" otherwise)."""
        if narrow.read("open_item", text).choice != "accept" or "there" not in plain(text):
            return ""
        thread = self.thread_of(session)
        if thread is None or thread.open_items or not (session.floor.in_meeting or session.thread_id):
            return ""
        seated = session.floor.seats() or thread.team
        points = [area for agent, area in _POINTS if agent in seated][:3]
        if len(points) < 2:
            return ""  # one point is no choice: the turn is taken as itself
        said = f"{', '.join(points[:-1])} or {points[-1]}"
        return f"We could start with {said}. Which one?"

    def _decided_by(self, who: str) -> str | None:
        """The agent named in "George, what did we decide last time?" (None: nobody, or the Advisor herself)."""
        agent = who if who in REGISTRY else self.agent_named(who) if who else None
        return agent if agent and agent not in ("advisor", HOST_AGENT) and agent in REGISTRY else None

    def work_state(self, session: Session) -> str:
        """0.8 / B3-fix2 item 2: who is still working, as one line ("The team is still working; Leo is nearly done.",
        "George is still working on your question."), or "" when nobody is."""
        running = self._running(session)
        if running is not None and not self._pending_agreement(running):
            busy = self.working_agents(running)
            if busy:
                verb = "is" if len(busy) == 1 else "are"
                return f"The team is still working; {room.names(busy[:3])} {verb} nearly done."
            return "The team is still working; nearly done."
        holder = session.floor.talking_to
        if holder and holder in REGISTRY and self._answer_coming(holder) is not None:
            return f"{first_name(holder) or meet.name_of(holder)} is still working on your question."
        return ""

    def _meeting_result(self, session: Session) -> Any | None:
        run = self.orchestrator.runs.get(session.floor.meeting or "") if session.floor.meeting else None
        return run.result if run is not None else None

    def options_line(self, session: Session) -> str:
        """B3-fix3 item 3: "What are our options so far?" in an open meeting: its options, leading first, rounded."""
        result = self._meeting_result(session)
        if result is None and not session.floor.in_meeting:
            kept = self._open_decision(session)  # F44: a one-to-one after the meeting is about the same options
            result = kept.result if kept is not None else None
        line = boardroom.options_so_far(result) if result is not None else ""
        if not line and session.floor.in_meeting and self._running(session) is not None:
            state = self.work_state(session)
            line = f"No options yet: {state[0].lower()}{state[1:]}" if state else ""
        return line

    def meeting_summary(self, session: Session) -> str:
        """B3-fix3 item 3 (16 Dec: "Mira, can you please give me a summary of the discussions?" got "Right, I'm back.
        What shall we look at?"): this meeting summed up from its record, one or two sentences a point, figures
        rounded from the code's results (never a card read out)."""
        record = self.meeting_record(session.id)
        if record is None or not session.floor.in_meeting:
            return ""
        result = self._meeting_result(session)
        thread = self.thread_of(session)
        topic = thread.title if thread is not None and thread.title else self._short_topic(session, record)
        topic = self._topic_said(session, record) if topic and _ACTION_TITLE.match(topic) else topic
        parts = [f"Here's where we are on {topic}." if topic else "Here's where we are."]
        options = boardroom.spoken_options(result) if result is not None else ""
        if options:
            parts.append(options)
        if record.leading:
            parts.append(f"The team leans towards {record.leading}.")
        challenge = next((line for who, line in record.challenge if who == "devils_advocate"), "")
        challenge = _first_sentence(challenge) if challenge and not room.has_figure(challenge) else ""
        if challenge:
            victor = first_name("devils_advocate") or "The Devil's Advocate"
            parts.append(f"{victor}'s challenge: {challenge[0].lower()}{challenge[1:]}")
        if record.scenarios:
            agent, asked, _answer = record.scenarios[-1]
            who = first_name(agent) or meet.name_of(agent)
            parts.append(f"You also asked {who}: {asked.strip().rstrip('?.')}?")
        if not options and not record.leading and not challenge:
            found = [a for a in record.findings if record.findings[a]]
            if not found:
                return "The team hasn't reported yet; " + (self.work_state(session) or "they're still working.")
            parts.append(f"{room.names(found)} have given their findings; the options aren't costed yet.")
        if record.options:
            parts.append("Still open: the costs are assumptions to confirm.")
        return " ".join(parts)

    async def meera_turn(self, session: Session, text: str, spoken: bool) -> TurnOutcome:
        """B3-fix3 item 2 (16 Dec, an open meeting: "Hey Meera, are the people still in this meeting?" and "Hey Meera,
        are you there?" were answered by Leo with "It depends…"; "Leo, I want Meera to speak to me." got no reply): a
        line addressed to her (Meera, or as the recogniser hears it) is answered by her, never by the agent holding
        the floor. Her name alone, or the owner asking for her, gives her the floor; "are the people still here?" gets
        who is seated; anything else is taken as her turn."""
        rules = Classified(kind="answerable_now", by="rules")
        rest = boardroom.to_advisor(text) or ""
        session.floor.back()  # the floor is hers: the agent that had it stops holding it
        session.floor.owner_moved(HOST_AGENT)
        session.asked = None

        # in a meeting her lines carry no `talking_to`: "advisor" there would be a one-to-one with her (the meeting
        # left, its agenda started again)
        if not rest or _HER_PRESENCE.match(rest):
            line = f"Yes, {MEETING_HERE}" if rest else MEETING_HERE
            return self._reply(session, rules, line, session.run_id)
        if team_names.view_asked(rest):
            line = self.her_view(session)
            if line:
                if any(said.text == line for said in session.situation.lines[-8:]):
                    line = f"Same view as a moment ago. {line}"
                return self._reply(session, rules, line, session.run_id)
        if _WHO_IS_HERE.search(rest):
            seated = [a for a in (session.floor.seats() or []) if a in REGISTRY and a not in _NOT_SEATED]
            if not seated:
                line = "It's just the two of us at the moment."
            else:
                who = "; ".join(f"{first_name(a) or meet.name_of(a)}, {meet.the(meet.name_of(a))}" for a in seated)
                line = f"Yes, everyone's still here: {who}."
            return self._reply(session, rules, line, session.run_id)
        sub = self.turn_step.rule(session, rest)
        if sub is not None and sub.name not in ("meera", "held"):
            taken = await self.rule_turn(session, sub, rest, spoken)
            if taken is not None:
                return taken
        return await self._turn(session, rest, spoken)

    def where_turn(self, session: Session, agent: str) -> TurnOutcome:
        """B3-fix2 item 17 (15 Dec: "Where is Priya? I want to speak to her." got "Let me check the numbers." and much
        later "the team hasn't tracked her location"): someone seated is here, and the floor is theirs at once. Never
        "is joining us" for someone already at the table."""
        rules = Classified(kind="answerable_now", by="rules")
        name = first_name(agent) or meet.name_of(agent)
        record = session.record
        spoke = record is not None and any(s.speaker == agent for s in record.talk)
        spoke = spoke or (record is not None and agent in record.findings)
        accent = str(getattr(load_cast().get(agent), "accent", "") or "").lower()
        them = "her" if "female" in accent else "him" if "male" in accent else name
        line = (
            f"{name} is here; you spoke with {them} a few minutes ago. Go ahead."
            if spoke
            else f"{name} is here, at the table. Go ahead."
        )
        self.talk_to(session.id, agent)
        outcome = self._reply(session, rules, line, session.run_id)
        # her "Go ahead." gives the owner the floor with that agent: no opening line of the agent's own after it
        return outcome.model_copy(update={"talking_to": agent, "seated_already": True, "opening": ""})

    def progress_line(self, session: Session, text: str = "") -> str:
        """B3-fix2: her answer to "How long will the team take?" / "What are they looking at first?": who is still
        working and what they start with (the agreed team's order), or where the meeting is once they are done. ""
        when no team is at work and no meeting is open (the turn is then taken as itself)."""
        running = self._running(session)
        working = running is not None and not self._pending_agreement(running)
        if not working and not session.floor.in_meeting:
            # B3-fix3 item 4b (16 Dec, local: "Meera, how long will the team take?" with the team still proposed got
            # an invented "about two weeks"): from the run's state only, never a duration of a model's own
            if self.proposed_team(session):
                return "The team hasn't started yet; they begin once you agree the team I proposed."
            return "No team is working on anything right now." if text else ""
        run = running if working else self.orchestrator.runs.get(session.floor.meeting or "")
        team = [i.type for i in run.plan.team] if run is not None and run.plan is not None else []
        team = [a for a in dict.fromkeys(team) if a in REGISTRY and a not in ("planner", "verifier", "memo_writer")]
        cast = load_cast()

        def who(agent: str) -> str:
            return f"{first_name(agent) or meet.name_of(agent)} {cast.get(agent).role}".strip()

        order = (
            f"They start with {who(team[0])}" + (f", then {who(team[1])}." if len(team) > 1 else ".") if team else ""
        )
        what = bool(re.search(r"\b(?:looking at|working on|doing|checking|first)\b", text, re.I))
        if working:
            parts = (order, self.work_state(session)) if what else (self.work_state(session), order)
            line = " ".join(x for x in parts if x)
        else:
            line = "They've finished their research; we're going through the findings now, one by one."
        recent = [said.text for said in session.situation.lines[-6:]]
        if line in recent or any(same_question(line, x) for x in recent):
            line = f"As I said a moment ago: {line[0].lower()}{line[1:]}"  # asked again: answered again, never dropped
        return line

    def hold_follow(self, session: Session) -> str:
        """B3-fix2 item 2 (15 Dec evening: "One moment." and then silence): `HOLD_FOLLOW_S` after her holding line, with
        still no answer, she says what is happening: the team's state, or why her own answer is slow. Said once per
        turn, never the same line as just said."""
        line = self.work_state(session)
        if not line:
            local = session.situation.model.mode == "local" or not self._cloud_for_understanding()
            line = (
                "I'm working that out on the local model; it needs a few more seconds."
                if local
                else "The cloud model is slow right now; I'll have it for you in a few seconds."
            )
        if line in {said.text for said in session.situation.lines[-4:]}:
            line = "Still on it; almost there."
        if not session.quiet:
            self._emit(session, "narration", text=line, kind="hold_follow")
            session.situation.say("advisor", line)
        return line

    def silence_turn(self, session: Session) -> TurnOutcome:
        """0.8: "Nobody is speaking." is about the room, never a new topic: she answers the state (who is still
        working, whose answer is coming), or the meeting goes on with what is ready."""
        rules = Classified(kind="answerable_now", by="rules")
        session.asked = None
        running = self._running(session)
        working = self.work_state(session)
        if working:
            return self._reply(session, rules, working, running.run_id if running is not None else session.run_id)
        holder = session.floor.talking_to
        again = session.quiet_said > 0
        session.quiet_said += 1
        if session.floor.in_meeting and session.decide_ask:
            # the team has reported and her question waits for him: the state, then her question again (kept open)
            state = (
                "The team has finished; nobody is working on anything now." if again else "Everyone has had their say."
            )
            return self._reply(
                session, rules, f"{state} Would you like to decide, ask more, or park it?", session.run_id
            )
        if session.floor.in_meeting:
            # B3-fix item 5 (15 Dec): never only "Let's carry on.": she says the team's state first
            if holder and holder != "advisor" and holder in REGISTRY:
                name = first_name(holder) or meet.name_of(holder)
                line = (
                    f"Nobody is working on anything now; {name} has answered. Ask {name} more, or shall we go on with "
                    "the meeting?"
                    if not again
                    else f"{name} has finished, and nobody else is working. What would you like to do next?"
                )
                return self._reply(session, rules, line, session.run_id)
            line = (
                "The team has finished; the floor is yours. What would you like to do next?"
                if again
                else "Nobody is working on anything now; the team has reported. Let's carry on with the meeting."
            )
            outcome = self._reply(session, rules, line, session.run_id)
            return outcome if again else outcome.model_copy(update={"resume": True})
        line = "Still here. What would you like to look at?" if again else "I'm here. What would you like to look at?"
        return self._reply(session, rules, line, session.run_id)

    def switch_ask(self, session: Session, which: str) -> TurnOutcome:
        """0.5: "SHO is the cloud model." (a misheard switch): she asks once, never echoes it and never "Got it"."""
        session.asked = Asked(kind="switch_to", ref=which)
        line = gate.app_line(f"Switch to the {which} model?")
        return self._reply(session, Classified(kind="answerable_now", by="rules"), line, session.run_id)

    async def _switch_to_answered(self, session: Session, asked: Asked, text: str, spoken: bool) -> TurnOutcome | None:
        yes = self._yes_no(asked, text)
        if yes is None:
            return None
        if yes:
            if asked.ref == "cloud":
                return await self._cloud_rule_turn(session, "Switch to the cloud model.")
            return await self._local_rule_turn(session, "Switch to the local model.", spoken)
        line = "Okay, we stay on the model we're on."
        return self._reply(session, Classified(kind="answerable_now", by="rules"), line, session.run_id)

    async def boardroom_turn(self, session: Session, text: str, spoken: bool) -> TurnOutcome | None:
        """0.2: "Take me to the boardroom." with the team proposed agrees that team (the boardroom never opens with no
        agreed team); with the deeper look offered, the yes proposes the team. None: nothing proposed (it navigates)."""
        asked = session.asked if session.asked is not None and session.asked.kind in ("team", "deeper") else None
        asked = asked or self._open_team(session, "Yes.")
        if asked is None:
            return None
        session.asked = asked
        return await self._answer_asked(session, "Yes.", spoken)

    def end_one_to_one(self, session: Session) -> TurnOutcome:
        """Founder decision 3 (part 8 a): "Thank you" / "that's all" ends the one-to-one; the floor goes back to the
        Advisor. In a meeting the agenda goes on where it was."""
        meeting = session.floor.in_meeting
        outcome = self._talk_to_agent(session, "advisor", "")
        if meeting:
            outcome = outcome.model_copy(update={"reply": THANKS_BACK, "resume": True})
            session.local.add("lane", THANKS_BACK)
        return self._topic(session, self._seated(session, outcome))

    def add_anywhere(self, session: Session, agent: str) -> TurnOutcome | None:
        """Part 8 c: "Can I get People & Ops in the boardroom?" works everywhere, not only in an open meeting. In a
        meeting the member joins its table (§11.40); outside one (Home, a one-to-one, after a close) it sits down at
        the one-to-one's table, says its one line and has the floor. None: a team proposal is waiting (adding to it
        is a team edit, "Anyone else, or fewer?"), or the meeting is closing."""
        if not self.spec11:
            return None
        floor = session.floor
        if floor.state is FloorState.CLOSING:
            return None
        if floor.in_meeting and floor.seats() is not None:
            return self._add_member_now(session, agent)
        running = self._running(session)
        if self._pending_agreement(running) or (floor.pending is not None and not floor.pending.paused):
            return None
        rules = Classified(kind="answerable_now", by="rules")
        if floor.talking_to == agent or agent in (self.turn_step.tables.get(session.id) or []):
            # B1b item 6: already at the table: "People & Ops is here.", and they have the floor (never silence)
            still = floor.talking_to == agent
            if not still:
                floor.talk_to(agent)
            session.asked = None
            outcome = self._reply(session, rules, here_line(agent, still), session.run_id)
            return outcome.model_copy(update={"talking_to": agent, "seated_already": True})
        self._drop_previous(session, running, agent)
        session.asked = None
        floor.talk_to(agent)
        there = session.in_boardroom
        opening = arrival(agent)
        outcome = self._reply(session, rules, bring_in(agent), session.run_id)
        self._say(session, opening, kind="talk", speaker=agent)
        return outcome.model_copy(
            update={"talking_to": agent, "opening": opening, "go_to": None if there else "boardroom"}
        )

    def _held_answer(self, session: Session, text: str) -> TurnOutcome:
        """F178: the agent who has the floor answers the turn in substance (its own earlier answer still going is
        replaced: the newest question wins; beside a team at work, as §5)."""
        running = self._running(session)
        if running is not None and (running.solo or running.run_id in session.exploring):
            task = running.task
            if task is not None and not task.done():
                session.superseded.add(running.run_id)
                self.orchestrator.cancel(running.run_id)
            running = None
        if running is not None and not self._gives_inputs(running, text):
            return self._beside_team(session, running, text)
        session.asked = None
        return self._ask_one(session, text)

    def _ask_one(self, session: Session, text: str) -> TurnOutcome:
        """The founder's question to the one agent they asked for: that agent alone, with its own prompt and tools."""
        agent = session.floor.agent or "advisor"
        # MEETING_SPEC §9 (F63): a one-to-one answer follows the member's privacy setting, like every agent turn: the
        # router places the agent on the cloud where the setting allows it (so Market Scout can research), else on
        # the local model. The owner asked for this agent, so the question itself never waits for an approval.
        one = _instance(agent, text, self.orchestrator.router)
        plan_ = Plan(intent="knowledge", team=[one], planner="talk to one")
        # §11.20: inside a meeting this is a turn of the meeting, never a new run with its own context: the agent reads
        # the meeting record (charter, findings, challenge, options, the last turns of talk).
        meeting = self._record_block(session, agent)
        # B2b item 2: "… or whatever Prioritiser mentioned" names that agent's last point
        referent = self.mentioned_point(session, text) if self.spec11 else ""
        found = None
        if self.spec11:
            found = (self.named_option(session, referent) if referent else None) or self.named_option(session, text)
        if found is not None:
            # B1f item 2: the question names an option: its engine figures, to answer the question as asked
            meeting = (
                f"{meeting}\nThe owner's question is about the option "
                f"{boardroom.option_line(found[0], found[1])} (engine figures: use exactly these numbers; answer the "
                "question as asked, about this option and when the owner said)."
            ).strip()
        by_code = self._price_answer(session, agent, text) if self.spec11 else ""
        if self.spec11 and not by_code and room.options_asked(text):
            by_code = self.options_line(session)  # B4-fix5 F44: whoever he asks has the meeting's options, as they are
        run = self._start_run(
            session, text, plan_override=plan_, solo=agent, lookup=True, meeting=meeting, by_code=by_code
        )
        self._count_one_to_one(session, agent, run.run_id, text)
        self._thread_note(session, agent, "asked", text)  # B3 B1: what the owner asked it, on the thread
        return TurnOutcome(session_id=session.id, reply="", run_id=run.run_id, started_run=True, talking_to=agent)

    # --- M7g-2b re-test (4 Dec): the newest request wins, one-to-one stays one-to-one, commands are hers -----------
    @staticmethod
    def _pending_agreement(run: RunContext | None) -> bool:
        """A decision's team proposed (or being planned) and not yet agreed: nothing of it has run."""
        return run is not None and bool(getattr(run, "agree", False)) and not run.approval.is_set()

    def _drop_proposal(self, session: Session, run: RunContext, *, keep: bool = False) -> None:
        """The proposal is withdrawn without a word ("The team was not approved" is not true: it was replaced).
        `keep`: paused by a talk request, so the floor keeps it to propose again (F55)."""
        if not keep:
            session.floor.pending = None
        elif session.floor.pending is None:
            session.floor.propose(run.message, run.run_id)
        session.superseded.add(run.run_id)
        session.agreeing.pop(run.run_id, None)
        session.staying.pop(run.run_id, None)
        if session.asked is not None and session.asked.ref == run.run_id:
            session.asked = None
        self.orchestrator.approve(run.run_id, approved=False)

    def _for_the_agent(self, text: str) -> bool:
        """F56: what the one agent the founder is talking to answers: anything but a decision, a stop or a sound."""
        if is_noise(text) or is_filler(text) or is_greeting(text) or by_rules(text) in ("backchannel", "stop"):
            return False
        if thinking_of(text) or intent_of(text) == "decision" or talk_target(text) is not None:
            return False
        return boardroom.meeting_command(text) is None

    @staticmethod
    def _closing(session: Session) -> bool:
        asked = session.asked
        closing = session.floor.state in (FloorState.CLOSING, FloorState.CLOSED)
        return closing or (asked is not None and asked.kind == "close_next")

    def _command(self, session: Session, command: str) -> TurnOutcome:
        """F57: close, memo or "keep it open", said to whoever: the Advisor takes it."""
        was = session.floor.talking_to
        session.floor.back()
        rules = Classified(kind="answerable_now", by="rules")
        if command == "close":
            outcome = self._close(session)
        elif command == "memo":
            recorded = self._record(session, "Record the decision.")
            outcome = recorded or self._reply(session, rules, boardroom.NO_MEMO_YET, session.run_id)
        else:
            decision = self._open_decision(session)
            if decision is None or decision.result is None:
                outcome = self._reply(session, rules, boardroom.NOTHING_TO_CLOSE, session.run_id)
            else:
                outcome = self._close_next(session, Asked(kind="close_next", ref=decision.run_id), "keep it open")
                assert outcome is not None
        return outcome.model_copy(update={"talking_to": "advisor"}) if was else outcome

    # --- M7g-2b: the Advisor moderates and closes the meeting (brief items 2, 4) ---------------------------------
    # --- §11.20: the meeting record ------------------------------------------------------------------------------
    def _open_record(self, session: Session, run: RunContext) -> None:
        """The boardroom opens (or a kept meeting continues): the record every agent turn of it reads."""
        session.team_ran = True
        self._thread_open(session, run)  # B3 A1: the thread is created (or re-opened) when a meeting opens
        shelved = session.record is None
        record = session.record if session.record is not None else self.records.pop(run.run_id, None)
        if record is not None and record.meeting_id == run.run_id:
            session.record = record
            record.floor = session.floor.snapshot()  # a kept meeting continued: the same record goes on
            if shelved:
                record.continued()  # F152: a "Continued hh:mm" part with its own header row in the same file
            return
        charter = boardroom.charter(run.message, run.plan, None, session.floor.depth).as_dict()
        session.record = MeetingRecord(
            meeting_id=run.run_id,
            objective=run.message,
            workspace=self.global_context().workspace_id,
            charter=charter,
            floor=session.floor.snapshot(),
            folder=self.meetings_dir,
            owner_name=lambda: self.owner_name(),  # F149: "Owner (<name>)" in the transcript
        )
        if run.result is not None:
            session.record.take_result(run.result)
        session.record.save()

    # --- B3 Parts A-B: the thread and each agent's memory on it ----------------------------------------------------
    def finished_elsewhere(self, session: Session, run: RunContext) -> str:
        """B4b hardening: a team has finished on another discussion than the one at the table (he left it at work and
        opened this one): one line where to find it, never its report in this meeting. "": it belongs here."""
        own = self.threads.get(run.thread_id)
        if own is None or not session.floor.in_meeting or session.thread_id in (None, own.id):
            return ""
        return f"By the way, the team has finished on {own.title}. It's there when you want it."

    def thread_of(self, session: Session) -> TopicThread | None:
        return self.threads.get(session.thread_id)

    def _thread_open(self, session: Session, run: RunContext) -> TopicThread:
        """A meeting opens (or continues): its thread is created, or the one it continues is opened again."""
        thread = self.threads.get(session.thread_id) or self.threads.by_run(run.run_id)
        on = session.proposed_on.pop(run.run_id, session.thread_id)
        about = thread.question or thread.title if thread is not None else ""
        if thread is not None and on != thread.id and not self._same_topic(run.message, about):
            # B4b hardening: he opened another discussion between her proposal and his yes ("Dubai office" held the
            # pop-up meeting): the proposal's own thread, never the one that happens to be open
            thread = self.threads.get(on)
        if thread is None or thread.status in ("decided", "dropped"):
            thread = self.threads.open_twin(run.message) or thread  # B4-fix3 F18: never a second one with its title
        changed = False  # B3-fix4 B3: a thread opened again keeps its date; a new thread or meeting moves it
        if thread is None or thread.status == "decided" or (thread.status == "dropped" and not self._same_topic(
            run.message, thread.title
        )):  # fmt: skip
            # B3-fix4 B4: a second thread on the same topic gets a title that tells them apart (F52: one he dropped and
            # raises again is the same one)
            thread = TopicThread(title=self.threads.distinct_title(run.message), question=run.message)
            changed = True
        if not any(m.run_id == run.run_id for m in thread.meetings):
            thread.meetings.append(MeetingRef(run_id=run.run_id))
            changed = True
        roster = session.floor.seats() or ([i.type for i in run.plan.team] if run.plan is not None else [])
        thread.team = [a for a in roster if a not in ("planner", "verifier", "memo_writer")] or thread.team
        thread.question = thread.question or run.message
        thread.context = list(dict.fromkeys([*thread.context, *session.context]))[-6:]  # his own words, as context
        session.context = []
        thread.status, thread.later = "open", False
        if run.plan is not None:
            thread.plan = run.plan.model_dump(mode="json")
        if run.result is not None:
            self._thread_found(thread, run.result)
        session.thread_id = run.thread_id = thread.id
        run.decision = run.decision or thread.question
        return self.threads.save(thread, touch=changed)

    def _thread_found(self, thread: TopicThread, result: Any) -> None:
        """B1: each agent's checked findings in this meeting go to its own memory on the thread (engine figures as the
        engine wrote them); the result is kept so the thread can be continued after a restart."""
        for agent in boardroom.reporters(result):
            for sentence in boardroom.statements(agent)[:3]:
                thread.of(agent.type).add("found", sentence)
        try:
            thread.result = result.model_dump(mode="json")
        except Exception as exc:  # the memory is kept even if the result cannot be
            logger.warning("Thread {}: result not kept ({})", thread.id, exc)

    def _thread_record(self, session: Session) -> MeetingRecord | None:
        """B3 A3 (replaces F179's `last_record`): the record of the last meeting on this session's thread."""
        thread = self.thread_of(session)
        last = thread.last_meeting() if thread is not None else None
        return self.records.get(last.run_id) if last is not None else None

    def _thread_note(self, session: Session, agent: str, kind: str, text: str) -> None:
        thread = self.thread_of(session)
        if thread is None or not agent or agent in (HOST_AGENT, "founder") or agent not in REGISTRY:
            return
        if thread.of(agent).add(kind, text):
            self.threads.save(thread)

    def _thread_end(self, session: Session, record: MeetingRecord | None, how: str) -> None:
        """The meeting closed, was kept open, decided or dropped: where it stands, its open items, its status."""
        thread = self.thread_of(session) or (self.threads.by_run(record.meeting_id) if record is not None else None)
        if thread is None:
            return
        if record is not None:
            if record.decision:
                how = "decided"
                thread.decision = f"Go with {record.decision}."
                for agent in thread.team:
                    thread.of(agent).add("decided", thread.decision)
            elif record.dropped:
                how = "dropped"
            lead = f"the team leaned towards {record.leading}" if record.leading else "the team gave its findings"
            earlier = next((m for m in reversed(thread.meetings) if m.run_id == record.meeting_id), None)
            # B4b (A10): the same meeting opened again and closed after a look: what it left open still is
            looked = earlier is not None and bool(earlier.ended) and not record.challenge
            before = list(thread.open_items)
            owned = dict(thread.owners)
            if not looked or not thread.stands:
                thread.stands = lead + ("; the options are costed" if record.options else "")
            opens = (
                [s for _a, s in record.challenge[:1]] + ["the costs are assumptions to confirm"]
                if record.options
                else []
            )
            # B3-fix4 A2 (17 Dec): what the team could not answer (missing data, costs not modelled) and the owner's
            # questions no agent answered are open, each with its owner; they lead the next opening
            run = self.orchestrator.runs.get(record.meeting_id) or self._thread_run(thread)
            gaps = boardroom.open_items(run.result) if run is not None and run.result is not None else []
            gaps = [(o, i) for o, i in gaps if i in ("the costs", "the market data", "the missing data")]
            asked = self._unanswered(record)
            owners = {item: owner for owner, item in [*gaps, *asked]}
            costs = [i for _o, i in gaps if i == "the costs"]  # the costs first (George's), as before
            opens = [*costs, *[i for _o, i in asked], *opens, *[i for _o, i in gaps if i != "the costs"]]
            if looked and before:
                opens, owners = [*before, *[i for _o, i in asked]], {**owned, **{i: o for o, i in asked}}
            thread.open_items = [x for x in dict.fromkeys(opens) if x][:3]
            thread.owners = {i: o for i, o in owners.items() if i in thread.open_items}
        meeting = next((m for m in reversed(thread.meetings) if record and m.run_id == record.meeting_id), None)
        if meeting is not None:
            meeting.ended = how
        thread.status = {"kept": "kept", "decided": "decided", "dropped": "dropped"}.get(how, "open")
        self.threads.save(thread)

    @staticmethod
    def _unanswered(record: MeetingRecord) -> list[tuple[str, str]]:
        """B3-fix4 A2: the owner's questions to a named agent that the agent never answered in this meeting:
        (agent, "your question to George, what one remote rep would cost us" as said)."""
        out: list[tuple[str, str]] = []
        talk = record.talk
        for i, said in enumerate(talk):
            if said.speaker != "founder" or not said.text.rstrip().endswith("?"):
                continue
            agent = named_in(said.text)
            if agent is None or agent == "advisor" or any(t.speaker == agent for t in talk[i + 1 :]):
                continue
            ask = re.sub(r"^\W*(?:hey\s+)?[\w&' ]{2,30}?,\s*", "", said.text.strip()).rstrip("?. ")
            out.append((agent, f"your question to {first_name(agent) or meet.name_of(agent)}: {ask}"))
        return out[-2:]

    def _thread_memo(self, session: Session, run: RunContext) -> None:
        memo = getattr(run.result, "memo", None) if run.result is not None else None
        thread = self.thread_of(session)
        if memo is None or thread is None:
            return
        if memo.path not in thread.memos:
            thread.memos.append(memo.path)
        chosen = str(getattr(memo, "chosen", "") or "")
        if thread.status != "decided":
            # B3-fix2 item 6 (15 Dec evening): "Write the memo." marked Dubai "Decided" while the memo itself says
            # "proposed … You have not decided yet". A memo proposes; only he decides ("I agree" at decide/ask/park, or
            # yes to her question): she asks once whether to mark the proposed option as decided.
            thread.status = "proposed"
            thread.proposed = chosen or str(memo.title)
            if chosen and session.asked is None:
                session.asked = Asked(kind="mark_decided", ref=thread.id, text=chosen)
                self._say(session, f"Shall I mark {chosen} as decided?", kind="ask_decided")
        self.threads.save(thread)

    def _mark_decided_answered(self, session: Session, asked: Asked, text: str) -> TurnOutcome | None:
        """B3-fix2 item 6: "Shall I mark Travel-led pilot as decided?": yes decides the thread, no keeps it proposed."""
        yes = self._yes_no(asked, text)
        if yes is None:
            session.asked = None
            return None
        session.asked = None
        rules = Classified(kind="answerable_now", by="rules")
        thread = self.threads.get(asked.ref)
        if thread is None:
            return self._reply(session, rules, "Okay.", session.run_id)
        if not yes:
            return self._reply(session, rules, f"Okay, {asked.text} stays proposed; you haven't decided yet.",
                               session.run_id)  # fmt: skip
        thread.status = "decided"
        thread.decision = f"Go with {asked.text}."
        for agent in thread.team:
            thread.of(agent).add("decided", thread.decision)
        self.threads.save(thread)
        logger.info("The owner decided {} on thread {}", asked.text, thread.id)
        return self._reply(session, rules, f"Done: {asked.text} is marked as decided.", session.run_id)

    # --- B3 A2-A3: continue a discussion; she knows the thread ---------------------------------------------------
    def home_offer(self) -> str:
        """A2: on Home with threads waiting: "Continue a discussion, or start something new? We kept Dubai office open
        on 14 Dec." ("" when there is none)."""
        waiting = [x for x in self.threads.all() if x.status in ("open", "kept", "proposed")]
        if not waiting:
            return ""
        newest = waiting[0]
        how = "kept" if self._kept_last(newest) else "left"
        return (
            f"Continue a discussion, or start something new? We {how} {newest.title} open on "
            f"{spoken_day(newest.updated)}."
        )

    def greeting_thread(self, session_id: str) -> str:
        """B3-fix5 C3 (17 Dec: with a thread kept open the Home greeting said "Would you like to meet the team, or shall
        we get started on a decision?"): the newest open thread and its first open item, offered to pick up ("Still
        open on Dubai office: the costs. Shall we pick it up?"); a yes continues it. "" with no thread open."""
        session = self.session(session_id)
        if session.floor.in_meeting or session.asked is not None:
            return ""
        waiting = [x for x in self.threads.all() if x.status in ("open", "kept", "proposed")]
        if not waiting:
            return ""
        thread = waiting[0]
        session.asked = Asked(kind="pick_thread", ref=thread.id, text=thread.title)
        session.thread_offered = thread.id
        if thread.open_items:
            return f"Still open on {thread.title}: {self._open_item_said(thread, thread.open_items[0])}. " + (
                "Shall we pick it up?"
            )
        how = "kept" if self._kept_last(thread) else "left"
        return f"We {how} {thread.title} open on {spoken_day(thread.updated)}. Shall we pick it up?"

    def threads_view(self) -> list[dict[str, Any]]:
        """A2/A4: every thread, newest first, with its one-line status (Home and the Decisions page)."""
        return [
            {
                "id": x.id,
                "title": x.title,
                "question": x.question,
                "status": x.status,
                "line": x.status_line(),
                "decision": x.decision,
                "memos": list(x.memos),
                "team": list(x.team),
                "open_items": list(x.open_items),
                "context": list(x.context),
                "updated": x.updated,
                "meetings": len(x.meetings),
            }
            for x in self.threads.all()
        ]

    def thread_request(self, session: Session, text: str) -> tuple[str, str] | None:
        """A2: ("continue", thread id) for "Continue a discussion" / "Let's continue Dubai"; ("new", "") for "Start
        something new"; None: neither (or nothing to continue)."""
        said = text.strip().replace("\u2019", "'")
        if session.floor.in_meeting:
            # B3-fix4 B1: "Let's continue Dubai office" again (a second click) while that thread is open here: no
            # second opening (thread_turn says nothing)
            meeting_words = CONTINUE_MEETING.match(plain(said))
            again = CONTINUE_THREAD.match(said) if session.thread_id and not meeting_words else None
            open_now = self.threads.get(session.thread_id)
            if again is not None and open_now is not None and content_words(again["what"]) & open_now.words():
                return ("continue", open_now.id)
            return None
        if START_NEW.match(said) and session.asked is None:
            return ("new", "")
        if session.asked is None and session.counsel is None and narrow.TAKE_UP.match(said):
            # B4-fix3 F18: "Take that up" on Home is the thread she last named, else the newest one open
            open_ones = self.threads.waiting()
            last = self.threads.get(session.thread_offered or "")
            named = last if last is not None and last in open_ones else next(iter(open_ones), None)
            if named is not None:
                return ("continue", named.id)
        found = None if CONTINUE_MEETING.match(plain(said)) else CONTINUE_THREAD.match(said)  # §11.13 keeps its own
        if found is None and not CONTINUE_MEETING.match(plain(said)):
            found = CONTINUE_ANY.match(said)  # B3-fix5 C2: a long title said back ("continue Go ahead with sorry …")
        if found is None:
            return None
        waiting = [x for x in self.threads.all() if x.status in ("open", "kept", "proposed")]
        if not waiting:
            return None
        what = found["what"]
        if re.match(r"(?i)^an?\s", what) or re.match(r"(?i)^(?:the|our)\s+(?:discussion|meeting|thread)$", what):
            return ("continue", waiting[0].id)
        matched = threads_match(waiting, what) or next((x for x in waiting if content_words(what) & x.words()), None)
        # B3-fix5 C2 (17 Dec: "Let's continue Go ahead with sorry I didn't" went to the model, "It seems like there was
        # a mix-up in your message…"): a title said back word for word is that thread; anything else asked to be
        # continued is the most recent open thread, never the model
        exact = next((x for x in waiting if plain(x.title) == plain(_THE_WORDS.sub("", what))), None)
        if exact is None and matched is None and not content_words(what) - _NOT_A_TITLE:
            return None  # "Continue, please." / "Carry on with it": no topic named
        return ("continue", (exact or matched or waiting[0]).id)

    def thread_opening(self, session_id: str | None, thread_id: str) -> tuple[str, str] | None:
        """B3-fix5 C2: Home's thread card opens a thread by its id. The session's next turn is that thread's opening
        by rule, whatever its words (the card's title never goes through intent routing, so a broken title cannot
        break it). Returns (the session id, the owner's turn as shown: "Continue: Dubai office"); None: no such
        thread."""
        thread = self.threads.get(thread_id)
        if thread is None:
            return None
        session = self.session(session_id)
        self.turn_step.forced[session.id] = Rule("thread", f"continue:{thread.id}")
        logger.info("Thread {} opened from its card on Home ({!r})", thread.id, thread.title)
        return session.id, f"Continue: {thread.title}"

    async def open_thread(self, session_id: str | None, thread_id: str) -> TurnOutcome | None:
        """B3-fix5 C2: the card's opening as a typed turn (voice off): `thread_opening`, then the turn."""
        opening = self.thread_opening(session_id, thread_id)
        if opening is None:
            return None
        return await self.turn(opening[0], opening[1])

    def thread_turn(self, session: Session, kind: str, thread_id: str) -> TurnOutcome:
        rules = Classified(kind="answerable_now", by="rules")
        if kind == "new":
            session.asked = None
            return self._reply(session, rules, "Sure. What's on your mind?", session.run_id)
        thread = self.threads.get(thread_id)
        if thread is None:
            return self._reply(session, rules, NOTHING_KEPT, session.run_id)
        if session.thread_id == thread.id and session.floor.in_meeting:
            if session.away and session.floor.state is not FloorState.CLOSING:
                # B4-fix4 F36 (31 Dec evening: "Continue Hire a part-time CFO" from Home, and the bar still said
                # "Talking to People & Ops"): he left without closing. It goes on, with her, and no seat selected
                session.away = False
                session.floor.owner_moved(HOST_AGENT)
                session.floor.back()
                session.floor.chosen = None
                line = f"Back to {thread.title}. Where would you like to go on?"
                outcome = self._reply(session, rules, line, session.run_id)
                update = {"go_to": "boardroom", "meeting": "open", "topic": thread.title, "talking_to": "advisor"}
                return self._seated(session, outcome.model_copy(update=update))
            # B3-fix4 B1 (17 Dec: a second click started a second opening, said over the first): already open here
            return self._reply(session, Classified(kind="backchannel", by="rules"), "", session.run_id)
        last = thread.last_meeting()
        if self.kept_meeting is not None and last is not None and self.kept_meeting[0] == last.run_id:
            session.thread_id = thread.id
            return self.continue_meeting(session.id)  # §11.13: kept open in this run of the app: its own recap
        return self.continue_thread(session, thread)

    @staticmethod
    def _kept_last(thread: TopicThread) -> bool:
        """The owner kept it open: the thread says so, or its last meeting ended with "Keep it open" (it reads "open"
        again while a continued meeting is at the table)."""
        last = thread.last_meeting()
        return thread.status == "kept" or (last is not None and last.ended == "kept")

    @staticmethod
    def _left_there(session: Session) -> str:
        """B3-fix item 15: "Okay, we'll leave it there." once; later declines are worded afresh."""
        said = session.left_there_said
        session.left_there_said = said + 1
        return LEFT_THERE if not said else LEFT_THERE_AGAIN[(said - 1) % len(LEFT_THERE_AGAIN)]

    def _thread_check(self, session: Session, question: str, *, accepted: bool = False) -> TurnOutcome | None:
        """A3 (MEETING_SPEC §11.48): before a team is proposed, the topic is matched against the open and kept
        threads. A match is asked about once ("We've been discussing Dubai office and you kept it open. Pick that up,
        or is this new?"), never merged silently."""
        if not self.spec11 or session.floor.in_meeting or _words(question) in session.thread_new:
            return None
        # B4-fix2 F18: the thread she offered on Home is the one meant (never "Dubai office (3)" after "(4)"), and a
        # thread he was asked about and left is not asked about again
        candidates = [
            x
            for x in self.threads.all()
            if x.id not in session.thread_settled
            and (x.id == session.thread_offered or any(m.ended for m in x.meetings))
        ]
        offered = [x for x in candidates if x.id == session.thread_offered]
        thread = threads_match(offered, question) or threads_match(candidates, question)
        if thread is None:
            return None
        how = "kept it open" if self._kept_last(thread) else "left it open"
        lead = (
            f"We've been discussing {thread.title} and you {how}."
            if not session.thread_asked
            else f"{thread.title[:1].upper()}{thread.title[1:]} is still open from before."
            if session.thread_asked % 2
            else f"You {how} {thread.title}, as before."
        )
        session.thread_asked += 1  # B3-fix item 15: asked again later, it is worded afresh (never said twice)
        line = f"{lead} Pick that up, or is this new?"
        session.asked = Asked(kind="thread", ref=f"{thread.id}|{'accepted' if accepted else ''}", text=question)
        return self._reply(session, Classified(kind="answerable_now", by="rules"), line, session.run_id)

    def _thread_answered(self, session: Session, asked: Asked, text: str) -> TurnOutcome | None:
        said = text.strip().replace("\u2019", "'")
        if (
            START_NEW.match(said)
            or re.search(r"(?i)\b(?:new|different|something\s+else|another)\b", said)
            or (_NO.match(plain(said)))
        ):
            left = self.threads.get(asked.ref.partition("|")[0])
            if left is not None:
                self._settle_thread(session, left, asked.text)
            return self._new_with(session, asked.text, asked.ref.split("|")[1:])
        thread = self.threads.get(asked.ref.partition("|")[0])
        if PICK_IT_UP.search(said) and thread is not None:
            return self.continue_thread(session, thread)
        session.asked = asked  # not an answer yet: she asked once; the question stands
        if self._yes_no(asked, text) is not None and thread is not None:
            # B4-fix3 F18 (31 Dec, "ask once at most"): a plain yes to "Pick that up, or is this new?" is the first one
            # she named (before: "Sorry, which one: …?")
            return self.continue_thread(session, thread)
        return None

    def _thread_run(self, thread: TopicThread) -> RunContext | None:
        """The thread's last meeting run: in memory, or rebuilt from the saved result and plan (after a restart)."""
        last = thread.last_meeting()
        if last is None:
            return None
        run = self.orchestrator.runs.get(last.run_id)
        if run is not None and run.result is not None:
            return run
        if thread.result is None or thread.plan is None:
            return None
        from app.agents.graph import ChatResult

        try:
            result = ChatResult.model_validate(thread.result)
            plan = Plan.model_validate(thread.plan)
        except Exception as exc:
            logger.warning("Thread {}: its last meeting could not be rebuilt ({})", thread.id, exc)
            return None
        if not boardroom._options(result.decision_frame):
            result.decision_frame = self._frame_of(thread) or result.decision_frame  # F19: never only "Wait"
        self._mend_part_time(thread, result)
        run = RunContext(run_id=last.run_id, message=thread.question or result.message, agree=True)
        run.result, run.plan, run.approved = result, plan, True
        run.approval.set()
        self.orchestrator.runs[run.run_id] = run
        return run

    def _mend_part_time(self, thread: TopicThread, result: Any) -> None:
        """B4-fix3 F24 (31 Dec): a part-time question saved before part-time was priced still held "Hire 1 as asked:
        $11,423.62 a month". Picked up again, its options are computed anew, and what the team said about the full-time
        price is left out, never presented as this one's."""
        role = part_time_role(thread.question)
        frame = result.decision_frame
        if not role or frame is None or frame.part_time:
            return
        old = [o for o in frame.options if re.match(r"(?i)hire\b", o.name)]
        result.decision_frame = self._frame_of(thread) or frame
        figures = {f"{abs(float(o.monthly or 0)):,.2f}" for o in old if o.monthly}
        figures |= {f.replace(",", "") for f in figures}
        names_ = [o.name.lower() for o in old]

        def full(sentence: str) -> bool:
            low = sentence.lower()
            return any(f in low for f in figures) or any(n in low for n in names_) or bool(_FULL_TIME.search(low))

        def rest(text: str) -> str:
            return "".join(x for x in re.split(r"(?<=[.!?\n])(?=\s|$)", text) if not full(x)).strip()

        for agent in result.agents:
            agent.text = rest(agent.text)
        result.answer = rest(result.answer)
        if full(thread.stands):
            thread.stands = "the team gave its findings; the price of a part-time one is still to be worked out"
        thread.open_items = [x for x in thread.open_items if not full(x)] or ["the costs"]
        for memory in thread.memory.values():
            for entries in (memory.found, memory.said):
                entries[:] = [e for e in entries if not full(e.text)]
        logger.info("Thread {}: its part-time question had full-time figures; computed again", thread.id)

    def _frame_of(self, thread: TopicThread) -> Any:
        """B4-fix2 F19: the decision's options and costs, computed again in code from its question."""
        from app.agents.decision_frame import build_frame

        if not clean(thread.question):
            return None
        try:
            return build_frame(thread.question, self.orchestrator.ctx_factory(""))
        except Exception as exc:  # no books: the thread still opens
            logger.warning("Thread {}: its options could not be computed ({})", thread.id, exc)
            return None

    def _run_from_memory(self, thread: TopicThread) -> RunContext | None:
        """B4-fix2 F19 (29 Dec: only her seat was at the table, one option was read, and the team "hadn't landed
        yet"): a thread without its saved result (parked while the team worked, or an unreadable file) still has its
        team, what each of them found, and its question."""
        from app.agents.graph import ChatResult

        team = [a for a in thread.team if a in REGISTRY and a not in _NOT_SEATED]
        if not team or not thread.question:
            return None
        last = thread.last_meeting()
        seats = [AgentInstance(type=a, name=REGISTRY[a].name, brief=thread.question) for a in team]
        found = {a: " ".join(e.text for e in thread.memory[a].found[-3:]) for a in team if a in thread.memory}
        agents = [
            AgentResult(agent_id=s.id, type=s.type, name=s.name, brief=s.brief, text=found.get(s.type, ""))
            for s in seats
        ]
        run = RunContext(run_id=last.run_id if last else f"run_{thread.id}", message=thread.question, agree=True)
        run.plan = Plan(intent="decision", team=seats, planner="the thread's memory")
        run.result = ChatResult(
            run_id=run.run_id, message=thread.question, answer="", intent="decision", planner=run.plan.planner,
            team=seats, approved=True, agents=agents, metrics=[], artifacts=[], citations=[],
            decision_frame=self._frame_of(thread), assumptions_to_confirm=0, verified=False, issues=[],
            advisor_provider="", advisor_model="", usage=Usage(), timings_ms={}, elapsed_ms=0.0,
        )  # fmt: skip
        run.approved = True
        run.approval.set()
        self.orchestrator.runs[run.run_id] = run
        logger.info("Thread {}: its table was rebuilt from the thread's memory ({} seats)", thread.id, len(seats))
        return run

    @staticmethod
    def _open_item_said(thread: TopicThread, raw: str) -> str:
        """An open item as the opening says it: "the costs are assumptions to confirm"; after the first, with its
        owner ("the market data for Leo")."""
        item = raw[:1].lower() + raw[1:] if raw[1:2].islower() else raw  # "Still open: the office costs …"
        item = item.rstrip(". ")
        owner = thread.owners.get(raw, "")
        if raw != thread.open_items[0] and owner and " for " not in item:
            item = f"{item} for {first_name(owner) or meet.name_of(owner)}"
        return item

    def continue_thread(self, session: Session, thread: TopicThread) -> TurnOutcome:
        """A2 (MEETING_SPEC §11.47, 11.48): the thread's team is re-seated with no introductions, she says in one
        sentence where it stands, and it starts from the open items. Works after a restart (the run is rebuilt from
        the thread)."""
        rules = Classified(kind="answerable_now", by="rules")
        session.asked = None
        if thread.later and not thread.meetings and thread.question:
            # B4b (7.6): saved while no model answered, never discussed: no "the team gave its findings"
            session.thread_id, session.counsel = thread.id, None
            if self.basic:
                said = f"You said: {thread.context[-1].rstrip('.')}." if thread.context else ""
                line = f"{thread.title} is saved, still undecided. {said}".strip()
                return self._reply(session, rules, line, session.run_id)
            return self._agree(session, thread.question, on=thread)
        run = self._thread_run(thread) or self._run_from_memory(thread)
        session.thread_id = thread.id
        day = spoken_day(thread.updated)
        stands = thread.stands or "the team gave its findings"
        items = [self._open_item_said(thread, raw) for raw in thread.open_items[:2]]
        items = items[:1] + [i for i in items[1:] if len(i.split()) <= 6]  # a second only when short
        # B3-fix4 A3: the opening names what the close left open (up to two; the second with its owner), and the yes
        # goes to the first item's owner
        first = items[0] if items else ""
        start = " Where would you like to start?"
        if first:
            start = f" Still open: {', and '.join(items)}. Shall we start there?"
        line = f"Back to {thread.title}: on {day} {stands}.{start}"
        if run is None:
            # B3-fix5 C2: the boardroom, always (17 Dec: "after clicking a thread the app stays on Home")
            outcome = self._reply(session, rules, line, session.run_id)
            return outcome.model_copy(update={"go_to": "boardroom", "kind": "continue", "topic": thread.title})
        session.floor.wake()
        session.reopened, session.recapped = thread.id, ""
        roster = [a for a in thread.team if a in REGISTRY] or ([i.type for i in run.plan.team] if run.plan else [])
        session.floor.open_round(run.run_id, run.message, session.depth, roster=roster)
        self._open_record(session, run)
        session.floor.wait_for_owner(run.run_id, "continue")
        session.run_id = session.decision_run_id = run.run_id
        if self.kept_meeting is not None and self.kept_meeting[0] == run.run_id:
            self.kept_meeting = None
        self._end_cost()
        for agent in roster:  # A2: introductions only the first time a team meets on a thread
            if agent not in thread.introduced:
                thread.introduced.append(agent)
        self.threads.save(thread, touch=False)  # B3-fix4 B3: opening a thread keeps its date on Home
        if first:
            # "Shall we start there?": a yes gives the open item to the agent it belongs to (the costs to George)
            owner = thread.owners.get(thread.open_items[0]) or room.owner_of(first, roster)
            if owner is not None:
                # a yes: that agent answers from its own thread memory, with the date (B1), never a model's guess
                session.asked = Asked(kind="open_item", ref=owner, text=first)
        outcome = self._reply(session, rules, line, run.run_id)
        # B3-fix item 13: the table's title is the thread's ("Dubai office"), after a restart too
        update = {"go_to": "boardroom", "meeting": "open", "kind": "continue", "topic": thread.title}
        return self._seated(session, outcome.model_copy(update=update))

    def meeting_record(self, session_id: str) -> MeetingRecord | None:
        """The record of the meeting at the table in this session (None: no meeting). Just closed, it still takes the
        last lines ("Thank you, everyone.") until the owner's next turn."""
        session = self.sessions.get(session_id)
        if session is None or session.record is None:
            return None
        if session.floor.seats() is None and session.floor.state is not FloorState.CLOSED:
            return None
        return session.record

    def _shelve_record(self, session: Session) -> None:
        """The meeting closed or was parked: its record is kept (saved, and for "Continue the meeting")."""
        record, session.record = session.record, None
        if record is not None:
            # B3 A3 (was F179's `last_record`): a one-to-one after the meeting carries its thread, wherever it is
            kept = self.kept_meeting is not None and self.kept_meeting[0] == record.meeting_id
            self._thread_end(session, record, "kept" if kept else "closed")
            record.save()
            self.records[record.meeting_id] = record
            for old in list(self.records)[:-20]:
                self.records.pop(old, None)

    def note_owner(self, session_id: str, text: str, *, via: str) -> None:
        """F149 (9 Dec): every owner turn in a meeting, voice or typed, goes on the record and into its transcript as
        heard, as "Owner (<name>)" with how it came ("voice" or "typed"), whichever path then handles it."""
        session = self.session(session_id)
        if session.record is not None and session.floor.state is FloorState.CLOSED:
            return  # the meeting is over: what the owner says next is not its talk
        record = self.meeting_record(session.id)
        if record is not None:
            record.note("founder", text, floor=session.floor.holder_state(), via=via)

    def note_said(self, session_id: str, speaker: str, text: str, run_id: str | None = None, kind: str = "") -> None:
        """A line the floor allowed and the voice is saying: it goes on the record and into the transcript."""
        if self.speech is not None:
            self.speech.note(text)  # §12.12: never the same phrasing twice in a meeting, whoever said it
        session = self.sessions.get(session_id)
        if session is not None:
            self.turn_step.event(session, "said", speaker=speaker, text=text)  # B1: the record's last 20 lines
        if session is not None and speaker != HOST_AGENT:
            self._thread_note(session, speaker, "said", text)  # B3 B1: what the agent said, on its thread
        record = self.meeting_record(session_id)
        if session is None or record is None:
            return
        record.floor = session.floor.snapshot()
        run = self.orchestrator.runs.get(run_id) if run_id else None
        answered_by = run_id if run is not None and run.solo else None
        record.note(speaker, text, floor=session.floor.holder_state(), run=answered_by, kind=kind)

    def _recall(self, session: Session, text: str) -> TurnOutcome | None:
        """§11.20: "Repeat what you said" / "What did the Financial Analyst say?" are answered from the record, by the
        one who holds the floor (the agent itself repeats its own words, in its own voice). Never a new run."""
        record = self.meeting_record(session.id)
        if record is None or not self.spec11:
            return None
        recalled = record.recall(text, session.floor.talking_to, self.agent_named)
        if recalled is None:
            return None
        who, words = recalled
        rules = Classified(kind="answerable_now", by="rules")
        if who == HOST_AGENT:
            return self._reply(session, rules, words, session.run_id)
        words = spoken_text(words)  # B3-fix2 item 16: said in round figures (the card keeps the exact ones)
        if who != session.floor.talking_to and who in REGISTRY:
            self.talk_to(session.id, who)
        self._say(session, words, kind="record", speaker=who)
        if not session.voiced:
            record.note(who, words, floor=session.floor.holder_state())
        outcome = self._reply(session, rules, "", session.run_id)
        return outcome.model_copy(update={"talking_to": who, "spoken": words})

    @staticmethod
    def _decision_words(text: str, one_to_one: bool = False) -> bool:
        """A decision said in the meeting. In a one-to-one only what the agent could not answer alone counts (as the
        one-to-one rule has it): "Where should I go on holiday?" is that agent's question."""
        if thinking_of(text) or is_decision_question(text):
            return True
        return not one_to_one and intent_of(text) == "decision"

    def _follow_up_words(self, session: Session, text: str) -> bool:
        """A turn that asks about a decision: a decision itself, "What about two people?", "What if rent is higher?".
        In a one-to-one, a "what if" / "what about" is that agent's to answer (it reads the record), not a hand-over."""
        if talk_target(text) is not None or self.talk_request(text) is not None:
            return False
        if boardroom.meeting_command(text) is not None or is_leave(text):
            return False
        if self._decision_words(text, one_to_one=session.floor.talking_to is not None) or _INSTEAD.search(text):
            return True
        return session.floor.talking_to is None and bool(_WHAT_IF.match(text) or _WHAT_ABOUT.match(text))

    def _related(self, session: Session, text: str, objective: str) -> bool:
        """§11.21: the follow-up refines the decision at the table: it shares its subject ("Dubai", "office", "hire"),
        or it varies what was just discussed ("What about two people?", "What if rent is higher?", "… instead")."""
        named = meet.place_in(text)
        if named and named.lower() not in objective.lower():
            return False  # another place is another decision
        topic = self._meeting_topic(session)
        if self._on_topic(text, objective) or (topic and self._on_topic(text, topic)):
            return True
        if _REFERS_BACK.search(text) or _WHAT_IF.match(text) or _WHAT_ABOUT.match(text) or _INSTEAD.search(text):
            return True  # "Can we afford it?", "What about two people?": about what is on the table
        return not self._decision_words(text)  # a decision with a subject of its own is a new question

    def _meeting_follow_up(self, session: Session, text: str) -> TurnOutcome | None:
        """§11.21 (F85): in an open meeting, a follow-up on the same decision stays in the meeting: the right agent
        answers it as a scenario on the same record, the team stays seated, and nothing new is proposed. Only a clearly
        different decision gets "That's a new question. Shall we finish Dubai first, or park it and start this one?"."""
        floor = session.floor
        record = self.meeting_record(session.id)
        if not self.spec11 or record is None or floor.state not in (FloorState.ROUND, FloorState.AGENT):
            return None
        if session.asked is not None or not self._follow_up_words(session, text):
            return None
        rules = Classified(kind="answerable_now", by="rules")
        chosen = floor.chosen if floor.talking_to and floor.chosen == floor.talking_to else None
        if chosen and not self._related(session, text, record.objective):
            # B4-fix3 F26 (31 Dec: "Do we have a recruitment manager?", asked of Priya, got "That's a new question.
            # Shall we finish the current one first, or park it …?"): the agent he is talking to answers, always
            return None
        if not self._related(session, text, record.objective):
            session.asked = Asked(kind="new_question", ref=record.meeting_id, text=text)
            return self._reply(session, rules, new_question(self._short_topic(session, record)), session.run_id)
        return self._scenario_turn(session, text)

    def raises_new(self, session: Session, text: str) -> bool:
        """B4-fix5 F43 (1 Jan: "Can we do a pop-up store at a trade fair in Dubai?" in the CFO meeting went to George:
        "It depends"): a decision of its own, on another subject than the meeting's, said to nobody by name and
        with no seat selected. A fixed rule: no model decides whether it is new."""
        record = self.meeting_record(session.id)
        if record is None or session.floor.state not in (FloorState.ROUND, FloorState.AGENT):
            return False
        if session.asked is not None and session.asked.kind in (*_HIS_ANSWER_FIRST, "new_question"):
            return False
        thing = _STARTS_A_THING.match(clean(text))
        if re.match(r"(?i)^\W*do\s+(?:we|i)\s+have\b", text):
            return False  # "Do we have a recruitment manager?" asks what there is
        if thing is None or single_metric(text) or room.missing_role(text, self.agent_named) is not None:
            return False
        about = content_words(thing["what"])
        if not about - _NO_THING or about & (_HOW_TO_DO_IT | _THE_MEETING):
            return False
        return not self._related(session, text, self._table_question(session) or record.objective)

    def new_question_turn(self, session: Session, text: str) -> TurnOutcome:
        """ "That's a new question. Shall we finish … first, or park it and start this one?"."""
        record = self.meeting_record(session.id)
        topic = self._short_topic(session, record) if record is not None else "this one"
        session.asked = Asked(kind="new_question", ref=session.floor.meeting or "", text=clean(text) or text)
        rules = Classified(kind="answerable_now", by="rules")
        return self._reply(session, rules, new_question(topic), session.run_id)

    def _scenario_turn(self, session: Session, text: str, agent: str | None = None) -> TurnOutcome:
        """§11.21: a follow-up inside the decision at the table, answered by the agent whose part it is (`agent`, or by
        the role cards' topics) as a turn on the same record; the team stays seated."""
        floor = session.floor
        seated = floor.seats() or []
        agent = (
            agent
            or boardroom.owner_of(text, seated)
            or ("financial_analyst" if "financial_analyst" in seated or not seated else seated[0])
        )
        was = floor.talking_to
        floor.talk_to(agent, handed=True)  # the floor passes to the agent whose part it is; the team stays seated
        running = self._running(session)
        if running is not None and running.run_id == floor.meeting:
            outcome = self._beside_team(session, running, text)  # the meeting's own research is still finishing
        else:
            self._drop_previous(session, running, agent)
            outcome = self._ask_one(session, text)
        if outcome.run_id and outcome.started_run:
            session.scenario_runs[outcome.run_id] = text
        # §11.37 (F112): the right agent simply answers, as a turn; never "That's one for the People & Ops."
        reply = "" if was == agent or self.spec11 else boardroom.hand_over(agent)
        return outcome.model_copy(update={"reply": reply, "talking_to": agent, "kind": "answerable_now"})

    def _short_topic(self, session: Session, record: MeetingRecord) -> str:
        # B4-fix5 F43 (1 Jan: "Okay, I'll park Dubai" in the CFO meeting): what the meeting at the table is about
        question = self._table_question(session) or record.objective
        place = meet.place_in(question)
        if place:
            return place
        topic = self._meeting_topic(session) or _topic(question)
        if re.match(r"(?i)^(?:this|that|these|those|our|your|my)\b", topic or ""):
            # B3-fix item 15: a frame subject "This hire" is never "the This hire"
            return boardroom.topic_words(question) or "the current one"
        return f"the {topic}" if topic and not topic.lower().startswith("the ") else (topic or "this one")

    def _new_question_answered(self, session: Session, asked: Asked, text: str) -> TurnOutcome | None:
        """ "Shall we finish Dubai first, or park it and start this one?": finish keeps the meeting as it is; park keeps
        it open (it can be continued) and the new decision starts its own journey."""
        words = plain(text)
        rules = Classified(kind="answerable_now", by="rules")
        record = self.meeting_record(session.id)
        topic = self._short_topic(session, record) if record is not None else "this one"
        # B4-fix3 F18: "This is something which came up to my mind now" and "Take that up" answer it too: the new one
        said = text.strip().replace("\u2019", "'")
        if PARK_IT.search(words) or narrow.NEW_SUBJECT.search(said) or narrow.TAKE_UP.match(said):
            meeting = self.orchestrator.runs.get(session.floor.meeting or "")
            if meeting is not None:
                self.kept_meeting = (meeting.run_id, meeting.message, session.floor.depth or session.depth)
                own = self.threads.by_run(meeting.run_id)
                if own is not None:
                    session.thread_id = own.id  # F43: the discussion parked is the one at the table, never another
            session.floor.closed()
            session.floor.wake()
            self._shelve_record(session)
            session.thread_new.add(_words(asked.text))  # new: never "pick Dubai office up, or is this new?"
            outcome = self._agree(session, asked.text)
            new = boardroom.topic_words(asked.text)
            lead = "" if not new or content_words(new) & content_words(outcome.reply) else f"Now, {new}. "
            reply = f"Okay, I'll park {topic}; you can continue it any time. {lead}{outcome.reply}".strip()
            return outcome.model_copy(update={"reply": reply, "meeting": "kept"})
        if FINISH_FIRST.search(words) or _NO.match(words):
            return self._reply(session, rules, f"Okay, let's finish {topic} first.", session.run_id)
        return None  # not an answer: the turn is taken as itself

    # --- §11.39 announced fallback to the local model ------------------------------------------------------------
    def _usage_limit(self, provider: str, to: LLMProvider | None = None, agent: str = "") -> None:
        """A cloud call failed over to another model (§11.39 and M7h-lite item 7, as replaced by F146 on 9 Dec).

        - To the next row in the member's list (the same provider or another): nothing is said. A small badge flashes
          by the Advisor's face for about 4 s, "Switching to <row label>" (an event the boardroom shows, never voiced).
        - To the local model: the badge, and she says once per meeting, at the next pause, "I'm switching to local mode
          for now." Without a list (the M7a single key) the meeting then stays local (no call against the limit)."""
        router = self.orchestrator.router
        if not self.spec11 or router.stay_local:
            return
        meeting = [s for s in self.sessions.values() if s.floor.in_meeting]
        if not meeting:
            return  # outside a meeting each call falls back on its own, as before
        label = provider_label(provider)
        local = router.pool is None or to is None or not to.is_cloud
        if router.pool is None or to is None:
            router.stay_local = True
            self.local_since = (label, self.clock())
        # F166 (fix round 9): the line, the badge and the header agree. "I'm switching to local mode for now." is said
        # only when the Advisor's own calls move to local (all calls, or hers); an agent alone on local is named in
        # the header, with no line.
        advisor = router.stay_local or agent in ("", "advisor")
        if local and not advisor:
            router.local_agents[agent] = time.time() + LOCAL_AGENT_S  # the header names it; nothing is said
            return
        local_model = to if to is not None and not to.is_cloud else router.local
        target = local_badge(local_model) if local or to is None else f"{provider_label(to.name)} · {to.model}"
        for session in meeting:
            self._switch_badge(session, target)
            if not local or session.floor.meeting in self.limit_announced:
                continue  # a row-to-row switch is never said; the local line once per meeting
            self.limit_announced.add(session.floor.meeting or "")
            self._say(session, LIMIT_SWITCH, kind="limit")

    def _cloud_busy(self, provider: str) -> None:
        """B1f item 3: a cloud call waits at its provider's per-minute limit (it stays on that model): once per meeting
        (or once outside one) she says "The cloud model is busy; answers may be slower." at the next pause."""
        sessions = [s for s in self.sessions.values() if s.floor.in_meeting] or list(self.sessions.values())[-1:]
        for session in sessions:
            key = session.id  # B3-fix2 item 5: once (it was said on Home and again in the meeting)
            if key in self.busy_announced:
                continue
            self.busy_announced.add(key)
            logger.info("{} is at its per-minute limit: answers wait for it (same model)", provider)
            self._say(session, CLOUD_BUSY, kind="limit")

    def _local_warming(self, provider: LLMProvider) -> None:
        """B4a (design 4.2): an owner turn on a local model that is still warming up: she says so once per warm-up; the
        call goes ahead, slowly."""
        health = getattr(provider, "health", None)
        if not isinstance(health, LocalModelHealth):
            return
        if health.state is not LocalState.WARMING_UP:
            self.warming_said = self.warming_said and not health.usable
            return
        if self.basic:
            return  # B4b (7.6): she has said that no model answers; not a second story beside it
        if not self.warming_said and self.sessions:
            self.warming_said = True
            sessions = [s for s in self.sessions.values() if s.floor.in_meeting] or list(self.sessions.values())[-1:]
            for session in sessions:
                self._say(session, WARMING_UP, kind="limit")

    def _model_switched(self, provider: str, to: LLMProvider | None = None, agent: str = "") -> None:
        """B1f item 3: a call moved to another model for a reason `_usage_limit` does not announce (a refused key, a
        busy or failed call): the badge by the Advisor's face, so a switch mid-answer is always seen (no line)."""
        if not self.spec11 or to is None:
            return
        local = local_badge(to)
        target = local if not to.is_cloud else f"{provider_label(to.name)} · {to.model}"
        for session in [s for s in self.sessions.values() if s.floor.in_meeting]:
            self._switch_badge(session, target)

    def _switch_badge(self, session: Session, target: str) -> None:
        """F146: "Switching to <row label>" by the Advisor's face; the same switch again within 4 s is not re-sent."""
        text = SWITCHING_TO.format(to=target)
        last = self.switch_shown.get(session.id)
        if last is not None and last[0] == text and self.clock() - last[1] < SWITCH_BADGE_S:
            return
        self.switch_shown[session.id] = (text, self.clock())
        self.turn_step.event(session, "model_switch", to=target)  # B1: the record's model status
        self._emit(session, "narration", text=text, kind="switching", chatter=True)

    def dev_fail_turn(self) -> bool:
        """The simulator's "the next owner turn fails inside" (fix round 3, F134: the recovery outcome keeps the agreed
        seats). Only with fake models."""
        if getattr(self.orchestrator.router.local, "name", "") != "fake":
            return False
        self.dev_fault = True
        return True

    def dev_agent(self, agent: str, delay_s: float = 0.0, fail: bool = False, disagree: str | None = None) -> bool:
        """B1f (the simulator and the browser tests, fake models only): the named agent asked alone is slow and/or its
        own call fails, as on Groq on 13 Dec. A delay and fail of 0/False clears it. B2 Part B: `disagree` is what this
        agent will raise a hand to say after the next answer of another agent at the table ("" clears it)."""
        if getattr(self.orchestrator.router.local, "name", "") != "fake":
            return False
        kind = agent if agent in REGISTRY else self.agent_named(agent)
        if kind is None or kind == HOST_AGENT:
            return False
        if disagree is not None:
            if disagree.strip():
                self.dev_points[kind] = disagree.strip()
            else:
                self.dev_points.pop(kind, None)
            if delay_s <= 0 and not fail:
                return True
        if delay_s <= 0 and not fail:
            self.orchestrator.dev_agents.pop(kind, None)
        else:
            self.orchestrator.dev_agents[kind] = {"delay_s": max(0.0, min(delay_s, 60.0)), "fail": fail}
        return True

    def dev_restart(self) -> bool:
        """B3 (browser tests, fake models only): forget what lives only in memory, as an app restart does (the meeting
        kept open in this run); threads and the agents' memory are read from disk."""
        if getattr(self.orchestrator.router.local, "name", "") != "fake":
            return False
        self.kept_meeting = None
        # B3-fix item 13: the runs of earlier meetings and their events are gone too
        gone = {m.run_id for thread in self.threads.all() for m in thread.meetings}
        for run_id in gone:
            self.orchestrator.runs.pop(run_id, None)
        self.bus.forget(gone)
        return True

    def dev_drop_threads(self) -> bool:
        """B3 (browser tests, fake models only): a spec that kept a thread open drops it when it ends, so the specs
        after it in the same backend are not asked "Pick that up, or is this new?"."""
        if getattr(self.orchestrator.router.local, "name", "") != "fake":
            return False
        for thread in self.threads.all():
            if thread.status in ("open", "kept", "proposed"):
                thread.status = "dropped"
                self.threads.save(thread)
        self.kept_meeting = None
        return True

    def dev_no_open_items(self) -> bool:
        """B3-fix4 B2 (browser tests, fake models only): the kept threads as the 17 Dec close left them, with nothing
        recorded as open, so Continue's "Yes, let's start there." has no item to go to."""
        if getattr(self.orchestrator.router.local, "name", "") != "fake":
            return False
        for thread in self.threads.all():
            if thread.status == "kept":
                thread.open_items, thread.owners = [], {}
                self.threads.save(thread, touch=False)
        return True

    def dev_thread_title(self, title: str) -> bool:
        """B3-fix5 C2 (browser tests, fake models only): the kept threads' title as the 17 Dec echo left it ("Go ahead
        with sorry I didn't"), so the card is shown to open a thread whatever its title says."""
        if getattr(self.orchestrator.router.local, "name", "") != "fake" or not title.strip():
            return False
        for thread in self.threads.all():
            if thread.status == "kept":
                thread.title = title.strip()[:80]
                self.threads.save(thread, touch=False, retitle=True)
        return True

    def dev_team(self, delay_s: float) -> bool:
        """B2b item 3 (the simulator and tests, fake models only): the next agreed team's research takes `delay_s`, as
        a team on a throttled cloud model does. 0 clears it."""
        if getattr(self.orchestrator.router.local, "name", "") != "fake":
            return False
        self.orchestrator.dev_team_s = max(0.0, min(float(delay_s), 120.0))
        return True

    # --- B2 Part B: raised hands in the discussion ------------------------------------------------------------------
    def point_after(self, session_id: str, answered: str, answer: str = "", question: str = "") -> str | None:
        """B2 Part B (founder rule): after `answered`'s answer, an agent at the table with something relevant to add
        (it disagrees, corrects a figure, has a related finding) raises a hand: ✋ on its seat. It never takes the
        floor: the Advisor gives it when the speaker has finished (B4-fix6 D2) or the owner says "go ahead <name>". The
        next agent whose hand went up (one more each time it is asked). None: nobody else has anything to add."""
        session = self.sessions.get(session_id)
        if session is None or not self.spec11 or not answered or answered == HOST_AGENT:
            return None
        floor = session.floor
        for agent in self.turn_step.seats(session):
            if agent in (answered, HOST_AGENT) or agent not in REGISTRY or agent in floor.hands:
                continue
            point = self.dev_points.get(agent, "") or self._point_of(session, agent, answer, question)
            if point and floor.raise_point(agent, point, answered):
                self.dev_points.pop(agent, None)  # said once
                logger.info("Raised hand: {} has a point on {}'s answer", agent, answered)
                return agent
        return None

    def _point_of(self, session: Session, agent: str, answer: str, question: str = "") -> str:
        """B2b item 1 (founder rule): what `agent` has to add to the answer just given, from its own findings in this
        meeting and the meeting record. A finding of its own that was never said at the table (`boardroom.new_point`
        against every line of the record's talk), not a disclaimer and not another agent's figure, that
        - corrects a figure: it gives a different figure on the same subject as the answer;
        - contradicts it: the same subject with the opposite sense ("no"/"not" on one side only); or
        - adds a directly related risk: a risk or condition word and the answer's (or the question's) subject.
        "": nothing to add (the hand stays down). Code's reading of checked sentences; no model call, no new figure."""
        if not answer.strip():
            return ""
        decision = self.orchestrator.runs.get(session.floor.meeting or "") or self._open_decision(session)
        result = decision.result if decision is not None else None
        people = boardroom.reporters(result) if result is not None else []
        mine = next((a for a in getattr(result, "agents", []) or [] if a.type == agent and a.status == "done"), None)
        if mine is None:
            return ""
        record = self.meeting_record(session.id)
        heard = [t.text for t in record.talk] if record is not None else []
        heard += [answer, *self._hand_points.get(session.id, set())]
        about = boardroom._content(answer) - _POINT_FILLER
        asked = boardroom._content(question) - _POINT_FILLER
        for sentence in boardroom.statements(mine):
            if (
                boardroom._DISCLAIMER.search(sentence)
                or _NOT_A_POINT.search(sentence)
                or _said_already(sentence, heard)
            ):
                continue
            if people and boardroom.borrowed_point(sentence, mine, people):
                continue
            words = boardroom._content(sentence) - _POINT_FILLER
            shared = words & about
            figures, theirs = boardroom._values(sentence), boardroom._values(answer)
            corrects = bool(shared and figures and theirs and not figures & theirs)
            negated = bool(words & boardroom._NEGATED) != bool(about & boardroom._NEGATED)
            contradicts = len(shared) >= 3 and negated
            risk = bool(_POINT_RISK.search(sentence)) and (len(shared) >= 2 or len(words & asked) >= 2)
            if sentence.startswith(MITIGATION_LEAD):
                # B2b-fix item 4: a mitigation is a point only when it answers the topic (its own words, not the lead's)
                own = words - boardroom._content(MITIGATION_LEAD)
                corrects = contradicts = False
                risk = len(own & about) >= 2 or len(own & asked) >= 2
            if corrects or contradicts or risk:
                self._hand_points.setdefault(session.id, set()).add(sentence)  # never the same point twice
                why = "corrects a figure" if corrects else "contradicts" if contradicts else "a related risk"
                logger.info("{} has a point on the answer ({}): {}", agent, why, sentence)
                return sentence
        return ""

    def give_line(self, agent: str, at: int = 0, *, report: bool = False, quiet: bool = False) -> str:
        """B4-fix6 D2: the Advisor gives a raised hand the floor, and asks for its point, its concern or what it needs
        cleared up, briefly (`report`: for what the team's work found; `quiet`: it found nothing). `at`: the wording."""
        who = first_name(agent) or meet.name_of(agent)
        lines = _GIVE_QUIET if quiet else _GIVE_REPORT if report else _GIVE_HAND
        return lines[at % len(lines)].format(who=who)

    def hand_reply(
        self, session_id: str, agent: str, point: str, *, report: bool = False, back: bool = False
    ) -> list[tuple[str, str]]:
        """B4-fix6 D2: the answer to a raised hand's point: from the agent at the table it concerns, when that one has
        something of its own on it that has not been said; else the Advisor's own short line. Code's reading of
        checked sentences: no model call (no wait), no new figure, no promise. `back`: the last hand: then the floor
        is the owner's again."""
        session = self.session(session_id)
        who = first_name(agent) or meet.name_of(agent)
        name = self.profiles.load().first_name if self.profiles is not None else ""
        ends = f" Back to you{f', {name}' if name else ''}." if back else ""
        if report:
            return [(HOST_AGENT, f"Thank you, {who}.{ends}")]
        seats = [a for a in self.turn_step.seats(session) if a not in (agent, HOST_AGENT) and a in REGISTRY]
        owner = role_cards.owner_of(point, seats)
        said = self._on_point(session, owner, point) if owner is not None else ""
        if owner is not None and said:
            theirs = first_name(owner) or meet.name_of(owner)
            lines = [(HOST_AGENT, f"Thanks, {who}. {theirs}, that one is yours."), (owner, said)]
            return [*lines, (HOST_AGENT, f"Thank you both.{ends}")] if back else lines
        if point.rstrip().endswith("?"):
            line = f"Good question, {who}. We have nothing on that yet, so it stays open."
        elif _POINT_RISK.search(point):
            line = f"Thanks, {who}. That's a risk to weigh before we decide."
        elif boardroom._values(point):
            line = f"Thanks, {who}. Let's keep that in mind when we compare the options."
        else:
            line = f"Thanks, {who}. That's good to know."
        return [(HOST_AGENT, f"{line}{ends}")]

    def _on_point(self, session: Session, agent: str, point: str) -> str:
        """What `agent` has of its own on another agent's point, not yet said at the table ("": nothing)."""
        decision = self.orchestrator.runs.get(session.floor.meeting or "") or self._open_decision(session)
        result = decision.result if decision is not None else None
        mine = next((a for a in getattr(result, "agents", []) or [] if a.type == agent and a.status == "done"), None)
        if mine is None or result is None:
            return ""
        record = self.meeting_record(session.id)
        heard = [point, *self._hand_points.get(session.id, set())]
        heard += [t.text for t in record.talk] if record is not None else []
        about, people = boardroom._content(point) - _POINT_FILLER, boardroom.reporters(result)
        for sentence in boardroom.statements(mine):
            if (
                boardroom._DISCLAIMER.search(sentence)
                or _NOT_A_POINT.search(sentence)
                or _said_already(sentence, heard)
                or boardroom.borrowed_point(sentence, mine, people)
            ):
                continue
            if len((boardroom._content(sentence) - _POINT_FILLER) & about) >= 2:
                self._hand_points.setdefault(session.id, set()).add(sentence)
                return sentence
        return ""

    def give_point(self, session_id: str, agent: str | None = None) -> tuple[str, str] | None:
        """B2 Part B: the raised hand of `agent` (the first one when None) is given the floor: its hand comes down and
        it holds the floor, so the owner's follow-up is answered by it. (the agent, its point); None: no such hand."""
        session = self.sessions.get(session_id)
        if session is None:
            return None
        floor = session.floor
        agent = agent or (floor.hands[0] if floor.hands else None)
        if agent is None or agent not in floor.hands:
            return None
        point = floor.points.get(agent, "")
        floor.give_hand(agent)
        if not point:
            return None
        floor.talk_to(agent)
        return agent, point

    def _hand_turn(self, session: Session, agent: str, chair: bool = False) -> TurnOutcome:
        """B2 Part B: "Go ahead, Victor.": the raised hand's point, said by that agent (it then holds the floor).
        B2b-fix item 3 (`chair`): "Yes, let's continue." while the hand waits, or "Devil's Advocate had a point": the
        Advisor gives it the floor ("Victor has a point. Victor?") and it says its point; a hand that came down unsaid
        is given too. The agent that was answering never goes on while a hand waits."""
        rules = Classified(kind="answerable_now", by="rules")
        floor = session.floor
        given = self.give_point(session.id, agent)
        if given is None and agent in floor.unsaid:
            given = agent, floor.unsaid.pop(agent)
            floor.talk_to(agent)
        if given is None:
            return self._reply(session, rules, "", session.run_id)
        session.asked = None
        logger.info("Raised hand: {} is given the floor", agent)
        outcome = self._reply(session, rules, given[1], session.run_id).model_copy(update={"point_by": given[0]})
        return outcome.model_copy(update={"give_line": self.give_line(agent)}) if chair else outcome

    def pointed_hand(self, session: Session, text: str) -> str | None:
        """B2b-fix item 3 (14 Dec): the raised hand this turn gives the floor to. While a hand waits, "continue / go on
        / carry on / let's continue / keep going / keep hashing it out" is for that hand, never the agent that was
        answering; "Devil's Advocate had a point", "Victor raised his hand", "let Victor speak" is for that agent's
        hand (or its point that came down unsaid). None: not such a turn."""
        floor = session.floor
        if not floor.in_meeting or len(text.split()) > 20:
            return None
        said = text.strip().replace("\u2019", "'")
        waiting = [a for a in floor.hands if a in floor.points]
        named = self._hand_named(said)
        if HAND_POINTED.search(said):
            if named is not None:
                return named if named in waiting or named in floor.unsaid else None
            known = waiting or list(floor.unsaid)
            return known[0] if len(known) == 1 else None
        if waiting and (HAND_CONTINUE.search(said) or self._continue_target(session, said) is not None):
            if named is not None and named not in waiting:
                return None  # "Continue, George." is the owner's choice: George goes on
            return named or waiting[0]
        return None

    def _hand_named(self, said: str) -> str | None:
        """The one agent named in the turn, by role ("Devil's Advocate") or first name ("Victor"), else None."""
        named = [a for a in named_agents(said) if a in REGISTRY and REGISTRY[a].spawnable]
        firsts = {n.lower(): a for a, n in first_names().items()}
        named += [firsts[w.lower()] for w in re.findall(r"[A-Za-z]+", said) if w.lower() in firsts]
        named = list(dict.fromkeys(named))
        return named[0] if len(named) == 1 else None

    def lower_hands(self, session_id: str) -> bool:
        """B2 Part B: the topic moved on: raised hands come down unsaid. True: a hand was up."""
        session = self.sessions.get(session_id)
        return bool(session is not None and session.floor.lower_hands())

    def dev_cost_check(self, session_id: str) -> bool:
        """The simulator's "the cost check-in comes now" (fix round 11, F176): only with fake models, in a meeting."""
        session = self.session(session_id)
        if getattr(self.orchestrator.router.local, "name", "") != "fake" or not session.floor.in_meeting:
            return False
        self.cost = CostCheck(session.id, session.floor.meeting, 0.0, 0.0, self.orchestrator.router.spent_usd)
        self.cost.asked = True
        # B1e item 2: the fake (local) model's calls wait at the gate as a cloud call does, until the owner answers
        self.orchestrator.router.gate_local = True
        self.cost.said_usd = 0.75
        sign, amount = self._money(0.75)
        session.asked = Asked(kind="cost", ref=session.floor.meeting)
        self._say(session, f"We've used about {sign}{amount} so far. Shall I continue?", kind="cost_check")
        return True

    def dev_usage_limit(self, session_id: str, provider: str, clear_s: float | None = None) -> bool:
        """The simulator's "Groq hit its limit now" (fix round 3, F131): only with fake models. The team moves to the
        local model as on a real limit, understanding is limited from here on, and the limit clears after `clear_s`."""
        if getattr(self.orchestrator.router.local, "name", "") != "fake":
            return False
        session = self.session(session_id)
        if clear_s is not None:
            self.limit_clear_s = clear_s
        session.limited_said = False  # the understanding step ran on the cloud model: it is limited now
        self._usage_limit(provider)
        return True

    def _maybe_switch_back(self, session: Session) -> None:
        """F132 (8 Dec): once the limit has cleared, the team goes back to the cloud model silently. No "Shall I switch
        back?" in a meeting: a question there would take the owner's turn."""
        router = self.orchestrator.router
        if not router.stay_local or self.local_since is None:
            return
        label, since = self.local_since
        if not session.floor.in_meeting or self.clock() - since < self.limit_clear_s:
            return
        logger.info("{} is available again: the team goes back to it quietly", label)
        self._back_to_cloud()

    def _switch_back_answered(self, session: Session, asked: Asked, text: str) -> TurnOutcome | None:
        yes = self._yes_no(asked, text)
        if yes is None:
            return None  # not an answer: the turn is taken as itself (the team stays local)
        rules = Classified(kind="answerable_now", by="rules")
        label = self.local_since[0] if self.local_since is not None else "the cloud model"
        if yes:
            self._back_to_cloud()
            back = gate.app_line(f"Okay, switching the team back to {label}.")
            return self._reply(session, rules, back, session.run_id)
        return self._reply(session, rules, gate.app_line("Okay, we'll stay on the local model."), session.run_id)

    def _back_to_cloud(self) -> None:
        self.orchestrator.router.stay_local = False
        self.local_since = None

    def _record_block(self, session: Session, agent: str) -> str:
        record = self.meeting_record(session.id)
        if record is None and session.floor.talking_to == agent:
            return self._decision_block(session, agent)
        if record is None:
            return ""
        # B1f item 3: an agent's follow-up in the meeting carries the compact record (a cloud model's per-minute limit)
        block = record.prompt_block(agent, compact=self.spec11)
        block = f"{block}\n{self._memory_block(session, agent)}".strip()  # B3 B1: its own memory of the thread
        if self.spec11:
            # §11.37 (F112): a question in the meeting is a turn, not a new run: a natural spoken answer.
            block = f"{block}\n{MEETING_TURN}".strip()
        return block

    def _memory_block(self, session: Session, agent: str) -> str:
        """B3 B1: the agent's own memory of this thread from earlier meetings (found, said, asked, decided, with dates),
        compact; figures as the engine gave them. "" with no thread or nothing remembered."""
        thread = self.thread_of(session)
        block = thread.agent_block(agent) if thread is not None else ""
        if not block:
            return ""
        return (
            f"{block}\nWhen the owner asks about earlier meetings, answer from this memory with its date; use these "
            "figures exactly and never different ones; if nothing has changed since, say so."
        )

    def _recent_record(self, session: Session) -> MeetingRecord | None:
        """F179: the open meeting's record, else the most recent one of this session (kept after it closed)."""
        return self.meeting_record(session.id) or session.record or self._thread_record(session)

    def _decision_block(self, session: Session, agent: str) -> str:
        """F179 (fix round 11): a one-to-one started from Home or the boardroom outside a meeting carries the open or
        most recent decision: its topic, the team's findings and what was said about it. "": no decision yet."""
        record = self._recent_record(session)
        if record is not None:
            lead = (
                f"ONE-TO-ONE: the founder is talking to you alone about the decision of the meeting just held: "
                f"{record.objective} Answer about this decision, from the record below and what you know; never "
                "generic points that could fit any decision."
            )
            return f"{lead}\n{record.prompt_block(agent)}\n{self._memory_block(session, agent)}".strip()
        run = self._open_decision(session)
        if run is None or run.result is None:
            question = self._undecided(session)
            if not question:
                return ""
            # B4-fix5 F44 (1 Jan: "What are the options?" to Priya got "Your question is open-ended - what decision?")
            return (
                f"ONE-TO-ONE: the founder is talking to you alone about this decision: {question} The team has not "
                "worked on it yet, so no option is worked out or priced. Answer about this decision from your own "
                "role; never ask which decision he means. Asked for the options, name the two or three practical "
                "ways you see, with no figures."
            )
        found = "\n".join(
            f"- {a.name}: {gate.findings(a.text)[:600]}" for a in run.result.agents if a.status == "done" and a.text
        )
        lead = (
            f"ONE-TO-ONE: the founder is talking to you alone about the open decision: {run.message} Answer about this "
            "decision; never generic points that could fit any decision."
        )
        return f"{lead}\nFindings so far:\n{found}" if found else lead

    def _undecided(self, session: Session) -> str:
        """B4-fix5 F40, F44: the decision being talked about while no meeting on it is open: the team she proposed for
        it, or the last one he raised in this conversation. "": none."""
        running = self._running(session)
        if running is not None and self._pending_agreement(running):
            return clean(str(running.message)) or str(running.message)
        if session.floor.pending is not None:
            return session.floor.pending.question
        raised = [clean(t.text) for t in session.local.recent() if t.role == "founder" and is_decision_question(t.text)]
        return next((q for q in reversed(raised) if q), "")

    def decision_topic(self, session_id: str) -> str | None:
        """F179: the decision a one-to-one carries (the table's topic), or None."""
        session = self.session(session_id)
        record = self._recent_record(session)
        if record is not None:
            return record.objective
        run = self._open_decision(session)
        return run.message if run is not None else None

    def _meeting_run(self, session: Session) -> RunContext | None:
        if not session.floor.in_meeting or session.floor.meeting is None:
            return None
        run = self.orchestrator.runs.get(session.floor.meeting)
        return run if run is not None and run.plan is not None and run.result is not None else None

    def _going(self, session: Session) -> str:
        """F121: "How is it going?" with no team at work: where the meeting stands, in one line."""
        topic = self._meeting_topic(session)
        if not topic:
            return NOTHING_RUNNING
        run = self._meeting_run(session)
        if run is not None and run.result is None:
            return MEETING_WORKING.format(topic=topic)
        return MEETING_GOING.format(topic=topic)

    def _meeting_topic(self, session: Session) -> str:
        run = self._meeting_run(session)
        if run is None:
            return ""
        frame = run.result.decision_frame if run.result is not None else None
        return (frame.subject if frame is not None and frame.subject else "") or _topic(run.message)

    @staticmethod
    def _on_topic(text: str, topic: str) -> bool:
        """Does the turn share a content word with the decision at the table ("Dubai", "office", "hire")?"""
        stop = {"the", "a", "an", "of", "in", "to", "for", "and", "our", "we", "what", "about", "is", "open", "small"}
        words = {w for w in re.findall(r"[a-z]{3,}", topic.lower()) if w not in stop}
        said = set(re.findall(r"[a-z]{3,}", text.lower()))
        return bool(words & said) or any(w.rstrip("s") in said or f"{w}s" in said for w in words)

    def _count_one_to_one(self, session: Session, agent: str, run_id: str, text: str = "") -> None:
        """About four one-to-one turns in a row with one agent during a meeting: she brings the meeting back."""
        topic = self._meeting_topic(session)
        if topic and session.floor.count_one_to_one(on_topic=self._on_topic(text, topic)):
            run = self._meeting_run(session)
            if re.match(r"(?i)this\b", topic) and run is not None:  # never "Let's stay focused on This hire."
                topic = boardroom.topic_words(run.message) or "this decision"
            session.focus_after[run_id] = boardroom.focus_line(topic, agent)

    def _hand_over(self, session: Session, text: str, intent: str | None) -> TurnOutcome | None:
        """During a meeting, the founder's question goes to the Advisor first: she hands a question that is clearly
        one agent's to that agent ("That's one for the Financial Analyst."), who answers in its own voice. A
        decision, an exploring question and a talk request are hers as before."""
        run = self._meeting_run(session)
        if run is None or intent in ("decision", "explore", "talk_to") or thinking_of(text):
            return None
        if is_decision_question(text) or not (clear_request(text) or single_metric(text)):
            return None
        team = [i.type for i in run.plan.team] if run.plan is not None else []
        owner = boardroom.owner_of(text, team)
        if owner is None:
            return None
        floor = session.floor
        if floor.talking_to and not floor.handed:
            return None  # the founder asked for one agent themselves: that agent answers (M7g-2a)
        same = floor.handed and floor.talking_to == owner
        floor.talk_to(owner, handed=True)
        if single_metric(text) and owner == "financial_analyst":
            # The checked routine answers at once, as before; the Financial Analyst says it, in his own voice.
            started = self._start_run(session, text, solo=owner, lookup=True)
            self._count_one_to_one(session, owner, started.run_id, text)
            outcome = TurnOutcome(session_id=session.id, run_id=started.run_id, started_run=True, talking_to=owner)
        else:
            outcome = self._ask_one(session, text)
        if same or self.spec11:
            return outcome  # §11.37: the agent simply answers (never "That's one for the …")
        session.local.add("lane", boardroom.hand_over(owner))
        return outcome.model_copy(update={"reply": boardroom.hand_over(owner), "kind": "answerable_now"})

    def _close(self, session: Session) -> TurnOutcome:
        """§5 close: whatever is running goes quiet at once. A one-to-one answer or a lookup is stopped; a team's
        research may finish quietly in the background (nothing of it is said), and its findings stay on screen.
        (The voice asks "Shall I let <speaker> finish the point, or stop now?" before it sends the close.)"""
        running = self._running(session)
        researching = False
        for beside in session.beside.values():  # §5: a one-to-one answer beside the team goes quiet too
            run = self.orchestrator.runs.get(beside)
            if run is not None and run.task is not None and not run.task.done():
                session.superseded.add(beside)
                self.orchestrator.cancel(beside)
        session.beside.clear()
        if running is not None:
            session.superseded.add(running.run_id)
            if running.solo or running.run_id in session.exploring or self._pending_agreement(running):
                self.orchestrator.cancel(running.run_id)
            else:
                researching = True
        return self._close_now(session, researching=researching)

    def _close_now(self, session: Session, stopped: bool = False, researching: bool = False) -> TurnOutcome:
        """The 2-3 sentence summary, then "Shall I write the memo, or keep this open for later?"."""
        rules = Classified(kind="answerable_now", by="rules")
        meeting = session.floor.meeting
        session.floor.closing()
        decision = self._open_decision(session)
        if self.spec11 and decision is not None and meeting and meeting != decision.run_id:
            amended = getattr(getattr(decision, "context", None), "amendment_of", None)
            if amended != meeting:
                # §11.43 (F125): this meeting's summary is about this meeting; another meeting's findings never are.
                current = self.orchestrator.runs.get(meeting)
                decision = current if current is not None and current.result is not None else None
                researching = researching or (current is not None and current.result is None)
        if (decision is None or decision.result is None) and researching:
            # The team is still at work: it finishes quietly, and its findings stay on screen for later.
            session.asked = Asked(kind="close_next", ref=session.run_id or "")
            question = self._table_question(session)
            stands = f"{self._nothing_decided(question)} " if question else ""
            text = f"{stands}{boardroom.STILL_RESEARCHING} {boardroom.CLOSE_ASK}"
            return self._reply(session, Classified(kind="answerable_now", by="rules"), text, session.run_id)
        question = self._table_question(session) if self.spec11 and not stopped else ""
        if (decision is None or decision.result is None) and question:
            return self._close_undecided(session, question, ref=meeting or "")
        if decision is None or decision.result is None:
            reply = (
                "I've stopped the team before it finished, so there's nothing to sum up yet. You can start it again "
                f"any time. {boardroom.THANKS}"
                if stopped
                else boardroom.NOTHING_TO_CLOSE
            )
            outcome = self._reply(session, rules, reply, session.run_id)
            if stopped or session.run_id:
                session.floor.closed()
                self._end_cost()
                return outcome.model_copy(update={"meeting": "closed"})
            session.floor.back()
            session.floor.state = FloorState.ADVISOR  # nothing was open: the floor is simply hers again
            return outcome
        try:
            lines = boardroom.closing_summary(decision.result)
        except Exception:  # the summary is code over the frame; a gap in it must never stop the meeting closing
            logger.exception("No closing summary for {}", decision.run_id)
            lines = []
        session.asked = Asked(kind="close_next", ref=decision.run_id)
        if self.spec11:
            # §11.11: "Thanks, let's close. …" → summary → memo or keep open (the next actions come after it).
            lines = [boardroom.CLOSE_OPEN, *lines[:-1]] if lines else [boardroom.CLOSE_OPEN]
        text = " ".join([*lines, boardroom.CLOSE_ASK])
        outcome = self._reply(session, rules, text, session.run_id)
        return outcome.model_copy(update={"spoken": text})

    def _close_next(self, session: Session, asked: Asked, text: str) -> TurnOutcome | None:
        """The answer to "Shall I write the memo, or keep this open for later?". Either way she thanks the team and
        they leave the table; the decision stays open, so nothing found is lost and it can be continued."""
        words = plain(text)
        no_memo = re.search(r"\b(no|not|don['\u2019]?t|do not|never)\b(\s+\w+){0,2}\s+(memo|write|record|draft)", words)
        memo = None if no_memo else re.search(r"\b(memo|write|record|draft|yes|yeah|please do)\b", words)
        keep = no_memo or re.search(r"\b(keep|later|open|no|not now|leave it|hold)\b", words)
        if not memo and not keep:
            if self.spec11 and not self._just_a_sound(text):
                # §11.19 (F83): the owner started something else while she waited: the meeting is kept open (no memo),
                # the closing completes quietly, and nothing waits for them. The turn is then taken as itself.
                self._keep_quietly(session, asked)
                return None
            # Not an answer: the question stays open (F58), and the turn is taken as itself.
            session.asked = asked
            return None
        seated = session.floor.seats()  # F169: the agreed team, before it leaves the table
        session.floor.closed()
        self._end_cost()
        rules = Classified(kind="answerable_now", by="rules")
        decision = self.orchestrator.runs.get(asked.ref)
        actions = ""
        if self.spec11:
            # §11.11: … → up to 3 next actions → "Thank you, everyone." → CLOSED: total silence until the owner starts
            # something new.
            session.floor.thanks_coming()
            if decision is not None and decision.result is not None:
                actions = f"{boardroom.next_actions(decision.result)} "
        if memo and not (keep and not re.search(r"\bmemo\b", words)):
            if self.spec11 and (decision is None or decision.result is None):
                # §11.43 (F125): this meeting has no findings yet: never a memo of an earlier meeting.
                if asked.text:
                    self._keep_undecided(session, asked.text)
                reply = f"{boardroom.NO_MEMO_YET} {actions}{boardroom.THANKS}"
                outcome = self._reply(session, rules, reply, session.run_id)
                return outcome.model_copy(update={"meeting": "closed"})
            recorded = self._record(
                session,
                "Record the decision.",
                decision if self.spec11 else None,
                seated=seated if self.spec11 else None,
            )
            if recorded is not None:
                if seated is not None:
                    # F169 (fix round 10): writing the memo adds only the Memo Writer; the seats stay the agreed team.
                    session.floor.memo_table = [*[a for a in seated if a != "memo_writer"], "memo_writer"]
                    recorded = self._seated(session, recorded)
                reply = f"{recorded.reply} {actions}{boardroom.THANKS}"
                return recorded.model_copy(update={"reply": reply, "meeting": "closed"})
        if self.spec11 and decision is not None and decision.result is not None:
            self.kept_meeting = (decision.run_id, decision.message, session.floor.depth or session.depth)
            self._thread_end(session, session.record, "kept")  # B3 A1: the thread says so now, not at the next turn
        elif asked.text:
            self._keep_undecided(session, asked.text)
        reply = f"{boardroom.KEPT_OPEN} {actions}{boardroom.THANKS}"
        outcome = self._reply(session, rules, reply, session.run_id)
        return outcome.model_copy(update={"meeting": "kept" if self.spec11 and actions else "closed"})

    @staticmethod
    def _just_a_sound(text: str) -> bool:
        return is_noise(text) or is_filler(text) or by_rules(text) == "backchannel"

    def _keep_quietly(self, session: Session, asked: Asked) -> None:
        """§11.19: keep the meeting open without a word: no memo, no next actions, no "Thank you, everyone."."""
        decision = self.orchestrator.runs.get(asked.ref)
        session.floor.closed()
        session.floor.wake()
        self._end_cost()
        if decision is not None and decision.result is not None:
            self.kept_meeting = (decision.run_id, decision.message, session.floor.depth or session.depth)
            self._thread_end(session, session.record, "kept")
        session.kept_quietly = True

    def left_meeting(self, session_id: str) -> TurnOutcome | None:
        """§11.19: the owner left the boardroom. While she waits for "memo or keep open?", the meeting is kept open
        quietly; otherwise nothing changes. The outcome (meeting "kept") tells the screen; None: nothing to do."""
        session = self.sessions.get(session_id)
        asked = session.asked if session is not None else None
        if session is not None:
            session.away = True
        if session is None or asked is None or asked.kind != "close_next" or not self.spec11:
            return None
        session.asked = None
        self._keep_quietly(session, asked)
        session.kept_quietly = False
        outcome = self._reply(session, Classified(kind="backchannel", by="rules"), "", session.run_id)
        return self._seated(session, outcome.model_copy(update={"meeting": "kept"}))

    def continue_meeting(self, session_id: str) -> TurnOutcome:
        """§11.13: a decision kept open is continued: the same team is re-seated without introductions and the Advisor
        recaps in two sentences ("Welcome back. Last time we found … Shall we pick up from the options?"). Only the
        in-workspace step: the full cross-day memory (§8) builds on this."""
        session = self.session(session_id)
        rules = Classified(kind="answerable_now", by="rules")
        kept = self.kept_meeting
        run = self.orchestrator.runs.get(kept[0]) if kept else None
        if kept is None or run is None or run.result is None:
            waiting = [x for x in self.threads.all() if x.status in ("open", "kept", "proposed")]
            if waiting:
                return self.continue_thread(session, waiting[0])  # B3 A2: the newest thread, also after a restart
            return self._reply(session, rules, NOTHING_KEPT, session.run_id)
        session.floor.wake()
        roster = [i.type for i in run.plan.team] if run.plan is not None else []
        session.floor.open_round(run.run_id, run.message, kept[2], roster=roster)  # §11.15: the same team re-seated
        self._open_record(session, run)
        session.floor.wait_for_owner(run.run_id, "continue")
        session.run_id = session.decision_run_id = run.run_id
        self.kept_meeting = None
        self._end_cost()  # a continued meeting starts its own check-in, never a past meeting's
        session.recapped = run.run_id
        outcome = self._reply(session, rules, boardroom.recap(run.result), run.run_id)
        outcome = outcome.model_copy(update={"go_to": "boardroom", "meeting": "open", "kind": "continue"})
        return self._seated(session, outcome)

    def next_steps_run(self, session_id: str, text: str) -> str | None:
        """F168 (fix round 10): in a meeting, "next step(s)", "move on", "let's look at the options" and a yes (or any
        of those) to "Shall we move to options, or keep deliberating?" go to the options and the recommendation,
        whoever has the floor, by rule before any model. The meeting run whose conclusion follows, or None."""
        session = self.session(session_id)
        floor = session.floor
        if not self.spec11 or not floor.in_meeting or self._closing(session):
            return None
        asked = session.asked
        timed = asked is not None and asked.kind == "time"
        words = plain(text).replace("\u2019", "'")
        if timed and KEEP_GOING.search(words):
            return None  # "keep deliberating": `_time_answered`
        yes = _YES.match(words) or BARE_YES.match(words) or meet.agrees(text)
        if not (NEXT_STEPS.search(words) or (timed and (TO_OPTIONS.search(words) or yes))):
            return None
        run = self._meeting_run(session)
        if run is None:
            return None
        if timed:
            session.asked = None
        floor.back()
        floor.waiting = None
        return run.run_id

    def next_steps_again(self, session_id: str, run_id: str) -> str | None:
        """F168: the options of this run were already given: a short line and her question, never the options word for
        word again. None: give them."""
        session = self.session(session_id)
        if session.options_given != run_id:
            session.options_given = run_id
            return None
        session.decide_ask = run_id
        return f"{OPTIONS_GIVEN} {boardroom.DECIDE_ASK}"

    def _next_steps(self, session: Session, text: str) -> TurnOutcome | None:
        """F168 typed (voice off): the options and the recommendation as the reply."""
        run_id = self.next_steps_run(session.id, text)
        run = self.orchestrator.runs.get(run_id) if run_id else None
        if run is None or run.result is None:
            return None
        again = self.next_steps_again(session.id, run.run_id)
        lines = boardroom.conclusion_lines(run.result, depth=session.floor.depth or session.depth or "quick")
        reply = again or " ".join(line.text for line in lines)
        if not reply:
            return None
        session.decide_ask = run.run_id
        outcome = self._reply(session, Classified(kind="answerable_now", by="rules"), reply, run.run_id)
        return outcome.model_copy(update={"talking_to": "advisor"})

    def _conclude_typed(self, session: Session, text: str) -> TurnOutcome | None:
        """§11.6 / §11.13 typed (voice off): the agenda's question answered with a yes gives the options and the
        recommendation as the reply. (With voice on, the voice session speaks them and never gets here.)"""
        answered = self.owner_answers_agenda(session.id, text)
        run = self.orchestrator.runs.get(answered[0]) if answered else None
        if run is None or run.result is None:
            return None
        lines = boardroom.conclusion_lines(run.result, depth=session.floor.depth or session.depth or "quick")
        reply = " ".join(line.text for line in lines)
        if not reply:
            return None
        session.options_given = run.run_id  # F168
        session.decide_ask = run.run_id  # typed: the reply ends with "decide, ask more, or park it?"
        return self._reply(session, Classified(kind="answerable_now", by="rules"), reply, run.run_id)

    def keeps_the_agenda(self, session_id: str) -> bool:
        """B4-fix3 F22, F28: her agenda question ("Do you agree with the findings …?") still waits after this turn: he
        asked about the team, asked for her view, talked to an agent or started something else. The options are never
        read out over that."""
        rule = self.session(session_id).begun
        base = rule[1].then if rule is not None and rule[1] is not None else None
        return base is not None and base.name in (
            "member",
            "asking",
            "new_topic",
            "talk_to",
            "held",
            "where_is",
            "hear_team",
        )

    def aside_of_floor(self, text: str) -> bool:
        """A turn that is not the owner's point on the findings: a talk-to (as heard: "speed to Prioritiser") or a
        request to move to the boardroom (§11.25, §11.28)."""
        if intent_of(text) == "talk_to" or TO_BOARDROOM_ASK.search(text) or RESTART_MEETING.search(plain(text)):
            return True
        return self.talk_request(heard_talk(text)) is not None

    def owner_answers_agenda(self, session_id: str, text: str) -> tuple[str, str] | None:
        """§11.6 / §11.13: the agenda waits for the owner. A clear yes or agreement: (run, kind) and the options
        follow now. A "no" to picking up: the floor is the Advisor's. Anything else: None (the turn is taken as itself;
        for concurrence the options follow once it is answered)."""
        session = self.session(session_id)
        waiting = session.floor.waiting
        if waiting is None:
            return None
        if session.asked is not None and session.asked.kind in ("offer", "open", "new_question", "add_which"):
            # F150 (c, 9 Dec 04:31): she asked something newer than the agenda's question ("Does that sound good?"):
            # a yes answers her latest question, never the agenda's older one (it gave the options instead).
            return None
        words = plain(text)
        if CONCUR_YES.match(words) or _YES.match(words) or meet.agrees(text):  # F157: "I'm okay with that." is a yes
            return session.floor.owner_answered()
        recap = waiting[1] == "continue" and waiting[0] == session.recapped  # not "Shall we start there?" (a thread)
        if recap and session.asked is None and narrow.read("open_item", text).choice == "accept":
            return session.floor.owner_answered()  # B4b (6.1): "Yeah, let's move ahead" to "Shall we pick up from …?"
        if waiting[1] == "continue" and _NO.match(words):
            session.floor.owner_answered()
        return None

    def _deeper_answered(self, session: Session, asked: Asked, text: str) -> TurnOutcome | None:
        """ "Want a deeper look?" / "Anyway, shall I bring in the team?": only a clear yes brings in the team."""
        yes = self._yes_no(asked, text)
        if yes is None and meet.team_answer(text, self.agent_named) is not None and asked.kind == "deeper":
            yes = not meet.is_plain_no(text) and meet.team_answer(text, self.agent_named).action != "hold"
        rules = Classified(kind="answerable_now", by="rules")
        pending = session.floor.pending
        corrected = _CORRECTION.sub("", text).strip()
        if yes is None and asked.kind == "deeper" and corrected != text.strip() and thinking_of(corrected):
            # B2b-fix item 2: "Not quite, I'm thinking of hiring two salespeople in Dubai" after the offer: the newest
            # decision, summed up and offered again (never a re-confirm question)
            run = self.orchestrator.runs.get(asked.ref)
            if run is not None and self._pending_agreement(run):
                self._drop_proposal(session, run)
            counsel = Counsel(first=corrected)
            counsel.hear(corrected, True, session.explored)
            return self._sum_up(session, counsel, corrected)
        if yes is None:
            if is_noise(text) or self._aside(text) or talk_target(text) is not None:
                session.asked = asked  # still the open question: a talk request or a plain question pauses it
            return None
        if not yes:
            run = self.orchestrator.runs.get(asked.ref)
            if run is not None and self._pending_agreement(run):
                self._drop_proposal(session, run)
            session.floor.pending = None
            session.thread_settled.clear()
            session.thread_new.clear()  # B3-fix item 15 (7c): raised again later, she asks about the thread again
            return self._reply(session, rules, self._left_there(session), session.run_id)
        if asked.kind == "resume":
            question = asked.text or (pending.question if pending is not None else "")
            return self._agree(session, question, accepted=True)
        run = self.orchestrator.runs.get(asked.ref)
        event = session.deeper.pop(asked.ref, None)
        if run is None or run.approval.is_set():
            return None
        if event is None:
            early = session.offering.get(asked.ref)
            if early is None or not self._pending_agreement(run):
                return None
            # F51: the plan is still being made: his yes is kept, and the team is named as soon as it is ready
            session.offering[asked.ref] = "yes"
            session.asked = asked
            if pending is not None:
                pending.accepted = True
            return self._reply(session, rules, TEAM_COMING[early == "yes"], asked.ref)
        if pending is not None:
            pending.accepted = True
        self._propose_team(session, asked.ref, event)
        return self._reply(session, Classified(kind="backchannel", by="rules"), "", asked.ref)

    def _aside(self, text: str) -> bool:
        """A plain question (not an answer, a command, a decision or a talk request)."""
        if is_noise(text) or is_filler(text) or is_greeting(text) or _YES.match(plain(text)) or _NO.match(plain(text)):
            return False
        if by_rules(text) in ("backchannel", "stop") or boardroom.meeting_command(text) is not None:
            return False
        if talk_target(text) is not None or intent_of(text) == "decision" or thinking_of(text):
            return False
        if meet.team_answer(text, self.agent_named) is not None:
            return False
        return bool(clear_request(text) or single_metric(text) or intent_of(text) == "explore")

    async def _answer_aside(self, session: Session, running: RunContext, text: str, spoken: bool) -> TurnOutcome:
        pending = session.floor.pending
        question = pending.question if pending is not None else running.message
        self._drop_proposal(session, running, keep=True)
        if session.floor.pending is not None:
            session.floor.pending.paused = True
        outcome = await self._turn_when_idle(session, text, spoken)
        if outcome.run_id and outcome.started_run:
            session.return_after[outcome.run_id] = question
        elif not (self.spec11 and session.team_ran):  # §11.23: not once a team has met in this session
            session.asked = Asked(kind="resume", text=question)
            reply = f"{outcome.reply} {RETURN_TO_PROPOSAL}".strip()
            outcome = outcome.model_copy(update={"reply": reply})
        return outcome

    def _time_answered(self, session: Session, asked: Asked, text: str) -> TurnOutcome | None:
        """§2: "Shall we move to options, or keep deliberating?". Keep going: no limit, never asked again in this
        meeting. Options: the options with their cost and runway effect (code's figures)."""
        choice = session.floor.time_answer(text)
        rules = Classified(kind="answerable_now", by="rules")
        if choice == "keep":
            task = self._agent_task(session, text)
            if task is not None:
                # F175 (fix round 11): "I want to deliberate bit more. I want Regulatory & Tax to counter Devil's
                # Advocate's inputs.": the meeting goes on, and the agent named answers the task.
                return task
            return self._reply(session, rules, KEEP_DELIBERATING, session.run_id)
        if choice == "options":
            run = self.orchestrator.runs.get(asked.ref)
            result = run.result if run is not None else None
            lines = boardroom.options_lines(result) if result is not None else []
            if lines:
                outcome = self._reply(session, rules, lines[0].text, session.run_id)
                return outcome.model_copy(update={"spoken": lines[0].spoken})
            return self._reply(session, rules, boardroom.NO_MEMO_YET, session.run_id)
        return None  # not an answer: the turn is taken as itself

    def _explore(self, session: Session, text: str) -> TurnOutcome:
        """ "What's the situation in Dubai?": a short answer from the data and the vault, then ONE question back.
        No team is called: the numbers and the notes only."""
        place = meet.place_in(text)
        session.explored = place or session.explored
        tasks = [
            ("financial_analyst", f"The numbers that bear on: {text}"),
            ("librarian", f"What the notes and past decisions say about: {text}"),
        ]
        if place:
            # Founder answer (3 Dec): a place also gets Market Scout, behind the scenes like the others.
            tasks.append(("market_scout", f"What is known about the market in {place}, briefly: {text}"))
        # F53: a lookup is not a team, so it never waits for an approval (it never holds the session busy).
        # MEETING_SPEC §9: like every agent turn it follows the member's privacy setting (cloud where allowed).
        team = [_instance(kind, brief, self.orchestrator.router) for kind, brief in tasks]
        plan_ = Plan(intent="knowledge", team=team, planner="explore (M7g-2a): data and vault, no team")
        run = self._start_run(session, text, plan_override=plan_, lookup=True)
        session.exploring[run.run_id] = place
        return TurnOutcome(session_id=session.id, reply="", run_id=run.run_id, started_run=True)

    def _agree(
        self,
        session: Session,
        text: str,
        staying: str | None = None,
        *,
        accepted: bool = False,
        back: bool = False,
        include: list[str] | None = None,
        restart: bool = False,
        on: TopicThread | None = None,
    ) -> TurnOutcome:
        """A decision (brief item 2): restated in one line, the team proposed, and agreed before it starts. The plan
        is made now; the team waits for the founder's answer (or the approval panel).

        `staying`: the agent the founder was talking to; it stays at the table and is in the proposal. A decision
        about a place ("… in Dubai") always proposes Market Scout too (founder answers, 3 Dec)."""
        if on is not None:
            session.thread_id = on.id  # B4b: a decision saved for later is picked up: its own thread, no question
        elif not back and not staying and not restart and not session.floor.in_meeting:
            # (a restart of the meeting is the same discussion, §11.27: never asked about)
            asked_thread = self._thread_check(session, text, accepted=accepted)
            if asked_thread is not None:
                return asked_thread  # B3 A3: she asks first, never merges silently
            session.thread_id = None  # a new topic is a new thread (a continued one is set by continue_thread)
        if self.basic:
            return basic_mode.turn(self, session, text)  # B4b (7.6): no team without a model: saved for later
        restated = meet.restate(text, session.explored)
        if on is not None and restated.question:
            # B4-fix7 F52 (2 Jan: "Continue the part-time CFO discussion" started from zero): she picks it up by name
            restated = meet.Restated(restated.question, f"Back to {on.title}: nothing is decided yet.")
        if not restated.question:
            return self._ask_choice(session, text)  # B4b (6.4): no clean decision, no plan, no thread, no team
        place = meet.place_in(text) or session.explored
        include = [*(include or []), *[a for a in (staying, "market_scout" if place else None) if a]]
        include = list(dict.fromkeys(include))
        run = self._start_run(session, restated.question, agree=True, include=include)
        session.proposed_on[run.run_id] = session.thread_id
        # A new decision replaces a pending (or paused) one.
        session.floor.propose(restated.question, run.run_id, accepted=accepted or bool(staying))
        # §1.2: the plan is made now, but the team is proposed only after a yes to "Want a deeper look?".
        offers = self.offer_deeper and not accepted and not staying
        if self.offer_deeper:
            # B4-fix7 F51 (2 Jan, real model: "Yes" came before the plan was made, answered nothing and was lost; her
            # offer then answered it, and every yes after that was one question behind: no team ever started): her
            # question is open from here on, not from when the plan is made
            session.offering[run.run_id] = ("resume" if back else "offer") if offers else "yes"
            session.asked = Asked(kind="deeper", ref=run.run_id, text=DEEPER)
        session.agreeing[run.run_id] = restated.line
        if staying:
            session.staying[run.run_id] = staying
        return TurnOutcome(session_id=session.id, reply="", run_id=run.run_id, started_run=True)

    def _offer_now(self, session: Session) -> None:
        """B4-fix7 F51, D1: her offer needs no plan, so it is said as soon as the turn has its reply ("Sounds like the
        real question is … Want a deeper look?"), never after the seconds a local model takes to plan (4.6 s of
        silence on 2 Jan)."""
        asked = session.asked
        mode = session.offering.get(asked.ref) if asked is not None and asked.kind == "deeper" else None
        run = self.orchestrator.runs.get(asked.ref) if asked is not None else None
        if mode not in ("offer", "resume") or run is None or not self._pending_agreement(run):
            return
        if run.run_id in session.superseded or session.quiet:
            return
        session.offering[run.run_id] = "offered"
        self._make_offer(session, run.run_id, mode)

    def planning(self, session_id: str) -> bool:
        """He has said yes, and the plan of who is needed is still being made."""
        session = self.session(session_id)
        return any(
            mode == "yes" and run not in session.superseded and self._pending_agreement(self.orchestrator.runs.get(run))
            for run, mode in session.offering.items()
        )

    def _propose_team(self, session: Session, run_id: str, event: AgentEvent) -> None:
        mode = session.offering.pop(run_id, None)
        if mode == "offered":
            session.deeper[run_id] = event  # offered already: the team is proposed on his yes
            return
        if mode in ("offer", "resume"):
            session.deeper[run_id] = event
            self._make_offer(session, run_id, mode)
            return
        self._name_team(session, run_id, event)

    def _make_offer(self, session: Session, run_id: str, mode: str) -> None:
        """§1.2: she restates the decision and offers the team; nothing is proposed or run before a clear yes."""
        line = session.agreeing.get(run_id) or meet.restate(self.orchestrator.runs[run_id].message).line
        offer = mode == "offer" or (self.spec11 and session.team_ran)  # §11.23: no "Anyway, …" after a meeting
        # B3 Part D (simulator f141_home_decision): the owner talked on past the offer; the next offer is said in
        # other words, never the same line again (a loop)
        offers = [said.text for said in session.situation.lines[-6:] if said.text.endswith((DEEPER, DEEPER_AGAIN))]
        ask = DEEPER_AGAIN if offers and offers[-1].endswith(DEEPER) else DEEPER
        text = f"{line} {ask}" if offer else RETURN_TO_PROPOSAL
        if run_id in session.confirmed:
            text = ask  # §11.31: the intent was confirmed in her own words; no restating it again
        session.asked = Asked(kind="deeper", ref=run_id, text=ask)
        self._say(session, text, kind="deeper")

    def _name_team(self, session: Session, run_id: str, event: AgentEvent) -> None:
        """He wants the team: who is in it, and "Anyone else, or fewer?"."""
        team = [str(i.get("type") or "") for i in event.data.get("team", [])]
        staying = session.staying.get(run_id)
        preset = session.preset.get(run_id)
        if preset:
            text = meet.names_proposal(preset)  # §11.27: the team from last time, as it was
        elif staying:
            text = meet.staying_proposal(staying, team)
        elif self.spec11:
            # §11.2: the intent is restated once. After "Want a deeper look?" the proposal names the members only.
            pending = session.floor.pending
            line = session.agreeing.get(run_id) or meet.restate(self.orchestrator.runs[run_id].message).line
            restated = pending is not None and pending.accepted
            # §12.5: with the intent pipeline, each member comes with one line on why ("… for the numbers").
            members = meet.proposal(team) if self.router is not None else meet.names_proposal(team)
            text = members if restated else f"{line} {members}"
        else:
            line = session.agreeing.get(run_id) or meet.restate(self.orchestrator.runs[run_id].message).line
            text = f"{line} {meet.proposal(team)}".strip()
        session.asked = Asked(kind="team", ref=run_id)
        topic = self._line_kind(session, run_id, event).get("topic", "")
        members = [
            {"type": i.get("type"), "name": i.get("name"), "id": i.get("id")} for i in event.data.get("team", [])
        ]
        self._say(session, text, kind="agree", team=members, topic=topic)

    def _agreed_team_line(self, session: Session, run_id: str) -> None:
        """Once agreed, the team as it will work: the voice introduces them at the table (M7g-1 intros)."""
        run = self.orchestrator.runs.get(run_id)
        if run is None or run.plan is None or not run.plan.team:
            return
        topic = boardroom.topic_words(run.message)  # §11.45 (F127): the question in plain words
        team = [{"type": i.type, "name": i.name} for i in run.plan.team]
        names = ", ".join(i.name for i in run.plan.team)
        self._say(session, f"Team: {names}.", kind="team", team=team, topic=topic)

    # --- §11.31: the Advisor converses on Home before any team ------------------------------------------------------
    def _open_decision_at_home(self, session: Session, text: str) -> bool:
        """B2b-fix item 2: "thinking of / considering / wondering about / exploring / not sure whether" X, on Home with
        nothing asked: an open decision for her exploring conversation (§11.31)."""
        home = not session.talking_to and not session.floor.in_meeting and session.asked is None
        if not (self.converse and self.spec11 and self.agree_team and home) or talk_target(text) is not None:
            return False
        return thinking_of(text) is not None and self.add_request(text) is None

    def _counsel_open(self, session: Session, text: str) -> bool:
        """B3-fix item 15 (checklist 8): her exploring conversation is open on Home and no rule took the turn: his
        answer is hers to hear, never the understanding step's own chat (qwen3:8b answered every line with the same
        "Can you tell me more…?": a loop, and the sum-up never came)."""
        home = not session.talking_to and not session.floor.in_meeting
        return session.counsel is not None and self.converse and home and talk_target(text) is None

    async def _counsel(self, session: Session, text: str, intent: str | None) -> TurnOutcome | None:
        """One turn of the exploring conversation, or None when the turn is not part of it (a plain question is
        answered as itself; the conversation waits)."""
        rules = Classified(kind="answerable_now", by="rules")
        decision = intent == "decision" or is_decision_question(text) or thinking_of(text) is not None
        plain_question = single_metric(text) or intent == "explore" or (clear_request(text) and not decision)
        counsel = session.counsel
        if counsel is not None and _COUNSEL_DECLINE.match(text.strip()):
            # B3-fix item 15: "Not now, thanks." while she explores: the conversation ends there (never her next
            # question, "What would a good result look like for you?")
            session.counsel = None
            return self._reply(session, rules, self._left_there(session), session.run_id)
        before: Counsel | None = None
        if counsel is not None and counsel.question and is_decision_question(text):
            asked = content_words(text) - content_words(counsel.question)
            if len(asked) >= 2:
                # B3-fix item 15 (checklist 7b): a new decision question while she explores another ("Should we open a
                # sales office in Dubai?" during the CFO questions): the conversation starts over on the new one
                before, counsel = counsel, None
                session.counsel = None
        if counsel is None:
            vague = not plain_question and not extract_figures(text) and len(text.split()) >= 3
            if not (decision or vague) or talk_target(text) is not None:
                return None
            fact = self._home_fact(text)
            if before is not None and before.fact_said and fact == before.fact:
                fact = ""  # the same fact is never said twice
            counsel = session.counsel = Counsel(first=text, fact=fact, round=session.counsel_rounds)
            session.counsel_rounds += 1  # B3-fix item 15: a second conversation never opens with the same line
        elif plain_question and not decision:
            return None
        # After "What's the decision you're weighing, then?" his answer is the decision, whatever its shape.
        # B4b (6.4): through the one door only; words that state none are kept as context, and she asks for the choice
        if counsel.thing and not counsel.question:
            counsel.question, counsel.thing = which(counsel.thing, text), ""
        counsel.hear(text, decision or "decision" in counsel.asked, session.explored)
        if "decision" in counsel.asked and not counsel.question:
            return self._ask_choice(session, text)
        if counsel.ready() or ("decision" in counsel.asked and counsel.question):
            return self._sum_up(session, counsel, text)
        aspect = counsel.next_aspect()
        if aspect is not None:
            counsel.asked.append(aspect)
        elif not counsel.question:
            counsel.asked.append("decision")
        line = await self._counsel_line(session, counsel, text, aspect)
        if before is not None:
            # never her first line of the other conversation again (the voice drops a line said twice: silence)
            lead = next((r for r in REACTIONS.get(aspect or "", ()) if line.startswith(r)), "")
            line = f"Alright, a new question then.{line[len(lead) :] if lead else ' ' + line}"
        return self._reply(session, rules, line, session.run_id)

    def _ask_choice(self, session: Session, text: str) -> TurnOutcome:
        """B4b (6.4): his words state no clean decision: she asks for it as a choice ("Which office?" when only the
        thing was named), and keeps his words as context, in his own words. Asked once: with the next answer unclear
        too, she leaves the decision and says so (6.3)."""
        rules = Classified(kind="answerable_now", by="rules")
        said = text.strip()
        if said and not meet.apology(said) and said not in session.context:
            session.context = [*session.context, said][-6:]
        last = next((t.text for t in reversed(session.local.recent()) if t.role == "lane"), "")
        counsel = session.counsel or Counsel(first=text, said=[text], round=session.counsel_rounds)
        thing = thing_only(said)
        if thing and not last.endswith(f"Which {thing}?"):
            counsel.thing, line = thing, f"Which {thing}?"
        elif last.endswith((PUT_AS_CHOICE, "What would you like to look at?")):
            session.counsel = None
            return self._reply(session, rules, LEAVE_DECISION, session.run_id)
        else:
            line = PUT_AS_CHOICE
        if "decision" not in counsel.asked:
            counsel.asked.append("decision")
        session.counsel = counsel
        return self._reply(session, rules, line, session.run_id)

    def _offered_question(self, session: Session) -> str:
        """B3-fix4 A1: the decision she has just summed up and offered a deeper look at, on Home ("" when none)."""
        asked = session.asked
        home = not session.talking_to and not session.floor.in_meeting
        pending = session.floor.pending
        if home and session.counsel is None and asked is None and pending is not None:
            # her sum-up is said and her offer not yet (it comes once the plan is made): his next line refines it too
            last = next((t.text for t in reversed(session.local.recent()) if t.role == "lane"), "")
            summed = last.startswith(("Sounds like the real question is ", "So the real question is "))
            return pending.question if summed and not meet.broken_decision(pending.question) else ""
        if not home or session.counsel is not None or asked is None or asked.kind not in ("deeper", "intent"):
            return ""
        run = self.orchestrator.runs.get(asked.ref) if asked.ref else None
        question = (pending.question if pending is not None else "") or (run.message if run is not None else "")
        return "" if meet.broken_decision(question) else question

    def _refine_at_home(self, session: Session, text: str) -> TurnOutcome | None:
        """B3-fix4 A1 (17 Dec, real qwen3:8b): the understanding step summed the decision up from his first line, then
        his context ("Our clients there keep asking for local support") got "Sorry, I didn't follow that" and his timing
        ("We'd want it running before March") became a new decision in his raw words ("whether to it running before
        March"; the thread "Go ahead with it running before"). After her sum-up, a line that is no new decision and no
        answer to her offer refines the decision on the table, by rule, before any model call: a time or a limit sums
        it up again with them ("whether to open an office in Dubai before March"). Context goes to the understanding
        step first (an agreement such as "Sure, go on" is its to read); one it cannot place is refined later."""
        question = self._refinable(session, text)
        if question is None or not gives_timing_or_limit(text):
            return None
        return self._refine_with(session, question, text.strip())

    def _refine_unplaced(self, session: Session, text: str) -> TurnOutcome | None:
        """B3-fix4 A1: his context after her sum-up ("Our clients there keep asking for local support") got "Sorry, I
        didn't follow that" when the understanding step could not place it (clarify, chat, no answer): it is the reason
        for the decision on the table, and her exploring goes on."""
        question = None if session.no_decision else self._refinable(session, text)
        return self._refine_with(session, question, text.strip()) if question else None

    def _refinable(self, session: Session, text: str) -> str | None:
        """The decision on the table when `text` could refine it: after her sum-up on Home, a statement that is no
        answer to her offer, no request and no decision of its own."""
        question = self._offered_question(session)
        said = text.strip()
        if not question or not said or said.endswith("?") or len(said.split()) < 3:
            return None
        asked = session.asked
        if (asked is not None and self._yes_no(asked, said) is not None) or _COUNSEL_DECLINE.match(said):
            return None
        if _YES.match(plain(said)) or _NO.match(plain(said)):
            return None
        if talk_target(said) is not None or boardroom.meeting_command(said) is not None or self.add_request(said):
            return None
        if is_decision_question(said) or thinking_of(said) is not None or LOCAL_ASK.search(said):
            return None
        stated = meet.decision_in(said)
        if stated and not meet.broken_decision(stated):
            return None  # a decision of its own ("We want to hire a CFO"): the understanding step takes it
        return question

    def _refine_with(self, session: Session, question: str, said: str) -> TurnOutcome:
        """The decision on the table refined by his line: a time or limit sums it up again; context is the reason."""
        counsel = Counsel(first=question, question=question, said=[question], round=session.counsel_rounds)
        session.counsel_rounds += 1
        rules = Classified(kind="answerable_now", by="rules")
        if gives_timing_or_limit(said):
            counsel.hear(said, False)
            return self._sum_up(session, counsel, said)
        # context: the reason for it; she goes on exploring (the next line is the counsel's, never the model's)
        counsel.said.append(said)
        counsel.asked.append("why")
        aspect = counsel.next_aspect()
        if aspect is not None:
            counsel.asked.append(aspect)
        session.counsel = counsel
        session.asked = None
        return self._reply(session, rules, fallback_turn(counsel, aspect), session.run_id)

    def _home_fact(self, text: str) -> str:
        """B3 C1 (MEETING_SPEC §13): one useful fact from the workspace for her first reply on Home: an earlier
        discussion of the same topic (from its thread, with the date), else how far the books run. Never a figure
        worked out by a model."""
        words = content_words(text)
        earlier = next((x for x in self.threads.all() if words & x.words() and x.meetings), None)
        if earlier is not None:
            day = spoken_day(earlier.last_meeting().on if earlier.last_meeting() else earlier.updated)
            if earlier.status == "decided" and earlier.decision:
                return f"We decided on {earlier.title} on {day}: {earlier.decision.rstrip('.')}."
            return f"We looked at {earlier.title} on {day}."
        latest = self.global_context().latest_month
        if latest:
            try:
                month = datetime.strptime(latest[:7], "%Y-%m").strftime("%B %Y")
            except ValueError:
                return ""
            return f"Your books run to {month}, so the team can work from real numbers."
        return ""

    def _sum_up(self, session: Session, counsel: Counsel, text: str) -> TurnOutcome:
        """B2b-fix item 2 (founder rule, 14 Dec): no re-confirm question. She sums the real decision up in one line
        ("Sounds like the real question is whether to open an office in Dubai."), and the deeper look is offered as soon
        as the plan is made ("Want a deeper look? I can have the team work on it."): only a yes brings in the team."""
        if not counsel.question:
            return self._ask_choice(session, text)
        session.counsel = None
        line = counsel.confirm_line()
        outcome = self._agree(session, counsel.decision())
        if outcome.run_id:
            session.confirmed.add(outcome.run_id)  # the decision is said once; the offer follows on its own
        rules = Classified(kind="answerable_now", by="rules")
        if session.asked is not None and session.asked.kind == "thread" and outcome.reply:
            # B3 A3: the topic matches a thread kept open: her question about it follows the sum-up, said, never
            # lost behind it (simulator b3_thread_match: a later "Yes" picked the thread up unasked)
            line = f"{line} {outcome.reply}"
            session.asked = session.asked.model_copy(update={"ref": f"{session.asked.ref}|summed"})
        if any(t.role == "lane" and t.text.strip() == line for t in session.local.recent()):
            # B3-fix2 item 5: "Sounds like the real question is…" was said twice: the second time only the offer
            line = "Shall I have the team dig into that?"
        said = self._reply(session, rules, line, session.run_id)
        return outcome.model_copy(update={"reply": said.reply})

    async def _counsel_line(self, session: Session, counsel: Counsel, text: str, aspect: str | None) -> str:
        """The model's words for her next turn (checked by `natural`), else her own."""
        fact_said = counsel.fact_said
        fallback = fallback_turn(counsel, aspect)
        provider = self.fast or self.orchestrator.router.local
        if provider is None or aspect is None or _advisor_called():
            # B3-fix items 18, 19: one Advisor call per owner turn; the understanding step made it, so her next
            # question is her own (on the local model a second call cost 3-5 s of silence)
            return fallback
        count_advisor_call()
        context = self.global_context()
        facts = [f"Currency: {context.currency}."]
        if context.latest_month:
            facts.append(f"Books up to {context.latest_month}.")
        if session.explored:
            facts.append(f"He asked about {session.explored} just before.")
        if self.kept_meeting is not None:
            facts.append(f"A meeting kept open: {self.kept_meeting[1]}")
        talk = "\n".join(f"{t.role}: {t.text}" for t in session.local.recent()[-8:])
        want = {
            "why": "what prompted this now",
            "outcome": "the outcome he wants",
            "timing": "when he needs to decide",
            "limits": "what would rule it out (money, people, time)",
        }[aspect]
        user = (
            f"Workspace facts:\n{chr(10).join(facts)}\n\nConversation so far:\n{talk}\n\n"
            f"He just said: {text}\nYou still need to learn: {want}. Reply as the Advisor, out loud."
        )
        messages = [Message.system(home_prompt()), Message.user(user)]
        try:
            completion = await asyncio.wait_for(provider.complete(messages), timeout=max(self.fast_timeout_s, 6.0))
        except Exception as exc:  # the conversation never depends on the model
            if self.spec11 and no_model(exc) and not self._cloud_for_understanding():
                self._basic_on()
            logger.info("Advisor on Home using her own words: {}", type(exc).__name__)
            return fallback
        line = natural(completion.text or "", owner=text)
        if not line or extract_figures(line):
            return fallback
        counsel.fact_said = fact_said  # her own words were not used: the fact goes into the model's line (§13.1)
        return with_fact(line, counsel)

    def _intent_answered(self, session: Session, asked: Asked, text: str) -> TurnOutcome | None:
        """ "Sounds like the real question is … Is that it?": yes offers the deeper look; a correction is taken as the
        new question and confirmed again; a plain no asks what it is, then."""
        counsel = session.counsel
        rules = Classified(kind="answerable_now", by="rules")
        if counsel is None:
            return None
        yes = self._yes_no(asked, text)
        if yes:
            session.counsel = None
            outcome = self._agree(session, counsel.decision() or text)
            if outcome.run_id:
                session.confirmed.add(outcome.run_id)
            return outcome
        corrected = _CORRECTION.sub("", text).strip() or text
        decision = intent_of(corrected) == "decision" or is_decision_question(corrected)
        if decision or thinking_of(corrected) is not None:
            counsel.question, counsel.when = "", ""
            counsel.hear(corrected, True, session.explored)
            return self._sum_up(session, counsel, corrected)
        if yes is False:
            counsel.question, counsel.confirming = "", False
            return self._reply(session, rules, "Okay. What's the real question, then?", session.run_id)
        return None  # something else: taken as itself, and the conversation carries on

    def _last_team(self, session: Session) -> list[str]:
        """The team of the meeting before (this session's last agreed team, else the last meeting record's seats)."""
        if session.last_team:
            return list(session.last_team)
        record = session.record or (next(reversed(self.records.values())) if self.records else None)
        seats = record.floor.get("seats") if record is not None else None
        return [str(a) for a in seats or [] if a]

    def _restart_answered(self, session: Session, asked: Asked, text: str) -> TurnOutcome | None:
        """§11.27: "What should we focus on this time?" then "Shall we bring back the team from last time (…), or a
        different team for this?". The team goes straight to its proposal: the request is never restated as a
        decision question."""
        rules = Classified(kind="answerable_now", by="rules")
        if is_noise(text) or is_filler(text) or boardroom.meeting_command(text) is not None:
            session.asked = asked
            return None
        if asked.kind == "restart_focus":
            team = self._last_team(session)
            if not team:
                return self._restart_with(session, text, None)
            session.asked = Asked(kind="restart_team", text=text)
            names = meet.team_names(team)
            return self._reply(session, rules, restart_team_question(names), session.run_id)
        if _OTHER_TEAM.search(text):
            return self._restart_with(session, asked.text, None)
        if _SAME_TEAM.search(text):
            return self._restart_with(session, asked.text, self._last_team(session))
        return None  # not an answer: the turn is taken as itself

    def _restart_with(self, session: Session, focus: str, team: list[str] | None) -> TurnOutcome:
        if session.floor.in_meeting or session.floor.state is FloorState.CLOSING:
            # A meeting still at the table is parked (it can be continued), as "park it and start this one" does.
            meeting = self.orchestrator.runs.get(session.floor.meeting or "")
            if meeting is not None:
                self.kept_meeting = (meeting.run_id, meeting.message, session.floor.depth or session.depth)
            session.floor.closed()
        session.floor.wake()
        if session.record is not None:
            self._shelve_record(session)
        words = focus.strip().rstrip(".!? ")
        if words and not (thinking_of(words) or is_decision_question(words) or intent_of(words) == "decision"):
            focus = f"What should we decide about {words[:1].lower()}{words[1:]}?"  # "the hiring plan for Dubai"
        outcome = self._agree(session, focus, accepted=True, include=team, restart=True)
        if team and outcome.run_id:
            session.preset[outcome.run_id] = team
        return outcome

    def _team_answered(self, session: Session, asked: Asked, text: str) -> TurnOutcome | None:
        """The founder's answer to "Anyone else, or fewer?". Their choice wins, even a team of one."""
        run = self.orchestrator.runs.get(asked.ref)
        answer = meet.team_answer(text, self.agent_named)
        if answer is None and _YES.match(plain(text)):
            answer = meet.TeamAnswer("go")  # B4-fix7 F51: "Yes please."
        if run is None or run.plan is None or run.approval.is_set() or answer is None:
            if answer is None and run is not None and not run.approval.is_set():
                session.asked = asked  # not about the team: the proposal is still open
            return None
        rules = Classified(kind="answerable_now", by="rules")
        if answer.action == "hold":
            self.orchestrator.approve(run.run_id, approved=False)
            session.agreeing.pop(run.run_id, None)
            return self._reply(session, rules, meet.HELD, run.run_id)
        actual = [i.type for i in run.plan.team]
        before = session.preset.pop(run.run_id, None) or actual
        staying = session.staying.get(run.run_id)
        if staying and answer.action == "go" and meet.is_plain_no(text):
            answer = meet.TeamAnswer("edit", keep=[staying])  # "shall I add Market Scout?" "No.": just that agent
        after = meet.edited_team(before, answer) if answer.action == "edit" else before
        if not after:
            session.asked = asked
            return self._reply(session, rules, "Who would you like on the team?", run.run_id)
        edit = None
        if after != actual:
            keep = set(after)
            remove = [i.id for i in run.plan.team if i.type not in keep]
            have = set(actual) & keep
            add = [{"type": a, "brief": f"Your part of this decision: {run.message}"} for a in after if a not in have]
            edit = TeamEdit(remove=remove, add=add)
        self.orchestrator.approve(run.run_id, approved=True, edit=edit)
        session.last_team = list(after)
        session.floor.seat_team(after)  # §11.15: the agreed team takes its seats now, before it reports
        reply = meet.agreed_line(before, after)
        if self.spec11:
            estimate = self._begin_cost(session, run, after)
            reply = f"{reply} {estimate}".strip()
        outcome = self._reply(session, rules, reply, run.run_id)
        return outcome.model_copy(update={"go_to": "boardroom"})

    # --- §11.12: the cost check-in --------------------------------------------------------------------------------
    def _money(self, usd: float) -> tuple[str, int | float]:
        currency, rate = self.orchestrator.currency_rate()
        amount = usd * rate
        whole: int | float = round(amount) if amount >= 2 else round(amount, 2)
        return symbol(currency), whole

    def _begin_cost(self, session: Session, run: RunContext, team: list[str]) -> str:
        """When the team is agreed, she gives an estimate (about ₹15 to 30). Local-only: nothing."""
        router = self.orchestrator.router
        # §11.17 (F82): every agreed member the router would place on a cloud model counts, each at its own model's
        # price (per-agent routes included, and members the owner added, who are not in the plan yet). The plan's own
        # placement is not enough: it was made before the owner's edits and may predate the key.
        providers = [p for p in (self._cloud_provider(t) for t in team) if p is not None]
        if not providers:
            self.cost = CostCheck()
            return ""
        usage = Usage(input_tokens=AGENT_TOKENS[0], output_tokens=AGENT_TOKENS[1])

        def price(provider: LLMProvider) -> float:
            each = router.ledger.estimate(provider.model, usage) if router.ledger is not None else None
            # A model with no known price is counted at the cap's safe price.
            return each if each else (AGENT_TOKENS[0] * 15 + AGENT_TOKENS[1] * 75) / 1_000_000

        high = sum(price(p) for p in providers) + price(providers[0])  # the team and the Advisor's own work
        self.cost = CostCheck(session.id, run.run_id, high / 2, high, router.spent_usd)
        sign, low_amount = self._money(high / 2)
        _, high_amount = self._money(high)
        return f"This should cost about {sign}{low_amount}\u2013{high_amount}."

    def _cloud_provider(self, agent_type: str) -> LLMProvider | None:
        """The cloud model `agent_type` would use now, or None (local only, by privacy setting or by choice)."""
        spec = REGISTRY.get(agent_type)
        if spec is None:
            return None
        try:
            chain = self.orchestrator.router.chain(spec.privacy, needs_tools=bool(spec.tools), agent_type=agent_type)
        except Exception:  # a router that cannot say is taken as local: no estimate rather than a wrong one
            return None
        first = chain[0] if chain else None
        return first if first is not None and first.is_cloud else None

    def _end_cost(self) -> None:
        """The meeting is over: its check-in ends with it, and any cloud call still waiting at the gate goes on (on
        the local model if the owner said no)."""
        self.cost.event.set()
        self.cost = CostCheck()
        self.orchestrator.router.gate_local = False  # B1e: the simulator's gate on the fake model ends with it

    async def _cost_gate(self) -> None:
        """Every cloud call passes here. Past the estimate she asks once ("We've used about ₹30 so far. Shall I
        continue?"); no further cloud call until the owner says yes or presses Continue. A "no" finishes locally."""
        cost = self.cost
        if not self.spec11 or cost.run_id is None or cost.go:
            return
        if cost.local:
            raise LocalChosen("the owner chose to finish this meeting on the local model")
        spent = self.orchestrator.router.spent_usd - cost.start
        if spent < cost.high:
            return
        session = self.sessions.get(cost.session_id or "")
        if session is None or not session.floor.in_meeting:
            self._end_cost()  # nobody left to ask: the check-in belonged to a meeting that has ended
            return
        if not cost.asked:
            cost.asked, cost.said_usd = True, spent
            sign, amount = self._money(spent)
            session.asked = Asked(kind="cost", ref=cost.run_id)
            self._say(session, f"We've used about {sign}{amount} so far. Shall I continue?", kind="cost_check")
        await cost.event.wait()
        if cost.local:
            raise LocalChosen("the owner chose to finish this meeting on the local model")

    def cost_waiting(self, session: Session) -> bool:
        """B1e item 2: the spend check-in has been asked in this session and a cloud call waits at the gate for the
        answer (whatever `session.asked` says now: another rule may have replaced her question)."""
        cost = self.cost
        return bool(self.spec11 and cost.asked and not cost.event.is_set() and cost.session_id == session.id)

    def cost_answer(self, text: str) -> bool | None:
        """B1e item 2: the owner's answer to "Shall I continue?" (True: carry on; False: no / finish locally), or
        None when the words are no answer to it. No side effects (the turn step reads it before any other rule)."""
        words = plain(text).replace("\u2019", "'")
        if not words:
            return None
        if wants_local(text):
            return True  # F176: carry on, on the local model (`_cost_answered` makes the switch)
        if COST_CONTINUE.match(words):
            return True
        return self._yes_no(Asked(kind="cost"), text)

    def cost_rule(self, session: Session, text: str) -> TurnOutcome:
        """B1e item 2: the answer to the spend check-in, by rule and before any other (a "Continue, please." to an
        agent holding the floor is this answer, never "continue, <agent>"): the cloud call waiting at the gate goes
        on (or finishes on the local model)."""
        asked = session.asked if session.asked is not None and session.asked.kind == "cost" else None
        asked = asked or Asked(kind="cost", ref=self.cost.run_id or session.floor.meeting)
        session.asked = None
        said = text if self.cost_answer(text) is not None else "continue"
        answered = self._cost_answered(session, asked, said)
        if answered is None:  # (never: the step only names this rule for an answer)
            session.asked = asked
            return self.cost_wait(session)
        held, self.cost_held = self.cost_held, None
        if held is not None and held[0] == session.id and session.floor.in_meeting:
            # the question asked while the check-in waited goes to its agent now, at the table
            _sid, agent, question = held
            asked_now = self._talk_to_agent(session, agent, question)
            return asked_now.model_copy(update={"reply": answered.reply, "kind": "answerable_now"})
        return answered

    def cost_wait(self, session: Session, text: str = "") -> TurnOutcome:
        """B1e item 2: any other turn while a cloud call waits at the gate: her question again, in other words when it
        was the last thing said (never a call that waits for good in silence). A question for an agent is kept: that
        agent answers it once the owner says to continue."""
        held = self._cost_question(session, text) if text else None
        if held is not None:
            self.cost_held = (session.id, *held)
        spent = max(self.orchestrator.router.spent_usd - self.cost.start, self.cost.said_usd)
        sign, amount = self._money(spent)
        lines = [
            f"We've used about {sign}{amount} so far, and the team is waiting for your go-ahead. Shall I continue?",
            f"We've used about {sign}{amount} so far. The team waits for your answer. Shall I continue?",
        ]
        recent = [x.text for x in session.situation.lines[-4:]]
        line = next((x for x in lines if x not in recent), lines[0])
        session.asked = Asked(kind="cost", ref=self.cost.run_id or session.floor.meeting)
        return self._reply(session, Classified(kind="confirm", by="rules"), line, session.run_id)

    def _cost_question(self, session: Session, text: str) -> tuple[str, str] | None:
        """(agent, question) of a question asked while the check-in waits: the agent named ("Devil's Advocate, are you
        okay …?"), else the one holding the floor. None: no question for an agent."""
        said = text.strip().replace("\u2019", "'")
        if not owner_question(said):
            return None
        to = addressed(said)
        question = to[1].strip() if to is not None and to[1].strip() else said
        request = self.talk_request(without_separate(said))
        named = [a for a in named_agents(said) if a in REGISTRY and REGISTRY[a].spawnable and addressed_to(said, a)]
        agent = request[0] if request is not None else named[0] if len(named) == 1 else session.floor.talking_to
        if not agent or agent == "advisor" or agent not in REGISTRY:
            return None
        return agent, question

    def _cost_answered(self, session: Session, asked: Asked, text: str) -> TurnOutcome | None:
        words = plain(text)
        yes = self._yes_no(asked, text)
        if yes is None and re.match(r"^(?:please\s+)?(?:continue|carry on|go on|keep going)\b", words):
            yes = True
        if yes is None and COST_CONTINUE.match(words.replace("\u2019", "'")):
            yes = True  # B4-fix6: "Yes, continue." is the yes `cost_answer` takes it for, never her question again
        local = wants_local(text)  # B2 A3: "OK. Let's do Local." is local, never the cloud's "OK"
        if yes is None and local:
            yes = True  # F176: "Change over to the local model." carries on, on the local model
        if yes is None:
            session.asked = asked  # still the open question; nothing goes to the cloud until it is answered
            return None
        self.cost.go, self.cost.local = yes, not yes or local
        if yes and local:
            self.orchestrator.router.stay_local = True  # B2b-fix item 6: before the waiting calls wake, never after
        self.cost.event.set()
        self.orchestrator.router.gate_local = False  # B1e: the simulator's gate on the fake model is answered
        rules = Classified(kind="answerable_now", by="rules")
        if yes and local:
            # F176 (fix round 11): "Continue. You can change over to the local model.": the meeting goes on, on the
            # local model (the Advisor and the agents), with the badge and the one switch line.
            return self._reply(session, rules, f"{COST_GO} {self._go_local(session)}".strip(), session.run_id)
        return self._reply(session, rules, COST_GO if yes else COST_LOCAL, session.run_id)

    def _go_local(self, session: Session) -> str:
        """F176: the owner asked for the local model: the rest of this meeting runs on it (the Advisor and the agents;
        the switch is for this meeting only, as §11.39), with the "Switching to Local" badge and, once per meeting, "I'm
        switching to local mode for now." The line to say ("" once it was said in this meeting)."""
        router = self.orchestrator.router
        router.stay_local = True
        self.local_since = None  # the owner's choice: never switched back quietly when a limit clears
        self._switch_badge(session, local_badge(router.local))
        meeting = session.floor.meeting or ""
        if meeting in self.limit_announced:
            return ""
        self.limit_announced.add(meeting)
        return LIMIT_SWITCH

    def _local_turn(self, session: Session, text: str) -> TurnOutcome | None:
        """F176: "Switch to the local model" said in a meeting (not as an answer to the cost check): the same switch."""
        if not self.spec11 or not session.floor.in_meeting or not wants_local(text):
            return None
        if session.asked is not None and session.asked.kind == "cost":
            return None  # the cost check's own answer (`_cost_answered`)
        rules = Classified(kind="answerable_now", by="rules")
        line = self._go_local(session) or ON_LOCAL
        return self._reply(session, rules, line, session.run_id)

    def continue_spend(self, session_id: str) -> TurnOutcome | None:
        """The highlighted Continue button beside the cost line."""
        session = self.session(session_id)
        asked = session.asked
        if (asked is None or asked.kind != "cost") and not self.cost_waiting(session):
            return None
        return self._seated(session, self.cost_rule(session, "continue"))

    # --- follow-ups in context (founder decision D) ----------------------------------------------------------------
    @staticmethod
    def _in_context(text: str) -> str:
        """ "And what about churn?" names a metric by reference: it becomes the plain question, so the same checked
        routine answers it. Anything else is left as the founder said it; the Advisor gets the earlier turns."""
        match = _WHAT_ABOUT.match(text.strip())
        if match is None:
            return text
        plain = f"What is our {match['rest'].strip()}?"
        return plain if single_metric(plain) else text

    # --- §11.46 drop an open decision ----------------------------------------------------------------------------
    def offered_decision(self, session: Session) -> RunContext | None:
        """The open decision Home offers (a meeting kept open, else the last decision answered), unless dropped."""
        kept = self.orchestrator.runs.get(self.kept_meeting[0]) if self.kept_meeting else None
        for run in (kept, self._open_decision(session)):
            if run is not None and run.run_id not in self.dropped:
                return run
        return None

    def decide_asked(self, session_id: str, run_id: str) -> None:
        """ "Would you like to decide, ask more, or park it?" has been said: the owner's next turn may decide."""
        self.session(session_id).decide_ask = run_id

    def _decide_turn(self, session: Session, text: str) -> TurnOutcome | None:
        """Fix round 3 (founder, 8 Dec): "I agree" (also "I agree with that", "Yes, go with it") at "decide, ask more,
        or park it?" decides on the leading option, the one every screen shows (F133): she says so, the meeting record
        keeps it, and the closing follows (§4 step 7, §7)."""
        newer = session.asked
        if newer is not None and newer.kind == "open" and "decide" not in newer.text and _YES.match(plain(text)):
            return None  # B4-fix1 F4: a bare yes answers her newer question; it decided the leading option
        asked, session.decide_ask = session.decide_ask, None
        yes = DECIDE_YES.match(text.strip().replace("\u2019", "'")) or meet.agrees(text)  # F157: "That works."
        if asked is None or not session.floor.in_meeting or not yes:
            return None
        run = self.orchestrator.runs.get(asked)
        leading = boardroom.leading_option(run.result) if run is not None and run.result is not None else None
        if leading is None:
            return None
        record = session.record if session.record is not None else self.records.get(asked)
        if record is not None:
            record.decision = leading.name
            record.save()
        logger.info("The owner decided on the leading option {} ({})", leading.name, asked)
        decided = DECIDED.format(option=leading.name)
        outcome = self._close(session)
        reply = f"{decided} {outcome.reply}".strip()
        spoken = f"{decided} {outcome.spoken or outcome.reply}".strip()
        return outcome.model_copy(update={"reply": reply, "spoken": spoken})

    def _drop_turn(self, session: Session, text: str) -> TurnOutcome | None:
        """ "Drop it" / "no, forget that one" on Home asks once: "Drop the Dubai office decision? You can still find it
        in Decisions."; yes drops it (kept in the record, no longer offered), no keeps it."""
        if not self.spec11:
            return None
        rules = Classified(kind="answerable_now", by="rules")
        asked = session.asked
        if asked is not None and asked.kind == "drop_decision":
            yes = self._yes_no(asked, text)
            if yes is None and DROP_IT.match(plain(text)):
                yes = True  # "drop it" said again is a yes
            if yes is None:
                session.asked = None
                return None  # not an answer: the turn is taken as itself
            session.asked = None
            if not yes:
                return self._reply(session, rules, NOT_DROPPED, session.run_id)
            self.drop_decision(session.id, asked.ref or "")
            return self._reply(session, rules, DROPPED, session.run_id).model_copy(update={"dropped": asked.ref})
        if session.floor.in_meeting or asked is not None or not DROP_IT.match(plain(text)):
            return None
        decision = self.offered_decision(session)
        if decision is None:
            return None
        session.asked = Asked(kind="drop_decision", ref=decision.run_id)
        return self._reply(session, rules, DROP_ASK.format(topic=decision_name(decision.message)), session.run_id)

    def drop_decision(self, session_id: str, run_id: str) -> bool:
        """§11.46: the decision is dropped: kept in its record (marked dropped), never offered or continued again."""
        if not run_id:
            return False
        self.dropped.add(run_id)
        if self.kept_meeting is not None and self.kept_meeting[0] == run_id:
            self.kept_meeting = None
        session = self.sessions.get(session_id)
        if session is not None and session.decision_run_id == run_id:
            session.decision_run_id = None
        record = self.records.get(run_id)
        if record is not None:
            record.dropped = True
            record.save()
        logger.info("Decision {} dropped by the owner (kept in the record)", run_id)
        return True

    def _define(self, session: Session, text: str) -> TurnOutcome | None:
        """F131 (8 Dec): "What does runway mean?" is answered by the Advisor at once, from the glossary or from what an
        agent at the table has written, whatever the understanding step can do (keyword mode included). Never handed
        to an agent's run. Talking with one agent the owner chose, that agent answers as before; F135: an agent the
        agenda gave the floor to (presenting, "Devil's Advocate, you had a point?") does not hold it against her."""
        chosen = session.talking_to not in (None, "advisor") and not session.floor.handed
        if not self.spec11 or chosen:
            return None
        if session.asked is not None and session.asked.kind not in ("team", "deeper", "resume", "intent", "close_next"):
            return None  # her own narrow question waits for its answer
        term = glossary.term_asked(text)
        if term is None:
            return None
        found: list[tuple[str, str]] = []
        root = self.brain.vault_root if self.brain is not None else None
        if root is not None and glossary.define(term) is None:
            with contextlib.suppress(Exception):
                from app.knowledge.brains import AgentBrain
                from app.voice.cast import name_of

                for agent in session.floor.seats() or []:
                    found += [(name_of(agent), _finding(f.text)) for f in AgentBrain(root, agent).relevant(term, k=3)]
        rules = Classified(kind="answerable_now", by="rules")
        return self._reply(session, rules, glossary.answer(term, found), session.run_id)

    def named_option(self, session: Session, question: str) -> tuple[Any, str] | None:
        """B1f item 2: the option of the decision at the table that the owner's question names ("to appoint a remote
        rep in Dubai?" -> "One remote rep"), with the decision's currency. None: no option named."""
        decision = self.orchestrator.runs.get(session.floor.meeting or "") or self._open_decision(session)
        result = decision.result if decision is not None else None
        frame = getattr(result, "decision_frame", None)
        options = list(getattr(frame, "options", None) or [])
        said = set(re.findall(r"[a-z]{3,}", question.lower().replace("-", " ")))
        said |= {w.rstrip("s") for w in said}
        filler = {"one", "the", "and", "office", "full", "small", "change", "price", "prices", "new", "not", "now"}
        best: tuple[int, Any] | None = None
        for option in options:
            words = {w for w in re.findall(r"[a-z]{3,}", option.name.lower().replace("-", " ")) if w not in filler}
            hits = len(words & said)
            if words and hits and hits * 2 >= len(words) and (best is None or hits > best[0]):
                best = (hits, option)
        if best is None and "full office" in question.lower():
            best = (1, next((o for o in options if o.is_full), None))
        if best is None or best[1] is None:
            return None
        return best[1], boardroom._currency(result)

    def option_answer(self, session: Session, question: str) -> str:
        """B1f item 2: the named option answered from the engine's figures (the record's options): its cost, its
        runway effect and when, as the owner asked it. "": no option named. Code's words; no figure is made up."""
        found = self.named_option(session, question)
        if found is None:
            return ""
        option, currency = found
        line = boardroom.option_line(option, currency)  # "One remote rep: $11,924.00 a month, runway down 0.7 months"
        cost = line.split(": ", 1)[1] if ": " in line else line
        when = _WHEN.search(question)
        start = f" from {when.group(0).replace(',', '')}" if when else ""
        trade = option.trade_off.strip().rstrip(".") if not extract_figures(option.trade_off) else ""
        trade_off = f" The trade-off: {trade}." if trade else ""
        return f"{option.name}{start} would cost {cost}.{trade_off}"

    # --- B2b item 2: a straight answer to a yes/no question -------------------------------------------------------
    def mentioned_point(self, session: Session, question: str) -> str:
        """B2b item 2: "… or whatever Prioritiser mentioned now" -> that agent's last point in the meeting (its last
        line of talk that is a point, not a greeting). "": the question refers to no agent's words."""
        found = _MENTIONED.search(question.replace("\u2019", "'"))
        if found is None:
            return ""
        who = self.agent_named(found["who"]) or named_in(found["who"])
        record = self.meeting_record(session.id) or session.record
        if who is None or record is None:
            return ""
        said = [t.text for t in record.talk if t.speaker == who and _point(t.text)]
        return _substance(said[-1]) if said else ""

    # --- B4-fix5 F41: every price is the open meeting's -----------------------------------------------------------
    def _table_question(self, session: Session) -> str:
        """The question of the meeting at the table ("" when none is open)."""
        run = self.orchestrator.runs.get(session.floor.meeting or "") if session.floor.in_meeting else None
        return str(run.message).split("\n")[0] if run is not None else ""

    def _table_frame(self, session: Session) -> Any:
        """The options of the meeting at the table, also while its team still works, with the days a week or the fee he
        gave since. None: no meeting is open, or nothing of it is worked out yet."""
        run = self.orchestrator.runs.get(session.floor.meeting or "") if session.floor.in_meeting else None
        if run is None:
            return None
        frame = getattr(run.result, "decision_frame", None) or getattr(run.plan, "frame", None)
        given = self._prices.get(run.run_id)
        if frame is None or not given or given in frame.message:
            return frame
        from app.agents.decision_frame import build_frame

        question = frame.message.split("\n")[0]
        priced = build_frame(f"{question}\n{given}", self.orchestrator.ctx_factory(""))
        if priced.cost_model is None:
            return frame
        if run.result is not None:
            # its price changes, never what the team recommended: that is said again when he asks for it
            keep = {"default_option": frame.default_option, "settled": frame.settled, "goals": priced.goals}
            run.result.decision_frame = priced = priced.model_copy(update=keep)
            record = self.meeting_record(session.id)
            if record is not None:
                record.options = [boardroom.option_line(o, priced.currency) for o in boardroom._options(priced)]
                record.save()
            thread = self.thread_of(session)
            if thread is not None and thread.result:
                thread.result["decision_frame"] = priced.model_dump(mode="json")
                self.threads.save(thread, touch=False)
        logger.info("Priced from his words ({!r}): {}", given, priced.cost_model.sentence())
        return priced

    def price_given(self, session: Session, text: str) -> bool:
        """ "Two days a week", "Say 4,000 dollars a month" in a meeting about a part-time hire: its price."""
        frame = self._table_frame(session)
        return bool(frame is not None and frame.part_time and names_a_price(text) and not clean(text))

    def price_asked(self, session: Session, text: str) -> bool:
        """ "Can we afford it?" about an option of this meeting that has no price, or about something that is none of
        its options: code answers, whoever he asks."""
        return bool(_AFFORDED.search(text) or names_a_price(text)) and bool(self._unpriced(session, text))

    def _unpriced(self, session: Session, text: str) -> str:
        """ "A part-time CFO is not priced yet. Tell me how many days a week, or the monthly fee." "": it is priced, or
        he asked about something else."""
        frame = self._table_frame(session)
        if frame is None or not _AFFORDED.search(text):
            return ""
        full = next((o for o in frame.options if o.is_full), None)
        referent = self.mentioned_point(session, text)  # "… or whatever Sarah mentioned"
        found = (self.named_option(session, referent) if referent else None) or self.named_option(session, text)
        if referent and found is None:
            return ""
        option = found[0] if found is not None and (full is None or found[0].name != full.name) else None
        about = self._priced_thing(text)
        decision = content_words(f"{frame.message} {frame.subject} {frame.part_time} {full.name if full else ''}")
        if option is None and about <= decision:
            if full is not None and full.modelled:
                return ""
            if frame.part_time:
                return f"A {frame.part_time[0].lower()}{frame.part_time[1:]} is {NOT_PRICED}. {_PART_TIME_NEEDS}"
            return "" if frame.cost_model is not None else f"This is {NOT_PRICED}. {_PRICE_NEEDS}"
        if option is not None:
            return "" if option.modelled else f"{option.name} is {NOT_PRICED}. {_QUOTE_NEEDS}"
        if hires_in_message(text) is not None or extract_figures(text) or not _AFFORD_ONLY.search(text):
            return ""  # a what-if he priced himself, a hire (priced from the payroll), or a figure of the books
        return f"That is {NOT_PRICED}: it is none of the options in this meeting. {_PRICE_NEEDS}"

    @staticmethod
    def _priced_thing(text: str) -> set[str]:
        """What he asks the price of, without the money words and the names of the team: nothing for "can we afford
        it?", {"laptop"} for "George, can we afford a laptop?"."""
        team = {w for a in REGISTRY for w in content_words(f"{first_name(a) or ''} {REGISTRY[a].name}")}
        return content_words(text) - _PRICE_WORDS - team

    def _price_answer(self, session: Session, agent: str, text: str) -> str:
        """The answer to a money question about the open meeting's options that no model may word: "not priced yet" from
        whoever he asked; once he has given the price, George's verdict on it. "": the agent answers itself."""
        run = self.orchestrator.runs.get(session.floor.meeting or "") if session.floor.in_meeting else None
        if run is not None and self.price_given_in(session, text):
            self._prices[run.run_id] = text
        frame = self._table_frame(session)
        if frame is None:
            return ""
        if agent == "financial_analyst" and names_a_price(text) and frame.part_time and frame.cost_model is not None:
            full = next(o for o in frame.options if o.is_full)
            cost = boardroom.option_line(full, frame.currency).split(": ", 1)[-1]
            cost = re.split(r",\s*runway\b", cost, maxsplit=1)[0]
            how = (
                "the fee you gave" if full.basis == "you said" else "a share of your average loaded cost, an assumption"
            )
            verdict = " ".join(self._money_verdict(session, "Can we afford it?"))
            return f"Then it costs {cost}: {how}. {verdict}".strip()
        return self._unpriced(session, text)

    def price_given_in(self, session: Session, text: str) -> bool:
        """His words name a price for this meeting's part-time hire, alone or in his question ("can we afford it at
        two days a week?")."""
        frame = self._table_frame(session)
        return bool(frame is not None and frame.part_time and names_a_price(text))

    def price_turn(self, session: Session, text: str) -> TurnOutcome:
        """George answers what the open meeting's option costs; with him not at the table, she does."""
        if "financial_analyst" in (session.floor.seats() or []) and boardroom.to_advisor(text) is None:
            return self._scenario_turn(session, text, "financial_analyst")
        answer = self._price_answer(session, "financial_analyst", text)
        return self._reply(session, Classified(kind="answerable_now", by="rules"), answer, session.run_id)

    def straight_answer(self, session_id: str, agent: str, question: str, lead: list[str]) -> list[str]:
        """B2b item 2 (founder rule, every agent): a direct yes/no or "can we / do we have" question is answered first
        in one sentence (yes / no / only if …), then the one or two figures behind it from the record, then it stops.
        Money asked about an option (named, or "whatever <agent> mentioned"): code's verdict from the engine's figures
        (runway now and after, the goal check, the Monte Carlo chance of running out). Otherwise the agent's own answer,
        its verdict sentence first (the gate's check, `gate.verdict_first`), cut to three sentences. `lead` as it was
        for any other question."""
        if not gate.yes_no_question(question):
            return lead
        session = self.session(session_id)
        if agent == "financial_analyst" and (_MONEY_ASKED.search(question) or _ENOUGH.search(question)):
            # B4-fix2 F26 (29 Dec: Priya said "Yes, we have the money for hire 1 as asked"): the verdict is George's
            verdict = self._money_verdict(session, question)
            if verdict:
                logger.info("A yes/no money question: {}'s answer is the record's verdict", agent)
                return verdict
        sentences = [x.strip() for line in lead for x in re.split(r"(?<=[.!?])\s+", line.strip()) if x.strip()]
        if not sentences:
            return lead
        first = next((x for x in sentences if gate.verdict_first(x)), None)
        if first is None:
            logger.info("{}'s answer to a yes/no question has no verdict: 'It depends' leads it", agent)
            return [" ".join(["It depends.", *sentences[:2]])]
        rest = [x for x in sentences if x is not first]
        return [" ".join([first, *rest[:2]])]

    def _money_verdict(self, session: Session, question: str) -> list[str]:
        """B2b item 2, B2b-fix item 1: "do we have enough money for X?" from X's own effect in the engine's figures (its
        cost, its runway change, the runway after it against the 6-month floor and the owner's runway goal). No when
        runway would fall under six months; "only if" when it moves runway by more than a month, or takes it below (or
        further from) the runway goal; else yes. The Monte Carlo chance of running out is the business as it is (no
        change), so it is context only ("Even without this, …"), never the reason for a no. A goal from the frame's
        goal check (the full office's) counts only for the full office. Code's words; every figure is the engine's.
        []: no option or cost model to go on."""
        decision = self.orchestrator.runs.get(session.floor.meeting or "") or self._open_decision(session)
        result = decision.result if decision is not None else None
        frame = self._table_frame(session) or getattr(result, "decision_frame", None)
        if frame is None:
            return []
        if unpriced := self._unpriced(session, question):
            return [unpriced]  # B4-fix5 F41: never a yes or a no about something with no price
        currency = boardroom._currency(result) if result is not None else frame.currency
        referent = self.mentioned_point(session, question)
        found = (self.named_option(session, referent) if referent else None) or self.named_option(session, question)
        full_one = next((o for o in frame.options if o.is_full and o.modelled), None)
        if found is None and not referent and full_one is not None and _AFFORDED.search(question):
            about = self._priced_thing(question)
            if about <= content_words(f"{frame.message} {frame.subject} {full_one.name}"):
                found = (full_one, currency)  # B4-fix5 F41: "can we afford it?" is this meeting's own question
        model = frame.cost_model
        base = model.case("base") if model is not None else None
        before = base.base_runway_months if base is not None else None
        if found is not None and found[0].modelled:
            option = found[0]
            when = _WHEN.search(question)  # B1f item 2: "in January, 2027?" is answered as asked
            name = _in_a_sentence(option.name)  # "the money for one remote rep", never "for One remote rep"
            if option.is_full and frame.part_time:
                name = f"a {frame.part_time[0].lower()}{frame.part_time[1:]}"
            name = f"{name} from {when.group(0).replace(',', '')}" if when else name
            change, full = option.runway_change_months, option.is_full
            cost = boardroom.option_line(option, currency).split(": ", 1)[-1]
            cost = re.split(r",\s*runway\b", cost, maxsplit=1)[0]  # the runway is said once, from → to, below
        elif base is not None and re.search(r"\boffice\b", f"{question} {referent}", re.I):
            name, change, full = "the full office", base.runway_change_months, True
            cost = f"{format_money(base.one_off, currency)} up front and {format_money(base.monthly, currency)} a month"
        else:
            return []
        risk = getattr(result, "cash_risk", None)
        chance = ""
        if risk is not None:  # the business as it is: context, never the verdict's reason
            chance = f" Even without this, in {risk.percent:.0f} % of simulated futures cash runs out within 12 months."
        if change is None or before is None:
            return [f"Yes: {name} does not make us run out of cash in the model.{chance}"]
        after = before + change
        moved = f"runway goes from {before:.2f} to {after:.2f} months ({change:+.2f})"
        target = next((float(m.group(1)) for g in frame.goals if (m := _RUNWAY_TARGET.search(g.goal))), None)
        away = next(
            (g.goal for g in frame.goals if full and g.status == "moves_away" and not _RUNWAY_TARGET.search(g.goal)), ""
        )
        costs = f"{name} costs {cost}, and {moved}"
        if after < 6:
            line = f"No: {costs}, under the six months we need."
        elif target is not None and change < -1.0 and after < target:
            further = "further from" if before < target else "below"
            line = f"Only if you accept moving {further} your {target:g}-month runway goal: {costs}."
        elif target is not None and change < 0 and before >= target > after:
            line = f"Only if you accept going below your {target:g}-month runway goal: {costs}."
        elif away:
            line = f"Only if you accept moving away from your goal: {costs}."
        elif change < -1.0:
            line = f"Only if we accept a shorter runway: {costs}."
        else:
            line = f"Yes, we have the money for {name}: {moved}."
        return [f"{line}{chance}"]

    def recap_unheard(self, session_id: str, agent: str, line: str) -> None:
        """He spoke over an agent's recap ("I covered that earlier: …"): asked again, it may give it once more."""
        if line.startswith(COVERED.format(recap="").rstrip()):
            used = self._own_said.get((session_id, agent), set())
            used -= {x for x in used if x.startswith("covered:")}

    def own_answer(self, session_id: str, agent: str, question: str) -> str:
        """F128: an agent asked directly whose answer came back as a word or two ("OK.") answers from what it found
        in this meeting (its checked statements), then from its own brain (found before, with the date), else says
        what it would need. Code's words and the agent's own checked sentences: no figure is made up."""
        session = self.session(session_id)
        if agent == "financial_analyst" or _MONEY_ASKED.search(question):
            # B1f item 2: an option named in the question ("a remote rep", "in January, 2027") is answered as asked,
            # from the options' engine figures
            answered = self.option_answer(session, question)
            if answered:
                # B4-fix2 F26: the figures are George's part; any other agent says so, never his line in its voice
                return answered if agent == "financial_analyst" else _GEORGES.format(
                    george=first_name("financial_analyst") or "The Financial Analyst")  # fmt: skip
        decision = self.orchestrator.runs.get(session.floor.meeting or "") or self._open_decision(session)
        result = decision.result if decision is not None else None
        mine = next((a for a in getattr(result, "agents", []) or [] if a.type == agent and a.status == "done"), None)
        said = boardroom.statements(mine) if mine is not None else []
        # B4-fix6 F48: the app's caveat ("Costs only: no new revenue …") is no finding and is said once in a meeting: as
        # an answer it left "From what I found." with nothing after it
        said = [x for x in said if gate.clean(x, caveat_said=True).strip()]
        used = self._own_said.setdefault((session.id, agent), set())
        if agent == "prioritiser" and result is not None:
            leading = boardroom.leading_option(result)
            line = ""
            if leading is not None:
                line = f"I'd start with {leading.name}; it's the smallest step that still tests the decision."
            if line and line not in used:
                used.add(line)  # B1f: said once; asked again, its findings or what it would need (never a loop)
                return line
        fresh = [x for x in said if x not in used]
        if said and not fresh:
            # everything it found has been said. B1e: asked again (its answer may have been cut off), it recaps its most
            # relevant finding once; then a new sentence, never the same finding again (no loop)
            want = set(re.findall(r"[a-z]{4,}", question.lower()))
            best = max(said, key=lambda x: len(want & set(re.findall(r"[a-z]{4,}", x.lower()))))
            if f"covered:{best}" in used:
                return boardroom.NOTHING_NEW
            used.add(f"covered:{best}")
            return COVERED.format(recap=floor_recap(best))
        if fresh:
            want = set(re.findall(r"[a-z]{4,}", question.lower()))
            best = max(fresh, key=lambda x: len(want & set(re.findall(r"[a-z]{4,}", x.lower()))))
            used.add(best)
            return f"From what I found: {boardroom.in_a_sentence(best)}" if best[:1].isupper() else best
        root = self.brain.vault_root if self.brain is not None else None
        if root is not None:
            with contextlib.suppress(Exception):
                from app.knowledge.brains import AgentBrain, same_matter

                found = AgentBrain(root, agent).relevant(question, k=8)
                if decision is not None and clean(decision.message):
                    # B4-fix2 F24: what it found for another decision is never this one's answer
                    found = [f for f in found if same_matter(f.text.split("?: ", 1)[0], decision.message)]
                # an earlier one-word answer ("OK.") saved in its brain is not a finding to repeat
                kept = [f for f in found if len(re.findall(r"[a-z]+", _finding(f.text).lower())) >= 3]
                past = _past_finding(kept[0].text, question) if kept else ""
                if past:
                    when = f" on {kept[0].date}" if kept[0].date else ""
                    return f"Last time{when} I found this: {past}"
        nothing = boardroom.NOTHING_BECAUSE.get(agent, boardroom.NOTHING_DEFAULT)
        alone = self.orchestrator.runs.get(session.run_id or "")
        for ran in (getattr(alone, "result", None), result):
            if any(a.type == agent and a.status == "failed" for a in getattr(ran, "agents", None) or []):
                return boardroom.FAILED_ALONE  # B4-fix2 F22: it says why, never as if it had looked and found nothing
        if agent == "regulatory_tax" and "points" not in used and not said:
            used.add("points")  # F22: what to check for this kind of decision, said once
            return tax_points("", getattr(getattr(result, "decision_frame", None), "type", ""))
        record = self.meeting_record(session.id)
        if record is not None and any(t.speaker == agent and t.text == nothing for t in record.talk):
            return boardroom.NOTHING_NEW  # it said why in the round: never the same line again
        return nothing

    def engine_values(self, session_id: str, run_id: str | None = None) -> list[tuple[float, str]]:
        """B3-fix2 item 15: every figure the engine computed for this meeting (the decision run's facts, metrics, cost
        model and options, and its agents' checked findings) and for the run `run_id` answered (a one-to-one or
        follow-up), plus the founder's own figures in that run's question. [] when there is no run to check against
        (nothing is then held back)."""
        from app.agents.verifier import extract_figures, facts_from_fields

        def written(text: str) -> list[tuple[float, str]]:
            said = [(q.value / (spoken_figures.WEEKS_A_MONTH if q.unit == "weeks" else 1), q.unit)
                    for q in spoken_figures.quantities(text)]  # fmt: skip
            return [(v, "months" if u == "weeks" else u) for v, u in said] + [
                (f.value, "money" if f.currency else "percent" if f.percent else "unknown")
                for f in extract_figures(text)
            ]

        session = self.session(session_id)
        runs = [self.orchestrator.runs.get(r) for r in (session.floor.meeting, session.decision_run_id, run_id) if r]
        question = self._table_question(session)
        if question:  # B4-fix5 F41: in a meeting, a figure of another decision is not this meeting's
            runs = [r for r in runs if r is not None and (r.run_id == run_id or r.message.split("\n")[0] == question)]
        values: list[tuple[float, str]] = []
        seen: set[int] = set()
        for run in runs:
            if run is None or id(run) in seen:
                continue
            seen.add(id(run))
            result = run.result
            values.extend(written(run.message))  # the founder's own figures may be said back
            if result is None:
                # B4-fix1 F9: a one-number question is answered as soon as its routine has the figure, before the run
                # is done ("The exact figures are on my card." was said in its place)
                for event in self.bus.history(run.run_id):
                    data = (event.data.get("artifact") or {}).get("data") if event.type == "agent.artifact" else None
                    if isinstance(data, dict) and isinstance(data.get("value"), int | float):
                        values.append((data["value"], "unknown"))
                continue
            for agent in result.agents:
                values.extend((f.value, f.kind) for f in [*agent.facts, *agent.inherited, *agent.record_facts])
                values.extend(written(agent.text))
            values.extend((m.value, "unknown") for m in result.metrics if isinstance(m.value, int | float))
            for part in (result.decision_frame, result.decision_impact, result.cash_risk):
                if part is not None:
                    values.extend((f.value, f.kind) for f in facts_from_fields(part.model_dump()))
        return values

    def _open_decision(self, session: Session) -> RunContext | None:
        """The last decision this session got an answer to, even if a metric was looked up since: what "that
        option" and "the Devil's Advocate" refer to."""
        run = self.orchestrator.runs.get(session.decision_run_id) if session.decision_run_id else None
        at_table = self.orchestrator.runs.get(session.floor.meeting or "") if session.floor.in_meeting else None
        if at_table is not None and (run is None or run.message.split("\n")[0] != at_table.message.split("\n")[0]):
            # B4-fix3 F32 (31 Dec: Leo talked about Dubai's local costs in the CFO meeting): the decision is the one of
            # the meeting that is open, also while its team still works; never the one before it
            run = at_table
        if run is None or run.result is None or run.result.decision_frame is None:
            return None
        return run

    def open_meeting(self, session: Session, opening: str | None = None) -> dict[str, str] | None:
        """B4-fix3 F32: the meeting at the table, for the screen (its run, title and question); None: none is open.
        `opening`: the run whose team he has just agreed (it takes the table a moment later: never the old one)."""
        new = self.orchestrator.runs.get(opening) if opening and opening in session.agreeing else None
        if new is not None and new.agree and session.floor.in_meeting and session.floor.meeting != opening:
            question = new.message.split("\n")[0]
            return {"run_id": str(opening), "topic": self._short_title(question), "question": question}
        if not session.floor.in_meeting or not session.floor.meeting:
            return None
        run = self.orchestrator.runs.get(session.floor.meeting)
        thread = self.thread_of(session)
        record = self.meeting_record(session.id)
        question = record.objective if record is not None else (run.message if run is not None else "")
        title = thread.title if thread is not None and thread.title else self._short_title(question)
        return {"run_id": session.floor.meeting, "topic": title, "question": question.split("\n")[0]}

    @staticmethod
    def _short_title(question: str) -> str:
        return short_title(question)

    def _why_reply(self, session: Session, text: str) -> str:
        """Why the proposed option, from the open decision's own frame. Code's words, and no figure: the lane states
        none (the costs are on the card)."""
        run = self._open_decision(session)
        if run is None or run.result is None or not _WHY_OPTION.match(text.strip()):
            return ""
        frame = run.result.decision_frame
        if frame is None or not frame.options:
            return ""
        proposed = next((o for o in frame.options if o.name == frame.default_option), frame.options[0])
        full = next((o for o in frame.options if o.is_full and o.name != proposed.name), None)
        away = next((g.goal for g in frame.goals if g.status == "moves_away"), "")
        # An option's name may carry a figure ("Change prices by +10 %"): then it is named by its role.
        name = "that option" if extract_figures(proposed.name) else proposed.name
        reason = "it is the smallest step that tests the decision"
        if full is not None:
            other = "the full option" if extract_figures(full.name) else full.name
            both = proposed.modelled and full.modelled
            cheaper = both and (proposed.monthly, proposed.one_off) != (full.monthly, full.one_off)
            cheaper = cheaper and proposed.monthly <= full.monthly and proposed.one_off <= full.one_off
            if away and not extract_figures(away):
                reason = f'{other} moves you away from your goal "{away}"'
            elif away:
                reason = f"{other} moves you away from one of your goals"
            elif cheaper:
                reason = f"it costs less than {other} and is easier to undo"
            else:
                reason = f"it is easier to undo than {other}"
        # `trade_off` is what the proposal gives up: said as that, never as a reason for it.
        gives_up = proposed.trade_off.strip().rstrip(".")
        trade_off = f" The trade-off: {gives_up}." if gives_up and not extract_figures(gives_up) else ""
        return f"I proposed {name} because {reason}.{trade_off} The costs of each option are on screen."

    # --- re-run one agent (founder decision E) ---------------------------------------------------------------------
    def _rerun(self, session: Session, text: str) -> TurnOutcome | None:
        """ "Re-run the analyst, assume three hires": the existing re-run path while that agent works, the amendment
        path once its findings have moved on, and a fresh run of the same team after the answer. None: not a re-run
        request, or it names no agent (then it is an ordinary turn)."""
        match = _RERUN.match(text.strip())
        if match is None:
            return None
        said = match["rest"].strip().replace("\u2019", "'")
        found = next(
            (
                (kind, alias)
                for kind, names in AGENT_ALIASES.items()
                for alias in names
                if re.match(rf"{re.escape(alias)}\b", said, re.I)
            ),
            None,
        )
        if found is None:
            fuzzy = fuzzy_agent(said)
            by_ = Classified(kind="confirm", by="rules")
            if fuzzy is None:
                return None  # "Redo the forecast": no agent named, an ordinary turn (rule U0 still applies)
            kind, alias, used, sure = fuzzy
            rest = " ".join(said.split()[used:])
            if not sure:
                session.asked = Asked(kind="number", text=f"Re-run the {alias} {rest}".strip())
                return self._reply(session, by_, f"Did you mean re-run the {REGISTRY[kind].title}?", session.run_id)
            said = f"{alias} {rest}".strip()
            found = (kind, alias)
        kind, alias = found
        change = re.sub(r"^(?:\s*again)?[\s,;:.!]*(?:and\s+|but\s+)?", "", said[len(alias) :]).strip().rstrip(".! ")
        by = Classified(kind="amendment", by="rules")
        run = self._running(session) or (self.orchestrator.runs.get(session.run_id) if session.run_id else None)
        if run is None or run.plan is None:
            return self._reply(session, by, "There is no team to re-run yet. Ask me something first.", session.run_id)
        title = REGISTRY[kind].title
        inst = next((i for i in run.plan.team if i.type == kind), None)
        decision = self._open_decision(session)
        switched = False
        if inst is None and not self._active(session):
            # A metric was looked up since, or a Librarian-only question (founder W5): "re-run the Analyst" still
            # means the most recent decision team that had one, and the reply says which question.
            earlier = self._team_with(session, kind, decision)
            if earlier is not None and earlier.plan is not None:
                run, switched = earlier, True
                inst = next((i for i in earlier.plan.team if i.type == kind), None)
        if inst is None or run.plan is None:
            return self._reply(session, by, f"The {title} is not on this team.", run.run_id)
        brief = f"{inst.brief}\nThe founder then added: {change}" if change else inst.brief
        if run.task is not None and not run.task.done():
            outcome = self.orchestrator.rerun_agent(run.run_id, inst.id, brief)
            if outcome is not None and outcome.restarted:
                how = "with your change" if change else "from the start"
                return self._reply(session, by, f"Re-running the {inst.name} {how}.", run.run_id)
            if change:  # its findings have gone to the next stage: only a restart of the run can take the change
                return self._offer_amendment(session, by, run, change)
            reply = f"The {inst.name} has handed its findings on. I can redo it when this run finishes."
            return self._reply(session, by, reply, run.run_id)
        # After the answer (founder re-test R8): only this agent runs again. The rest of the team's findings are kept
        # as they were, and the Advisor writes the answer again from all of them.
        frame = run.plan.frame
        # M6b (HANDOVER next step 4): "Re-run the analyst, assume two hires" when the answer already rests on two
        # hires is no change to the decision: only that agent runs again, as for a plain re-run, and the reply says so.
        assumed = self._already_assumed(run, change) if change else ""
        if assumed:
            change, brief = "", inst.brief
        changes_inputs = bool(change) and (
            bool(parse_inputs(change, frame.type if frame is not None else "")) or self._gives_inputs(run, change)
        )
        if changes_inputs:
            # "Assume three hires" changes the decision itself: every agent's findings rest on the old cost model,
            # so the whole team runs again with the change, as for any amendment.
            plan = self._same_decision(run.run_id) or run.plan
            team = [i.model_copy(update={"brief": brief}) if i.type == kind else i for i in plan.team]
            new = self._start_run(
                session,
                f"{run.message}\nThe founder then added: {change}",
                amendment_of=run.run_id,
                plan_override=plan.model_copy(update={"team": team}),
            )
            reply = f"That changes the decision, so the whole team runs again with it, the {inst.name} included."
            return self._reply(session, by, reply, new.run_id).model_copy(update={"started_run": True})
        earlier = {r.agent_id: r for r in (run.result.agents if run.result is not None else [])}
        team, reuse = [], {}
        for old in run.plan.team:
            fresh = old.model_copy(update={"id": f"agt_{uuid.uuid4().hex[:8]}"})
            if old.id == inst.id:
                fresh = fresh.model_copy(update={"brief": brief})
            elif old.id in earlier and earlier[old.id].status == "done":
                reuse[fresh.id] = earlier[old.id]
            team.append(fresh)
        new = self._start_run(
            session,
            run.message,
            amendment_of=run.run_id,
            plan_override=run.plan.model_copy(update={"team": team}),
            reuse=reuse,
        )
        how = "with your change" if change else "again"
        if switched:
            place = _place(run.message)
            on = f"on the {place} question" if place else f'on "{_topic(run.message)}"'
            how = f"{on} with your change" if change else on
        reply = f"Re-running only the {inst.name} {how}. The rest of the team's findings stand."
        if assumed:
            reply = f"That's already in this answer: it assumes {assumed}. {reply}"
        return self._reply(session, by, reply, new.run_id).model_copy(update={"started_run": True})

    def _team_with(self, session: Session, kind: str, decision: RunContext | None) -> RunContext | None:
        """The most recent finished decision run of this session whose team had an agent of `kind`."""
        if decision is not None and decision.plan is not None and any(i.type == kind for i in decision.plan.team):
            return decision
        for run in reversed(list(self.orchestrator.runs.values())):
            ctx = run.context
            if ctx is None or getattr(ctx, "session_id", None) != session.id or run.plan is None:
                continue
            done = run.result is not None and run.result.status == "done"
            if done and self._is_decision(run.run_id) and any(i.type == kind for i in run.plan.team):
                return run
        return None

    def _reply(self, session: Session, classified: Classified, reply: str, run_id: str | None) -> TurnOutcome:
        reply = gate.line(reply)  # fix round 8: every reply passes the one output gate, whichever path wrote it
        if reply:
            session.local.add("lane", reply)
        return TurnOutcome(
            session_id=session.id, kind=classified.kind, classified_by=classified.by, reply=reply, run_id=run_id
        )

    @classmethod
    def _already_in(cls, running: RunContext, text: str) -> str:
        """M6a carry-over (founder, M5 gate): "Assume two hires." when the answer already rests on two local hires is
        not a change, so no restart is offered. Every number the founder gave must equal the base case of the frame
        this run used; the reply names counts in words and other figures by name only (the lane states no figure)."""
        what = cls._already_assumed(running, text)
        if not what:
            return ""
        if running.task is not None and not running.task.done():
            return f"The team is already assuming {what}. Nothing to restart."
        return f"That's already in this answer: it assumes {what}. Nothing to restart."

    @staticmethod
    def _already_assumed(running: RunContext, text: str) -> str:
        """What the run already assumes, in words ("two local hires"), when every number in `text` equals the base
        case of its frame; "" when any differs or the text gives none."""
        frame = running.result.decision_frame if running.result is not None else None
        if frame is None and running.plan is not None:
            frame = running.plan.frame
        if frame is None or frame.cost_model is None:
            return ""
        given = parse_inputs(text, frame.type)
        items = {i.key: i for i in frame.cost_model.items}
        if not given or any(k not in items or abs(items[k].base - v) > 1e-9 for k, v in given.items()):
            return ""
        words = {v: k for k, v in _COUNT_NAMES.items()}
        parts = []
        for key, value in given.items():
            item = items[key]
            if item.cadence == "count" and float(value).is_integer() and int(value) in words:
                parts.append(f"{words[int(value)]} {item.name.lower()}")
            else:
                parts.append(f"that {item.name.lower()}")
        return parts[0] if len(parts) == 1 else f"{', '.join(parts[:-1])} and {parts[-1]}"

    def _decision_to_record(self, session: Session, text: str) -> RunContext | None:
        """The decision "record the decision" means: the one open in this session, else the latest answered decision
        on the same place ("the Dubai office") from any session, so a reload of the page loses nothing."""
        place = _place(text)
        open_ = self._open_decision(session)
        if open_ is not None and (not place or _place(open_.message) == place):
            return open_
        for run in reversed(list(self.orchestrator.runs.values())):
            done = run.result is not None and run.result.status == "done" and run.result.decision_frame is not None
            if done and run.plan is not None and (not place or _place(run.message) == place):
                return run
        return None

    def _record(
        self, session: Session, text: str, chosen: RunContext | None = None, *, seated: list[str] | None = None
    ) -> TurnOutcome | None:
        """Founder M6 gate D1: the memo is written from the latest frame of the open decision (its options with their
        costs and runway, the cost model with the founder's own figures, the goal check, what is still to confirm),
        never from a frame rebuilt from the words "record the decision". The team's findings are kept as they were;
        only the Memo Writer runs."""
        if not _RECORD.match(text.strip()):
            return None
        decision = chosen or self._decision_to_record(session, text)
        if decision is None or decision.plan is None or decision.result is None:
            return None
        if seated is None and self.spec11:
            # F169 (fix round 11): whichever path asks for the memo (the closing question, "Prepare the memo" in the
            # meeting or after its close), only the table's team is in it, and the Memo Writer joins that table.
            floor = session.floor
            table = floor.seats() if floor.team else None
            if table is None and floor.state is FloorState.CLOSED and floor.memo_table is None:
                table = list(floor.last_roster) or None
            seated = [a for a in table if a != "memo_writer"] if table else None
        frame = decision.result.decision_frame
        leading = boardroom.leading_option(decision.result) if self.spec11 else None
        if frame is not None and leading is not None:
            # F133 (8 Dec): the memo proposes the option the meeting led with (said in the recommendation and the close
            # summary, marked on the options panel and the decision frame): one source of truth, never the memo
            # writer's own pick.
            frame = frame.model_copy(update={"default_option": leading.name, "settled": True})
        earlier = {r.agent_id: r for r in decision.result.agents}
        team, reuse = [], {}
        for old in decision.plan.team:
            if old.type == "memo_writer":
                continue
            if seated is not None and old.type not in seated:
                continue  # F169: only the agreed team's findings; no agent who was never at the table joins
            fresh = old.model_copy(update={"id": f"agt_{uuid.uuid4().hex[:8]}"})
            if old.id in earlier and earlier[old.id].status == "done":
                reuse[fresh.id] = earlier[old.id]
            team.append(fresh)
        brief = f"Write the decision memo for: {decision.message}"
        team.append(_instance("memo_writer", brief, self.orchestrator.router))
        plan = decision.plan.model_copy(update={"team": team, "frame": frame, "intent": "decision"})
        run = self._start_run(session, decision.message, amendment_of=decision.run_id, plan_override=plan, reuse=reuse)
        session.decision_run_id = decision.run_id
        if seated is not None and self.spec11 and (not session.floor.team or session.floor.state is FloorState.CLOSED):
            session.floor.memo_table = [*[a for a in seated if a != "memo_writer"], "memo_writer"]  # F169
        reply = "Writing the memo from this answer: its options, costs and goal check. The team's findings stand."
        return self._reply(session, Classified(kind="new_question", by="rules"), reply, run.run_id).model_copy(
            update={"started_run": True}
        )

    def _frame_type(self, run: RunContext) -> str | None:
        frame = run.result.decision_frame if run.result is not None else None
        if frame is None and run.plan is not None:
            frame = run.plan.frame
        return frame.type if frame is not None else None

    def _new_what_if(self, running: RunContext, text: str) -> bool:
        """Founder M6 gate D2: "What if we raise prices 10% and churn goes up two points?" is a question of its own,
        not a change to the open decision. A "what if" is a change only when its numbers belong to that decision's
        own frame ("What if we hired three instead?" for a hire); the run's own request said again is never one."""
        if _same(text, running.message):
            return True
        if not _WHAT_IF.match(text.strip()):
            return False
        kind = self._frame_type(running)
        if kind is not None and parse_inputs(text, kind):
            return False  # its numbers are this decision's own: a change to it
        own = classify_decision(text)
        return own != kind and bool(parse_inputs(text, own))  # it brings levers of its own

    def _as_new_question(self, session: Session, classified: Classified, running: RunContext, text: str) -> TurnOutcome:
        if running.task is not None and not running.task.done():
            if _same(text, running.message):
                return self._reply(session, classified, "The team is working on that now.", running.run_id)
            return self._enqueue(session, Classified(kind="new_question", by="rules"), running, text)
        run = self._start_run(session, text)
        return TurnOutcome(session_id=session.id, reply="", run_id=run.run_id, started_run=True)

    def _offer_amendment(self, session: Session, classified: Classified, running: RunContext, text: str) -> TurnOutcome:
        if self._new_what_if(running, text):
            return self._as_new_question(session, classified, running, text)
        same_as_answer = self._already_in(running, text)
        if same_as_answer:
            return self._reply(session, classified, same_as_answer, running.run_id)
        # A run whose team is still being chosen has no plan yet: only a run known not to be a decision is a
        # "request".
        known_other = running.plan is not None and not self._is_decision(running.run_id)
        reply = RESTART_REQUEST if known_other else RESTART_OFFER
        if running.task is not None and running.task.done():
            # Founder RL2 (2026-11-16): the answer is already out, so the change is not in it. Said once:
            # "Your change to three hires isn't in this answer yet. Say yes to restart with it."
            reply = change_reminder(text)
        # Founder re-test T3: one change, one offer, one card. The same change said again (the founder repeating
        # it, or the recogniser hearing it twice) is the offer already open, not a second one.
        same = next(
            (
                a
                for a in session.amendments.values()
                if a.status == "offered" and a.run_id == running.run_id and _same(a.text, text)
            ),
            None,
        )
        if same is not None:
            session.asked = Asked(kind="amendment", ref=same.id)
            return self._reply(session, classified, reply, running.run_id).model_copy(update={"amendment_id": same.id})
        amendment = Amendment(
            id=f"amd_{uuid.uuid4().hex[:8]}",
            run_id=running.run_id,
            text=text,
            edited_message=f"{running.message}\nThe founder then added: {text}",
        )
        session.amendments[amendment.id] = amendment
        session.asked = Asked(kind="amendment", ref=amendment.id)  # "yes" answers it, as the card's button does
        # Founder re-test S4: the same offer, in the same words, while the team works as after the answer.
        self._emit(session, "amendment.offered", amendment_id=amendment.id, text=text, reply=reply)
        outcome = self._reply(session, classified, reply, running.run_id)
        return outcome.model_copy(update={"amendment_id": amendment.id})

    def _enqueue(self, session: Session, classified: Classified, running: RunContext, text: str) -> TurnOutcome:
        if self.spec11:
            return self._answer_now(session, running, text)
        same = next((q for q in session.queue if q.status in ("queued", "offered") and _same(q.text, text)), None)
        if same is not None:  # asked twice while waiting: one card, kept where it was
            outcome = self._reply(session, classified, "That question is already queued.", running.run_id)
            return outcome.model_copy(update={"queue_id": same.id})
        item = QueuedQuestion(id=f"que_{uuid.uuid4().hex[:8]}", text=text)
        session.queue.append(item)
        waiting = sum(q.status in ("queued", "offered") for q in session.queue)
        self._emit(session, "queue.added", queue_id=item.id, text=text, position=waiting)
        reply = "I'll keep that for when this run finishes."
        outcome = self._reply(session, classified, reply, running.run_id)
        return outcome.model_copy(update={"queue_id": item.id})

    # --- what the founder answers ----------------------------------------------------------------------------------
    def _answer_now(self, session: Session, running: RunContext, text: str) -> TurnOutcome:
        """§11.26 (F103): the newest request wins, also during a run: never "once this run finishes", never a queued
        question. A misheard talk-to is handed over; a decision inside a meeting gets "That's a new question…"; any
        other question is answered now from the numbers and the notes, beside the team, which carries on."""
        talk = self.talk_request(text)
        if talk is not None:
            return self.talk_to(session.id, talk[0], question=talk[1])
        record = self.meeting_record(session.id)
        if record is not None and self._decision_words(text) and not self._related(session, text, record.objective):
            session.asked = Asked(kind="new_question", ref=record.meeting_id, text=text)
            reply = new_question(self._short_topic(session, record))
            return self._reply(session, Classified(kind="answerable_now", by="rules"), reply, running.run_id)
        asked, more = session.asked, session.more
        outcome = self._explore(session, text)
        session.run_id, session.asked, session.more = running.run_id, asked, more  # the team's run stays the session's
        return outcome

    def set_depth(self, session_id: str, depth: str) -> Session:
        """§2: Quick (~5 min of talk) or Thorough (~15 min, with the pre-mortem), from the Welcome toggle."""
        session = self.session(session_id)
        session.depth = depth if depth in ("quick", "thorough") else "quick"
        if session.floor.in_meeting:
            session.floor.depth = session.depth
        return session

    def set_quiet(self, session_id: str, quiet: bool) -> Session:
        session = self.session(session_id)
        session.quiet = quiet
        return session

    def answer_amendment(self, session_id: str, amendment_id: str, accept: bool) -> dict[str, Any]:
        session = self.sessions.get(session_id)
        amendment = session.amendments.get(amendment_id) if session else None
        if session is None or amendment is None or amendment.status != "offered":
            raise ConversationError("no such amendment on offer")
        amendment.status = "accepted" if accept else "declined"
        if not accept:
            return {"accepted": False, "run_id": session.run_id}
        self.orchestrator.cancel(amendment.run_id)
        self._close_offers(session)
        run = self._start_run(
            session,
            amendment.edited_message,
            amendment_of=amendment.run_id,
            plan_override=self._same_decision(amendment.run_id),
        )
        return {"accepted": True, "run_id": run.run_id, "replaces": amendment.run_id}

    def answer_queue(self, session_id: str, queue_id: str, accept: bool) -> dict[str, Any]:
        """Only the offered question can be answered, so the order stays first in, first out."""
        session = self.sessions.get(session_id)
        item = next((q for q in session.queue if q.id == queue_id), None) if session else None
        if session is None or item is None or item.status != "offered":
            raise ConversationError("that question is not on offer")
        if accept and self._active(session):
            raise ConversationError("a run is still working")
        item.status = "started" if accept else "dismissed"
        session.queue.remove(item)
        if not accept:
            self._offer_next(session)
            return {"accepted": False, "run_id": None}
        text = self._in_context(item.text)
        if self.agree_team and (intent_of(text) == "decision" or is_decision_question(text)):
            # F53: a decision that waited in the queue is agreed with the founder like any other decision.
            return {"accepted": True, "run_id": self._agree(session, text).run_id, "agree": True}
        return {"accepted": True, "run_id": self._start_run(session, text).run_id}
