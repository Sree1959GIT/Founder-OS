"""M7g-2a, "the conversation" (founder brief `docs/design/M7G2_BRIEF.md` items 2 and 3).

Explore, then intent, then agree the team. These are plain functions over words; the conversation lane uses them.

- An exploring question gets a short answer and ONE question back, and no team.
- A decision is restated in one line, the team is proposed with a few words each, and the founder adds or removes
  people ("Anyone else, or fewer?"). The founder's choice wins. Only then does the team start.
- "I just want to speak to the Financial Analyst" brings only that agent, which opens in its own role.

No figure is ever made here: every line is a template over the founder's own words and the agents' names.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from app.conversation.classifier import plain, thinking_of
from app.voice.cast import HOST, Cast, load_cast, name_of

# F157 (fix round 8, 9 Dec 07:14:54): "I'm okay with that." after "Do you agree with the findings…?" got "Sorry, I
# think I missed that". An agreement phrase answers her latest question as yes, whatever the question.
AGREEMENT = re.compile(
    r"^(?:(?:yes|yeah|yep|ok(?:ay)?|sure|right|fine|good|great|well|alright)\s+)*"
    r"(?:(?:i'?m|i am|we'?re|we are|that'?s|that is|it'?s|it is|all)\s+)?"
    r"(?:(?:(?:perfectly|totally|completely|quite|absolutely)\s+)?(?:ok(?:ay)?|fine|happy|good|comfortable)"
    r"(?:\s+with\s+(?:that|this|it|those|them|the findings|the options))?"
    r"|sounds\s+(?:good|fine|right|great)|that\s+works(?:\s+for\s+(?:me|us))?|works\s+for\s+(?:me|us)|agreed"
    r"|i\s+agree(?:\s+with\s+(?:that|it|you|this|the findings))?|go\s+ahead|fair\s+enough|yes|yeah|yep)"
    r"(?:\s+(?:(?:yes|so\s+)?(?:go\s+ahead|sounds\s+good|that\s+works|agreed|let'?s\s+go|carry\s+on|go\s+on)))*"
    r"(?:\s+(?:then|please|thanks|thank you))?$",
    re.I,
)


def agrees(text: str) -> bool:
    """F157: is the owner's turn an agreement phrase ("I'm okay with that.", "Fine.", "Sounds good.", "That works.",
    "Agreed.", "Go ahead.")? Marks and case do not matter."""
    return bool(AGREEMENT.match(plain(text.replace("\u2019", "'"))))


ANYONE_ELSE = "Anyone else, or fewer?"
TO_BOARDROOM = "Let's go to the boardroom."  # §11.25 (F98)
WORTH_IT = "That's worth a proper discussion."
BACK_TO_ADVISOR = "Sure, I'm back. What shall we look at?"
HELD = "Okay, I'll hold the team back. Tell me when you'd like to look at it."

_GERUNDS = {
    "opening": "open",
    "hiring": "hire",
    "raising": "raise",
    "launching": "launch",
    "cutting": "cut",
    "expanding": "expand",
    "entering": "enter",
    "buying": "buy",
    "building": "build",
    "starting": "start",
    "closing": "close",
    "moving": "move",
    "increasing": "increase",
    "lowering": "lower",
    "investing": "invest",
    "signing": "sign",
    "acquiring": "acquire",
    "outsourcing": "outsource",
    "relocating": "relocate",
    "adding": "add",
    "getting": "get",
    "renting": "rent",
    "taking": "take",
    "setting up": "set up",
    "dropping": "drop",
    "changing": "change",
    "selling": "sell",
}
_VERBS = set(_GERUNDS.values()) | {"go", "make", "do", "try", "run", "pay", "leave", "stop", "switch"}
_OPENS = re.compile(r"\b(office|branch|store|shop|showroom|warehouse|factory|outlet|location|site|studio|cafe|hub)s?\b")
_HIRES = re.compile(
    r"\b(engineers?|developers?|people|persons?|salespeople|salesperson|staff|employees?|hires?|team)\b"
)
# A place the founder explored: the capitalised words after "in", "about", "on" ("What's the situation in Dubai?").
_PLACE = re.compile(r"\b(?:in|about|on|for|around|with)\s+(?:the\s+)?(?P<place>[A-Z][\w'-]*(?:\s+[A-Z][\w'-]*){0,2})")
_SHOULD = re.compile(
    r"^(?:(?:so|ok|okay|and|now|then)[,\s]+)*(?:should|shall|can|could)\s+(?:we|i)\s+(?P<what>.+?)\s*\??$", re.I
)
# F55: typed in lower case, "Can we open dubai office?" still names a place: the word before "office".
_OFFICE_WORD = re.compile(
    r"\bopen(?:ing)?\s+(?:an?\s+|the\s+|our\s+)?(?:(?:small|new|big|first|second)\s+)?(?P<place>[a-z][\w'-]+)\s+office\b",
    re.I,
)
_NOT_PLACES = {"an", "a", "the", "our", "small", "new", "big", "local", "sales", "regional", "satellite", "branch"}


def place_in(text: str) -> str:
    """The place or subject an exploring question is about: "What's the situation in Dubai?" -> "Dubai"."""
    found = [m["place"] for m in _PLACE.finditer(text.strip())]
    if found:
        return found[-1].strip()
    office = _OFFICE_WORD.search(text)
    if office is not None and office["place"].lower() not in _NOT_PLACES:
        return office["place"][:1].upper() + office["place"][1:]
    return ""


def _as_action(what: str) -> str:
    """ "a small office" -> "open a small office"; "hiring two engineers" -> "hire two engineers"."""
    what = re.sub(r"^to\s+", "", what.strip().rstrip(".!?"), flags=re.I)  # "not sure whether to open …"
    low = what.lower()
    for gerund, verb in _GERUNDS.items():
        if low.startswith(gerund + " "):
            return verb + what[len(gerund) :]
    first = low.split()[0] if low.split() else ""
    if first in _VERBS:
        return what
    if _OPENS.search(low):
        return f"open {what}"
    if _HIRES.search(low):
        return f"hire {what}"
    # B4b (6.4): the thing's own plain verb, or nothing. The old fallback, "go ahead with {the words}", pasted any words
    # into a decision ("Go ahead with it's a local office …") and hid them from every check.
    verb = next((v for v, thing in _THINGS if thing.search(low)), "")
    return f"{verb} {what}" if verb else ""


# What one does with a thing named on its own ("I'm thinking of a loan" -> "take a loan").
_THINGS = [
    (verb, re.compile(rf"\b(?:{things})\b"))
    for verb, things in (
        ("form", "partnerships?|joint venture"),
        ("take", "loans?|mortgage"),
        ("raise", "(?:funding |seed |series \\w )?rounds?"),
        ("launch", "products?|subscriptions?|tiers?|plans?|apps?|campaigns?|pilots?|service"),
        ("offer", "discounts?|trials?"),
        ("sign", "contracts?|deals?|leases?"),
        ("buy", "vehicles?|equipment|software|tools?|vans?|cars?"),
        ("change", "prices?|pricing"),
        ("enter", "markets?"),
        ("make", "investments?|acquisitions?"),
    )
]


def _place_fixed(action: str, text: str, place: str = "") -> str:
    """The place in an action, written as a name and never missing: "dubai" -> "Dubai", "a small office" + Dubai."""
    place = place or place_in(text)
    if place and place.lower() in action.lower() and place not in action:
        action = re.sub(rf"\b{re.escape(place.lower())}\b", place, action, flags=re.I)  # "dubai" -> "Dubai"
    # B2b-fix item 2: "starting Dubai office" -> "open an office in Dubai" (a place's name, capitalised)
    action = re.sub(r"^(?:open|start) ([A-Z][a-z]+(?: [A-Z][a-z]+)?) office$", r"open an office in \1", action)
    if place and place.lower() not in action.lower():
        action = f"{action} in {place}"
    return action


# F141 (8 Dec): a decision stated in the owner's own words, found sentence by sentence (the last one wins).
_LEAD = re.compile(
    r"^(?:(?:so|ok|okay|and|now|then|well|yes|yeah|right|maybe|perhaps|i think(?: that)?|i guess|i feel like)[,\s]+)+",
    re.I,
)
_WANT = re.compile(
    r"^(?:i|we)(?:'d|'m|'re| would| am| are)?\s+(?:really\s+|also\s+|just\s+)?"
    r"(?:want|wanna|would like|like|planning|plan|intending|intend|hoping|hope|need|going|looking|considering|"
    r"thinking about|might|may|could|should|must|ought to|have to)\s+(?:to\s+)?(?P<what>.+)$",
    re.I,
)
_TIME_TO = re.compile(r"^(?:is it|is now)\s+(?:the\s+)?(?:right\s+)?time\s+to\s+(?P<what>.+?)\??$", re.I)
_LETS = re.compile(r"^let'?s\s+(?P<what>.+)$", re.I)
_DECIDE_WHETHER = re.compile(
    r"^(?:to\s+)?(?:decide|choose|work out|figure out)\s+(?:on\s+)?(?:whether|if)\s+(?:or not\s+)?"
    r"(?:to\s+|we should\s+|i should\s+)?",
    re.I,
)
_THERE = re.compile(r"\s+(?:over\s+)?(?:there|here)$", re.I)
# Verbs that ask for something rather than state a decision ("I want to know more", "Can I ask the team?").
_NOT_DECIDING = {
    "know", "see", "ask", "talk", "speak", "hear", "understand", "learn", "check", "say", "discuss", "chat", "look",
    "think", "tell", "find", "get", "go", "continue", "carry", "have", "be", "do", "start", "make",
}  # fmt: skip
_DECIDING_OBJECT = re.compile(r"\b(?:an?|the|our|my|some|\w+ing|two|three|four|five|\d+)\b", re.I)


# B3-fix4 A1 (17 Dec, qwen3:8b): "it running before March" was taken as the decision and pasted into her sum-up
# ("whether to it running before March") and the thread title ("Go ahead with it running before"). A decision starts
# with what to do; one that starts with a pronoun or a time word refers to the decision already on the table.
_REFERS_BACK = frozenset(
    ["it", "its", "it's", "this", "that", "these", "those", "them", "they", "he", "she", "him", "her", "there", "here",
     "one", "which", "what", "when", "before", "after", "by", "until", "till", "soon", "later", "now", "then", "next"]
)  # fmt: skip


# B4-fix1 F7 (founder, 25 Dec): "Let's go to the boardroom" became the decision "Should we go ahead with let's go to the
# boardroom?" and stayed one. Going to the room, or who sits in it, is a request about this meeting, never a decision.
_ABOUT_THE_MEETING = re.compile(
    r"^(?:go|move|get|come|bring|take|join|enter|open|return|call|invite|add|have|be|head|switch|meet)\b.*"
    r"\b(?:board\s?room|meeting\s+room|(?:this|the|our)\s+(?:meeting|room|table))\b"
    r"|^(?:get|bring|call|invite|have)\s+(?:me\s+)?(?:him|her|them)\b",
    re.I,
)


def about_the_meeting(action: str) -> bool:
    """ "go to the boardroom", "let's go to the boardroom", "get more people in this meeting"."""
    said = re.sub(r"^\W*(?:let'?s|let\s+us)\s+", "", (action or "").replace("\u2019", "'").strip(), flags=re.I)
    return bool(_ABOUT_THE_MEETING.match(said))


def broken_decision(decision: str) -> bool:
    """Is this no decision in clean words ("it running before March", "before March", "that")?"""
    words = re.findall(r"[a-z']+", (decision or "").lower().replace("\u2019", "'"))
    words = words[2:] if words[:2] in (["whether", "to"], ["should", "we"]) else words
    wrapped = words[:3] == ["go", "ahead", "with"]  # B4b: the old wrapper hid what follows it
    words = words[3:] if wrapped else words
    if wrapped and words[:1] in (["let's"], ["lets"], ["let"]):
        return True
    return not words or words[0] in _REFERS_BACK or about_the_meeting(" ".join(words))


# B3-fix5 C1 (17 Dec): her own "Sorry, I didn't follow that.", heard back through the mic as his line, became the
# decision "sorry I didn't follow that" and the thread "Go ahead with sorry I didn't". An apology, a "didn't follow" or
# a line of two words or fewer never starts a decision; "Sorry, should we hire a CFO?" still does (what follows it).
_APOLOGY = re.compile(
    r"^(?:(?:oh|ah|um+|uh+|er+|hm+|well|so|no|ok(?:ay)?)[,\s]+)*(?:i'?m\s+)?(?:sorry|pardon(?:\s+me)?|excuse\s+me|"
    r"my\s+apologies|apologies|come\s+again|what)\b[\s,.!?-]*",
    re.I,
)
_NOT_FOLLOWED = re.compile(
    r"\b(?:i\s+)?(?:didn'?t|did\s+not|don'?t|do\s+not|couldn'?t|could\s+not)\s+(?:quite\s+)?(?:follow|catch|get|"
    r"understand|hear)\b|\bnot\s+(?:quite\s+)?(?:sure\s+i\s+)?(?:follow|with\s+you)\b|\blost\s+(?:you|me)\b|"
    r"\b(?:say|put)\s+(?:it|that)\s+(?:again|another\s+way|differently)\b",
    re.I,
)
# what may follow the apology word and keep it one: "sorry I didn't" (cut off), "sorry, I missed that"; anything else
# ("Sorry, where were we?", "What about two people?") is a line of its own
_APOLOGY_TAIL = re.compile(
    r"^(?:i\s+)?(?:didn'?t|did\s+not|don'?t|do\s+not|couldn'?t|could\s+not|missed\s+(?:that|it|you))\b", re.I
)


def starts_no_decision(text: str) -> bool:
    """Can this line never start a new decision ("Sorry, I didn't follow that.", "sorry I didn't follow that",
    "Sorry?", "Okay then")? An apology or a "didn't follow" with no decision question after it, or two words or
    fewer."""
    words = re.findall(r"[a-z']+", (text or "").lower())
    return len(words) <= 2 or apology(text)


def apology(text: str) -> bool:
    """An apology or a "didn't follow" and nothing else ("Sorry, I didn't follow that.", "Sorry?", "What?", "sorry I
    didn't"). "Sorry, where were we?" or "What about two people?" is not one: what follows is a line of its own."""
    said = " ".join((text or "").replace("\u2019", "'").split())
    if _NOT_FOLLOWED.search(said):
        return True
    rest = _APOLOGY.sub("", said, count=1).strip()
    if rest == said.strip():
        return False
    return not rest.strip(" .,!?-") or bool(_APOLOGY_TAIL.match(rest))


def decision_in(text: str, earlier: str = "") -> str:
    """F141: the decision a turn states, as a clean action ("start an office in Dubai"), or "" when it states none.
    "I have a few customers in Dubai who require support. So I want to start an office over there." -> "start an
    office in Dubai". `earlier`: what was said before, for "over there" when the place was named in an earlier turn."""
    if starts_no_decision(text):
        return ""  # B3-fix5 C1: "Sorry, I didn't follow that." is never a decision
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s.strip()]
    for sentence in reversed(sentences):
        s = _LEAD.sub("", sentence).strip().rstrip(".!")
        noun = thinking_of(s)
        what = ""
        if noun is None:
            for pattern in (_SHOULD, _TIME_TO, _WANT, _LETS):
                found = pattern.match(s)
                if found is not None:
                    what = found["what"]
                    break
        what = _DECIDE_WHETHER.sub("", (what or noun or "").strip().rstrip(".!?"))
        what = re.sub(r"^to\s+", "", what, flags=re.I)
        there = bool(_THERE.search(what))
        what = _THERE.sub("", what).strip()
        words = what.split()
        if not words:
            continue
        if noun is not None:
            action = _as_action(what)
        else:
            action = _as_action(what) if words[0].lower().endswith("ing") else what
            if not action:
                continue
            low = action.split()[0].lower()
            if low in {"a", "an", "the", "some", "more", "your", "my", "our", "to"}:
                continue  # "I'd like a discussion with the team": a request, not a decision
            if broken_decision(action):
                continue  # B3-fix4 A1: "We'd want it running before March" is timing, never "it running before March"
            # "start/get/make X" decides only with an object ("start an office"); "know more" never does
            with_object = len(words) > 1 and _DECIDING_OBJECT.match(words[1]) is not None
            if low in _NOT_DECIDING and not (low in {"start", "get", "make"} and with_object):
                continue
        if not action:
            continue  # B4b: a thing with no plain verb of its own is no decision yet
        place = place_in(text) or place_in(earlier)
        if place and place.lower() in action.lower() and place not in action:
            action = re.sub(rf"\b{re.escape(place.lower())}\b", place, action, flags=re.I)
        if place and place.lower() not in action.lower() and (there or _OPENS.search(action) or _HIRES.search(action)):
            action = f"{action} in {place}"
        return action
    return ""


