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
- F47: no internal score, confidence or id ("0.65", "confidence: 0.8", "run_7e3e58c2b3") is said or shown (`no_scores`).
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
_PROVIDERS = (  # B1e item 6: "Groq" as the recogniser hears it too (Grok, Grokki)
    r"groq|grok|grokk?i|gemini|openai|open\s?router|anthropic|ollama|strata|qwen|llama|mistral|deepseek|claude"
)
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

# --- B1e item 6: claims of an action the app did not do --------------------------------------------------------------
# 12 Dec: asked to use the Groq key, she said "I'll use the Grok key… Let me do that right away." Nothing was done. A
# model never says it has done, or will do, what only the owner can do in Settings (keys, models, the mic, the voice)
# or what the app cannot do at all (send, email, book, pay …). The sentence goes; one line says what she can't do and
# where it is done. App code's own lines (registered with `app_line`, and saying what the app really did) pass.
_SETUP_VERB = (
    r"use|using|switch|chang|updat|add|sav|set(?:\s+up)?|enabl|disabl|turn\w*\s+(?:on|off)|install|configur|connect|"
    r"enter|past|appl|activat|restart|reset|plug\w*\s+in|link|swap|replac|remov|delet|rotat"
)
_APP_OBJECT = (
    r"(?:api\s+|access\s+|secret\s+)?keys?|tokens?|settings?|(?:cloud|local|ai|language|groq|grok\w*|gemini)\s+models?|"
    r"providers?|groq|grok\w*|gemini|openai|passwords?|mic(?:rophone)?|volume|the\s+app|notifications?|integrations?"
)
_EXTERNAL_VERB = r"send|email|e-mail|book|pay|transfer|publish|submit|upload|download|forward|invite"
_I_ACT = (
    r"\b(?:i(?:'ll|\s+will|'m\s+going\s+to|\s+am\s+going\s+to|'ve|\s+have|'m|\s+am|\s+just|\s+can\s+go\s+ahead\s+and)"
    r"|let\s+me)\s+(?:go\s+ahead\s+and\s+|now\s+|quickly\s+|just\s+|also\s+)?"
)
SETUP_CLAIM = re.compile(rf"{_I_ACT}(?:{_SETUP_VERB})\w*\b[^.!?…]{{0,40}}?\b(?:{_APP_OBJECT})\b", re.I)
EXTERNAL_CLAIM = re.compile(rf"{_I_ACT}(?:{_EXTERNAL_VERB})(?:ed|ing|s)?\b", re.I)
DONE_CLAIM = re.compile(
    r"\blet\s+me\s+do\s+(?:that|it|this)\b|\bi(?:'ll|\s+will)\s+do\s+(?:that|it|this)\s+(?:right\s+away|now|for\s+you|"
    r"straight\s+away|immediately)\b|\bconsider\s+it\s+done\b|\b(?:that's|it's|all)\s+done\s+now\b",
    re.I,
)
_SETTING_WORD = re.compile(r"\b(?:keys?|tokens?|settings?|passwords?|mic(?:rophone)?|volume|notifications?)\b", re.I)
CANT_SETUP = "I can't change that from here. Keys, models and the other settings are changed in Settings."
CANT_EXTERNAL = "I can't send, book or pay for anything from here; that's done outside FounderOS."


def no_self_intro(text: str, name: str) -> str:
    """B1e item 8: an agent's answer never re-introduces it ("Mm, good. Financial Analyst here. …", "This is the
    Financial Analyst."): its name was said when it sat down. The rest of the line, or "" when nothing is left."""
    if not name:
        return text
    lead = re.compile(
        rf"^\W*(?:(?:mm+|hmm+|okay|ok|right|good|sure|yes|great|so)\b[,.!\s]*)*(?:this\s+is\s+|it'?s\s+)?(?:the\s+|your\s+)?"
        rf"{re.escape(name)}(?:\s+here)?\s*(?:[,.!:\u2014\u2013-]+\s*|$)",
        re.I,
    )
    match = lead.match(text)
    if match is None or not re.search(r"\bhere\b|this\s+is|it'?s\s", match.group(0), re.I):
        return text
    out = text[match.end() :].strip()
    return out[:1].upper() + out[1:] if out else ""


