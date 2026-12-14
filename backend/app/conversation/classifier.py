"""What a founder's turn means while a run is working (PRD F5).

Rules decide the clear cases at once, because this lane must answer while the GPU is busy with the agents. Only an
unclear turn goes to the decision service, under a short timeout. If that is slow, down or unsure, the turn counts as a
new question: it is queued, so nothing is lost and the running work is not disturbed.
"""

from __future__ import annotations

import asyncio
import re
from typing import Literal

from loguru import logger
from pydantic import BaseModel

from app.decision.base import DecisionError, DecisionService

# "confirm": the lane asked a yes/no question back ("Stop the team? Say yes to stop.") and nothing has changed yet.
TurnKind = Literal["backchannel", "answerable_now", "amendment", "new_question", "stop", "confirm"]
KINDS: list[str] = ["backchannel", "answerable_now", "amendment", "new_question", "stop"]
TURN_QUESTION = (
    "A founder said this while their team is working on an earlier request. Which is it? backchannel: an "
    "acknowledgement. answerable_now: asks about the work's progress. amendment: changes the running request. "
    "new_question: a separate request. stop: stop the work."
)

# A whole turn, about the work itself: "Cancel the Acme contract" and "Stop hiring contractors" are requests.
_STOP = re.compile(
    r"^(please\s+)?(stop|cancel|abort|halt|hold it|hold on|hang on|wait|pause|never ?mind|forget it)"
    r"([\s,]+(it|that|this|there|here|the run|the team|the work|everything|now|please|stop|wait|"
    r"a (sec|second|moment|minute)|one (sec|second|moment)))*[\s.!,]*$",
    re.I,
)
# Founder re-test R1: only these words can stop a team. A model's guess never does. Founder M6 gate D3: "Wait, stop
# there." and "Hold on." stop and listen; they are never a change.
STOP_WORD = re.compile(r"\b(stop|cancel|abort|halt|hold it|hold on|hang on|never ?mind|forget it)\b", re.I)
_BACKCHANNEL = re.compile(
    r"^(ok|okay|k|thanks|thank you|thx|got it|cool|great|nice|sure|yes|yeah|yep|right|good|fine|mm+|hm+|"
    r"uh[- ]?huh|mm+[- ]?hm+|mhm+|i see|go on|go ahead|continue|sounds good|understood)[\s.!,]*(thanks|thank you)?"
    r"[\s.!]*$",
    re.I,
)
# A noise, not a word: what "uh-huh" and "mm" come out of the recogniser as ("Ugh!", "Huh.", "Oh.").
FILLER = re.compile(
    r"^(u+g+h+|u+h+|u+m+|e+r+m*|a+h+|o+h+|h+u+h+|h+a+h*|m+|h+m+|e+h+|aha|ooh|wow|oops|phew|hey|bye|you|the|a|and|"
    r"so|well|i)([\s,-]+(u+g+h+|u+h+|u+m+|a+h+|o+h+|h+u+h+|m+|h+m+))*[\s.!,?…-]*$",
    re.I,
)
# About this work, not the business: "How long is our runway?" and "the status of the Acme deal" are questions.
_STATUS = re.compile(
    r"^(what('s| is) the )?(status|progress)( update)?\s*\??$|^where are (we|you)( at| now)?\s*\??$|"
    r"\b(how long (will|does|is) (this|it|that)|how much longer|how far along|still (working|running)|"
    r"are you (done|finished)|is it (done|finished)|who is working|who's working|"
    r"what are you (doing|working on)|what's happening|which agents|"
    r"how('s| is) (it|everything|the meeting) going|how are (we|things) (doing|going))\b",
    re.I,
)
# Seen live: "also make it a two person team" was queued as a new question. A change to the running request may
# start with "also", "add" or "only", and "make it a", "change it to" or "instead" may come anywhere in it.
_AMENDMENT = re.compile(
    r"^(actually|instead|wait|correction|sorry|no,|also|and also|plus|add|include|only|assume|what if|"
    r"make (it|that|this)|change (it|that|this|the))\b|"
    r"\b(i meant|assume|assuming|rather than|instead|make (it|that|this) (a|an|\d+|one|two|three|four|five)|"
    r"change (it|that|this|the \w+) to|use .{1,40} instead|not .{1,40} but|only (\d+|one|two|three|four|five))\b",
    re.I,
)
_QUESTION = re.compile(
    r"^(what|who|why|how|when|where|which|should|shall|can|could|do|does|did|is|are|will)\b.*\?$", re.I
)