@dataclass(frozen=True)
class Restated:
    question: str  # what the team works on ("Should we open a small office in Dubai?")
    line: str  # what the Advisor says ("So the question is whether to open a small office in Dubai. …")


def restate(text: str, place: str = "") -> Restated:
    """The decision in one line (brief item 2), through the one door (B4b): both parts are "" when the words state no
    clean decision, never the words themselves. `place`: what the founder explored just before ("Dubai"), so "I'm
    thinking of a small office" after "What's the situation in Dubai?" is about a small office in Dubai."""
    from app.conversation.decision_text import clean

    question = clean(text, place)
    if not question:
        return Restated("", "")
    asked = question.rstrip("?")
    if question.startswith("Should we "):
        return Restated(question, f"So the question is whether to {asked.removeprefix('Should we ')}. {WORTH_IT}")
    return Restated(question, f"So the question is: {asked}. {WORTH_IT}")


CHECKING = "Let me check the numbers."  # F52: the only line while an exploring lookup runs (no team is announced)


def explore_question(place: str) -> str:
    """The ONE question back after an exploring answer (brief item 2): something only the founder can answer."""
    if place:
        return f"Is there something you're weighing up in {place}, or are you keeping an eye on it for now?"
    return "Is there a decision behind this, or are you keeping an eye on it for now?"