def action_claim(sentence: str) -> str:
    """B1e item 6: the kind of action a sentence claims that the app did not do: "setup", "external", "done" or ""."""
    if is_app_line(sentence):
        return ""
    if SETUP_CLAIM.search(sentence):
        if MODEL_TALK.search(sentence) and not _SETTING_WORD.search(sentence):
            return ""  # F146: a model's own switch talk goes quietly (the app announces a real switch itself)
        return "setup"
    if EXTERNAL_CLAIM.search(sentence):
        return "external"
    return "done" if DONE_CLAIM.search(sentence) else ""


# --- F167 offers of what the app cannot do (a web search on request) -------------------------------------------------
_WEB = (
    r"(?:web\s+search(?:es)?|search(?:ing)?\s+(?:the\s+)?(?:web|internet|online)|online\s+search|google\s+it|"
    r"browse\s+the\s+web|look\s+(?:it|this|that)\s+up\s+online)"
)
WEB_TALK = re.compile(rf"\b{_WEB}\b", re.I)
OFFER = re.compile(
    r"\b(?:let\s+me\s+know\s+if\s+you(?:'d|\s+would)\s+like|would\s+you\s+like\s+me\s+to|do\s+you\s+want\s+me\s+to|"
    r"want\s+me\s+to|shall\s+i|should\s+i|i\s+can\s+(?:run|do|search|look)|i\s+could\s+(?:run|do|search|look)|happy\s+to\s+(?:run|do|search|look))\b",
    re.I,
)
# "To size the market, we'll need to run a web search." → what is missing: "Nothing in our records covers the market."
_NEEDED_FOR = re.compile(
    r"\b(?:to\s+(?:find|get|check|confirm|know|see|size|estimate|work\s+out)|for)\s+(?P<what>[^,.;]+?)\s*(?:,|\s+(?:we|i|you)(?:'ll|\s+will|\s+would|'d)?\s)",
    re.I,
)


def _missing_line(sentence: str) -> str:
    """F167: a sentence that says a web search is needed, as what is missing only (or "")."""
    match = _NEEDED_FOR.search(sentence)
    if match is None:
        return ""
    what = re.sub(r"^out\s+", "", match.group("what").strip(), flags=re.I)
    if not what or WEB_TALK.search(what) or len(what.split()) > 8:
        return ""
    return f"Nothing in our records covers {what}."


# --- F155 acknowledgements --------------------------------------------------------------------------------------------
ACK_LEAD = re.compile(
    r"^\W*(?:(?:got\s+it|okay|ok|sure|right|alright|all\s+right|fair\s+enough|understood|i\s+see|makes\s+sense|"
    r"noted|great|good|perfect|mm,?\s*good|ah,?\s*okay|absolutely|of\s+course|certainly|thanks|thank\s+you)"
    r"(?:\s+then)?\s*[,.!\u2014\u2013-]+\s*)+",
    re.I,
)

# Lines app code says only when the owner has acted without words (a tapped face, a button): they keep their "Sure,".
_ANSWERS_AN_ACT = re.compile(r"^Sure, I'll hand over to\b")
# F162 (fix round 9, founder preference): no line opens with "Got it", whoever wrote it and whether or not it replies.
GOT_IT_LEAD = re.compile(r"^\W*got\s+it(?:\s+then)?\s*[,.!\u2014\u2013-]*\s*", re.I)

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