class Classified(BaseModel):
    kind: TurnKind
    by: str
    probability: float | None = None
    decision_id: str | None = None


def plain(text: str) -> str:
    """A short answer without its marks and case (founder re-test T2): the recogniser writes a spoken "yes" as
    "Yes?", "Yes." or "Yes!", and they are all the same answer."""
    return re.sub(r"\s+", " ", re.sub(r"[?!.,;:…]+", " ", text)).strip().lower()


# Founder rule U0 (2026-11-15): only a clear question or decision request starts a team.
_GREETING = re.compile(
    r"^(?:(?:hi|hello|hey|hiya|hallo|good (?:morning|afternoon|evening))\b[\s,.!?]*)+"
    r"(?:(?:there|yes|yeah|yep|ok|okay|again|founderos|everyone)\b[\s,.!?]*)*$",
    re.I,
)
_LEAD_IN = r"^(?:(?:and|so|ok|okay|also|now|then|but|please|hey|right)[,\s]+)*"
_ASKS = re.compile(
    _LEAD_IN + r"(?:what|how|why|when|where|which|who|whose|should|shall|can|could|would|will|is|are|do|does|did|"
    r"has|have|tell me|show me|give me)\b",
    re.I,
)
_REQUEST = re.compile(
    _LEAD_IN + r"(?:(?:can|could|would) you\s+)?(?:analy[sz]e|compare|model|forecast|project|draft|write|"
    r"summari[sz]e|show|explain|estimate|calculate|review|check|find|list|plan|evaluate|assess|help|simulate|"
    r"prioriti[sz]e|rank|look (?:at|into)|search|break down|walk me through|i want|i'd like|i would like|we want|"
    r"we need|i need|we're (?:thinking|considering)|we are (?:thinking|considering)|we plan|let's|let us)\b",
    re.I,
)
_DECIDE = re.compile(r"\bshould (?:we|i)\b", re.I)


# Founder RZ re-test S3 (scripted runner): Whisper wrote a spoken "hmm" as "Ahem." and "uh-huh" as "Ahoy.".
_NOISE_TOO = re.compile(r"^(?:uh[- ]?huh|mm+[- ]?hm+|mhm+|hmm+|hm|ahem|ahoy|aha+|ah[- ]ha)[\s.!,?]*$", re.I)


def is_noise(text: str) -> bool:
    """A sound, not a word (founder re-test U2): "Ugh.", "mm", "hmm", "uh", "uh-huh", "ah", "oh". Never yes or no."""
    words = text.strip()
    return bool(words) and bool(FILLER.match(words) or _NOISE_TOO.match(words))


# Founder W4 (2026-11-16): "Ok, I will leave it as it is.", "leave it", "keep it as is", "that's fine": keep things as
# they are. Never read back, never a team.
_LEAVE = re.compile(
    r"^(?:(?:ok|okay|alright|all right|fine|no|yes|yeah|right|then|so)[,\s]+)*"
    r"(?:(?:i(?:'ll| will| would)?|let's|we(?:'ll| will)?|just)\s+)*"
    # M6a carry-over: "leave as it is" (no "it"), "leave that as it is", "keep as is", "leave it like it is".
    r"(?:(?:leave|keep)\s+(?:it|this|that|things|everything)"
    r"(?:\s+(?:as it is|as is|as they are|like that|like this|like it is|the way it is|alone|there))?"
    r"|(?:leave|keep)\s+(?:as it is|as is|like that|like it is|the way it is)|let it be)"
    r"(?:\s+(?:then|for now|please))*[\s.!]*$"
    r"|^(?:(?:ok|okay|alright|no)[,\s]+)*(?:that's|that is|it's|it is|that'll do|that will do)\s*(?:fine|ok|okay|good)?"
    r"(?:\s+(?:then|for now|thanks|thank you))*[\s.!]*$",
    re.I,
)


