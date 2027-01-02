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

import asyncio
import contextvars
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from loguru import logger

from app.agents.registry import REGISTRY
from app.conversation import agree as meet
from app.conversation import names, room, team_voice
from app.conversation.classifier import addressed, by_rules, is_filler, is_noise, plain
from app.conversation.handoff import named_agents
from app.conversation.situation import Situation, SituationLog, Waiting
from app.conversation.topic import is_decision_question
from app.voice import boardroom
from app.voice.cast import first_names
from app.voice.meeting import FINISH, INTRO_REST, MEET_TEAM, STOP_WORK
from app.voice.music import music_request

if TYPE_CHECKING:
    from app.conversation.manager import ConversationManager, Session, TurnOutcome

# Design part 6 hook. B2 Part C reads first names where every role name is read (`manager.agent_named`, `named_in`,
# from voices.json), so "Sarah, what should we do first?" keeps its question; this table stays empty.
FIRST_NAMES: dict[str, str] = {}

# B3-fix item 3: an agent's name (or role) said alone, with at most a soft word around it
_NAME_ALONE = re.compile(
    r"\W*(?:(?:ok(?:ay)?|so|and|now|yes|yeah|please|right)[,\s]+)*(?:the\s+)?(?P<who>[A-Za-z'&]+(?:\s+[A-Za-z'&]+){0,2}?)"
    r"(?:[,\s]+(?:please|then|now))?[\s.!?,]*",
    re.I,
)

# B2 Part B: the owner gives a raised hand the floor: "Go ahead, Victor.", "Victor, go ahead.", "Yes, go ahead."
# B4-fix2 F26: "What is your name?", "Who are you?", "Who am I speaking to?"
_YOUR_NAME = re.compile(
    r"^\W*(?:(?:so|and|ok(?:ay)?|sorry|hey|hi|hello)[,\s]+)*(?:(?P<name>[a-z]+)\s*,\s*)?(?:what(?:'s|\s+is)\s+your\s+name|who\s+are\s+you|"
    r"who\s+am\s+i\s+(?:speaking|talking)\s+(?:to|with)|who(?:'s|\s+is)\s+(?:this|that|speaking|talking))"
    r"(?:\s+(?:again|now|please))?[\s.!?]*$",
    re.I,
)
GO_AHEAD = re.compile(r"\b(?:go\s+ahead|what(?:'s|\s+is)\s+your\s+point|let'?s\s+hear\s+(?:it|you))\b", re.I)
_GO_FILLER = re.compile(r"\b(?:yes|yeah|ok(?:ay)?|sure|please|then|so)\b", re.I)

# Founder decision 3 (10 Dec): "Thank you" / "that's all" ends a one-to-one and hands the floor back to the Advisor.
_ENDS = re.compile(
    r"\b(?:thank\s+you|thanks|cheers|that'?s\s+all|that\s+is\s+all|that'?ll\s+be\s+all|that\s+will\s+be\s+all|"
    r"that'?s\s+it)\b",
    re.I,
)
_SOFT = {"ok", "okay", "great", "good", "perfect", "right", "alright", "lovely", "brilliant", "cool", "super", "so",
         "much", "very", "for", "now", "then", "really", "that", "helps", "helpful", "you", "the"}  # fmt: skip
# Words that make it something else ("thank you, close the meeting" is a close; "thanks, and what about rents?" a
# question; "that's it for now, we can close" a close)
_MORE_THAN_THANKS = re.compile(
    r"\b(close|memo|what|why|how|who|when|where|can|could|tell|and|but|next|we|let'?s|should|would|is|are)\b", re.I
)

# B1b (founder test 11 Dec): asking for the local model in any words, at any time, switches by rule: "Advisor, can we
# switch over to the local model?", "Now I want you to change over to the local LLM, that is AI model.", "Use Ollama",
# "Can we save on API cost?". Never "the local model is slow" (no request) or "local suppliers" (not the model).
_LOCAL_NOUN = (
    r"(?:local\s+(?:llm|ai|model|mode|one|qwen|version)\b|ollama\b|strata\b|qwen\s?4?\b|offline\s+model\b|local\b(?=\s*(?:[.,!?;]|$|now|"
    r"please|instead|for\s+now|mode)))"
)
LOCAL_REQUEST = re.compile(
    r"\b(?:(?:switch|change|chang|move|go|swap|shift|turn|put|run|use|using|try|stay|stick|fall\s+back|drop)\w*"
    r"|do|doing)\b"  # B1f item 5: "Let's do local."
    r"(?:\s+\w+){0,4}?\s+(?:to\s+|on\s?to\s+|over\s+to\s+|back\s+to\s+|on\s+|with\s+)?(?:the\s+|a\s+|our\s+|your\s+)?"
    + _LOCAL_NOUN
    + r"|\bsave\b(?:\s+\w+){0,3}?\s+(?:on\s+)?(?:the\s+|our\s+)?(?:api|cloud|groq|gemini|token)\s*(?:costs?|money|"
    r"spend|spending|credits?|bills?|tokens?)\b|\b(?:stop|no\s+more)\s+(?:using|paying\s+for)\s+(?:the\s+)?"
    r"(?:cloud|groq|gemini|api)\b",
    re.I,
)
_NOT_ASKED = re.compile(r"\b(?:don'?t|do\s+not|never|not|no\s+need\s+to|shouldn'?t|why\s+did\s+you)\b", re.I)
# "Are you on local model now?", "Is it on local or Groq?", "Which model are you using?": answered from the record.
STATUS_QUESTION = re.compile(
    r"^(?:(?:so|and|okay|ok|now|advisor|meera|tell\s+me|yeah|yes|again|i\s+asked(?:\s+you)?|i'?m\s+asking(?:\s+you)?|"
    r"i\s+said|my\s+question\s+(?:is|was))[,:\s]+)*(?:are|is|am|which|what(?:'s|\s+is)?)\b[^.!]*?(?:"
    r"\b(?:on|using|running|with)\s+(?:the\s+)?(?:local|cloud|groq|gemini|ollama|qwen|openai)\b|"
    r"\b(?:local|cloud)\s+(?:model|llm|mode|ai)\b|\b(?:which|what)\s+(?:ai\s+|language\s+)?model\b|\bllm\b)",
    re.I,
)
# B1c item 2: "Did you switch?", "Have you changed over to the local model?", "Which model now?"
_STATUS_MORE = re.compile(
    r"^\W*(?:(?:so|and|okay|ok|now|advisor|meera|yeah|i\s+asked(?:\s+you)?|i'?m\s+asking(?:\s+you)?|i\s+said)[,:\s]+)*"
    r"(?:did|have|has)\s+(?:you|we|it)\s+(?:already\s+|actually\s+)?(?:switch|switched|change|changed|move|moved|go|"
    r"gone)\b(?:\s+(?:over|across|back))?(?:\s+(?:to|on\s?to)\s+(?:the\s+)?(?:local|cloud|ollama|qwen|groq|gemini)\b"
    r"[^?.!]*)?\s*[?.!]?\s*$|^\W*(?:so\s+|and\s+)?(?:which|what)\s+(?:ai\s+|language\s+)?model(?:\s+(?:now|then|today|"
    r"is\s+it|are\s+we\s+on|are\s+you\s+on|is\s+this))?\s*\?",
    re.I,
)
# Her own question about the model in use ("Are you asking if we're on the local model?"): a yes to it is answered
# from the record (B1c item 2)
_MODEL_TOPIC = re.compile(r"\b(?:local|cloud)\s+(?:model|llm|mode|ai)\b|\bollama\b|\b(?:which|what)\s+model\b|\bgroq\b|"
                          r"\bgemini\b|\bswitch(?:ed)?\b", re.I)  # fmt: skip