# --- F170 markdown tables, F172 stray markers and inline source notes (fix round 10) ---------------------------------
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)*\|?\s*$")
_INDEX_CELL = re.compile(r"^(?:#|no\.?|n|\d+[.)]?)$", re.I)
# "*(source: Financial Analyst - runway reduction; Librarian - kill criterion)*", "[Source: …]", "(sources: …)"
SOURCE_NOTE = re.compile(
    r"\s*[*_]*\s*[(\[]\s*[*_]*\s*(?:sources?|per|via|based\s+on|from|see|cf\.?|ref(?:erence)?s?)\s*[*_]*\s*:"
    r"[^()\[\]\n]*(?:\([^()\n]*\)[^()\[\]\n]*)*[)\]]\s*[*_]*",
    re.I,
)
_STRAY_MARKS = re.compile(r"\*+|(?<!\w)_{1,2}(?=\S)|(?<=\S)_{1,2}(?!\w)|`+|~~|^\s*#+\s*|^\s*>\s+", re.M)


def _cells(line: str) -> list[str]:
    inner = line.strip()
    inner = inner[1:] if inner.startswith("|") else inner
    inner = inner[:-1] if inner.endswith("|") else inner
    return [_STRAY_MARKS.sub("", c).strip() for c in inner.split("|")]


def _row_sentence(cells: list[str], header: list[str]) -> str:
    """F170: one table row as one whole sentence ("Trade licence costs — estimate: AED 50,000; who can confirm: your
    finance team."): no index column, no empty cell, no pipe."""
    pairs: list[tuple[str, str]] = []
    for i, cell in enumerate(cells):
        value = cell.strip().rstrip(".;,").strip()
        label = header[i].strip().rstrip(":") if i < len(header) else ""
        if not value or _INDEX_CELL.match(value) or value in ("-", "\u2014", "\u2013", "\u2026", "..."):
            continue
        if label and _INDEX_CELL.match(label):
            label = ""
        pairs.append((label, value))
    if not pairs:
        return ""
    subject = pairs[0][1]
    rest: list[str] = []
    for label, value in pairs[1:]:
        if len(value) > 1 and value[0].isupper() and value[1].islower() and value.split()[0] not in ("I",):
            value = value[0].lower() + value[1:]
        rest.append(f"{label[:1].lower()}{label[1:]}: {value}" if label else value)
    sentence = subject if not rest else f"{subject} — {'; '.join(rest)}"
    sentence = sentence[:1].upper() + sentence[1:]
    return sentence if sentence.endswith(("!", "?")) else sentence + "."


def tables_as_sentences(text: str) -> str:
    """F170 (10 Dec): a markdown table (Regulatory & Tax's) becomes whole sentences, one per row; a pipe is never
    left in the text."""
    if "|" not in text:
        return text
    lines = text.split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.count("|") < 2 and not line.strip().startswith("|"):
            out.append(line)
            i += 1
            continue
        block: list[str] = []
        while i < len(lines) and (lines[i].count("|") >= 2 or lines[i].strip().startswith("|")):
            block.append(lines[i])
            i += 1
        header: list[str] = []
        rows = block
        if len(block) >= 2 and _TABLE_SEP.match(block[1]):
            header, rows = _cells(block[0]), block[2:]
        for row in rows:
            if _TABLE_SEP.match(row):
                continue
            sentence = _row_sentence(_cells(row), header)
            if sentence:
                out.append(sentence)
    joined = "\n".join(out)
    joined = re.sub(r"\s*\|+\s*", ", ", joined)  # a stray pipe outside a table
    return re.sub(r"(?m)^,\s*|,\s*$", "", joined)


def prose(text: str) -> str:
    """F170, F172 (fix round 10): the text as prose before anything splits it into sentences: tables as whole
    sentences, no inline source notes (the source stays in the card's source line) and no stray markdown marks."""
    if not text:
        return text
    out = tables_as_sentences(str(text))
    out = SOURCE_NOTE.sub("", out)
    out = _STRAY_MARKS.sub("", out)
    return re.sub(r"[ \t]{2,}", " ", out)