def _joined(parts: list[str]) -> str:
    if len(parts) <= 1:
        return "".join(parts)
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def the(name: str) -> str:
    """ "the Financial Analyst", but "Devil's Advocate" and "People & Ops" stand on their own, as the brief says."""
    return (
        name if name.lower().startswith(("devil", "people", "revenue", "regulatory", "market scout")) else f"the {name}"
    )


def proposal(team: list[str], cast: Cast | None = None) -> str:
    """ "I'd bring in the Financial Analyst for the numbers and the Librarian for what you decided before." """
    cast = cast or load_cast()
    parts = []
    for agent in dict.fromkeys(team):
        role = cast.get(agent).role
        parts.append(f"{the(name_of(agent))} {role}".strip())
    if not parts:
        return ""
    return f"I'd bring in {_joined(parts)}. {ANYONE_ELSE}"


PROPER = "Let's make this a proper discussion."


def staying_proposal(staying: str, team: list[str]) -> str:
    """Founder answer (3 Dec): a decision asked while talking to one agent. "Let's make this a proper discussion.
    The Financial Analyst stays; shall I add Market Scout?" """
    others = [a for a in dict.fromkeys(team) if a != staying]
    stays = the(name_of(staying))
    stays = stays[0].upper() + stays[1:]
    if not others:
        return f"{PROPER} {stays} stays. {ANYONE_ELSE}"
    return f"{PROPER} {stays} stays; shall I add {team_names(others)}?"