_ANSWER_IT = re.compile(
    r"^\W*(?:yes|yeah|yep|yup|sure|right|correct|exactly|of\s+course|that'?s\s+right|i\s+(?:did|am|was))\b|"
    r"\banswer\s+(?:that|it|me|the\s+question)\b|\btell\s+me\b|\bthat'?s\s+what\s+i\s+(?:asked|meant|said)\b",
    re.I,
)
_STATUS_NOT = re.compile(r"\b(?:business|pricing|revenue|operating|financial|hiring|staffing)\s+model\b", re.I)
# Requests about the app itself (keys, the mic, the voice, settings, its status): never a decision, a team or a topic.
APP_REQUEST = re.compile(
    r"\b(?:api\s+keys?|(?:groq|gemini|openai|cloud)\s+keys?|microphone|mic\b|mute|unmute|volume|settings?\b|the\s+app\b|"
    r"this\s+app\b|(?:turn|switch)\s+(?:the\s+)?voice\s+(?:on|off)|voice\s+(?:settings?|mode)|speak\s+(?:slower|faster|"
    r"louder|softer)|dark\s+mode|theme|speak\s+up|(?:can'?t|cannot)\s+hear\s+you)\b",
    re.I,
)


_SENTENCES = re.compile(r"(?<=[.!?…])\s+")

# B1d item 2 (founder test 11 Dec, local qwen3:8b): complaints, corrections and instructions to an agent are never a
# new decision. "Don't ask me that question again… tell me whether we have money or not." became "That's a new
# question… park it?", Dubai was parked, and "So the question is: Don't ask me that question again…".
_COMPLAINT_CORE = (
    r"\b(?:don'?t|do\s+not|stop|quit|no\s+need\s+to)\s+(?:keep\s+)?(?:ask(?:ing)?|repeat(?:ing)?)\b(?:\s+me)?"
    r"(?:\s+(?:that|this|the\s+same|it))?(?:\s+(?:question|thing))?(?:\s+(?:again|anymore|any\s+more|every\s+time))?"
    r"|\bi(?:'ve|\s+have)?\s+already\s+(?:told|said|answered|asked)\b(?:\s+(?:you|that|this|it))*"
    r"|\bi\s+(?:just\s+)?told\s+you\b(?:\s+(?:that|this|already))*"
    r"|\byou(?:'re|\s+are)\s+not\s+(?:listening|answering(?:\s+(?:me|my\s+question))?)\b"
    r"|\bthat'?s\s+not\s+what\s+i\s+(?:asked|said|meant)\b"
    r"|\bwhy\s+(?:do|did|are)\s+you\s+(?:keep|still)\s+\w+ing\b(?:\s+(?:me|that|this|it))*"
    r"|\bi\s+(?:didn'?t|did\s+not)\s+ask\s+(?:for\s+)?(?:that|this|a\s+new\s+(?:question|decision))\b"
)
_COMPLAINT = re.compile(
    _COMPLAINT_CORE + r"|\b(?:just|simply)\s+(?:tell|answer|give)\s+me\b|\banswer\s+(?:my|the)\s+question\b", re.I
)
_COMPLAINT_SUB = re.compile(_COMPLAINT_CORE, re.I)
_JUST = re.compile(r"\b(?:just|simply)\s+(?=(?:tell|answer|give)\s+me\b)", re.I)
# "Should we stop asking customers for deposits?" is a decision of the owner's business, not a complaint
_BUSINESS_ASK = re.compile(r"^\W*(?:should|shall|can|could|would|do|does|is|are)\s+(?:we|i|you|they)\b.*\?\s*$", re.I)

# B1d item 1: naming an agent gives it the floor AT THE TABLE; a separate one-to-one only when the owner asks for one.
SEPARATE = re.compile(
    r"\b(?:separately|one[\s-]+(?:to|on)[\s-]+one|1[\s:-]*(?:to|on)[\s:-]*1|privately|in\s+private|in\s+(?:another|a\s+"
    r"separate|a\s+different|the\s+other)\s+room|outside\s+(?:the|this)\s+meeting|on\s+the\s+side)\b",
    re.I,
)


def complaint(text: str) -> bool:
    """B1d item 2: "Don't ask me that question again.", "I already told you.", "Just tell me whether we have money.",
    "That's not what I asked." Never a business question that happens to say "stop asking"."""
    said = text.strip().replace("\u2019", "'")
    return any(
        _COMPLAINT.search(x) and not _BUSINESS_ASK.match(x) and not _HAND_TO.search(x)
        for x in _SENTENCES.split(said)
        if x.strip()
    )


# "I want Financial Analyst to answer my question" gives the floor (the respond rule), it is no complaint
_HAND_TO = re.compile(r"\b(?:want|get|have|let|ask|need)\s+(?:the\s+)?[\w&' ]{3,30}?\s+to\s+answer\b", re.I)


# B1d item 7: "I want to talk to you later. Not now.": she says she'll be there, and pauses (no agenda, no prompt).
_LATER = re.compile(
    r"\b(?:talk|speak|chat|continue|carry\s+on|come\s+back\s+to\s+(?:this|it)|pick\s+(?:this|it)\s+up|do\s+this|"
    r"get\s+back\s+to\s+(?:you|this|it))\b[^.?!]{0,25}\blater\b|^\W*(?:let'?s\s+)?pause(?:\s+(?:here|for\s+now|the\s+"
    r"meeting|this|for\s+a\s+(?:bit|moment|minute)))?[\s.!]*$",
    re.I,
)
_LATER_BARE = re.compile(
    r"^\W*(?:(?:okay|ok|sorry|no)[,.\s]+)*(?:not\s+now|later|maybe\s+later|give\s+me\s+(?:a\s+)?(?:minute|moment|second|few"
    r"\s+minutes)|hold\s+on(?:\s+a\s+(?:minute|second|moment))?)[\s.!]*$",
    re.I,
)
# B1d item 8: a correction about how the app behaves ("Next time, make sure I get an answer directly…"): "Understood."
_CORRECTION = re.compile(
    r"^\W*(?:(?:and|also|okay|ok|so|please)[,\s]+)*(?:next\s+time|from\s+now\s+on|in\s+(?:the\s+)?future|going\s+forward|"
    r"(?:please\s+)?always|(?:please\s+)?make\s+sure|never\s+(?:again\s+)?|you\s+(?:should(?:n'?t)?|need\s+to|have\s+to|must)|"
    r"i\s+(?:want|need|expect)\s+you\s+to)\b.*\b(?:answer|answers|reply|respond|ask|asking|say|repeat|confirm|interrupt|"
    r"speak|talk|wait|directly|straight\s+away|quickly|first)\b",
    re.I,
)


# B1d item 5: "Re-run the Financial Analyst.": that agent answers again (its last question, or the owner's pending one)
RERUN = re.compile(
    r"^\W*(?:(?:okay|ok|so|please|can\s+you|could\s+you)[,\s]+)*(?:re-?run|run\s+again|redo|retry|ask\s+again)\s+"
    r"(?:the\s+)?(?P<who>[\w'&\s]+?)(?:\s+(?:again|please|now))*[\s.!?]*$",
    re.I,
)


def later(text: str, asked: Any = None) -> bool:
    said = text.strip().replace("\u2019", "'")
    if _LATER.search(said):
        return True
    sentences = [x for x in _SENTENCES.split(said) if x.strip()]
    return asked is None and bool(sentences) and all(_LATER_BARE.match(x) for x in sentences)


def correction(text: str) -> bool:
    said = text.strip().replace("\u2019", "'")
    return any(_CORRECTION.search(x) for x in _SENTENCES.split(said) if x.strip())


def status_in(text: str, asked: Any = None) -> bool:
    """B1d item 9: a status question in any sentence of the turn ("Yeah. Are we on the local model now?")."""
    said = text.strip().replace("\u2019", "'")
    sentences = [x for x in _SENTENCES.split(said) if x.strip()] or [said]
    return any(status_question(x) for x in [said, *sentences]) or status_follow_up(asked, said)