def is_leave(text: str) -> bool:
    """ "Ok, I will leave it as it is." and its close variants (founder W4): the founder keeps things as they are."""
    words = plain(text)
    return bool(words) and bool(_LEAVE.match(words)) and words not in ("it's", "it is", "that's", "that is")


def is_greeting(text: str) -> bool:
    """ "Hello", "Hi there", "Hello? Yes?" (founder re-test U4): a greeting, answered with one, never a team."""
    return bool(_GREETING.match(text.strip()))


def clear_request(text: str) -> bool:
    """A clear question or decision request: three words or more, asked as a question or made as a request
    ("Should we open a Dubai office?", "Compare the two pricing options"). "Okay, I will leave it as it is." is
    not one (founder re-test U2), and nor is any turn of one or two words."""
    words = plain(text).split()
    if len(words) < 3:
        return False
    t = text.strip()
    return bool(_ASKS.match(t) or _REQUEST.match(t) or _DECIDE.search(t) or (t.endswith("?") and len(words) >= 4))


def is_filler(text: str) -> bool:
    """A listening noise or a single stray word that asks nothing and orders nothing (founder re-test R1): "Ugh!",
    "mm", "hmm", "right", "okay", "Thanks." Never a question, never a command."""
    words = text.strip()
    if not words or FILLER.match(words) or _BACKCHANNEL.match(words) or _BACKCHANNEL.match(plain(words)):
        return True
    if "?" in words or STOP_WORD.search(words):
        return False
    return len(words.split()) == 1 and not _AMENDMENT.search(words) and not _STATUS.search(words)


def by_rules(text: str) -> TurnKind | None:
    """The clear cases. Order matters: "actually, stop" is a stop, and "how long if we assume two?" is an amendment."""
    cleaned = re.sub(r"^(actually|wait|sorry)[,\s]+", "", text.strip(), flags=re.I)
    if _STOP.match(cleaned):
        return "stop"
    if _BACKCHANNEL.match(text.strip()) or FILLER.match(text.strip()) or _BACKCHANNEL.match(plain(text)):
        return "backchannel"  # "Yes?" and "Okay?" too: with nothing asked, a bare yes is a listening noise
    if _AMENDMENT.search(text):
        return "amendment"
    if _STATUS.search(text):
        return "answerable_now"
    if _QUESTION.match(text.strip()):
        return "new_question"
    if is_filler(text):
        return "backchannel"  # one stray word while a team works changes nothing
    return None