_PLAIN_NO = re.compile(r"^(?:no|nope|nah|no thanks|no thank you|not needed|no need)[\s.!,]*$", re.I)


def is_plain_no(text: str) -> bool:
    """A bare "no" to "shall I add …?": nobody is added."""
    return bool(_PLAIN_NO.match(plain(text)))


def team_names(team: list[str]) -> str:
    return _joined([the(name_of(a)) for a in dict.fromkeys(team)])


def names_proposal(team: list[str]) -> str:
    """§11.2: "I'd bring in the Financial Analyst, Market Scout and Devil's Advocate. Anyone else, or fewer?" """
    members = [a for a in dict.fromkeys(team) if a]
    return f"I'd bring in {team_names(members)}. {ANYONE_ELSE}" if members else ""


def to_boardroom(agent: str) -> str:
    """§11.3: talking to an agent from Home: "Let's go to the boardroom; Market Scout is there." """
    return f"Let's go to the boardroom; {the(name_of(agent))} is there."


def talk_opening(agent: str, cast: Cast | None = None) -> str:
    """What an agent says when the founder asks for it alone (brief item 3), in its own role."""
    return (cast or load_cast()).get(agent).open


def talk_reply(agent: str) -> str:
    """ "Sure, here's the Financial Analyst." (the brief's test sentence)."""
    return f"Sure, here's {the(name_of(agent))}."