# B4-fix1 F15 (founder, 27 Dec: "Hmm, I'm not quite tracking there"): no "Hm", "Hmm" or "Mm" in any line, scripted or
# from a model, at the start of a sentence or inside it. (Small letters after the first: "HM Revenue" is a name.)
_HUM = r"(?:[Hh]+m+|[Mm]m+(?:-?hm+)?)"
_HUM_ONLY = re.compile(rf"(^|[.!?\u2026]\s+){_HUM}\s*(?:[.!?\u2026]+(?=\s|$)|$)")
_HUM_LEAD = re.compile(rf"(^|[.!?\u2026:]\s+|[\"\u201c]){_HUM}(?:\s*[,.!\u2026\u2013\u2014-]+\s*|\s+)(\S)")
_HUM_INSIDE = re.compile(rf",\s*{_HUM}\s*(?=[,.!?\u2026])|(?<=\s){_HUM}(?:[,\u2026]|\.{{3}})\s*")


def no_humming(text: str) -> str:
    out = _HUM_LEAD.sub(lambda m: m.group(1) + m.group(2).upper(), text)
    out = _HUM_ONLY.sub(r"\1", out)
    return re.sub(r"[ \t]{2,}", " ", _HUM_INSIDE.sub("", out)).strip()


# --- B4-fix6 F47: internal scores, confidences and ids ----------------------------------------------------------------
# 1 Jan evening, the team round: "0.65" was said aloud: the Prioritiser's own weighted score. What a number without a
# unit between 0 and 1 measures is ours (a score, a weight, a confidence), never something the owner asked for.
_SCORE = (
    r"(?:confidence|relevance|similarity|certainty|score|scored|scoring|scores|rank(?:ed|s|ing)?|rated|rating|"
    r"weight(?:ed|ing)?)"
)
_UNIT_0 = r"(?:0?\.\d+|[01]\.0+)"  # 0.65, .65, 1.0
_ENDS_HERE = r"(?!\d|\.\d|\s*%|\s*(?:percent|per\s+cent)\b)"
_ID = re.compile(
    r"(?:\s+(?:from|in|of|see|for))?\s*[(\[]?\b(?:run|vt|ses|sess|session|thr|thread|turn|msg|art|agent|dec)_[0-9a-f]{6,}\b[)\]]?"
    r"|\s*[(\[]?\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\b[)\]]?",
    re.I,
)
_SCORE_NOTE = re.compile(  # "(0.65)", "(score 0.65)", "[confidence: 80%]"
    rf"\s*[(\[](?:[^()\[\]]*\b{_SCORE}\b[^()\[\]]*\d[^()\[\]]*|\s*{_UNIT_0}\s*)[)\]]", re.I
)
_SCORE_SAID = re.compile(  # ", with a confidence of 0.65", "scores 0.65", "Relevance: 82%", "a score of 3.4 out of 5"
    rf"(?:\s*[,;:\u2013\u2014-])?\s*\b(?:(?:and|with|at|has|have|gets?|got|by|on)\s+)?(?:(?:a|an|the|my|its|our|total|overall|weighted|"
    rf"combined|highest|lowest|average)\s+)*{_SCORE}\b(?:\s+(?:score|level|rating|is|was|of|at|with|by|highest|lowest|best))*\s*[:=]?\s*"
    rf"(?:{_UNIT_0}|\d(?:\.\d+)?(?:\s*/\s*\d+|\s+out\s+of\s+\d+)|\d\.\d+|\d{{1,3}}\s*%){_ENDS_HERE}",
    re.I,
)
_HIS_SCORE = re.compile(
    r"\b(?:credit|nps|promoter|satisfaction|csat|tests?|exams?|reviews?|reviewers|stars?|customers|clients|"
    r"(?:consumer|business|customer)\s+confidence)\b",
    re.I,
)
_RANKED = re.compile(
    r"\b(?:scores?|scored|ranks?|ranked|rated)\s+(?:the\s+)?(?:highest|lowest|best|first|last)\b", re.I
)
_RANKS = re.compile(r"\b(?:scores|scored|ranks|ranked|rated)\b", re.I)
_BARE_SCORE = re.compile(  # "…, 0.65.", "at 0.65,", "0.65: the part-time CFO": no unit, no currency, nothing it counts
    rf"(?:\s*[,;:=\u2013\u2014-])?\s*(?:\b(?:at|is|of|with|to|has)\s+)*(?<![\w.,$\u20ac\u00a3-]){_UNIT_0}"
    r"(?=\s*(?:[.,;:!?)\u2013\u2014]\s|[.,;:!?)]?$|\b(?:and|or|but|versus|vs|against)\b))",
    re.I,
)
_MONEY_BEFORE = re.compile(  # "₹0.05", "INR 0.10", a range of them: an amount, whatever its currency
    r"(?:[$\u20ac\u00a3\u00a5\u20b9]|\b[A-Z]{3}|\bRs\.?)\s?[\d.,]*\s*(?:[\u2013\u2014-]|to|and)?\s*$"
)
_RATIO = re.compile(r"\b(?:ratio|multiple|coefficient|elasticity|factor|ltv|cac|burn multiple)\b", re.I)


