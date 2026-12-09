"""Fix round 8 (founder test 9 Dec, meeting run_7e3e58c2b3): one output gate.

Every spoken line (her replies, generated speech, the agenda's and the agents' lines, typed or voice) and every card or
findings text passes through here, whichever path or model produced it. What the gate guarantees:

- F120: the "no new revenue" caveat is the app's (`COSTS_ONLY`, from the decision frame) and appears once. A model
  sentence that restates it ("Costs only; no new revenue is assumed.", "…, and no new revenue is assumed from this
  decision.") is dropped; a clause that restates it is cut from an otherwise useful sentence.
- F146: switch lines come only from app code (registered with `app_line`). A model sentence about switching, local
  mode, providers, keys or limits is dropped, and a line that holds one is never handed to a model to reword.
- F155: no acknowledgement ("Got it", "Sure", …) opens a line when the owner has not spoken (`replying=False`).
- F158: a card point is a whole sentence: one cut short ("…", "...") is never shown.
- F159: citation marks ("【decisions/x.md】", "[decisions/x.md]") never reach speech or card text; the sources stay in
  the card's source chips.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from app.agents.decision_frame import COSTS_ONLY

# --- F159 citation marks ----------------------------------------------------------------------------------------------
_EXT = r"(?:md|markdown|csv|json|txt|pdf|xlsx?|docx?)"
CITATION = re.compile(
    r"\s*【[^】]*】"  # the full-width brackets some models cite with
    rf"|\s*\[(?:[^\[\]\n]*?/)?[^\[\]\s/]+\.{_EXT}(?:[#:][^\[\]\n]*)?\]"  # [decisions/x.md], [ledger.csv#3]
    r"|\s*\[(?:decisions|vault|agents|notes|docs|data|memos?|sources?)/[^\[\]\n]*\]"  # [decisions/….md] elided
    rf"|\s*\((?:source|sources|from|see|cf\.?)\s*:?\s*[^()\n]*?\.{_EXT}[^()\n]*\)",  # (source: decisions/x.md)
    re.I,
)

# --- F120 the "no new revenue" caveat ---------------------------------------------------------------------------------
CAVEAT = re.compile(
    r"\bno\s+(?:new|additional|extra|incremental)\s+revenues?\b"
    r"|\b(?:without|excludes?|excluding|ignor\w+)\s+(?:any\s+)?(?:new\s+|additional\s+)?revenues?\b"
    r"|\bcosts?[\s-]+only\b"
    r"|\b(?:new\s+)?revenues?\s+(?:is|are)\s+not\s+(?:assumed|modell?ed|included|counted)\b",
    re.I,
)
# Where a clause that restates the caveat starts inside a longer sentence ("…, and no new revenue is assumed").
_CLAUSE_START = re.compile(r"(?:[,;:\u2013\u2014]\s*|\s+)(?:and|but|so|while|with|though)?\s*$", re.I)

# --- F146 model talk about switching, local mode, providers, keys or limits -------------------------------------------
_PROVIDERS = r"groq|gemini|openai|open\s?router|anthropic|ollama|qwen|llama|mistral|deepseek|claude"
MODEL_TALK = re.compile(
    r"\b(?:switch|shift|mov|chang|fall|go|going|went|drop|hand)\w*\b[^.!?]{0,40}?"
    r"\b(?:local|cloud|offline|online)\s+(?:mode|model|ai|version|server)s?\b"
    r"|\b(?:local|cloud|offline)\s+mode\b"
    r"|\b(?:switch|shift)\w*\s+(?:over\s+)?(?:to|into|back\s+to)\s+(?:the\s+)?(?:local|cloud|offline|online)\b"
    r"|\b(?:switch|shift)\w*\s+(?:the\s+)?(?:models?|providers?)\b"
    rf"|\b(?:{_PROVIDERS})\b"
    r"|\b(?:the|a|another|cloud|model|ai|llm)\s+providers?\b"
    r"|\b(?:api|access|cloud|provider|secret)[\s-]+keys?\b|\bkeys?\s+(?:failed|expired|was\s+refused|is\s+invalid)\b"
    r"|\b(?:rate|usage|per[\s-]minute|token|request|daily|free[\s-]tier)[\s-]+limits?\b"
    r"|\brate[\s-]limited\b|\bhit\s+(?:its|the|a|my|our|their)\s+(?:\w+\s+)?limit\b|\bquotas?\b",
    re.I,
)

# --- F155 acknowledgements --------------------------------------------------------------------------------------------
ACK_LEAD = re.compile(
    r"^\W*(?:(?:got\s+it|okay|ok|sure|right|alright|all\s+right|fair\s+enough|understood|i\s+see|makes\s+sense|"
    r"noted|great|good|perfect|mm,?\s*good|ah,?\s*okay|absolutely|of\s+course|certainly|thanks|thank\s+you)"
    r"(?:\s+then)?\s*[,.!\u2014\u2013-]+\s*)+",
    re.I,
)

# Lines app code says only when the owner has acted without words (a tapped face, a button): they keep their "Sure,".
_ANSWERS_AN_ACT = re.compile(r"^Sure, I'll hand over to\b")

_SENTENCE_END = re.compile(r"(?<=[.!?])(\s+)")
_CUT = re.compile(r"(?:…|\.\.\.)\s*$")


def _key(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


_APP_CAVEAT = _key(COSTS_ONLY)
_APP: set[str] = set()  # F146: the switch, model and key lines app code says (each sentence, normalised)


def app_line(text: str) -> str:
    """Registers a line app code wrote about the model in use, a switch, a key or a limit (the greeting's model notice,
    "I'm switching to local mode for now."): the gate lets these through. Returns `text`."""
    for sentence in _split(text):
        if sentence.strip():
            _APP.add(_key(sentence))
    return text


def _split(text: str) -> list[str]:
    """Sentences and the whitespace between them, alternating (so the text can be put back together as it was)."""
    return _SENTENCE_END.split(text)


def is_app_line(sentence: str) -> bool:
    return _key(sentence) in _APP


def model_talk(text: str) -> bool:
    """Does `text` hold a sentence about switching, local mode, providers, keys or limits that app code did not
    write?"""
    return any(MODEL_TALK.search(s) and not is_app_line(s) for s in _split(text)[::2])


def caveat(text: str) -> bool:
    return bool(CAVEAT.search(text))


def _without_caveat(sentence: str) -> str:
    """The sentence without its caveat clause, or "" when nothing worth saying is left ("Costs only; no new revenue
    is assumed." → "")."""
    match = CAVEAT.search(sentence)
    if match is None:
        return sentence
    head = sentence[: match.start()]
    lead = _CLAUSE_START.search(head)
    head = head[: lead.start()] if lead is not None else head
    head = head.strip(" ,;:\u2013\u2014-")
    if len(head.split()) < 3 or CAVEAT.search(head):
        return ""
    return head + "."


def clean(text: str, *, replying: bool = True, caveat_said: bool = False) -> str:
    """The text as the owner may hear or see it: no citation marks (F159), no model sentence about switching, local
    mode, providers, keys or limits (F146), the app's caveat at most once and no restatement of it (F120), and no
    acknowledgement in front when the owner has not spoken (`replying=False`, F155)."""
    if not text:
        return text
    out = CITATION.sub("", text)
    parts = _split(out)
    kept: list[str] = []
    said = caveat_said
    for i in range(0, len(parts), 2):
        sentence = parts[i]
        gap = parts[i + 1] if i + 1 < len(parts) else ""
        if not sentence.strip():
            continue
        if MODEL_TALK.search(sentence) and not is_app_line(sentence):
            continue
        if CAVEAT.search(sentence):
            if _key(sentence) == _APP_CAVEAT:
                if said:
                    continue
                said = True
            else:
                sentence = _without_caveat(sentence)
                if not sentence:
                    continue
        kept.append(sentence + gap)
    out = "".join(kept).strip()
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r"\s+([.,!?;:])", r"\1", out)
    if not replying and not _ANSWERS_AN_ACT.match(out):
        out = ACK_LEAD.sub("", out, count=1).strip()
        out = out[:1].upper() + out[1:] if out else out
    return out