# --- the founder's answer to "Anyone else, or fewer?" ------------------------------------------------------------
_HOLD = re.compile(
    r"^(?:(?:no|ok|okay|actually)[,\s]+)*(?:hold(?: it| on| off| the team(?: back)?)?|not now|never ?mind|forget it|"
    r"cancel(?: it| that)?|don't run it|leave it for now|stop|wait)\b",
    re.I,
)
_GO = re.compile(
    # §11.22 (F88): "Good to go", "I'm good to go" agree the team as well
    r"^(?:(?:(?:i'm |i am |we're |we are |all )?good to go|all set|"
    r"yes|yeah|yep|yup|sure|ok|okay|fine|good|great|perfect|right|no|nope|nah|all good|looks good|sounds good|"
    r"that's fine|that is fine|that's good|that works|that's perfect|that's everyone|that's all|that's it|"
    # B2b item 3 (14 Dec): "That's okay" waited on the understanding call before the team could start
    r"that's (?:ok|okay|alright|all right|great)|that is (?:ok|okay|alright)|it's (?:ok|okay|fine)|alright|all right|"
    r"sounds (?:ok|okay|fine|great)|works for me|fine by me|"
    r"no one else|nobody else|no,? that's fine|go|go ahead|let's go|let's do it|let's start|start|start it|"
    r"please do|do it|carry on|go on|thanks|thank you|bring them in|that's the team|approve|approved|run it|"
    # B4-fix7 F51: "… or is that enough?" is how his model asks it
    r"(?:that's |that is |it's )?(?:enough|plenty)|absolutely|definitely|of course|certainly|let's do (?:that|this)|"
    r"please)\b"
    r"[\s.!,]*)+$",
    re.I,
)
_JUST = re.compile(r"^(?:(?:no|ok|okay|actually|then)[,\s]+)*(?:just|only)\s+(?P<who>.+?)[\s.!?]*$", re.I)
_ADD = re.compile(
    r"(?:\b(?:add|bring in|also|plus|include|get)\s+(?P<who>[^,.!?]+?)(?:\s+(?:too|as well))?(?=$|[,.!?]|\s+"
    r"(?:but|and drop|and remove|without)\b))|(?:(?P<who2>[^,.!?]+?)\s+(?:too|as well))",
    re.I,
)
_DROP = re.compile(
    r"\b(?:without|drop|remove|leave out|skip|minus|not|no|no need for)\s+(?:the\s+)?(?P<who>[^,.!?]+?)(?=$|[,.!?]|"
    r"\s+(?:but|and add|and bring|please)\b)",
    re.I,
)
_SPLIT = re.compile(r"\s*(?:,|\band\b|&|\bplus\b)\s*", re.I)