def _bare_score(found: re.Match[str]) -> str:
    """What is left of a bare 0.65: nothing, unless a currency stands before it."""
    figure = found.start() + re.search(r"(?:0?\.\d+|[01]\.0+)$", found.group(0)).start()  # type: ignore[union-attr]
    return found.group(0) if _MONEY_BEFORE.search(found.string[:figure]) else ""


def no_scores(sentence: str) -> str:
    """F47: the sentence without internal scores, confidences and ids; "" when little else is left of it. A figure with
    a unit (0.65 months, $0.65, 65%), a ratio and a score of his own (credit, NPS) stay."""
    out = _ID.sub("", sentence)
    if re.search(r"\d", out):
        if not _HIS_SCORE.search(out):
            out = _SCORE_NOTE.sub("", out)
            for said in [m.group(0) for m in _SCORE_SAID.finditer(out)]:
                ranked = _RANKED.search(said)  # "… scores highest at 0.65": that it is the highest is worth saying
                if ranked is None and _RANKS.search(said) and not re.match(r"\s*[,;:(\u2013\u2014-]", said):
                    return ""  # "The part-time CFO scores 0.65.": the score is all it says
                out = out.replace(said, f" {ranked.group(0)}" if ranked else "", 1)
        if not _RATIO.search(out):
            out = _BARE_SCORE.sub(_bare_score, out)
    if out == sentence:
        return sentence
    out = re.sub(r"^[\s.,;:\u2013\u2014-]+", "", out)
    out = re.sub(r"[\s,;:\u2013\u2014-]+([.!?]?)\s*$", r"\1", out)
    if len(re.findall(r"[A-Za-z]{2,}", out)) < 3:
        return ""
    out = out if out.endswith((".", "!", "?")) or not sentence.rstrip().endswith((".", "!", "?")) else f"{out}."
    return out[:1].upper() + out[1:]