class TurnClassifier:
    def __init__(self, decisions: DecisionService | None = None, timeout_s: float = 4.0) -> None:
        self.decisions = decisions
        self.timeout_s = timeout_s

    async def classify(self, text: str, running_message: str) -> Classified:
        ruled = by_rules(text)
        if ruled is not None:
            return Classified(kind=ruled, by="rules")
        if self.decisions is None:
            return Classified(kind="new_question", by="default")
        try:
            decision = await asyncio.wait_for(
                self.decisions.choose(TURN_QUESTION, KINDS, {"turn": text, "running": running_message}, kind="turn"),
                timeout=self.timeout_s,
            )
        except (TimeoutError, DecisionError) as exc:
            logger.info("Turn classifier fell back to new_question: {}", type(exc).__name__)
            return Classified(kind="new_question", by="default")
        if decision.probability < self.decisions.min_confidence or decision.choice not in KINDS:
            return Classified(kind="new_question", by="default", probability=decision.probability)
        if decision.choice == "stop" and not STOP_WORD.search(text):
            # Founder re-test R1: "Ugh!" was taken as stop. Without one of the stop words a turn never stops a team:
            # two words or fewer is a listening noise, anything longer is kept as a question.
            kind: TurnKind = "backchannel" if len(text.split()) <= 2 and "?" not in text else "new_question"
            return Classified(kind=kind, by="rules", probability=decision.probability, decision_id=decision.id)
        if decision.choice == "backchannel" and len(text.split()) >= 3:
            # Founder re-test S4: words said while the team works are never dropped on a model's guess. A listening
            # noise is short and the rules know it; three words or more are kept as a question, so nothing is lost.
            return Classified(
                kind="new_question", by="rules", probability=decision.probability, decision_id=decision.id
            )
        return Classified(
            kind=decision.choice,  # type: ignore[arg-type]
            by="decision",
            probability=decision.probability,
            decision_id=decision.id,
        )


# --- M7g-2a (brief docs/design/M7G2_BRIEF.md item 2, 3): what an idle turn is for ---------------------------------
# fact: a direct answer, as before. explore: a short answer from the data and the vault plus ONE question back, no
# team. decision: restated in one line, the team proposed and agreed before it starts. talk_to: one agent, by name.
Intent = Literal["fact", "explore", "decision", "talk_to"]

_TALK_TO = re.compile(
    _LEAD_IN + r"(?:(?:actually|well|sorry)[,\s]+)?"
    r"(?:i(?:'d| would)?\s+(?:just\s+|really\s+|now\s+)?(?:want|like|need)\s+to|i(?:'d| would) like to|can i|could i|"
    r"may i|let me|i want to|i wanna|put me through to|bring me|give me)\s+(?:just\s+|now\s+|quickly\s+)?"
    r"(?:speak|talk|have a word|chat|a word)\s+(?:to|with)\s+(?:just\s+)?(?:the\s+|our\s+|my\s+|your\s+|an?\s+)?"
    r"(?P<who>[^.!?]+?)[\s.!?]*$",
    re.I,
)
_EXPLORE = re.compile(
    _LEAD_IN
    + r"(?:what(?:'s| is)\s+(?:the\s+)?(?:situation|picture|story|latest|news|scene|outlook|market|state of play)"
    r"\s+(?:in|with|on|for|around|like in)\b"
    r"|what(?:'s| is)\s+(?:going on|happening)\s+(?:in|with)\b"
    r"|tell me (?:about|more about)\b|what do (?:we|you) know about\b|what have we got on\b"
    r"|how(?:'s| is| are)\s+(?:things|business|the market|it going)\s+(?:in|with)\b"
    r"|give me (?:a|an|the) (?:overview|picture|sense|feel) of\b|how does .{1,40}\blook\b)",
    re.I,
)
_THINKING = re.compile(
    _LEAD_IN + r"(?:i'?m|i am|we'?re|we are|i'?ve been|we'?ve been)\s+"
    r"(?:thinking|considering|planning|looking at|toying with|weighing|"
    # B2b-fix item 2 (14 Dec): "wondering about", "exploring", "not sure whether": an open decision too
    r"wondering|exploring|not\s+(?:quite\s+)?sure|undecided)"
    r"(?:\s+(?:of|about|whether|if))?\s+(?P<what>.+?)[\s.!?]*$"
    r"|" + _LEAD_IN + r"(?:i|we)\s+(?:might|may|want to|would like to|could)\s+(?P<act>(?:open|hire|launch|raise|cut|"
    r"expand|enter|buy|build|start|close|move|increase|lower|invest|sign|acquire|outsource|relocate)\b.+?)[\s.!?]*$",
    re.I,
)