@dataclass
class TeamAnswer:
    action: Literal["go", "hold", "edit"]
    keep: list[str] | None = None  # "just the Financial Analyst": exactly these
    add: list[str] = field(default_factory=list)
    drop: list[str] = field(default_factory=list)


def _agents(words: str, resolve: Callable[[str], str | None]) -> list[str]:
    found = []
    for chunk in _SPLIT.split(words):
        agent = resolve(chunk.strip())
        if agent and agent != HOST and agent not in found:
            found.append(agent)
    return found


def team_answer(text: str, resolve: Callable[[str], str | None]) -> TeamAnswer | None:
    """What the founder said back to the proposed team. None: not about the team (an ordinary turn)."""
    from app.conversation.classifier import talk_target
    from app.conversation.team_voice import without_others

    words = plain(text)
    if not words:
        return None
    alone = without_others(text)
    if alone != text and (asked := resolve(talk_target(alone) or "")) not in (None, HOST):
        return TeamAnswer("edit", add=[str(asked)])  # B4-fix7 F53: "… Market Scout with others present": in the team
    if _HOLD.match(words):
        return TeamAnswer("hold")
    just = _JUST.match(words)
    if just is not None:
        keep = _agents(just["who"], resolve)
        if keep:
            return TeamAnswer("edit", keep=keep)
    drop = [a for m in _DROP.finditer(words) for a in _agents(m["who"], resolve)]
    add = [a for m in _ADD.finditer(words) for a in _agents(m["who"] or m["who2"] or "", resolve) if a not in drop]
    if add or drop:
        return TeamAnswer("edit", add=add, drop=drop)
    if _GO.match(words):
        return TeamAnswer("go")
    named = _agents(words, resolve)
    if named and len(words.split()) <= 6:
        return TeamAnswer("edit", add=named)  # "Devil's Advocate." on its own: add them
    return None