def clean(text: str, *, replying: bool = True, caveat_said: bool = False, model_talk: bool = True) -> str:
    """The text as the owner may hear or see it: prose (F170 tables as sentences, F172 no stray markdown or inline
    source notes), no citation marks (F159), no claim of an action the app did not do (B1e item 6: the line saying
    what she can't do and where instead), no model sentence about switching, local mode, providers, keys or limits
    (F146), the app's caveat at most once and no restatement of it (F120), and no acknowledgement in front when the
    owner has not spoken (`replying=False`, F155)."""
    if not text:
        return text
    out = CITATION.sub("", prose(text))
    parts = _split(out)
    kept: list[str] = []
    said = caveat_said
    offered_web = False  # F167: a web search came up, so "Let me know if you'd like me to do that" offers it
    claims: list[str] = []
    for i in range(0, len(parts), 2):
        sentence = parts[i]
        gap = parts[i + 1] if i + 1 < len(parts) else ""
        sentence = no_scores(sentence)  # B4-fix6 F47
        if not sentence.strip():
            continue
        claim = action_claim(sentence)
        if claim:
            claims.append(claim)  # B1e item 6: never a claim of an action the app did not do
            continue
        if model_talk and MODEL_TALK.search(sentence) and not is_app_line(sentence):
            continue
        if not is_app_line(sentence) and (WEB_TALK.search(sentence) or (OFFER.search(sentence) and offered_web)):
            # F167 (fix round 9): no agent offers what the app cannot do. A web search is never run on request: an
            # offer of one goes, and "we'll need to run a web search" says only what is missing.
            if OFFER.search(sentence) or not WEB_TALK.search(sentence):
                offered_web = True
                continue
            offered_web = True
            sentence = _missing_line(sentence)
            if not sentence:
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
    if claims:
        # what she can't do, and where it is done (once): "setup" (and a bare "Let me do that right away") -> Settings
        cant = CANT_EXTERNAL if "external" in claims and "setup" not in claims else CANT_SETUP
        if "done" in claims and len(set(claims)) == 1 and kept:
            cant = ""  # "Let me do that." after a line that did nothing wrong: the claim goes, nothing to explain
        if cant and _key(cant) not in _key("".join(kept)):
            kept.append((" " if kept and not kept[-1].endswith((" ", "\n")) else "") + cant)
    out = "".join(kept).strip()
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r"\s+([.,!?;:])", r"\1", out)
    out = no_humming(out) or ("Okay." if replying and out else "")
    out = no_reconfirm(out)
    out = no_ack_before_sum_up(out)
    # B3 0.5: "Got it." is never said, not even mid-line
    out = re.sub(r"[ \t]{2,}", " ", _GOT_IT_MID.sub(" ", out)).strip()
    # B3-fix2 item 20 (15 Dec: "Fair enough. Anything else you'd like to discuss on this?"): never said, anywhere
    if FAIR_ENOUGH.search(out):
        out = FAIR_ENOUGH.sub(lambda m: m.group(1) + m.group(2).upper(), out).strip() or ("Okay." if replying else "")
    if GOT_IT_LEAD.match(out):
        rest = GOT_IT_LEAD.sub("", out, count=1).strip()
        out = (rest[:1].upper() + rest[1:]) if rest else ("Okay." if replying else "")
    if not replying and not _ANSWERS_AN_ACT.match(out):
        out = ACK_LEAD.sub("", out, count=1).strip()
        out = out[:1].upper() + out[1:] if out else out
    return out


# B3 0.4 / C2 (founder rule, every path, cloud and local): no re-confirm. "So you want to open an office in Dubai. Is
# that right?" and "So the question is whether … Is that right?" become her sum-up ("Sounds like the real question is
# whether to open an office in Dubai."); the offer that follows is the caller's.
_RECONFIRM_ASK = re.compile(
    r"\s*(?:is\s+that\s+(?:right|it|correct|what\s+you\s+mean(?:t)?)|did\s+i\s+get\s+that\s+right|have\s+i\s+got\s+"
    r"that\s+right|right|correct|am\s+i\s+right)\s*\?\s*$",
    re.I,
)
_RESTATED = re.compile(
    r"^(?P<lead>(?:okay[,.]?\s+|alright[,.]?\s+)?so\s+(?:you(?:'d|\s+would)?\s+(?:like|want)\s+to|you'?re\s+(?:thinking|"
    r"looking|planning)\s+(?:of|about|to)|the\s+question\s+is:?(?:\s+whether(?:\s+to)?)?|the\s+decision\s+is:?"
    r"(?:\s+whether(?:\s+to)?)?))\s+(?P<what>[^?]+?)[.,]?\s*$",
    re.I,
)
_GOT_IT_MID = re.compile(r"(?<=[.!?])\s+got\s+it[.!]?(?=\s|$)", re.I)
FAIR_ENOUGH = re.compile(r"(^|[.!?]\s+)fair\s+enough[.,!;:]?\s*(\S|$)", re.I)  # B3-fix2 item 20


# B3-fix item 9: "Fair enough. So the real question is …": no acknowledgement in front of her sum-up
SUM_UP = re.compile(r"^(?:so|sounds\s+like|it\s+sounds\s+like)\b[^.?!]{0,40}?\b(?:real\s+)?question\b", re.I)