def complaint_rest(text: str) -> str:
    """What the owner still asks for in a complaint turn ("Don't ask me that question again… tell me whether we have
    money or not." -> "Tell me whether we have money or not."); "" when it is only the complaint."""
    said = text.strip().replace("\u2019", "'")
    kept: list[str] = []
    for sentence in [x for x in _SENTENCES.split(said) if x.strip()]:
        if _CORRECTION.search(sentence):
            continue  # B1d item 8: how the app should behave: acknowledged, not a question
        if not _COMPLAINT.search(sentence) or _BUSINESS_ASK.match(sentence):
            kept.append(sentence.strip())
            continue
        rest = _JUST.sub("", _COMPLAINT_SUB.sub(" ", sentence))
        rest = re.sub(r"^[\s,.;:!?…-]*(?:(?:so|and|but|please|okay|ok|now)\b[\s,]*)*", "", rest).strip()
        if len(plain(rest).split()) > 2:
            kept.append(rest[0].upper() + rest[1:])
    return " ".join(kept).strip()


_QUESTION = re.compile(
    r"\?\s*$|^\W*(?:(?:so|and|but|okay|ok|now)[,\s]+)*(?:what|why|how|who|when|where|which|can|could|should|shall|"
    r"would|will|do|does|did|is|are|tell\s+me)\b",
    re.I,
)


# B1f item 2 (13 Dec): the voice's endpointer cut one long question into utterances ("Financial Analyst, do you think
# we have that kind of money to spend" / "to appoint a remote rep in Dubai?" / "in January, 2027?"). A turn that only
# continues the question before it is that question, completed; never a new question that cancels the answer coming.
_CONTINUES = re.compile(
    r"^(?:\.{2,}|\u2026)?\s*(?:(?:to|in|on|by|for|with|from|at|before|after|within|during|until|about|including|"
    r"especially|than|like|plus|over|under|per)\b|(?:and|or|but)\b(?!\s+(?:what|who|how|why|when|where|which|is|are|"
    r"do|does|did|can|could|should|would|will|shall|let'?s|i|we)\b))",
    re.I,
)


def continuation(text: str) -> bool:
    """A short turn that only continues the owner's question before it ("to appoint a remote rep in Dubai?", "in
    January, 2027?", "…and for two years?"). Never a turn that names an agent or asks its own question."""
    said = text.strip().replace("\u2019", "'")
    words = plain(said).split()
    return bool(_CONTINUES.match(said)) and 1 <= len(words) <= 14 and not named_agents(said)


def joined(earlier: str, more: str) -> str:
    """The owner's question and its continuation as one question."""
    head = earlier.strip().rstrip(" ?.!,\u2026")
    tail = more.strip().lstrip(" .\u2026")
    tail = tail[:1].lower() + tail[1:] if tail[:2] != "I " else tail
    end = "" if tail.endswith(("?", ".", "!")) else "?"
    return f"{head} {tail}{end}"


def owner_question(text: str) -> bool:
    """A question of the owner's for the table ("Who would run the office?", "Do you think we can spend that?"). Not a
    talk-to or respond request alone ("I want Financial Analyst to respond." asks nothing new)."""
    said = text.strip().replace("\u2019", "'")
    words = plain(said).split()
    if _RESPOND_ASK.search(said):
        return False  # "Can I get response from …?", "… respond to my previous question": it refers to an earlier one
    return len(words) >= 3 and bool(_QUESTION.search(said)) and not _BARE_ASK.match(said)


_RESPOND_ASK = re.compile(
    r"\b(?:respon(?:d|se)|comment|reply)\s+(?:from|to|on)\b|\b(?:respond|comment|reply)\s*[.!?]*$", re.I
)


_BARE_ASK = re.compile(
    r"^\W*(?:(?:i\s+want|i'd\s+like|can\s+i\s+(?:have|get)|let)\s+(?:the\s+)?[\w'&\s]{2,30}?\s+to\s+(?:respond|answer|"
    r"comment|reply)|(?:can|could|may)\s+i\s+(?:talk|speak)\s+(?:to|with)\s+[\w'&\s]{2,30}?)[\s.!?]*$",
    re.I,
)


def without_separate(text: str) -> str:
    """ "I want to speak to the Financial Analyst privately." -> "I want to speak to the Financial Analyst." """
    out = re.sub(r"\s*,?\s*" + SEPARATE.pattern, "", text, flags=re.I)
    return re.sub(r"\s+([.!?])", r"\1", out).strip()


def separate(text: str) -> bool:
    return bool(SEPARATE.search(text.strip().replace("\u2019", "'")))


_GET_BARE = re.compile(
    r"^(?:\W*(?:i'?m\s+sorry|sorry|ok(?:ay)?|so|and|right|now)[,.!\s]+)*(?:can|could|may)\s+(?:i|we)\s+(?:please\s+)?"
    r"(?:get|have)\s+(?:the\s+|our\s+)?(?P<who>[^.!?,]+?)(?:\s+please)?[\s.!?]*$",
    re.I,
)


# B1e item 5: back to the cloud model in any words. The recogniser hears "Groq" as Grok, Grokki, growth or draw:
# Grok-like words count anywhere a model is named; "growth" and "draw" only with "model"/"key", or ending the sentence.
_CLOUD_NOUN = r"(?:cloud|groq|grok|grokk?i|grokky|grock|groc)\b(?:\s+(?:model|mode|llm|ai|key|api))?"
CLOUD_REQUEST = re.compile(
    r"\b(?:switch|change|chang|move|go|swap|shift|turn|put|run|use|using|try|back)\w*\b"
    r"(?:\s+\w+){0,4}?\s+(?:to\s+|on\s?to\s+|over\s+to\s+|back\s+to\s+|on\s+|with\s+)?(?:the\s+|a\s+|our\s+|your\s+)?"
    + _CLOUD_NOUN
    + r"|\b(?:switch|change|move|go|swap|shift|use)\w*\s+(?:it\s+)?(?:over\s+|back\s+)?(?:to\s+)?(?:the\s+)?"
    r"(?:growth|draw)(?:\s+(?:model|mode|key)\b|\s*[.!?]*$)",
    re.I,
)
# a business question about the cloud is never a model switch ("Should we move our data to the cloud?")
_CLOUD_BUSINESS = re.compile(
    r"\b(?:should|shall)\s+we\b|\b(?:migrat\w*|host\w*)\b|\bour\s+(?:data|servers?|files|systems?|infrastructure|"
    r"business|company|operations|software|platform|product|app)\b",
    re.I,
)
_TO_MODEL = re.compile(r"\bto\s+(?:the\s+|a\s+|our\s+)?(local|cloud|groq|grok\w*|grock|groc|growth|draw)\b", re.I)


def cloud_request(text: str) -> bool:
    """B1e item 5: "Switch to the cloud model", "Use the Grok key", "Go back to Groq". When local is named too, the
    model after "to" is the one asked for ("switch from local to cloud")."""
    said = text.strip().replace("\u2019", "'")
    if not CLOUD_REQUEST.search(said) or _NOT_ASKED.search(said) or status_question(said):
        return False
    if _CLOUD_BUSINESS.search(said):
        return False
    if LOCAL_REQUEST.search(said):
        wanted = _TO_MODEL.findall(said)
        return bool(wanted) and wanted[-1].lower() != "local"
    return True


def local_request(text: str) -> bool:
    said = text.strip().replace("\u2019", "'")
    return bool(LOCAL_REQUEST.search(said)) and not _NOT_ASKED.search(said) and not status_question(said)


def status_question(text: str) -> bool:
    said = text.strip().replace("\u2019", "'")
    which = re.match(r"^\W*(?:which|what)\s+(?:ai\s+|language\s+)?model\s+(?:are|is|am|do)\b", said, re.I)
    if _STATUS_MORE.search(said) and not _STATUS_NOT.search(said):
        return True
    return (
        (bool(which) or bool(STATUS_QUESTION.search(said)))
        and not _STATUS_NOT.search(said)
        and ("?" in said or bool(re.match(r"^\W*(?:are|is|am|which)\b", said, re.I)))
    )