def consents(text: str, resolve: Callable[[str], str | None]) -> bool:
    """B4-fix7 F51: a plain yes to the team, in any of his words ("That's fine.", "Okay, go.", "That's enough."); "No"
    to "Anyone else, or fewer?" is read by `team_answer` alone."""
    answer = team_answer(text, resolve)
    return answer is not None and answer.action == "go" and not is_plain_no(text)


def team_edit(text: str, resolve: Callable[[str], str | None]) -> TeamAnswer | None:
    """B3-fix3 item 4a: an explicit change to the proposed team ("Add People & Ops and Regulatory & Tax.", "Without
    Market Scout", "Just the Financial Analyst"), read by rule; a name said on its own is not one here."""
    from app.conversation.team_voice import without_others

    words = plain(text)
    if not (_ADD.search(words) or _DROP.search(words) or _JUST.match(words) or without_others(text) != text):
        return None
    answer = team_answer(text, resolve)
    return answer if answer is not None and answer.action == "edit" else None


def edited_team(team: list[str], answer: TeamAnswer) -> list[str]:
    """The team after the founder's answer. The founder's choice wins, even a team of one."""
    if answer.keep is not None:
        return list(answer.keep)
    kept = [a for a in team if a not in answer.drop]
    return [*kept, *(a for a in answer.add if a not in kept)]


def agreed_line(before: list[str], after: list[str]) -> str:
    """What the Advisor says once the team is agreed, before the meeting moves to the boardroom."""
    if after == before:
        return TO_BOARDROOM
    if len(after) == 1:
        return f"Just {the(name_of(after[0]))}, then. {TO_BOARDROOM}"
    return f"Okay: {team_names(after)}. {TO_BOARDROOM}"