def no_ack_before_sum_up(text: str) -> str:
    """B3-fix item 9: the sum-up line ("So the real question is …", "Sounds like the real question is …") is said
    with nothing in front of it: a leading "Fair enough." / "Okay." / "Right." goes."""
    said = text.strip()
    rest = ACK_LEAD.sub("", said, count=1).strip()
    if rest != said and SUM_UP.match(rest):
        return rest[:1].upper() + rest[1:]
    return text


def reconfirm(text: str) -> bool:
    """B3 D2: the line restates the owner's words and asks whether that is right."""
    said = text.strip().replace("\u2019", "'")
    if not _RECONFIRM_ASK.search(said):
        return False
    head = _RECONFIRM_ASK.sub("", said).strip()
    last = re.split(r"(?<=[.!?])\s+", head)[-1] if head else ""
    return bool(_RESTATED.match(last)) or bool(re.match(r"^\W*so\b", last, re.I))


def no_reconfirm(text: str) -> str:
    """The line without its re-confirm: the restatement becomes her sum-up, the "Is that right?" goes."""
    if not reconfirm(text):
        return text
    said = text.strip().replace("\u2019", "'")
    head = _RECONFIRM_ASK.sub("", said).strip()
    parts = re.split(r"(?<=[.!?])\s+", head)
    found = _RESTATED.match(parts[-1])
    if found is not None:
        what = found["what"].strip().rstrip(".")
        what = re.sub(r"^(?:whether\s+(?:to\s+)?|to\s+)", "", what, flags=re.I)
        what = what if re.match(r"^(?:we|i|you|they)\b", what, re.I) else f"whether to {what}"
        parts[-1] = f"Sounds like the real question is {what}."
    else:
        parts = parts[:-1]
    return " ".join(p for p in parts if p).strip()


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


_MARKDOWN = re.compile(r"\*\*|__|`|(?<![\w*])\*(?=\S)|(?<=\S)\*(?![\w*])|^#+\s*|^\s*[-*\u2022]\s+", re.M)
# "*Who can confirm?* Your finance team." → "Your finance team can confirm."
_WHO_LABEL = re.compile(r"^who\s+(?P<verb>[^?]+?)\?\s+(?P<who>[^.?!]+?)[.!]?$", re.I)
_LABEL_QUESTION = re.compile(r"^[^?]+\?\s+\S")


def unmarked(text: str) -> str:
    """No raw markdown: no "**", "*…*", "`", heading or list marks."""
    out = _MARKDOWN.sub("", str(text or ""))
    return re.sub(r"\s{2,}", " ", out).strip()


def point(text: str) -> str:
    """F158: a card point is a whole sentence: "" for one that was cut ("…"), else its clean text, with no raw
    markdown (F165)."""
    text = clean(unmarked(str(text or "")))
    if not text or _CUT.search(text):
        return ""
    return text


def headline(text: str) -> str:
    """F165 (fix round 9): the card's headline is the key figure or a whole sentence: never raw markdown, never a
    fragment ("*Who can confirm?* Your finance team." → "Your finance team can confirm."). "" when it cannot be."""
    text = point(text)
    if not text:
        return ""
    who = _WHO_LABEL.match(text)
    if who is not None:
        person = who.group("who").strip()
        return f"{person[:1].upper()}{person[1:]} {who.group('verb').strip()}."
    if _LABEL_QUESTION.match(text) or text.endswith("?") or text[:1].islower() or len(text.split()) < 2:
        return ""
    return text


def card(shown: dict[str, Any] | None) -> dict[str, Any] | None:
    """A presenter or findings card: its headline and points through the gate (whole sentences, no citation marks, no
    model talk, the app's caveat once). Its figures and its source chips are the app's and stay as they are."""
    if not shown:
        return shown
    out = dict(shown)
    raw_points = list(out.get("points") or [])
    top = headline(str(out.get("headline") or ""))
    if not top:  # F165: a fragment as the headline: the first whole point takes its place
        while raw_points and not top:
            top = headline(str(raw_points.pop(0)))
    points: list[str] = []
    said = top != "" and _key(top) == _APP_CAVEAT
    for raw in raw_points:
        kept = point(clean(str(raw), caveat_said=said))
        if not kept or kept in points or kept == top:
            continue
        said = said or _key(kept) == _APP_CAVEAT
        points.append(kept)
    out["headline"] = top or str(out.get("title") or "")
    out["points"] = points
    return out