def line(text: str, *, replying: bool = True) -> str:
    """A spoken line, or a line in the conversation: `clean`."""
    return clean(text, replying=replying)


def findings(text: str) -> str:
    """An agent's findings text (the meeting record, the findings card): `clean`."""
    return clean(text)


def statements(sentences: Iterable[str]) -> list[str]:
    """Sentences to say or show one by one (an agent's checked statements): each through the gate, the app's caveat
    once over all of them."""
    out: list[str] = []
    said = False
    for sentence in sentences:
        kept = clean(sentence, caveat_said=said)
        if not kept:
            continue
        said = said or _key(kept) == _APP_CAVEAT
        out.append(kept)
    return out


def point(text: str) -> str:
    """F158: a card point is a whole sentence: "" for one that was cut ("…"), else its clean text."""
    text = clean(str(text or ""))
    if not text or _CUT.search(text):
        return ""
    return text


def card(shown: dict[str, Any] | None) -> dict[str, Any] | None:
    """A presenter or findings card: its headline and points through the gate (whole sentences, no citation marks, no
    model talk, the app's caveat once). Its figures and its source chips are the app's and stay as they are."""
    if not shown:
        return shown
    out = dict(shown)
    headline = point(str(out.get("headline") or ""))
    points: list[str] = []
    said = headline != "" and _key(headline) == _APP_CAVEAT
    for raw in out.get("points") or []:
        kept = point(clean(str(raw), caveat_said=said))
        if not kept or kept in points or kept == headline:
            continue
        said = said or _key(kept) == _APP_CAVEAT
        points.append(kept)
    out["headline"] = headline or str(out.get("title") or "")
    out["points"] = points
    return out


def generation_ok(gist: str) -> bool:
    """F146, F120: may this line be handed to a model to say in its own words? Never a line about the model, a switch,
    a key or a limit (those are the app's, said as written, so no model prompt ever mentions a switch), and never the
    app's caveat."""
    return not MODEL_TALK.search(gist) and not CAVEAT.search(gist)
