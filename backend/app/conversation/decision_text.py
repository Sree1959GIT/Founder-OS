"""One door for decision text (B4b, design section 6.4).

Everything that is shown, said or stored as "the decision" (her sum-up, the charter, a thread's title, the team's run,
the agents' memory) comes through `clean()`: it returns a clean decision ("Should we open an office in Dubai?") or
nothing. Clean means "Should we" + a plain verb + an object. It never starts from a reference ("it's …", "that"), an
apology or a sentence with its own subject ("customers are asking for …").

Nothing means that she asks: `PUT_AS_CHOICE`, or "Which office?" when only the thing was named. The owner's words are
then kept as context, in their own words, and never pasted into a decision.
"""

from __future__ import annotations

import re

from app.conversation.agree import (
    _NOT_DECIDING,
    _REFERS_BACK,
    _VERBS,
    _as_action,
    _place_fixed,
    about_the_meeting,
    apology,
    decision_in,
    place_in,
)
from app.conversation.classifier import thinking_of

PUT_AS_CHOICE = "Put it as a choice for me: should we do what?"

_LEAD = re.compile(
    r"^(?:(?:so|ok|okay|and|now|then|well|yes|yeah|right|maybe|perhaps|actually|i think(?: that)?|i guess|"
    r"(?:the\s+)?(?:real\s+)?question\s+is)[,:\s]+)+",
    re.I,
)
_WHETHER = re.compile(r"^(?:whether|if)\s+(?:or\s+not\s+)?(?:to|we\s+should|i\s+should|we\s+could)\s+", re.I)
_SHOULD = re.compile(
    r"^(?:should|shall|can|could|do|must)\s+(?:we|i|the\s+company|our\s+company)\s+(?P<what>.+)$", re.I
)
_WORTH = re.compile(
    r"^(?:is|would)\s+(?:it|now)\s+(?:be\s+)?(?:worth(?:\s+it\s+to)?|(?:the\s+)?(?:right\s+)?time\s+to|wise\s+to|"
    r"smart\s+to|better\s+to|a\s+good\s+idea\s+to)\s+(?P<what>.+)$",
    re.I,
)
# B4-fix2 F18: "What about a pop-up store at a trade fair in Dubai?", "Should we have a pop-up store …?": a thing he
# proposes, said as a thing. Its plain verb is added (or "have" stands), never his raw words after "Should we".
_WHAT_ABOUT = re.compile(r"^(?:what|how)\s+about\s+(?P<what>(?:a|an|another|some|\w+ing)\s+.+)$", re.I)
_HAVE_A = re.compile(r"^have\s+(?:a|an|another|our\s+own|some)\s+[a-z]", re.I)
# A question of the owner's own that is no yes/no choice but is about what to do: it stands as asked.
_OPEN_QUESTION = re.compile(
    r"^(?:what|which|how|where|when|who)\b.*\b(?:should|shall|can|could|would|do)\s+(?:we|i|it|the\s+company)\b|"
    r"^(?:what|which|where|when|how)\s+(?:[\w'-]+\s+){0,4}should\b|^what\s+if\s+we\b|^(?:are|am)\s+(?:we|i)\s+(?:ready|"
    r"able)\s+to\b",
    re.I,
)
# B4-fix1 F9 (27 Dec): "What do we decide last week?" (as heard) and "How much cash do we have?" ask for a fact or a
# past decision: never a decision of their own.
_ASKS_A_FACT = re.compile(
    r"^how\s+(?:much|many|long)\b.*\b(?:do|does|did|have|has|is|are|was|were)\b(?!.*\b(?:should|could|can|would)\b)|"
    r"^(?:what|which|when|how|who|where)\b.*\b(?:do|does|did|have|has)\s+(?:we|i|you)\s+(?:\w+\s+)?(?:decided?|agreed?|have|"
    r"know|earn|make|owe|say|said|spend|spent|choose|chose|chosen|discuss|discussed)\b",
    re.I,
)
_VERBS_TOO = _VERBS | {
    "accept", "adopt", "appoint", "approve", "automate", "borrow", "bring", "cancel", "charge", "create",
    "delay", "develop", "double", "employ", "end", "extend", "fire", "form", "freeze", "fund", "give", "grow",
    "halve", "hold", "introduce", "join", "keep", "lease", "let", "license", "list", "merge", "offer",
    "partner", "pause", "pilot", "plan", "pivot", "postpone", "promote", "put", "rebrand", "recruit",
    "reduce", "refuse", "renegotiate", "renew", "replace", "restructure", "sack", "scale", "sell", "set",
    "shift", "shut", "spend", "split", "sponsor", "target", "test", "turn", "upgrade", "use", "wait", "work",
    "write",
}  # fmt: skip
_ALONE = {"expand", "relocate", "fundraise", "rebrand", "pivot", "restructure", "downsize", "diversify"}
# Words that can never be the plain verb after "Should we".
_NO_VERB = _REFERS_BACK | {
    "a", "an", "the", "our", "my", "your", "their", "his", "i", "we", "you", "i'm", "we're", "sorry", "local",
    "new", "some", "many", "more", "customers", "clients", "people", "because", "since", "maybe", "not",
    "also", "about", "there's", "that's", "they're", "he's", "she's", "you're", "yes", "no", "ok", "okay",
    "well", "really", "just", "be",
}  # fmt: skip
_POINTS = {"it", "it's", "its", "that", "this", "these", "those", "them", "him", "her", "one", "so", "there", "here"}
# "go ahead with let's go …", "go ahead with can we …": the start of a sentence, not a thing (B4-fix1 F7)
_SENTENCE_START = _POINTS | {"let's", "lets", "let", "can", "could", "should", "shall", "would", "will", "may"}
_EMPTY = _POINTS | {
    "the", "a", "an", "our", "my", "to", "now", "then", "first", "next", "today", "soon", "with", "about", "up", "on",
    "off", "out", "in", "at", "for", "again", "ahead", "something", "anything", "what", "or", "and", "not",
}  # fmt: skip
# "customers are asking", "our clients want": a sentence with its own subject and a finite verb
_FINITE = re.compile(
    r"\b(?:is|are|was|were|am|has|have|had|keep|keeps|kept|want|wants|wanted|need|needs|say|says|said|ask|asks|asked|"
    r"asking|would|will|didn't|don't|doesn't|isn't|aren't|can't|think|thinks|love|loves|like|likes)\b",
    re.I,
)
_AHEAD = re.compile(r"^go(?:ing)?\s+(?:ahead\s+)?with\s+", re.I)
_THING = re.compile(
    r"^(?:(?:a|an|the|our|my|some)\s+)?(?:(?:new|small|big|bigger|another|local|second|first|own)\s+)*(?P<thing>office|"
    r"branch|store|shop|showroom|warehouse|factory|outlet|site|studio|hub|product|market|hire|contract|partnership|"
    r"loan|supplier|tool)$",
    re.I,
)


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9][a-z0-9'-]*", text.lower())


def _sound(action: str, *, stated: bool) -> bool:
    """Is this a plain verb and an object? `stated`: the owner (or the model) put it after "should we", so a verb this
    file does not know is taken too, unless the rest reads as a sentence of its own."""
    words = _words(action)
    if not words:
        return False
    rest = _AHEAD.sub("", action).strip()
    if rest != action:  # "go ahead with X": X must be a thing, never a sentence or a reference
        named = _words(rest)
        return bool(named) and named[0] not in _SENTENCE_START and not apology(rest) and not _FINITE.search(rest) and (
            bool(set(named) - _EMPTY)
        )  # fmt: skip
    verb, after = words[0], words[1:]
    if verb in _NO_VERB or verb in _SENTENCE_START - {"let"} or apology(action) or about_the_meeting(action):
        return False
    known = verb in _VERBS_TOO or verb in _ALONE
    if not known and (not stated or _FINITE.search(action) or verb in _NOT_DECIDING):
        return False
    if not after:
        return verb in _ALONE
    if after[0] in _POINTS and (len(after) == 1 or after[0] not in ("this", "that", "these", "those", "one")
                                or after[1] in _REFERS_BACK or after[1].endswith("ing")):  # fmt: skip
        return False  # "do that", "have it running before March": the object is somewhere else
    return bool(set(after) - _EMPTY)


_THERE = re.compile(r"\s+(?:over\s+|out\s+)?there(?=[\s.,!?]*$)", re.I)


def _one(sentence: str, place: str) -> str:
    s = _LEAD.sub("", " ".join(sentence.replace("\u2019", "'").split())).strip().strip("\"'").rstrip(".!?;:, ")
    if not s or apology(s):
        return ""
    if _ASKS_A_FACT.match(s):
        return ""
    if _OPEN_QUESTION.match(s) and sentence.rstrip().endswith("?"):
        return f"{s[:1].upper()}{s[1:]}?"
    what, stated = "", True
    whether = _WHETHER.sub("", s, count=1)
    found = _SHOULD.match(s) or _WORTH.match(s)
    about = _WHAT_ABOUT.match(s)
    noun = thinking_of(s) or (about["what"] if about is not None and not _FINITE.search(about["what"]) else None)
    if whether != s:
        what = whether
    elif found is not None:
        what = re.sub(r"^afford\s+(?:to\s+)?", "", found["what"], flags=re.I)
    elif noun is not None:
        what, stated = re.sub(r"^whether\s+to\s+", "", noun, flags=re.I), False
    else:
        what, stated = s, False
    first = (_words(what) or [""])[0]
    if found is not None and _HAVE_A.match(what) and not _FINITE.search(what[5:]):
        action = what
        return f"Should we {_place_fixed(action, sentence, place)}?"
    if first in _VERBS_TOO or (stated and first not in _NO_VERB and not first.endswith("ing")):
        action = what
    elif _FINITE.search(what) or apology(what) or first in _POINTS or (_THING.match(what) and not (stated or noun)):
        action = ""
    else:
        action = _as_action(what) if (stated or noun is not None or first.endswith("ing")) else ""
    if not action or not _sound(action, stated=stated):
        return ""
    return f"Should we {_place_fixed(action, sentence, place)}?"


def clean(text: str, place: str = "") -> str:
    """The clean decision a line states ("Should we open an office in Dubai?"), or "" when it states none. `place`:
    where the talk was about just before, for "a small office" with no place of its own."""
    said = " ".join((text or "").split())
    if not said:
        return ""
    for sentence in reversed([s for s in re.split(r"(?<=[.!?])\s+", said) if s.strip()]):
        there = _THERE.search(sentence)
        if there is not None and not place_in(sentence):
            where = place_in(said) or place
            if not where:
                continue  # "start an office over there": where?
            sentence = _THERE.sub(f" in {where}", sentence)  # the place he named a sentence earlier
        question = _one(sentence, place)
        if question:
            return question
    stated = decision_in(said)  # "We want to …", "It's time to …", with a place named a sentence earlier
    if stated and _sound(stated, stated=False):
        return f"Should we {_place_fixed(stated, said, place)}?"
    return ""


def thing_only(text: str) -> str:
    """ "New office" -> "office": a thing with nothing that tells it apart, so she asks "Which office?"."""
    found = _THING.match((text or "").strip().rstrip(".!?"))
    return found["thing"].lower() if found is not None else ""


def which(thing: str, answer: str) -> str:
    """The answer to "Which office?" as a decision ("The one in Dubai" -> "Should we open an office in Dubai?")."""
    from app.conversation.threads import known_place

    whole = clean(answer)
    if whole:
        return whole
    place = place_in(answer) or known_place(answer)
    said = _words(answer)
    if place:
        return clean(f"Should we {_as_action(_with_article(thing))} in {place}?")
    if thing in said and len(said) <= 6 and not _FINITE.search(answer) and not thing_only(answer):
        return clean(f"Should we {_as_action(_with_article(answer.strip().rstrip('.!?')))}?")
    return ""


def _with_article(noun: str) -> str:
    if re.match(r"(?:a|an|the|our|my|another)\s", noun, re.I):
        return noun
    return f"{'an' if noun[:1].lower() in 'aeiou' else 'a'} {noun}"