def generation_ok(gist: str) -> bool:
    """F146, F120: may this line be handed to a model to say in its own words? Never a line about the model, a switch,
    a key or a limit (those are the app's, said as written, so no model prompt ever mentions a switch), and never the
    app's caveat."""
    return not MODEL_TALK.search(gist) and not CAVEAT.search(gist)


# --- B2b item 2 (14 Dec): a yes/no question is answered with a verdict first ---------------------------------------
# "George, do we have enough money to start …?", "Can we afford it?", "Is it worth it?", "Should we wait?"
_YES_NO = re.compile(
    r"(?:^|[,.;:!?]\s*|\b(?:so|and|but|now|then|okay|ok|well|tell me|honestly)[,\s]+)"
    r"(?:do|does|did|can|could|should|shall|will|would|is|are|was|were|have|has|am)(?:n't)?\s+"
    r"(?:we|i|you|it|they|this|that|there|our|the|he|she)\b",
    re.I,
)
_VERDICT = re.compile(
    r"^\W*(?:yes|yeah|yep|no|nope|not\s+(?:yet|now|really|quite|with|on|unless)|only\s+if|only\s+(?:just|once|after)|"
    r"we\s+(?:can|can't|cannot|do|don't|have|haven't|should|shouldn't|could|couldn't)|it\s+(?:is|isn't|does|doesn't)|"
    r"i\s+(?:think|don't think)\s+(?:so|not)|probably(?:\s+not)?|absolutely|definitely(?:\s+not)?|it\s+depends)\b",
    re.I,
)


# B3 0.6 (14 Dec evening): a question about the agent itself ("Leo, are you still thinking?", "Can you hear me?") is
# no yes/no decision question: never "It depends." in front of its answer.
_ABOUT_THE_AGENT = re.compile(
    r"\b(?:are|were|is)\s+(?:you|he|she|they)\s+(?:still\s+)?(?:thinking|there|working|done|ready|finished|with\s+us|"
    r"listening|awake|on\s+it|busy)\b|\bcan\s+you\s+hear\b|\bdid\s+you\s+(?:hear|get|catch)\b|"
    r"\bstill\s+(?:thinking|working)\b",
    re.I,
)


# B3-fix2 item 18 (15 Dec: "Priya, do you remember what Victor mentioned?" -> "It depends. …"): an indirect question
# ("do you remember what …", "can you tell me how …") asks for the thing itself, never a yes or no.
_INDIRECT = re.compile(
    r"\b(?:do|did|can|could|would)\s+you\s+(?:remember|recall|know|tell\s+(?:me|us)|explain|say|repeat|walk\s+(?:me|us)"
    r"\s+through)\s+(?:what|who|where|when|why|how|which|whatever)\b",
    re.I,
)


def yes_no_question(text: str) -> bool:
    """B2b item 2: the owner asked a direct yes/no question ("do we have …", "can we …", "is it …"). B3 0.6: only a
    decision's question, never one about the agent itself ("are you still thinking?")."""
    said = text.strip().replace("\u2019", "'")
    if _ABOUT_THE_AGENT.search(said) or _INDIRECT.search(said):
        return False
    lead = re.match(r"^\W*(?:\w+,\s*)?(?:do|does|can|could|should|is|are|have|has)\s+(?:we|i|it|our)\b", said, re.I)
    return (bool(_YES_NO.search(said)) and "?" in said) or bool(lead)


def verdict_first(answer: str) -> bool:
    """B2b item 2 (the gate's check): the answer's first words are a verdict: yes, no, only if …, we can / can't …"""
    return bool(_VERDICT.match(answer.strip().replace("\u2019", "'")))