def status_follow_up(asked: Any, text: str) -> bool:
    """B1c item 2: a yes to her own question about the model in use ("Are you asking if we're on the local model?"
    -> "Yeah, you could answer that."): answered from the record, never with a new question."""
    if asked is None or asked.kind != "open" or not _MODEL_TOPIC.search(asked.text or ""):
        return False
    said = text.strip().replace("\u2019", "'")
    return bool(_ANSWER_IT.search(said)) and not _NOT_ASKED.search(said) and "?" not in said


def app_request(text: str) -> bool:
    said = text.strip().replace("\u2019", "'")
    return bool(APP_REQUEST.search(said)) or local_request(said) or status_question(said)


# The rules, in the order they are checked (design part 2.1). Each name is logged as the record's `last_rule`.
RULES = (
    "music",  # B4-fix1 F16: "No music", "Turn off the music", "Play the music again": remembered
    "stop",
    "close",  # close, memo or keep open
    "boardroom",  # B3 0.2: "Take me to the boardroom." with the team proposed agrees that team
    "thanks",
    "entire_team",  # B4b 6.5: "Bring the entire team": the thread's agreed team is seated, or one is proposed
    "narrow",  # B4b 6.1: her pending question ("Shall we pick it up?") answered: accept, decline, a new subject
    "thread",  # B3 A2: "Continue a discussion" / "Let's continue Dubai" / "Start something new"
    "meet_team",  # "meet the team" / "introduce the rest": the voice introduces them (its presentation)
    "status",  # "are you on the local model?": the record's model status (B1b item 3)
    "cloud",  # B1e item 5: back to the cloud model, in any words ("Groq" heard as Grok, Grokki, growth, draw)
    "local",  # switch to local, in any words, anywhere (B1b item 2)
    "switch_ask",  # B3 0.5: "SHO is the cloud model.": "Switch to the cloud model?"
    "app",  # a request about the app itself: never a decision (B1b item 4)
    "cost",  # the answer to "Shall I continue?" while a cloud call waits at the gate (B1e item 2)
    "cost_wait",  # any other turn while it waits: her question again (B1e item 2)
    "quiet",  # B3 0.8: "Nobody is speaking.": she answers the state, never "That's a new question"
    "complaint",  # a complaint, correction or instruction: never a new decision, never a park (B1d item 2)
    "ack",  # a correction about how the app behaves: "Understood." and carry on (B1d item 8)
    "hand",  # B2 Part B: "Go ahead, Victor.": the raised hand's point, in its own voice
    "last_time",  # B3 Part B: "What did we decide last time about Dubai?": from the thread, with the date
    "still",  # B3 0.3: "Leo, are you still thinking?": the seat status or his answer, never a new question
    "progress",  # B3-fix2: "Meera, how long will the team take?": from the run and the agenda, never a lookup
    "more_people",  # B4-fix1 F4: "Can we get more people in this boardroom": who can come, by name
    "where_is",  # B3-fix2 item 17: "Where is Priya?" for someone seated: "Priya is here; … Go ahead."
    "no_such",  # B3 0.1: "Is there a political analyst …?": no such agent; the closest ones are offered
    "later",  # "talk to you later, not now": "Of course. I'll be here when you're ready." and pause (B1d item 7)
    "add",
    "rerun",  # "Re-run the Financial Analyst.": it answers again (B1d item 5)
    "talk_to",
    "continue",
    "next_steps",
    "repeat",
    "answer",  # a yes or no to her open question
    "not_followed",  # B3-fix5 C1: "Sorry, I didn't follow that.": "No problem. Which part shall I go over again?"
    "unclear",  # B4b 6.3: no answer to "Shall we pick it up?": the two readings offered once, then the harmless one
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
    """ "Thank you.", "Thanks, that's all.", "That's all, thanks.", "Okay, thank you Devil's Advocate.", "That's all for
    now." Not when anything else is asked or said in the same turn (at most a name besides)."""
    said = text.strip().replace("\u2019", "'")
    if not _ENDS.search(said) or "?" in said:
        return False
    rest = _ENDS.sub(" ", said)
    if _MORE_THAN_THANKS.search(rest):
        return False
    words = [w for w in re.findall(r"[\w'&]+", rest.lower()) if w not in _SOFT]
    return len(words) <= 3


def record_repeat(said: str) -> bool:
    """B3-fix2 items 16 and 18: "George, please repeat." / "Priya, do you remember what Victor mentioned?": from the
    record, before the talk-to rule sends it to a model."""
    from app.conversation.record import REPEAT, WHAT_DID

    said = said.replace("\u2019", "'")
    return REPEAT.match(said) is not None or WHAT_DID.match(said) is not None


_ASKED_BY_NAME = re.compile(
    r"^\W*(?:so|okay|ok|and|now)?[,\s]*(?:can|could|would|will)\s+(?:the\s+)?(?:[\w&']+\s+){0,3}?(?P<name>\w+)\s+"
    r"(?:give|tell|walk|explain|update|share|run|take|say|brief|go\s+over|talk)\b",
    re.I,
)  # B3-fix2 item 19: "Can Financial Analyst George give us an update…"
HOLD_LEAST_S = 0.6  # B4-fix5 F45: the model always gets this long before her holding line
HOLD_FOLLOW_S = 7.0  # B3-fix2 item 2: a holding line is followed by a real line within 8 s


@dataclass
class Rule:
    name: str
    agent: str = ""
    then: Rule | None = None  # a presentation rule's fallback: the step's own rule for the turn (B1d item 10)


# B1d item 10: the four presentation rules the voice kept (B1c "still in the voice"), named by the step from the record:
# the voice says their lines; a typed turn never has their state (except the agenda's question, which it answers by
# its own rule).
VOICE_RULES = ("close_choice", "moderation", "agenda", "finish_or_move")
# §11.10: "Shall we come back to <agent> after?"
CARRY_ON = re.compile(
    r"\b(carry on|keep going|go on|continue|let (?:him|her|them|me) (?:go on|continue|finish))\b", re.I
)
COME_BACK = re.compile(r"^(?:yes|yeah|yep|ok(?:ay)?|sure|fine|please|let's|come back|go ahead)\b", re.I)


class TurnStep:
    def __init__(self, manager: ConversationManager) -> None:
        self.manager = manager
        self.log = SituationLog()
        # outside a meeting: who sits at the one-to-one's table (the agent talked to, and members the owner added)
        self.tables: dict[str, list[str]] = {}
        self._decide_before: dict[str, str | None] = {}
        self.joins: dict[str, tuple[str, str]] = {}  # B1f item 2: session -> (the words said, the whole question)
        # "Meet the team" outside a meeting: the team being (or just) introduced, seated until the floor moves
        self.intros: dict[str, list[str]] = {}  # the "decide, ask more, or park it?" open as a turn began
        # B3-fix5 C2: the next turn of a session taken by this rule whatever its words (Home's thread card opens a
        # thread by its id; the card's title never goes through intent routing)
        self.forced: dict[str, Rule] = {}

    # --- the record ------------------------------------------------------------------------------------------------
    def record(self, session: Session) -> Situation:
        return session.situation

    def seats(self, session: Session) -> list[str]:
        """Who sits at the table besides the Advisor: exactly what the screen draws.

        A meeting at the table: its roster (while the memo is written after the close, the agreed team and the Memo
        Writer). A one-to-one outside a meeting (after a close included, part 8 b): its agent and any member the owner
        added; they stay seated when "thank you" hands the floor back to the Advisor, until a new talk-to, a proposal
        or a meeting. A team proposed and waiting for the owner's yes: that team. Otherwise the room at rest: the
        Advisor alone (B3-fix2 item 24, 15 Dec: after a restart #/boardroom showed the whole team seated)."""
        floor = session.floor
        roster = floor.seats()
        if roster is not None:
            self.tables.pop(session.id, None)  # a meeting at the table: a one-to-one's table outside it is over
            self.intros.pop(session.id, None)
            return list(roster)
        proposed = self.manager.proposed_team(session)
        if proposed:
            self.tables.pop(session.id, None)
            self.intros.pop(session.id, None)
            return proposed
        if floor.talking_to is None and session.id in self.intros:
            return list(self.intros[session.id])  # "Meet the team": the team introduced sits at the table
        if floor.talking_to:
            self.intros.pop(session.id, None)
        table = self.tables.get(session.id) or []
        if floor.talking_to and floor.talking_to not in table:
            table = [floor.talking_to]
        if table:
            self.tables[session.id] = table
            return list(table)
        return []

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
        used = cloud if sit.model.mode == "cloud" else router.local
        sit.model.model = str(getattr(used, "label", "") or getattr(used, "model", "") or "")  # B4a: "Qwen4"
        sit.cost_usd = float(getattr(router, "spent_usd", 0.0) or 0.0)
        return sit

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
        music = music_request(said) if m.spec11 else ""
        if music:
            return Rule("music", music)  # B4-fix1 F16: before "stop" ("Stop the music") and every "no"
        if by_rules(said) == "stop" or STOP_WORK.match(words):
            return Rule("stop")
        meant = m.asking(session, said) if m.spec11 else None
        if meant is not None:
            return Rule("asking", meant)  # B4-fix3 F26: "Park it … I'm asking Priya": his question goes to Priya
        if boardroom.meeting_command(said) is not None:
            return Rule("close")
        if m.spec11 and self.to_boardroom(session, said):
            return Rule("boardroom")  # B3 0.2: the team proposed is agreed, never a room with no agreed team
        if m.spec11 and team_voice.entire_team(said):
            return Rule("entire_team")  # B4b (6.5): seats only; work still needs his yes
        if m.spec11 and team_voice.hear_everyone(said):
            return Rule("hear_team")  # B4-fix2 F23: "the people", "the team", "everyone": all of them, in turn
        if m.spec11 and not m.cost_waiting(session):
            member = m.member_question(session, said)
            if member is not None:
                return Rule("member", member)  # B4-fix3 F22: "Is Arjun around?": she knows the whole team
            hers = boardroom.to_advisor(said) if not session.floor.in_meeting else None
            if hers:  # on Home, said to her by name: "Meera, do you have a recruitment manager?"
                member = m.member_question(session, hers)
                role = room.missing_role(hers, m.agent_named)
                if member is not None or role is not None:
                    return Rule("member", member) if member is not None else Rule("no_such", role or "")
                if names.view_asked(hers) and m.her_view(session):
                    return Rule("meera")
            by_name = self.named_question(session, said)
            if by_name is not None:
                return Rule("talk_to", by_name)  # F22: a question put to someone by name is that agent's, before all
            if m.new_topic(session, said):
                return Rule("new_topic")  # F18: "something which came up to my mind now", in a meeting too
        if m.spec11 and m.restart_on(session, said):
            return Rule("restart")  # B4-fix2 F25: "restart the discussion on …" restarts it
        to_george = m.spec11 and session.floor.in_meeting and self.chosen(session) in (None, "financial_analyst")
        if to_george and (m.price_given(session, said) or m.price_asked(session, said)):
            return Rule("price")  # B4-fix5 F41: this meeting's own price, or "not priced yet"; never a model's yes
        seat = self.selected_agent(session)  # (the seat he selected answers his questions, F26)
        hers = seat is None or seat == session.asked_once
        if m.spec11 and session.floor.in_meeting and hers and m.raises_new(session, said):
            return Rule("new_question")  # B4-fix5 F43: another decision inside a meeting: finish this one, or park it?
        narrow = m.narrow_answer(session, said) if m.spec11 else None
        if narrow is not None:
            return narrow  # B4b (6.1): her pending question read against its declared answers, before anything else
        wanted = m.thread_request(session, said) if m.spec11 else None
        if wanted is not None:
            return Rule("thread", f"{wanted[0]}:{wanted[1]}")
        if (sit.place == "one_to_one" or session.floor.talking_to) and thanks_end(said):
            return Rule("thanks", session.floor.talking_to or "")
        if INTRO_REST.match(words):
            return Rule("meet_team", "rest")
        if MEET_TEAM.match(words):
            return Rule("meet_team")
        if m.spec11 and status_in(said, session.asked):
            return Rule("status")
        if m.spec11 and cloud_request(said):
            return Rule("cloud")  # B1e item 5: before local ("switch from local to the cloud model")
        if m.spec11 and local_request(said):
            return Rule("local")
        near = room.near_switch(said) if m.spec11 else None
        if near is not None:
            return Rule("switch_ask", near)  # B3 0.5: a misheard switch is asked about, never echoed
        if m.spec11 and APP_REQUEST.search(said) and m.add_request(said) is None and m.talk_request(said) is None:
            return Rule("app")
        if m.spec11 and m.cost_waiting(session):
            # B1e item 2: a cloud call waits at the gate for "Shall I continue?": its answer comes before any other rule
            # ("Continue, please." to an agent holding the floor is this answer); anything else gets her question again
            if m.cost_answer(said) is not None:
                return Rule("cost")
            added = self._add(
                session, said
            )  # B2b-fix item 5: bringing someone in is answered before the spend check-in
            return Rule("add", added) if added is not None else Rule("cost_wait")
        if m.spec11 and session.floor.in_meeting and boardroom.to_advisor(said) is not None:
            # B3-fix3 item 2 (16 Dec: "Hey Meera, are you there?" was answered by Leo, "Leo, I want Meera to speak to
            # me." got nothing): a line addressed to her is hers, whoever has the floor; before hands and names
            return Rule("meera")
        given = self.go_ahead(session, said) if m.spec11 and session.floor.hands else None
        if given is None and m.spec11:
            given = m.pointed_hand(session, said)  # B2b-fix item 3: "let's continue" / "Victor had a point"
        if given is not None:
            return Rule("hand", given)  # B2 Part B: before talk-to ("Go ahead, Victor" is not a talk request)
        if m.spec11 and room.silence_complaint(said):
            return Rule("quiet")
        back = room.last_time(said) if m.spec11 else None
        if back is not None and m.last_time_ready(session, back[0], back[2], back[1]):
            return Rule("last_time", "|".join(back))
        still = self.still(session, said) if m.spec11 else None
        if still is not None:
            return Rule("still", still)
        asks_one = self.selected_agent(session) or self.named_question(session, said)  # F44: then it is that agent's
        if (
            m.spec11
            and session.floor.in_meeting
            and not asks_one
            and room.options_asked(said)
            and m.options_line(session)
        ):
            return Rule("options")  # B3-fix3 item 3: from the meeting's own options, never a lookup
        if m.spec11 and session.floor.in_meeting and room.summary_asked(said) and m.meeting_summary(session):
            return Rule("summary")  # B3-fix3 item 3: this meeting summed up from its record
        if m.spec11 and room.team_progress(said) and m.progress_line(session, said):
            return Rule("progress")
        where = room.where_is(said) if m.spec11 else None
        seated = m.agent_named(where) if where else None
        if seated and seated != "advisor" and seated in (session.floor.seats() or []):
            return Rule("where_is", seated)
        if m.spec11 and complaint(said):
            return Rule("complaint")
        if m.spec11 and correction(said):
            return Rule("ack")
        if m.spec11 and later(said, session.asked):
            return Rule("later")
        holder, name = session.floor.talking_to, _YOUR_NAME.match(said)
        if m.spec11 and holder in REGISTRY and name and (not name["name"] or m.agent_named(name["name"]) == holder):
            return Rule("who_are_you", holder)  # B4-fix2 F26: an agent knows its own name
        selected = holder or self.chosen(session)
        role = room.missing_role(said, m.agent_named) if m.spec11 else None
        if role is not None and selected and not room.about_the_team(said):
            role = None  # B4-fix3 F26: he is talking to Priya: "Do you have a recruitment manager?" is hers to answer
        if role is not None:
            return Rule("no_such", role)
        # add X / talk to X in any sentence of the turn ("I'm sorry. Can I get Prioritiser? I want to speak to
        # Prioritiser.": B1b item 5)
        sentences = [x for x in _SENTENCES.split(said) if x.strip()] or [said]
        if m.spec11 and m.proposed_team(session) and meet.team_edit(said, m.agent_named) is not None:
            # B3-fix3 item 4a (16 Dec, local: "Add People & Ops and Regulatory & Tax." with a team proposed got "I'm not
            # sure I follow"): a change to the proposed team is the team edit, by rule, never the model's
            return Rule("team_edit")
        which = m.add_which(session, said) if m.spec11 else None
        if which is not None:
            return Rule("add", which)  # B2b-fix item 5: the answer to "People & Ops or Market Scout?"
        added = self._add(session, said)
        if added is not None:
            return Rule("add", added)
        if m.spec11 and (session.floor.in_meeting or session.in_boardroom) and m.asks_for_more(said):
            return Rule("more_people")
        rerun = RERUN.match(said) if m.spec11 else None
        again = m.agent_named(rerun["who"]) if rerun is not None else None
        if again not in (None, "advisor") and again in REGISTRY:
            return Rule("rerun", again)
        if m.spec11 and record_repeat(said) and m.repeat_rule(session, said):
            return Rule("repeat")  # B3-fix2 item 16: "George, please repeat.": from the record, before talk-to
        alone = team_voice.without_others(said)
        if m.spec11 and alone != said and (request := m.talk_request(alone)) is not None:
            return Rule("talk_to", request[0])  # B4b (6.5): "… with others present": the others keep their seats
        named = self.first_name(said) or self.name_alone(said)
        if named is not None:
            return Rule("talk_to", named)
        for sentence in [said, *sentences] if len(sentences) > 1 else [said]:
            request = m.talk_request(without_separate(sentence))
            if request is not None:
                return Rule("talk_to", request[0])
        responded = m.respond_request(said) if m.spec11 else None
        if responded is not None:
            return Rule("talk_to", responded[0])
        if m.continue_meeting_rule(said):
            return Rule("continue", "meeting")
        if m.continue_target(session, said) is not None:
            return Rule("continue")
        if m.next_steps_rule(session, said):
            return Rule("next_steps")
        if m.repeat_rule(session, said):
            return Rule("repeat")
        if session.asked is not None and m.yes_no_rule(session, said):
            return Rule("answer", session.asked.kind)
        if m.start_there_owner(session, said) is not None or m.start_points(session, said):
            # B3-fix item 17 / B3-fix3 item 1: her "Shall we start there?" was lost or replaced by a newer question (on
            # qwen3:8b a model line of hers with a "?", a queued point): the yes still goes to the open item's owner
            return Rule("start_there")
        if m.spec11 and not session.floor.talking_to and meet.apology(said):
            # B3-fix5 C1: "Sorry, I didn't follow that." (his, or her own heard back): never a decision, no model call
            return Rule("not_followed")
        if m.spec11 and m.unclear_answer(session, said):
            return Rule("unclear", session.asked.kind)  # B4b (6.3): never an interview: she offers the two readings
        # B4-fix5 F44: "Hire a part-time CFO" too (1 Jan: with Priya selected it got no answer at all)
        asks = owner_question(said) or is_decision_question(said)
        waits = session.asked is not None and session.asked.kind == "close_next"
        if waits and asks and session.floor.in_meeting and self.selected_agent(session):
            session.asked = None  # he went on with a seat instead of "memo, or keep it open?": the meeting goes on
        held = self.held(session, said)
        if held is not None:
            return Rule("held", held)  # last: the one-to-one's own record rules (repeat, continue) come first
        chosen = self.chosen(session)
        if chosen and holder is None and asks and not m.not_for_the_agent(session, said):
            return Rule("talk_to", chosen)  # B4-fix3 F26: the agenda took the floor back; his question is still hers
        return None

    def chosen(self, session: Session) -> str | None:
        """B4-fix3 F26: the seated agent he chose to talk to (a face tapped, a name said) and has not left."""
        floor = session.floor
        agent = floor.chosen
        return agent if floor.in_meeting and agent in REGISTRY and agent in (floor.seats() or []) else None

    def selected_agent(self, session: Session) -> str | None:
        """The agent he is talking to (never one she only gave a question of his to)."""
        floor = session.floor
        return self.chosen(session) or (floor.talking_to if not floor.handed else None)

    def selected(self, session: Session) -> str:
        """B4-fix4 F36: whom his next words go to, for the bar ("Talking to …"): the agent with the floor, the seat he
        chose, or "advisor" (no seat selected). The screen never keeps one of its own."""
        return session.floor.talking_to or self.chosen(session) or "advisor"

    def named_question(self, session: Session, said: str) -> str | None:
        """B4-fix3 F22 (31 Dec: "Arjun, any tax issue with a part-time CFO?" was answered by Priya): the agent a
        question is put to by name ("Arjun, …?", "…, Arjun?"). None: no name, hers, or a turn with its own rule (a hand,
        "please repeat", "are you still thinking?", "what's your name?")."""
        m = self.manager
        to = addressed(said)
        agent, rest = (m.agent_named(to[0]), to[1]) if to is not None else (None, "")
        if agent is None:
            tail = re.match(r"^(?P<rest>.+?),\s*(?P<who>[A-Za-z][\w&']*(?:\s+[A-Za-z&][\w&']*){0,2})\s*\?+\s*$", said)
            named = m.agent_named(tail["who"]) if tail is not None else None
            agent, rest = (named, tail["rest"]) if tail is not None and named else (None, "")
        if agent in (None, "advisor") or agent not in REGISTRY or not REGISTRY[agent].spawnable:
            return None
        own = (
            GO_AHEAD.search(said)
            or room.still_thinking(said) is not None
            or room.silence_complaint(said)
            or room.last_time(said) is not None  # "George, what did you say last time?": from the thread, with its date
            or _YOUR_NAME.match(said)
            or RERUN.match(rest)
            or m.respond_request(said) is not None
            or record_repeat(said)
            or m.add_request(said) is not None
            or status_question(rest)
        )
        if own or not (said.rstrip().endswith("?") or owner_question(rest)) or len(rest.split()) < 2:
            return None
        return agent

    def to_boardroom(self, session: Session, said: str) -> bool:
        """B3 0.2: "Take me to the boardroom." while the team proposed (or the deeper look offered) waits."""
        from app.conversation.manager import TO_BOARDROOM_ASK

        if not TO_BOARDROOM_ASK.search(said) or session.floor.in_meeting:
            return False
        asked = session.asked
        if asked is not None and asked.kind in ("team", "deeper"):
            return True
        return self.manager.proposed_team(session) != []

    def still(self, session: Session, said: str) -> str | None:
        """B3 0.3: the agent asked "are you still thinking?" (named, else the one holding the floor), or None."""
        who = room.still_thinking(said)
        if who is None:
            return None
        agent = session.floor.talking_to if not who else self.manager.agent_named(who)
        return agent if agent and agent != "advisor" and agent in REGISTRY else None

    def _add(self, session: Session, said: str) -> str | None:
        """An add request in any sentence of the turn: the agent, "a|b" for a name heard as two agents (B2b-fix item 5),
        or None."""
        m = self.manager
        sentences = [x for x in _SENTENCES.split(said) if x.strip()] or [said]
        for sentence in [said, *sentences] if len(sentences) > 1 else [said]:
            added = (
                m.add_request(sentence)
                or self._get_bare(sentence)
                or (m.add_them(session, sentence) if m.spec11 else None)
            )
            if added is not None:
                return added
            pair = m.add_pair(sentence) if m.spec11 else None
            if pair is not None:
                return "|".join(pair)
        return None

    def voice_rule(self, session: Session, text: str, base: Rule | None) -> Rule | None:
        """B1d item 10: the presentation rule this spoken turn answers, from the record's state: her "finish the point,
        or stop now?" (`closing_choice`), "Shall we come back to <agent> after?" (`moderating`), the agenda's waiting
        question (concur / pick it up: `floor.waiting`), "Shall I finish the summary, or move on?" (`finish_or_move`).
        `then`: the step's own rule, taken when the voice has nothing of the presentation to say."""
        from app.conversation.floor import finish_answer

        thread = session.situation.thread
        said = text.strip().replace("\u2019", "'")
        words = plain(said)
        name = base.name if base is not None else ""
        if name == "music":
            return None  # B4-fix1 F16: never the "no" to what she had asked
        if thread.closing_choice is not None:
            again = boardroom.meeting_command(said) == "close"
            return Rule("close_choice", "again" if again else (finish_answer(words) or ""), then=base)
        if name in ("stop", "close", "cost", "cost_wait"):
            return None  # her commands go to their rules (B1d item 6); so does the spend check-in's answer (B1e)
        if thread.moderating is not None:
            kind = "carry_on" if CARRY_ON.search(words) else "come_back" if COME_BACK.match(words) else ""
            if kind:
                return Rule("moderation", kind, then=base)
        if session.voiced and session.floor.waiting is not None and name != "next_steps":
            return Rule("agenda", session.floor.waiting[1], then=base)
        if thread.finish_or_move is not None:
            return Rule("finish_or_move", "finish" if FINISH.match(words) else "move", then=base)
        return None

    def _get_bare(self, text: str) -> str | None:
        """ "Can I get Prioritiser?": a member asked for by name alone is an add (it sits down and has the floor)."""
        found = _GET_BARE.match(text.strip())
        if found is None:
            return None
        agent = self.manager.agent_named(found["who"].strip(" ,"))
        return agent if agent not in (None, "advisor") and agent in REGISTRY and REGISTRY[agent].spawnable else None

    def go_ahead(self, session: Session, text: str) -> str | None:
        """B2 Part B: "Go ahead, Victor." / "Devil's Advocate, go ahead." / "Go ahead." with one hand up: the agent
        whose raised hand the owner gives the floor. None: not this, or that agent has no hand up."""
        if GO_AHEAD.search(text) is None:
            return None
        hands = session.floor.hands
        rest = _GO_FILLER.sub(" ", GO_AHEAD.sub(" ", text)).strip(" ,.!?")
        if not rest:
            return hands[0] if len(hands) == 1 else None
        firsts = {n.lower(): a for a, n in first_names().items()}
        named = firsts.get(rest.lower()) or self.manager.agent_named(rest)
        return named if named in hands else None

    def first_name(self, text: str) -> str | None:
        """B2 hook (design part 6): "George, …" or "talk to George" by an agent's first name."""
        asked = _ASKED_BY_NAME.match(text)
        if asked is not None:
            # B3-fix2 item 19 (15 Dec: "Can Financial Analyst George give us an update…" was answered by Emma): a
            # request put to an agent by name, with or without the role in front, goes to that agent
            from app.conversation.manager import first_named

            named = first_named(asked["name"])
            if named and named != "advisor":
                return named
        if not FIRST_NAMES:
            return None
        lead = re.match(r"^\W*(?:(?:i want to|can i|let me)\s+(?:talk|speak)\s+(?:to|with)\s+)?(\w+)\b", text, re.I)
        if lead is None:
            return None
        return next((a for a, n in FIRST_NAMES.items() if n.lower() == lead[1].lower()), None)

    def name_alone(self, text: str) -> str | None:
        """B3-fix item 3: "Victor.", "George?", "Okay, Leo." (an agent's first name, or its role, said alone) gives that
        agent the floor: a line naming an agent always reaches it (never an answer to an offer of hers)."""
        from app.conversation.manager import _PLAIN_WORDS, first_named

        bare = _NAME_ALONE.fullmatch(text.strip())
        if bare is None or bare["who"].lower() in _PLAIN_WORDS:
            return None  # "Tax." or "People." alone is a word, not a name
        who = bare["who"]
        agent = first_named(who) if " " not in who else None
        if agent is None:
            agent = self.manager.agent_named(who)
        return agent if agent and agent != "advisor" and agent in REGISTRY and REGISTRY[agent].spawnable else None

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
        forced = self.forced.pop(session.id, None)
        session.turn_source = "button" if forced is not None else ""  # B3-fix5 C5: for the turn's log line
        session.understood_as = ""
        text = names.mend_names(text)  # B4-fix3 F33 (the voice and `turn` mend it too: the same words)
        rule = forced or self.rule(session, text)
        rule = rule if forced is not None else self.voice_rule(session, text, rule) or rule
        sit = session.situation
        prior = str(session.owner_question or "") if sit.turn - session.owner_question_turn <= 0 else ""
        sit.turn += 1
        sit.last_rule = rule.name if rule is not None else ""
        sit.advisor_calls = 0
        session.paused = False  # B1d item 7: any owner turn ends a pause ("later" sets it again)
        CURRENT.set(sit)
        session.begun = (text, rule, session.asked)
        self._decide_before[session.id] = session.decide_ask
        base = rule.then if rule is not None and rule.name in VOICE_RULES else rule
        asked = complaint_rest(text) if base is not None and base.name == "complaint" else text
        # a question put to the table (a meeting, a one-to-one, or an agent named): never one she took as a decision
        table = sit.place in ("meeting", "one_to_one") or (base is not None and base.name in ("held", "talk_to"))
        self.joins.pop(session.id, None)
        if table and prior and base is not None and base.name == "held" and continuation(text):
            # B1f item 2: the rest of the question before: the agent is asked the whole question, once
            whole = joined(prior, text)
            session.owner_question, session.owner_question_turn = whole, sit.turn
            self.joins[session.id] = (text, whole)
            return rule
        to = addressed(asked)  # "Financial Analyst, do you think …?": the question as the agent is asked it
        question = to[1] if to is not None and to[1].strip() else asked
        # B1f item 2: "Financial Analyst, do you think we have that kind of money to spend" (cut before its "?")
        if (
            table
            and (base is None or base.name in ("held", "talk_to", "complaint"))
            and (owner_question(asked) or (question != asked and owner_question(question)))
        ):
            session.owner_question, session.owner_question_turn = question.strip(), sit.turn
        return rule

    def joined_question(self, session: Session, text: str) -> str:
        """B1f item 2: this turn's words, or the whole question when they only continue the one before."""
        join = self.joins.get(session.id)
        return join[1] if join is not None and join[0] == text else text

    def pending_question(self, session: Session) -> str:
        """B1d item 3: the owner's question still waiting for an agent (asked this turn or the one before): an agent
        given the floor answers it, never "<Agent> here. Which … shall we look at?"."""
        sit = session.situation
        if session.owner_question and sit.turn - session.owner_question_turn <= 1:
            return str(session.owner_question)
        return ""

    def end(self, session: Session, why: str = "") -> Situation:
        """The owner turn is taken: her open question or offer lapses after one turn, and the record is written."""
        begun, session.begun = session.begun, None
        prior = begun[2] if begun is not None else None
        if prior is not None and prior.kind in ("open", "offer") and session.asked is prior:
            session.asked = None  # never left open to swallow a later "I agree" meant for the agenda (F150)
        decide = self._decide_before.pop(session.id, None)
        if decide is not None and session.decide_ask == decide:
            session.decide_ask = None  # "decide, ask more, or park it?" is answered by the next turn, or lapses
        sit = session.situation
        return self.write(session, why or f"owner:{sit.last_rule or 'model'}")

    async def turn(self, session: Session, text: str, spoken: bool) -> TurnOutcome:
        """Every owner turn. Rules first (no model); otherwise the manager's one model call. The record is written
        once the turn is taken, and the outcome carries the record's seats and a brief of it."""
        text = names.mend_names(text)  # B4-fix3 F33: "Mira" is Meera, "Pria" is Priya
        begun = session.begun
        rule = begun[1] if begun is not None and begun[0] == text else self.begin(session, text)
        if begun is not None and begun[0] != text:
            session.begun = (text, rule, begun[2])
        if rule is not None and rule.name in VOICE_RULES:
            rule = rule.then  # the voice had nothing of the presentation to say: the step's own rule takes the turn
        holder = session.floor.talking_to
        if rule is not None and rule.name == "talk_to":
            if self.named_question(session, text) != rule.agent:
                session.asked_once = None  # "I want to talk to George": now he is selected
            elif self.selected_agent(session) != rule.agent:
                session.asked_once = rule.agent
        outcome = await self._watched(session, rule, text, spoken)
        if session.floor.talking_to != holder:
            # B1f item 1: the owner's turn moved the floor (thanks, back to the team, a command): an owner's move
            session.floor.owner_moved(session.floor.talking_to)
        if rule is None and self.silent(session, text, outcome):
            # B1c item 1: every owner turn gets an answer ("Yes." after the switch line got nothing on --local)
            logger.info("Owner turn {!r} was taken with nothing to say: she keeps the thread", text)
            outcome = self.manager.kept_thread(session, text, outcome)
        sit = self.end(session)
        if outcome.reply:
            sit.say(outcome.talking_to if outcome.talking_to not in (None, "advisor") else "advisor", outcome.reply)
        turn_log(session.turn_source or ("voice" if spoken else "typed"), text, False, route(rule, session),
                 session.thread_id)  # fmt: skip
        if outcome.reply:  # B4-fix3 F22, F24, F26: a typed turn's reply gets the same last check as a spoken line
            said = self.manager.right_names(session.id, "advisor", outcome.reply)
            outcome = outcome.model_copy(update={"reply": said or outcome.reply})
        opening = outcome.run_id if outcome.go_to == "boardroom" else None  # B4b hardening: his yes to a new team
        table = self.manager.open_meeting(session, opening)  # B4-fix3 F32
        return outcome.model_copy(
            update={
                "seats": list(sit.seats),
                "situation": self.brief(sit),
                "open_meeting": table,
                "selected": self.selected(session),
            }
        )

    async def _watched(self, session: Session, rule: Rule | None, text: str, spoken: bool) -> TurnOutcome:
        """B1c item 1 (design part 7): the turn's watchdog. No answer after `hold_s` (3 s): one short holding line
        ("One moment."), sent as a lane event the voice says at once. No answer within the hard limit (25 s on the
        local model, 10 s on a cloud one; read again as the turn goes, a turn that falls back to local gets local's):
        the turn is given up and she says a short plain line that keeps the thread. Never silence.

        The turn itself runs at once in the caller's task (turns keep their order: a second turn never begins before
        the first has started); the watchdog runs beside it and cancels it at the hard limit."""
        me = asyncio.current_task()
        fired: list[bool] = []
        watch = asyncio.ensure_future(self._watch(session, text, me, fired))
        try:
            return await self._take(session, rule, text, spoken)
        except asyncio.CancelledError:
            if not fired or me is None:
                raise  # cancelled from outside (the session closing): not the watchdog's
            me.uncancel()
            session.situation.last_rule = "timeout"
            return self.manager.lost_turn(session)
        finally:
            watch.cancel()

    async def _watch(self, session: Session, text: str, turn: asyncio.Task[Any] | None, fired: list[bool]) -> None:
        m = self.manager
        loop = asyncio.get_running_loop()
        start, held = loop.time(), False
        # B4-fix5 F45: counted from the end of his sentence (the voice tells how long that was ago), not from here
        hold_s = max(min(HOLD_LEAST_S, m.hold_s), m.hold_s - session.waited_s)
        said_at: float | None = None  # B3-fix2 item 2: when her holding line went out (it is followed within 8 s)
        while True:
            limit = self.limit(session)
            until = start + (limit if held or hold_s >= limit else hold_s)
            if said_at is not None:
                until = min(until, said_at + HOLD_FOLLOW_S)
            await asyncio.sleep(max(0.0, min(until - loop.time(), 0.5)))
            now = loop.time()
            if not held and now - start >= hold_s:
                held = True
                if m.hold_line(session):
                    said_at = now
            if said_at is not None and now - said_at >= HOLD_FOLLOW_S:
                said_at = None
                m.hold_follow(session)
            if now - start >= self.limit(session) and turn is not None:
                logger.warning("Owner turn {!r} gave no answer in {:.0f} s: the fallback line", text, now - start)
                fired.append(True)
                turn.cancel()
                return

    def limit(self, session: Session) -> float:
        """The hard limit for an owner turn: the local model's when the record (or her understanding call) is on
        local, else the cloud's."""
        m = self.manager
        local = session.situation.model.mode == "local" or not m._cloud_for_understanding()
        return m.turn_limit_local_s if local else m.turn_limit_cloud_s

    def silent(self, session: Session, text: str, outcome: TurnOutcome) -> bool:
        """B1c item 1: a model turn was taken but nothing will be said for it: no reply, no run, no agent given the
        floor, no meeting whose agenda speaks next. (A listening noise, "mm", is not a turn to answer; a rule's own
        silence, such as Close pressed again while she waits, is the rule's.)"""
        if outcome.reply.strip() or outcome.started_run or outcome.opening or outcome.go_to or outcome.meeting:
            return False
        if outcome.amendment_id or outcome.answered or outcome.kind == "stop" or outcome.spoken:
            return False
        if is_noise(text) or not plain(text):
            return False
        if self.selected_agent(session) and session.floor.state.value != "closing":
            return True  # B4-fix5 F44: a seat is selected, so no agenda speaks next: if that agent does not, she does
        if outcome.talking_to not in (None, "advisor"):
            return False
        floor = session.floor
        # the agenda or the team speaks next
        return not (floor.in_meeting or floor.state.value == "closing" or self.manager._running(session) is not None)

    async def _take(self, session: Session, rule: Rule | None, text: str, spoken: bool) -> TurnOutcome:
        """B1b: the step dispatches every rule itself (`ConversationManager.rule_turn`, no model); a rule that does not
        fit the record after all (an add while a team proposal waits is a team edit) leaves the turn to the one model
        call."""
        m = self.manager
        name, agent = (rule.name, rule.agent) if rule is not None else ("", "")
        before = list(self.tables.get(session.id) or ([session.floor.agent] if session.floor.talking_to else []))
        outcome = await m.owner_turn(session, text, spoken, rule=rule)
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

    def introducing(self, session: Session, team: list[str]) -> list[str]:
        """The voice introduces `team` ("Meet the team", or the agreed team joining): the record's table while it does
        (in a meeting, its roster; outside one, the team introduced). Returns the record's seats."""
        if session.floor.seats() is None and self.manager.proposed_team(session) == []:
            self.tables.pop(session.id, None)
            self.intros[session.id] = list(team)
        return list(self.write(session, "event:intro").seats)

    def waiting(self, session: Session) -> Waiting | None:
        return session.situation.waiting


def route(rule: Rule | None, session: Any) -> str:
    """B3-fix5 C5: where an owner turn went: the rule that took it ("rule thread (continue:thr_…)"), else the model's
    action."""
    if rule is not None:
        return f"rule {rule.name}" + (f" ({rule.agent})" if rule.agent else "")
    return f"model {getattr(session, 'understood_as', '') or '(no action)'}"


def turn_log(source: str, text: str, echo: bool, routed: str, thread_id: str | None) -> None:
    """B3-fix5 C5: one INFO line per owner turn in the local log (run.bat's window and logs/): how it came (voice,
    typed, button), the words heard, whether it was dropped as an echo of our own line, where it went, its thread."""
    logger.info("Owner turn | source={} | heard={!r} | echo dropped={} | routed={} | thread={}", source, text,
                "yes" if echo else "no", routed, thread_id or "-")  # fmt: skip