# §11.16 (F80): "Let me ask Market Scout about rents", "Can I ask the Librarian …": the words after the verb, whose
# first few words name the agent (resolved by the conversation manager) and the rest is the question for it.
_ASK_ONE = re.compile(
    _LEAD_IN + r"(?:(?:actually|well|sorry|ok(?:ay)?)[,\s]+)?"
    r"(?:let me|can i|could i|may i|i(?:'d| would) like to|i want to|i wanna|i need to)\s+(?:just\s+|quickly\s+)?"
    r"(?:ask|hear from|turn to|go to|bring in)\s+(?P<rest>.+)$",
    re.I,
)
# "Market Scout, what about rents?" / "Devil's Advocate: …": an agent addressed by name.
_ADDRESS = re.compile(r"^(?:(?:hey|ok(?:ay)?|so|and|now)[,\s]+)?(?P<who>[^,:;.!?]{3,40})\s*[,:;]\s*(?P<rest>.*)$")


def ask_words(text: str) -> str | None:
    """ "Let me ask Market Scout about rents" -> "Market Scout about rents". None: not that form."""
    match = _ASK_ONE.match(text.strip().replace("\u2019", "'"))
    return match["rest"].strip() if match else None


def addressed(text: str) -> tuple[str, str] | None:
    """ "Market Scout, what about rents?" -> ("Market Scout", "what about rents?"). None: not that form."""
    match = _ADDRESS.match(text.strip().replace("\u2019", "'"))
    return (match["who"].strip(), match["rest"].strip()) if match else None


def talk_target(text: str) -> str | None:
    """ "I just want to speak to the Financial Analyst" -> "Financial Analyst". None: not a request to talk to one."""
    match = _TALK_TO.match(text.strip())
    return match["who"].strip() if match else None


# What a "thinking of" turn must name to be a decision: an act or a thing one opens, hires, prices or buys. "I'm looking
# at the dashboard" or "I'm thinking about what you said" are not decisions (code review of M7g-2a).
_DECISION_OBJECT = re.compile(
    r"\b(?:open(?:ing)?|hir(?:e|es|ing)|launch(?:ing)?|rais(?:e|ing)|cut(?:ting)?|expan(?:d|ding|sion)|enter(?:ing)?|"
    r"buy(?:ing)?|build(?:ing)?|start(?:ing)?|clos(?:e|ing)|mov(?:e|ing)|increas(?:e|ing)|lower(?:ing)?|"
    r"invest(?:ing|ment)?|sign(?:ing)?|acquir(?:e|ing)|outsourc(?:e|ing)|relocat(?:e|ing)|pric(?:e|es|ing)|"
    r"office|branch|store|shop|showroom|warehouse|factory|outlet|location|site|studio|cafe|hub|"
    r"engineers?|developers?|people|staff|employees?|salespeople|team|loan|round|product|market|"
    r"subscription|plan|tier|discount|partnership|contract|deal|vehicle|equipment)s?\b",
    re.I,
)


def thinking_of(text: str) -> str | None:
    """ "I'm thinking of a small office" -> "a small office": the founder states a decision on their mind."""
    match = _THINKING.match(text.strip())
    if match is None:
        return None
    if match["act"]:
        return match["act"].strip() or None
    what = (match["what"] or "").strip()
    return what if _DECISION_OBJECT.search(what) else None


def intent_of(text: str) -> Intent | None:
    """The intent step (brief item 2, 3), by rules only, so it answers at once. None: as before (a request goes to
    the planner, which tells a fact from a decision)."""
    t = text.strip()
    if talk_target(t):
        return "talk_to"
    if thinking_of(t) or _DECIDE.search(t):
        return "decision"
    from app.conversation.topic import is_decision_question  # topic imports nothing from here; kept local for clarity

    if is_decision_question(t):
        return "decision"
    if _EXPLORE.match(t):
        return "explore"
    return None
