"""The meeting itself (M7g-2b, founder brief `docs/design/M7G2_BRIEF.md` §M7g-2b). Code only: no model writes a word.

- Agents report their own findings, one or two sentences each, in their own voice. A finding is taken from the
  agent's own checked answer, and a sentence with a figure is kept only when every figure in it is one the engine
  gave that agent (its tool results); it is then said the spoken way ("about 32 thousand dollars a month").
- The Advisor chairs the agenda (MEETING_SPEC §4): the charter in two sentences, the findings round (Librarian,
  Financial Analyst, Market Scout, others), one challenge (the owning agent replies once, she notes it), the options
  (always with "wait"), the pre-mortem (Thorough only), her recommendation with a confidence, and the decision.
- A team of one is not a meeting: that agent gives the answer itself, in its own voice (founder re-test R5).
- Closing the meeting (F50): a 2-3 sentence summary from the decision frame (findings, the leading option, what is
  still open), then "Shall I write the memo, or keep this open for later?".
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Any

from app.agents import role_cards
from app.agents.decision_frame import NOT_PRICED, cost_phrase
from app.agents.verifier import extract_figures, format_money, split_sentences, verify_numbers
from app.conversation import gate
from app.conversation.raw_text import without_raw
from app.voice.cast import HOST, first_name, name_of
from app.voice.spoken import (
    _cost_words,
    _runway_words,
    field_points,
    field_sentences,
    risk_prose,
    spoken_text,
    summarise,
)

# Who reports at the table: everyone the founder met, except the ones whose work is not a finding of their own.
NOT_REPORTING = {HOST, "planner", "verifier", "memo_writer", "devils_advocate"}
MAX_WORDS = 40  # a finding is one or two short sentences, never a paragraph read out
CHALLENGE_REPLY = "That's fair. It rests on assumptions we should check before you commit."
STILL_OPEN_ASSUMED = "Still open: the costs are assumptions for you to confirm."
STILL_OPEN_UNVERIFIED = "Still open: part of it is unverified, so check the screen."
STILL_OPEN_NOTHING = "Nothing major is left open."
CLOSE_ASK = "Shall I write the memo, or keep this open for later?"
THANKS = "Thank you, everyone."
KEPT_OPEN = "Okay, I'll keep it open. You can continue it any time."
NOTHING_TO_CLOSE = "There's no discussion open to close."
STILL_RESEARCHING = "The team is still finishing its research quietly; its findings will be on screen."
FINISH_OR_MOVE_ON = "Shall I finish the summary, or move on?"
_LEAD = (
    r"(?:(?:ok(?:ay)?|right|so|alright|good|great|thanks|thank you|yeah|yes)[,.!\s]+)*"
    # F169 (fix round 11): "That's it for now. We can close the meeting."
    r"(?:(?:that's|that is)\s+(?:it|all|enough)(?:\s+for\s+(?:now|today))?[,.!\s]+)?"
    r"(?:(?:advisor|adviser|meera)[,.!\s]+)?(?:(?:i\s+think|i\s+guess|maybe|now|so|okay|ok|then)[,\s]+)*"
    r"(?:(?:let's|let us|can we|could we|we can|we could|you can|i'd like to|i want to|please|shall we)\s+)?"
)
CLOSE_MEETING = re.compile(
    rf"^{_LEAD}(?:"
    r"(?:end|close|conclude|finish|wrap up)\s+(?:the|this|our)\s+(?:discussion|meeting|session)"
    r"|conclude(?:\s+(?:this|it|here))?"
    r"|wrap(?:\s+(?:it|this|things))?\s+up"
    r"|close meeting"
    r")(?:\s+(?:here|now|then|for (?:now|today)|right now))*[\s.!,?]*(?:please|then|now)?[\s.!,?]*"
    r"(?:(?:advisor|adviser|meera|everyone|everybody|team)[\s.!?]*)?$",
    re.I,
)
_REPLY_HINT = re.compile(r"\b(assum\w+|if\b|depends?|but\b|however|although|only\b|still\b|unless|even so)", re.I)


@dataclass(frozen=True)
class Line:
    """One line of the meeting: who says it, the words on screen, and the words said (figures the spoken way)."""

    speaker: str
    text: str
    kind: str  # call | report | challenge | reply | sum_up
    spoken: str = ""
    hand: str | None = None  # §11.5: this agent raises a hand while the line is heard (✋ on its face)
    gives: str | None = None  # §11.5: the Advisor gives this raised hand the floor ("…, you had a point?")
    card: dict[str, Any] | None = None  # §11.18: the presenter card shown beside the speaker while this line is heard


def wants_to_close(text: str) -> bool:
    """ "Let's end the discussion", "Let's conclude this", "Wrap up", "Close the meeting" (F50)."""
    return bool(CLOSE_MEETING.match(text.strip()))


# --- F57: meeting commands are the Advisor's, whoever the founder is talking to ------------------------------------
CLOSE_REMIND = "Memo, or keep it open for later?"  # F58: the one reminder when the closing question goes unanswered
NO_MEMO_YET = "There's no finished decision to write up yet."
PAUSED = "I'll hold the decision until you're back with me."  # F55: a talk request pauses a pending proposal
MEMO_REQUEST = re.compile(
    rf"^{_LEAD}(?:"
    r"(?:(?:can|could|would|will)\s+you\s+)?(?:please\s+)?"
    r"(?:create|write(?:\s+up)?|draft|make|prepare|produce|generate|do|record|start)\b.{0,40}\bmemo\b"
    r"|(?:the\s+)?memo(?:\s+please)?"
    r"|(?:i'd like|i want|give me|let's have|let us have)\b.{0,20}\bmemo\b"
    r")[\s.!?]*$",
    re.I,
)
KEEP_OPEN = re.compile(
    rf"^{_LEAD}(?:"
    r"(?:just\s+)?keep\s+(?:it|this|that|the\s+(?:decision|discussion|meeting))\s+open\b.*"
    r"|park\s+(?:it|this|that|the\s+decision)\b.*"  # §4 step 7: decide, ask more, or park it
    r")$",
    re.I,
)
BACK_TO_ADVISOR = re.compile(
    r"^(?:(?:ok|okay|so|right|thanks|thank you)[,.!\s]+)*(?:(?:let's|let us|can we|take me|bring me)\s+)?(?:go\s+)?"
    r"back\s+to\s+(?:the\s+)?(?:advisor|adviser|whole team|team)\b[\s.,!?]*(?:please[\s.!?]*)?$",
    re.I,
)
# B3-fix3 item 2 (16 Dec: "Hey Meera, are you there?" was answered by Leo): her name, and the ways the recogniser hears
# it (B3-fix item 4, B2b), addresses her as her role does
ADVISOR_CALLED = r"(?:advisor|adviser|meera|mira|neera|nira|meara|mera|meerah|vira|miro)"
ADDRESS_ADVISOR = re.compile(
    rf"^(?:(?:hey|hi|hello|ok|okay|so)[,\s]+)?(?:the\s+)?{ADVISOR_CALLED}\b[,.:!?\s]*(?P<rest>.*)$", re.I
)
# "Are you there, Meera?": her name after a comma, at the end of the turn
ADVISOR_AT_END = re.compile(rf"^(?P<rest>.+?),\s*(?:the\s+)?{ADVISOR_CALLED}[\s.!?]*$", re.I)
# "Leo, I want Meera to speak to me.": the owner asks for her, whoever has the floor
WANT_ADVISOR = re.compile(
    rf"\b(?:i\s+want|i'?d\s+like|i\s+would\s+like|let|can|could)\s+(?:the\s+)?{ADVISOR_CALLED}\s+(?:to\s+)?"
    r"(?:speak|talk|answer|respond|reply|come\s+in|take\s+over)\b",
    re.I,
)


def meeting_command(text: str) -> str | None:
    """F57: "close" | "memo" | "keep": always the Advisor's, whoever the founder is talking to."""
    said = text.strip().replace("\u2019", "'")
    if wants_to_close(said):
        return "close"
    if MEMO_REQUEST.match(said):
        return "memo"
    if KEEP_OPEN.match(said):
        return "keep"
    return None


def to_advisor(text: str) -> str | None:
    """F56 (c): "Advisor, what's our runway?" addresses her by name: the rest of the turn ("" for her name alone)."""
    said = text.strip().replace("\u2019", "'")
    if BACK_TO_ADVISOR.match(said) or WANT_ADVISOR.search(said):
        return ""
    match = ADDRESS_ADVISOR.match(said) or ADVISOR_AT_END.match(said)
    return match["rest"].strip() if match else None


def owner_of(text: str, team: list[str]) -> str | None:
    """The agent at the table whose part `text` is about, by the role cards' topics (§3), or None."""
    return role_cards.owner_of(text, team)


def _plain(sentence: str) -> str:
    """A sentence as it would be said: no markdown, no list marks, no citation brackets."""
    out = re.sub(r"\*\*|__|`|^#+\s*|^\s*[-*•]\s+|^\s*\d+[.)]\s+", "", sentence.strip(), flags=re.M)
    return re.sub(r"\s{2,}", " ", out).strip()


def _known(agent: Any) -> list[Any]:
    return [*list(getattr(agent, "facts", []) or []), *list(getattr(agent, "inherited", []) or [])]


# B3-fix2 item 8 (15 Dec evening, the Librarian: "It involves a full Dubai office" while the pilot was proposed): a line
# that says what the decision is about names the decision, never its full option ("It involves a Dubai office")
_ABOUT_FULL = re.compile(
    r"\b(?P<verb>involves|is about|concerns|covers|means|is whether to open)\s+(?P<art>a|an|the)\s+full(?:-scale)?\s+",
    re.I,
)


def about_the_decision(sentence: str) -> str:
    return _ABOUT_FULL.sub(lambda m: f"{m['verb']} {'a' if m['art'].lower() == 'an' else m['art']} ", sentence)


def statements(agent: Any) -> list[str]:
    """The agent's own checked sentences that can be said: statements (no questions), short, and with a figure only
    when every figure is one the engine gave it."""
    known = _known(agent)
    out: list[str] = []
    raw = gate.prose(
        without_raw(str(getattr(agent, "text", "") or ""))
    )  # F170, F172: tables as sentences, no source notes
    raw = risk_prose(raw)  # B2b-fix item 4: a risk card as sentences, never "Mitigation: …"
    natural = field_sentences(raw)  # F153: "Owner: … Trade-off: … First steps: 1. …" said as natural sentences
    pieces = natural or split_sentences(raw)
    # F120 (fix round 7): "**Costs only: …**\n\nThe cost implications …" came through as one piece: split it again
    # once the markdown is gone, so each sentence is checked (and said) on its own.
    plain = [part for piece in pieces for part in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])", _plain(piece))]
    caveat_said = False
    for sentence in plain:
        # Fix round 8: through the one output gate first (no citation marks, no model talk about switching, models,
        # keys or limits, the app's "no new revenue" caveat once and never restated).
        sentence = about_the_decision(gate.clean(sentence.strip(), caveat_said=caveat_said))
        caveat_said = caveat_said or gate.caveat(sentence)
        if len(sentence) < 12 or sentence.endswith("?") or sentence.endswith(":"):
            continue
        if len(sentence.split()) > MAX_WORDS:
            continue
        if extract_figures(sentence) and (not known or verify_numbers(sentence, known)):
            continue  # a figure the engine did not give this agent is never said
        if repeats(sentence, out):
            continue  # F120: a caveat the text already has ("Costs only; no new revenue is assumed") is said once
        out.append(sentence)
    return out


_STOP = frozenset(
    ("the", "a", "an", "is", "are", "was", "were", "be", "been", "of", "to", "and", "or", "from", "this", "that", "for",
     "on", "in", "it", "its", "we", "our", "you", "your", "with", "at", "by", "as")
)  # fmt: skip


def _words(text: str) -> list[str]:
    return re.findall(r"[\w$%]+", text.lower())


_NEGATIONS = frozenset(("no", "not", "none", "without", "never"))
_NEGATED = frozenset(("no", "not", "non", "without", "never"))  # the negations as `_stem` leaves them
_IRREGULAR = {"isn": "not", "aren": "not", "don": "not", "doesn": "not", "won": "not", "nothing": "no", "zero": "no"}


def _stem(word: str) -> str:
    """F120 (9 Dec): one form per word, so "No new revenues assumed" and "Assumes no new revenue" match: plural and
    verb endings off ("revenues" → "revenu", "assumed"/"assumes" → "assum"), a final "e" off."""
    word = _IRREGULAR.get(word, word)
    if len(word) > 4 and word.endswith("ies"):
        word = word[:-3] + "y"
    elif len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
    for ending in ("ing", "ed"):
        if len(word) > len(ending) + 2 and word.endswith(ending):
            word = word[: -len(ending)]
            break
    if len(word) > 3 and word.endswith("e"):
        word = word[:-1]
    return word


def _content(sentence: str) -> set[str]:
    """The sentence's content words, normalised (case, punctuation, word endings), negations kept ("no", "not")."""
    return {_stem(w) for w in _words(sentence) if (len(w) > 2 and w not in _STOP) or w in _NEGATIONS}


def repeats(sentence: str, said: Any) -> bool:
    """F120: is `sentence` already among `said`, word for word or in other words (most of its content words)?"""
    key = _content(sentence)
    if len(key) < 3:  # F120: a short line is the same line in any case or punctuation
        return sentence in said or (bool(key) and any(_content(other) == key for other in said))
    negated = bool(key & _NEGATED)
    for other in said:
        theirs = _content(other)
        if negated != bool(theirs & _NEGATED):
            continue  # "No new revenue is assumed" is not "New revenue is assumed from month three"
        if len(theirs) >= 3 and len(key & theirs) / min(len(key), len(theirs)) >= 0.75:
            return True
    return False


def _values(text: str) -> set[float]:
    return {round(float(f.value), 2) for f in extract_figures(text) if f.value is not None}


def new_point(sentence: str, said: Any) -> bool:
    """F147 (9 Dec): a point not already made at the table: not the same sentence in other words (F120), and not a
    figure someone already gave (the Librarian repeating the Financial Analyst's runway was no point of her own)."""
    if repeats(sentence, said):
        return False
    figures = _values(sentence)
    return not (figures and figures <= {v for other in said for v in _values(other)})


def borrowed_point(sentence: str, agent: Any, people: list[Any]) -> bool:
    """F147 (fix round 7, 9 Dec 04:30): "Librarian, you had a point?" then "It involves a full Dubai office, which
    reduces runway by 2.07 months", the Financial Analyst's figure. A sentence with a figure is not this agent's own
    point when another agent at the table has that figure, or when its subject (runway) is another seated agent's."""
    figures = _values(sentence)
    if not figures:
        return False
    others = [p for p in people if p is not agent]
    theirs = {v for p in others for v in _values(str(getattr(p, "text", "") or ""))}
    for p in others:
        for fact in _known(p):
            value = getattr(fact, "value", fact)
            try:
                theirs.add(round(float(value), 2))
            except (TypeError, ValueError):
                continue
    if figures & theirs:
        return True
    subject = owner_of(sentence, [p.type for p in people])
    return subject is not None and subject != getattr(agent, "type", None)


def _said(sentence: str, currency: str) -> str:
    return spoken_text(sentence, currency)


def finding(agent: Any, currency: str = "USD") -> list[str]:
    """What the agent reports at the table: its first one or two statements (B4-fix2 F22: never only its caveat)."""
    return [s for s in statements(agent) if not _DISCLAIMER.search(s)][:2]


MAX_CARD_FIGURES = 3
MAX_CARD_POINTS = 3
MIN_CARD_POINTS, CARD_POINTS = 3, 5
CARD_RUN = 6  # §11.41: a run of this many words spoken as on the card is reading it out


def _shared_run(line: str, spoken: str, run: int = CARD_RUN) -> int | None:
    """Where in `line` (word index) a run of `run` words starts that is also in `spoken`; None when there is none."""
    said = _words(spoken)
    grams = {tuple(said[i : i + run]) for i in range(len(said) - run + 1)}
    mine = line.split()
    for i in range(len(mine)):
        tokens = _words(" ".join(mine[i:]))
        if len(tokens) >= run and tuple(tokens[:run]) in grams:
            return i
    return None


def presenter_card(agent: Any, spoken: str = "") -> dict[str, Any] | None:
    """§11.18 (F81), §11.34, §11.41: what the agent presents while it speaks: its figures exactly as the engine gave
    them (value and unit, from its metric cards, never from the model's words), their source, a short headline and 3-5
    short points in note form (about 8 words each, from its own checked sentences and figures). The spoken words
    explain the points; no card line is a run of 6+ words of what is said (`spoken`). None: nothing to show."""
    figures: list[dict[str, Any]] = []
    sources: list[str] = []
    for artifact in getattr(agent, "artifacts", []) or []:
        data = getattr(artifact, "data", {}) or {}
        if getattr(artifact, "kind", "") == "metric_card" and data.get("value") is not None:
            if len(figures) < MAX_CARD_FIGURES:
                figures.append(
                    {
                        "label": str(data.get("label") or getattr(artifact, "title", "")),
                        "value": data["value"],
                        "unit": str(data.get("unit") or ""),
                        "as_of": str(data.get("as_of") or ""),
                    }
                )
            lineage = data.get("lineage") or {}
            files = lineage.get("source_files") if isinstance(lineage, dict) else None
            period = lineage.get("period") if isinstance(lineage, dict) else None
            for name in files or []:
                label = f"{name} ({period})" if period else str(name)
                if label not in sources:
                    sources.append(label)
    from app.knowledge.brains import borrowed_from

    borrowed: list[str] = []
    for citation in getattr(agent, "citations", []) or []:
        other = borrowed_from(str(getattr(citation, "path", "")), str(getattr(agent, "type", "")))
        if other is not None:  # F148: another agent's brain is that agent's finding, never this agent's source
            label = f"{name_of(other)} found"
            if label not in borrowed:
                borrowed.append(label)
            continue
        label = str(getattr(citation, "heading", "") or getattr(citation, "path", ""))
        if label and label not in sources:
            sources.append(label)
    sources = [*sources[:2], *borrowed] if borrowed else sources
    said = [s for s in statements(agent) if not _DISCLAIMER.search(s)] or statements(agent)  # F165: its note at least
    if not figures and not said:
        return None
    whole = field_points(gate.prose(str(getattr(agent, "text", "") or "")))
    source = " · ".join(sources[: 2 + len(borrowed)]) if sources else ""
    if whole:  # F153: one whole field per point, never cut mid-field
        return gate.card(
            {
                "speaker": getattr(agent, "type", ""),
                "title": getattr(agent, "name", ""),
                "headline": whole[0],
                "key": figures[0] if figures else None,
                "figures": figures,
                "source": source,
                "points": whole[1 : CARD_POINTS + 1],
            }
        )
    # F165 (fix round 9, §11.41 as the founder reads it): a presenting agent always shows its card: the key figure (or
    # a whole sentence) as the headline and 2-3 short whole-sentence points of its own. Only reading the card out word
    # for word is wrong (`in_other_words` frames what is said), never the card itself. F158: whole sentences, never
    # "…"; the headline is never a fragment or raw markdown.
    figure_lines = [f"{f['label']}: {format_figure(f['value'], f['unit'])}" for f in figures]
    short = [card_point(s) for s in said]
    short = [s for s in short if s]
    if figure_lines:
        headline = figure_lines[0]
    elif short:
        headline = short.pop(0)
    else:
        headline = str(getattr(agent, "name", ""))
    points: list[str] = []
    for sentence in short:
        if len(points) >= MAX_CARD_POINTS:
            break
        if repeats(sentence, points) or repeats(sentence, [headline]):
            continue  # F120: never the same point twice, in other words or any case
        points.append(sentence)
    for line in figure_lines[1:]:  # a figure line where the sentences give fewer than two points
        if len(points) >= 2:
            break
        if not repeats(line, points):
            points.append(line)
    if not points and headline == str(getattr(agent, "name", "")):
        return None
    return gate.card(
        {
            "speaker": getattr(agent, "type", ""),
            "title": getattr(agent, "name", ""),
            "headline": headline,
            "key": figures[0] if figures else None,
            "figures": figures,
            "source": source,
            "points": points[:MAX_CARD_POINTS],
        }
    )


CARD_POINT_WORDS = 14  # F165: a card point is short: a longer sentence is cut back to its main clause
_CLAUSE_BREAK = re.compile(
    r",\s+(?:so|because|which|while|but|and|as|since|although)\s+|;\s+|\s+[\u2013\u2014]\s+|\s+because\s+"
)


def card_point(sentence: str) -> str:
    """F165: a short whole sentence for the card: the sentence itself, or for a long one its main clause (never cut
    with "…", never fewer than four words)."""
    text = re.sub(r"\s+", " ", str(sentence or "")).strip()
    if not text:
        return ""
    if len(text.split()) <= CARD_POINT_WORDS:
        return text
    match = _CLAUSE_BREAK.search(text)
    if match is not None:
        head = text[: match.start()].rstrip(" ,;:")
        if len(head.split()) >= 4:
            return head + "."
    return text


_LEADS = ("What stands out is that", "On top of that,", "And")


def _lower_lead(sentence: str, context: str) -> str:
    """The sentence with its first word in lower case, unless that word is a name (capitalised elsewhere in
    `context`, or with capitals inside it, or "I")."""
    first = sentence.split(" ", 1)[0]
    word = re.sub(r"\W", "", first)
    if (
        not word
        or word == "I"
        or word[1:] != word[1:].lower()
        or re.search(rf"(?<![.!?]\s)(?<!^)\b{re.escape(word)}\b", context)
    ):
        return sentence
    return sentence[:1].lower() + sentence[1:]


def in_other_words(sentences: list[str], card: dict[str, Any] | None, context: str = "") -> list[str]:
    """F165 (§11.41): what the agent says while its card is shown explains the points; it never reads a card line out
    word for word. A sentence that is a card line as it stands is said framed ("What stands out is that …")."""
    if not card:
        return list(sentences)
    shown = {_card_key(x) for x in [card.get("headline") or "", *(card.get("points") or [])] if x}
    out: list[str] = []
    framed = 0
    for sentence in sentences:
        if _card_key(sentence) in shown and not gate.caveat(sentence) and not gate.is_app_line(sentence):
            lead = _LEADS[min(framed, len(_LEADS) - 1)]
            framed += 1
            sentence = f"{lead} {_lower_lead(sentence, context)}"
        out.append(sentence)
    return out


_FRAMED = re.compile(r"(^|(?<=[.!?]\s))(?:What stands out is that|On top of that,|And) (\w)")


def unframed(text: str) -> str:
    """The agent's own sentences without the framing `in_other_words` put in front of them."""
    return _FRAMED.sub(lambda m: m.group(1) + m.group(2).upper(), str(text or ""))


def _card_key(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", str(text).lower()))


_CAVEAT_KEY = _card_key(gate.COSTS_ONLY)


def reads_card(spoken: str, card: dict[str, Any] | None) -> bool:
    """Is a card line said word for word (a whole sentence of what is said is that line)?"""
    if not card:
        return False
    shown = {_card_key(x) for x in [card.get("headline") or "", *(card.get("points") or [])] if x}
    sentences = [s for s in re.split(r"(?<=[.!?])\s+", spoken) if s.strip()]
    # the app's own caveat (F120), shown and said once, is no card read out
    return any(_card_key(s) in shown for s in sentences if not gate.is_app_line(s) and _card_key(s) != _CAVEAT_KEY)


def format_figure(value: Any, unit: str) -> str:
    """A card figure as the engine gave it: money with its currency, months, a percentage, else the value."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if unit in ("USD", "EUR", "GBP", "INR", "AED") or (len(unit) == 3 and unit.isupper()):
        return format_money(number, unit)
    if unit in ("months", "month"):
        return f"{number:.1f} months"
    if unit in ("%", "percent"):
        return f"{number:.1f}%"
    return f"{number:g} {unit}".strip()


def reporters(result: Any) -> list[Any]:
    """The agents who report, in the findings-round order (§4), each with something to say."""
    agents = [a for a in getattr(result, "agents", []) or [] if a.status == "done" and a.type not in NOT_REPORTING]
    seats = role_cards.seat_order([a.type for a in agents])  # §4: Librarian, Financial Analyst, Market Scout, others
    return sorted((a for a in agents if finding(a)), key=lambda a: seats.index(a.type))


def _currency(result: Any) -> str:
    frame = getattr(result, "decision_frame", None)
    return getattr(frame, "currency", None) or "USD"


# --- §2 the charter, §4 the agenda: fixed phases, the Advisor announces each in one short line ---------------------
DEPTHS = {"quick": "Quick, about 5 minutes of talk", "thorough": "Thorough, about 15 minutes of talk"}
DONE_WHEN = "the options with their cost and runway effect, a recommendation, and your decision, or we park it"
WAIT_OPTION = "Wait"
DECIDE_ASK = "Would you like to decide, ask more, or park it?"
_ONE_WAY_TYPES = {"new_office", "hire", "fundraise"}


def after_objective(opening: str) -> str:
    """Her opening without its first sentence, "Our objective: Should we …?" (B4b: never asked twice)."""
    return re.sub(r"^Our objective: [^?]*\?\s+(?=\S)", "", opening)


@dataclass(frozen=True)
class Charter:
    """Set by the Advisor when the meeting opens, shown on screen (§2). She uses it to bring talk back on track."""

    objective: str
    decision_type: str  # "one-way door" | "two-way door"
    done_when: str
    time_box: str
    depth: str
    constraints: tuple[str, ...] = ()

    def opening(self, owner: str) -> str:
        """§4 phase 1: the charter in two sentences, then the floor to the team."""
        who = owner or "You"
        asks = "have" if who == "You" else "has"
        return (
            f"Our objective: {self.objective.rstrip('?')}? It's a {self.decision_type}, and we're done when we have "
            f"the options with their cost and runway effect, and a recommendation. {who} {asks} this question. "
            "Let's hear from each of you."
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "objective": self.objective,
            "decision_type": self.decision_type,
            "done_when": self.done_when,
            "time_box": self.time_box,
            "depth": self.depth,
            "constraints": list(self.constraints),
        }


def door(reversibility: str | None, decision_type: str | None, objective: str = "") -> str:
    """One-way or two-way door: the planner's reversibility, else the decision type (an office, a hire, a raise).
    B3-fix2 item 9 (15 Dec evening: "It's a one-way door" said, "two-way door" on the charter): with no frame yet the
    type is read from the question itself, as the frame reads it, so the opening and the charter always agree."""
    if reversibility in ("one_way", "two_way"):
        return "one-way door" if reversibility == "one_way" else "two-way door"
    if not decision_type and objective.strip():
        from app.agents.decision_frame import classify_decision

        decision_type = classify_decision(objective)
    return "one-way door" if decision_type in _ONE_WAY_TYPES else "two-way door"


def charter(objective: str, plan: Any = None, frame: Any = None, depth: str = "quick") -> Charter:
    depth = depth if depth in DEPTHS else "quick"
    goals = [str(getattr(g, "goal", g)) for g in (getattr(frame, "goals", None) or [])]
    return Charter(
        objective=objective.strip() or "the decision",
        decision_type=door(getattr(plan, "reversibility", None), getattr(frame, "type", None), objective),
        done_when=DONE_WHEN,
        time_box=DEPTHS[depth],
        depth=depth,
        constraints=tuple(goals[:3]),
    )


def _options(frame: Any) -> list[Any]:
    return list(getattr(frame, "options", None) or [])


def option_line(option: Any, currency: str) -> str:
    """ "Small office: $5,000.00 up front and $3,000.00 a month, runway down 0.5 months" (engine figures only).
    B4-fix2 F24: an option with no price says so, never "no new cost, runway unchanged"."""
    if not getattr(option, "modelled", True):
        return f"{option.name}: {NOT_PRICED}"
    cost = cost_phrase(float(option.one_off or 0), float(option.monthly or 0), lambda v: format_money(v, currency))
    months = getattr(option, "runway_change_months", None)
    if months is None or abs(months) < 0.05:
        runway = "runway unchanged"
    else:
        runway = f"runway {'down' if months < 0 else 'up'} {abs(months):.1f} months"
    return f"{option.name}: {cost}, {runway}"


def option_said(option: Any, currency: str) -> str:
    """B4-fix3 F24 (31 Dec: "Hire 1 as asked: $11,423.62 a month"): an option as she says it, rounded, never cents."""
    if not getattr(option, "modelled", True):
        return f"{option.name}: {NOT_PRICED}"
    return f"{option.name}: {_cost_words(option, currency)}, {option_line(option, currency).rpartition(', ')[2]}"


def options_lines(result: Any) -> list[Line]:
    """§4 phase 4: 2-4 options, always including "wait / do nothing", each with cost and runway effect."""
    frame = getattr(result, "decision_frame", None)
    currency = _currency(result)
    named = _options(frame)[:3]
    leading = leading_option(result)
    if leading is not None and leading not in named:
        named = [*named[:2], leading]  # F133: the option she will recommend is always among the options said
    parts = [option_said(o, currency) for o in named]
    if not any(re.match(r"(?i)^(wait|do nothing|do not hire|hold|not now)", o.name) for o in named):
        parts.append(f"{WAIT_OPTION}, or do nothing: no new cost, runway unchanged")
    text = "The options. " + "; ".join(parts) + "."
    return [Line(HOST, text, "options", _said(text, currency))]


def _assumptions(result: Any) -> list[str]:
    frame = getattr(result, "decision_frame", None)
    model = getattr(frame, "cost_model", None)
    items = [i for i in (getattr(model, "items", None) or []) if getattr(i, "basis", "") != "founder"]
    names = [str(getattr(i, "name", "")).strip().lower() for i in items if getattr(i, "name", "")]
    return names[:2]


def confidence(result: Any) -> str:
    """low / medium / high, from code: unverified figures are low, open assumptions medium, else high."""
    state = getattr(getattr(result, "verification", None), "state", "verified")
    if state == "not_verified":
        return "low"
    if getattr(result, "assumptions_to_confirm", 0) or _assumptions(result):
        return "medium"
    return "high"


def leading_option(result: Any) -> Any | None:
    frame = getattr(result, "decision_frame", None)
    options = _options(frame)
    if not options:
        return None
    return next((o for o in options if o.name == getattr(frame, "default_option", None)), options[0])


def recommendation_line(result: Any) -> Line | None:
    """§4 phase 6: the leading option, the confidence, and the assumptions to confirm."""
    leading = leading_option(result)
    if leading is None:
        return None
    assumed = _assumptions(result)
    confirm = f" Assumptions to confirm: {' and '.join(assumed)}." if assumed else " Check the figures on screen."
    open_ = [o for o in result.decision_frame.options if not o.modelled and o.name != leading.name]
    if open_ and getattr(leading, "modelled", True):  # B4-fix2 F24: never a "no" just because nothing else has a price
        confirm = f" The other option{'s are' if len(open_) > 1 else ' is'} {NOT_PRICED}, so this can change.{confirm}"
    text = f"My recommendation is {leading.name}, with {confidence(result)} confidence.{confirm}"
    return Line(HOST, text, "recommendation", text)


_RISK = re.compile(r"\b(risk\w*|fail\w*|unproven|rising|cost\w* more|delay\w*|slow\w*|nobody|lose|limit\w*)\b", re.I)


def pre_mortem(result: Any, people: list[Any], said: set[str], currency: str) -> list[Line]:
    """§4 phase 5 (Thorough only): one line each from the two most relevant agents, from their own words."""
    advocate = next(
        (a for a in getattr(result, "agents", []) or [] if a.type == "devils_advocate" and a.status == "done"), None
    )
    pool = [a for a in [advocate, *people] if a is not None]
    lines: list[Line] = [Line(HOST, "Pre-mortem: imagine it failed in a year. Why?", "phase")]
    for agent in pool:
        rest = [s for s in statements(agent) if s not in said]
        why = next((s for s in rest if _RISK.search(s)), None)
        if why is None:
            continue
        said.add(why)
        lines.append(Line(agent.type, why, "pre_mortem", _said(why, currency)))
        if len(lines) == 3:
            break
    return lines if len(lines) > 1 else []


def meeting_lines(
    result: Any,
    *,
    challenge: bool = True,
    owner: str = "",
    objective: str = "",
    depth: str = "quick",
    plan: Any = None,
    open_line: bool = True,
) -> list[Line]:
    """The agenda for a finished decision run with two or more agents reporting (§4): open, findings round, challenge,
    options, pre-mortem (Thorough), recommendation, decide. Code's words; each agent's lines are its own. [] when it
    is not a meeting."""
    frame = getattr(result, "decision_frame", None)
    if getattr(result, "status", "done") != "done" or frame is None:
        return []
    people = reporters(result)
    seated = [a for a in getattr(result, "agents", []) or [] if a.type not in SEATED_NOT_REPORTING]
    if len(people) < 2 and len({a.type for a in seated}) < 2:
        return []  # F129: two or more at the table always get the round, even when none has a finding
    currency = _currency(result)
    lines: list[Line] = []
    if open_line:
        the_charter = charter(objective or getattr(frame, "subject", "") or "", plan, frame, depth)
        lines.append(Line(HOST, the_charter.opening(owner), "open"))
    said: set[str] = set()
    for i, agent in enumerate(people):
        call = f"{agent.name}, what do we know?" if i == 0 else f"{agent.name}?"
        lines.append(Line(HOST, call, "call"))
        report = " ".join(finding(agent, currency))
        said.update(finding(agent, currency))
        lines.append(Line(agent.type, report, "report", _said(report, currency)))
    if challenge:
        lines.extend(challenge_round(result, people, currency))
    lines.extend(options_lines(result))
    if depth == "thorough":
        lines.extend(pre_mortem(result, people, said, currency))
    recommendation = recommendation_line(result)
    if recommendation is not None:
        lines.append(recommendation)
    lines.append(Line(HOST, DECIDE_ASK, "decide", DECIDE_ASK))
    return lines


def challenge_round(result: Any, people: list[Any], currency: str = "USD") -> list[Line]:
    """§4 phase 3: Devil's Advocate challenges the leading option, the owning agent replies once, the Advisor
    notes it."""
    advocate = next(
        (a for a in getattr(result, "agents", []) or [] if a.type == "devils_advocate" and a.status == "done"), None
    )
    said = statements(advocate) if advocate is not None else []
    if not said or not people:
        return []
    challenge = said[0]
    team = [a.type for a in people]
    owner_type = owner_of(challenge, team) or team[0]
    owner = next(a for a in people if a.type == owner_type)
    spoken_already = set(finding(owner, currency))
    rest = [s for s in statements(owner) if s not in spoken_already]
    reply = next((s for s in rest if _REPLY_HINT.search(s)), rest[0] if rest else CHALLENGE_REPLY)
    return [
        Line(HOST, "Now the challenge. Devil's Advocate?", "call"),
        Line("devils_advocate", challenge, "challenge", _said(challenge, currency)),
        Line(HOST, f"{owner.name}, your reply?", "call"),
        Line(owner.type, reply, "reply", _said(reply, currency)),
        Line(HOST, "Noted. That risk goes on the open points.", "note"),
    ]


def solo_speaker(result: Any) -> str | None:
    """A decision answered by one agent alone: that agent gives the answer, in its own voice (R5)."""
    done = [a for a in getattr(result, "agents", []) or [] if a.status == "done" and a.type not in NOT_REPORTING]
    everyone = [a for a in getattr(result, "agents", []) or [] if a.type not in (HOST, "planner", "verifier")]
    if len(done) == 1 and len(everyone) == 1:
        return str(done[0].type)
    return None


_CENTS = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)\.\d{2}\b")


def spoken_point(sentence: str, currency: str = "USD") -> str:
    """B3-fix3 item 4d (16 Dec, local: the close summary flagged "card read out"): a sentence of the team's own (a
    finding, "My proposal…") as said in her summary: its first sentence, no asides in brackets, the figures said the
    spoken way, and no figure with cents left ("$32,347.24" is never said). The card keeps the exact figures."""
    text = re.sub(r"\s*\([^)]*\)", "", sentence).split(";")[0].strip()
    first = re.split(r"(?<=[.!?])\s+", text)[0].strip().rstrip(" .!?:")
    first = _CENTS.sub(lambda m: f"{round(float(m.group(0).replace(',', ''))):,}", spoken_text(first, currency))
    return f"{first}."


# B3-fix4 A2 (17 Dec, qwen3:8b): the close said "Nothing major is left open." while Market Scout had said "your vault
# has no market data for this decision" and the Financial Analyst "the cost of this is not modelled yet". What the team
# could not answer is open, with the agent it belongs to: (what it says, the open item as said).
_GAPS = (
    (re.compile(r"\bcosts?\b[^.]{0,40}\bnot (?:modelled|costed|known)\b|\bnot (?:modelled|costed|priced) yet\b", re.I),
     "the costs"),
    (re.compile(r"\bno market data\b|\bno data on (?:the )?market\b", re.I), "the market data"),
    (re.compile(r"\bno (?:\w+ ){0,2}data\b|\bnot enough (?:data|information)\b", re.I), "the missing data"),
)  # fmt: skip
_NO_GAP = {"librarian", "devils_advocate"}  # "Nothing on record yet" is a finding: nothing was decided before


def open_items(result: Any) -> list[tuple[str, str]]:
    """B3-fix4 A2: the run's open items, each with its owner: (agent type, item), "the costs" first. Missing data and
    unmodelled costs from what the agents said (code-written lines), options not costed, unverified or assumed
    figures. Empty when nothing is open."""
    items: list[tuple[str, str]] = []
    for agent in getattr(result, "agents", []) or []:
        if agent.status != "done" or agent.type in NOT_REPORTING or agent.type in _NO_GAP:
            continue
        text = " ".join(statements(agent)) or str(getattr(agent, "text", "") or "")
        for gap, item in _GAPS:
            if gap.search(text):
                items.append((str(agent.type), item))
                break
    team = [str(a.type) for a in getattr(result, "agents", []) or []]
    money = "financial_analyst" if "financial_analyst" in team else (team[0] if team else HOST)
    leading = leading_option(result)
    if leading is not None and not getattr(leading, "modelled", True):
        items.append((money, "the costs"))
    state = getattr(getattr(result, "verification", None), "state", "verified")
    if state == "not_verified":
        items.append((money, "the unverified figures"))
    elif getattr(result, "assumptions_to_confirm", 0):
        items.append((money, "the cost assumptions"))
    seen: set[str] = set()
    out = []
    for owner, item in items:
        if item not in seen:
            seen.add(item)
            out.append((owner, item))
    return sorted(out, key=lambda x: x[1] != "the costs")[:3]


def _for(owner: str) -> str:
    return first_name(owner) or name_of(owner)


def still_open_line(items: list[tuple[str, str]]) -> str:
    """ "Still open: the costs for George, and the market data for Leo." (one sentence; "" when none)."""
    if not items:
        return ""
    said = [f"{item} for {_for(owner)}" for owner, item in items]
    joined = said[0] if len(said) == 1 else f"{', '.join(said[:-1])}, and {said[-1]}"
    return f"Still open: {joined}."


def closing_summary(result: Any) -> list[str]:
    """§7: a 2-3 sentence summary from code (what was found, the leading option, what is still open), then up to
    three next actions with owners."""
    spoken = summarise(result)
    proposal = next((s for s in spoken.lead if s.startswith("My proposal")), "")
    findings = [
        s
        for s in spoken.lead
        if not s.startswith(("My proposal", "The trade-off", "Part of this", "The costs are", "One warning"))
        and is_finding(s)  # B4-fix6 F48: never a fallback line as what the team found
        and len(_words(s)) >= 4  # F125: a bare "OK." from the model is not a finding to sum up
    ]
    lines: list[str] = []
    leading = leading_option(result)
    costliest = _costliest(result, leading)
    if leading is not None:
        # B3-fix item 8: the leading option first, with its own figures; the full office only as the costliest
        lines.append(f"The leading option is {leading.name}{_option_words(leading, _currency(result))}.")
        if costliest is not None:
            lines.append(f"{_the(costliest.name)} is the costliest, at {_cost_words(costliest, _currency(result))}.")
    currency = _currency(result)
    gaps = [(o, i) for o, i in open_items(result) if i in ("the costs", "the market data", "the missing data")]
    findings = [f for f in findings if not any(gap.search(f) for gap, _i in _GAPS)]  # said once, as "Still open"
    if findings and costliest is None and not _full_finding(findings[0], result):
        found = spoken_point(findings[0], currency)
        lines.insert(0, f"The team found that {in_a_sentence(found)}")
    if leading is None and proposal:
        lines.append(spoken_point(proposal, currency))
    state = getattr(getattr(result, "verification", None), "state", "verified")
    if gaps:
        lines.append(still_open_line(gaps))  # B3-fix4 A2: what the team could not answer, with its owners
    elif state == "not_verified":
        lines.append(STILL_OPEN_UNVERIFIED)
    elif getattr(result, "assumptions_to_confirm", 0):
        lines.append(STILL_OPEN_ASSUMED)
    else:
        lines.append(STILL_OPEN_NOTHING)
    return [*lines[:3], next_actions(result)]


def memory_figures(result: Any) -> str:
    """B3-fix items 11, 12: the figures of a memory answer, the leading option first and the full office only as the
    costliest: "the leading option, Travel-led pilot, would cost about 3 thousand dollars a month, which shortens your
    runway by about a week. The full office is the costliest, at …." ("" when no option is costed)."""
    leading = leading_option(result)
    if leading is None or not getattr(leading, "modelled", True):
        return ""
    currency = _currency(result)
    months = getattr(leading, "runway_change_months", None)
    text = f"the leading option, {leading.name}, would cost {_cost_words(leading, currency)}{_runway_words(months)}."
    costliest = _costliest(result, leading)
    if costliest is not None:
        text += f" {_the(costliest.name)} is the costliest, at {_cost_words(costliest, currency)}."
    return text


def spoken_options(result: Any) -> str:
    """B3-fix2 item 13: the Financial Analyst's finding as said: "The travel-led pilot is about 3 thousand dollars a
    month, which shortens your runway by about a week; the full office is 30 thousand dollars up front and around 32
    thousand dollars a month." (code's figures, rounded; "" when no option is costed)."""
    leading = leading_option(result)
    if leading is None or not getattr(leading, "modelled", True):
        return ""
    currency = _currency(result)
    months = getattr(leading, "runway_change_months", None)
    name = leading.name if leading.name[:1].isupper() and not leading.name.startswith("Full ") else _the(leading.name)
    said = f"{_cost_words(leading, currency)}{_runway_words(months)}"
    is_action = _lead_name(name) == name and not name.startswith("The ")  # "Do not hire now: no new cost"
    text = f"{_lead_name(name)}{':' if is_action else ' is'} {said}"
    costliest = _costliest(result, leading)
    if costliest is not None:
        full = _the(costliest.name)
        text += f"; {full[0].lower()}{full[1:]} is {_cost_words(costliest, currency)}"
    return text + "."


def options_so_far(result: Any) -> str:
    """B3-fix3 item 3 (16 Dec: "What are our options so far?" in a meeting got "Let me check the numbers." and a
    lookup): the options of this meeting, the leading one first, each with the code's figures rounded ("" when none)."""
    options = _options(getattr(result, "decision_frame", None))
    if not options:
        return ""
    leading = leading_option(result)
    rest = [o for o in options if leading is None or o.name != leading.name]
    rest.sort(key=lambda o: (bool(getattr(o, "is_full", False)), float(o.one_off or 0) + 12 * float(o.monthly or 0)))
    ordered = [o for o in [leading, *rest] if o is not None]
    currency = _currency(result)

    def said(option: Any, first: bool) -> str:
        name = _lead_name(option.name) if first or option.name.startswith("Full ") else option.name
        if not first:
            name = f"{name[0].lower()}{name[1:]}"
        if not getattr(option, "modelled", True):
            return f"{name}, {NOT_PRICED}"
        return f"{name}, {_cost_words(option, currency)}{_runway_words(getattr(option, 'runway_change_months', None))}"

    words = {1: "one option", 2: "two options", 3: "three options", 4: "four options", 5: "five options"}
    head = f"So far we have {words.get(len(ordered), f'{len(ordered)} options')}. "
    lead = f"{said(ordered[0], True)}; the team leans towards it."
    others = [said(o, False) for o in ordered[1:]]
    if len(others) > 1:
        others = [*others[:-1], f"and {others[-1]}"]
    return head + lead + (f" Then {'; '.join(others)}." if others else "")


def price_said(option: Any, currency: str) -> str:
    """An option's cost the spoken way ("about 11 thousand dollars a month"), or "not priced yet"."""
    return _cost_words(option, currency) if getattr(option, "modelled", True) else NOT_PRICED


def _lead_name(name: str) -> str:
    """ "Travel-led pilot" said as "The travel-led pilot" (an option's name reads as a thing, not a title)."""
    if name.startswith("The ") or re.match(r"(?:Do not|Don't|Hire|Wait|Keep|Change|Cut|Add|Launch|Raise)\b", name):
        return name  # a name that is an action takes no "the" (B4-fix2 F24: "The do not hire now")
    return f"The {name[0].lower()}{name[1:]}"


def _option_words(option: Any, currency: str) -> str:
    """B3-fix item 8: ": about 3 thousand dollars a month, which shortens your runway by about a week" (code's figures,
    said the spoken way), or "" when the option is not modelled."""
    if not getattr(option, "modelled", True):
        return ""
    months = getattr(option, "runway_change_months", None)
    return f": {_cost_words(option, currency)}{_runway_words(months)}"


def _costliest(result: Any, leading: Any) -> Any | None:
    """B3-fix item 8: the full option (or else the dearest modelled one), when it is not the leading option."""
    options = [o for o in _options(getattr(result, "decision_frame", None)) if getattr(o, "modelled", True)]
    if leading is None or len(options) < 2:
        return None
    full = next((o for o in options if getattr(o, "is_full", False)), None)
    if full is None:
        full = max(options, key=lambda o: float(o.one_off or 0) + 12 * float(o.monthly or 0))
    return None if full.name == leading.name else full


def _full_finding(sentence: str, result: Any) -> bool:
    leading = leading_option(result)
    full = _costliest(result, leading)
    return full is not None and full.name.lower() in sentence.lower()


def _the(name: str) -> str:
    """ "Full office" is said as "The full office"; any other name as it is written."""
    return f"The {name[0].lower()}{name[1:]}" if name.startswith("Full ") else name


def next_actions(result: Any) -> str:
    """§7: up to three next actions with owners ("Confirm the rent quote: you; review in 30 days: me")."""
    actions: list[str] = []
    assumed = _assumptions(result)
    if assumed:
        actions.append(f"confirm the {assumed[0]}: you")
    state = getattr(getattr(result, "verification", None), "state", "verified")
    if state == "not_verified":
        actions.append("check the unverified figures on screen: you")
    review = "I'll put a review in 30 days."  # B4-fix6 F49: was "Next: review in 30 days: me."
    return f"Next: {'; '.join(actions[:2])}. {review}" if actions else review


def focus_line(topic: str, agent: str | None) -> str:
    """After about four one-to-one turns, or an off-topic turn (brief item 2)."""
    who = f"the {name_of(agent)}" if agent and "advocate" not in agent else name_of(agent) if agent else "the team"
    subject = topic.strip().rstrip(".?") or "the decision"
    # B3-fix item 8: the topic, never one option of it ("the full Dubai office" while the pilot leads)
    subject = re.sub(r"(?i)^(?:(?:the|a|an)\s+)?full\s+", "the ", subject)
    if re.match(r"(?i)^(a|an)\s", subject):
        subject = "the " + subject.split(" ", 1)[1]
    return f"Let's stay focused on {subject}. Anything else you'd like to ask {who} before we move on?"


def hand_over(agent: str) -> str:
    """The founder's interruption goes to the Advisor first; she hands it to its owner (brief item 2)."""
    name = name_of(agent)
    return f"That's one for {name}." if "advocate" in agent else f"That's one for the {name}."


# --- MEETING_SPEC §11: dialogue, raised hands, concurrence before conclusions --------------------------------------
_FOLLOW_HINT = re.compile(r"\b(if|unless|depends?|assum\w+|provided)\b", re.I)
_LABEL = re.compile(r"\((?:assumption, confirm|[^)]*\bassum\w*[^)]*)\)", re.I)
_FIGURE_ROW = re.compile(r"^[^:]{1,60}:\s*[-\u2212]?[$\u20ac\u00a3]?\s*[\d,.]+(?:\s*\w+){0,3}\W*$")


def what_would_change(sentence: str) -> bool:
    """B3-fix2 item 14 (15 Dec: "Market Scout, what would change that?" -> "Rent or desk (assumption, confirm):
    $5,000.00."): the answer to her follow-up says what would change the finding, in words: never a figure row of the
    card, and an "(assumption, confirm)" label is no "assume"."""
    words = _LABEL.sub("", sentence).strip()
    if _FIGURE_ROW.match(words) or len(re.findall(r"[A-Za-z]{2,}", words)) < 5:
        return False
    return bool(_FOLLOW_HINT.search(words))


_DISCLAIMER = re.compile(r"\b(not (?:legal|tax|financial) advice|cloud is off|vault only|qualified adviser)\b", re.I)
ANYTHING_TO_ADD = "Anything to add before I sum up?"
CONCUR_ASK = "Do you agree with the findings, or should we look into something?"
NOTHING_TO_ADD = ("Nothing to add.", "Nothing more from me.", "No, that covers it.", "Nothing further.", "All said.")
FOLLOW_UP = "{name}, what would change that?"
LOOK_AT_THAT = "Let me look at that\u2026"  # §11.1: the floor holder's instant acknowledgement
CLOSE_OPEN = "Thanks, let's close. I'll sum up and ask a couple of quick questions first."  # §11.11
WELCOME_BACK = "Welcome back."  # §11.13
PICK_UP = "Shall we pick up from the options?"


def you_had_a_point(agent: str) -> str:
    return f"{name_of(agent)}, you had a point?"


def hand_over_to(agent: str) -> str:
    """§11.16 (F80): every talk-to request, in any phrasing and from any state: "Sure, I'll hand over to <agent>." """
    from app.conversation.agree import the

    return f"Sure, I'll hand over to {the(name_of(agent))}."


BACK_AT_TABLE = "Everyone's back at the table."  # §11.15: "bring the others back", no re-introductions
ALL_SEATED = "Everyone's already at the table."
# §11.15: "Bring the others back", "I want the other members here", "get the entire team in", "I want other members in
# the board room": restore the members missing from the table.
BRING_BACK = re.compile(
    r"\b(?:bring|get|call|have|want|need|put|let)\b.{0,25}?\b(?:(?:all\s+)?(?:the\s+)?others?|other\s+"
    r"(?:members|agents|advisors|people)|everyone|everybody|(?:the\s+)?(?:entire|whole|full|rest\s+of\s+the)\s+team|"
    r"all\s+(?:the\s+)?(?:members|agents|advisors)|the\s+team)\b.{0,25}?\b(?:back|in|here|boardroom|board\s+room|room|"
    r"table|to\s+join|join(?:\s+us)?)\b",
    re.I,
)
SEAT_CHANGE = re.compile(
    r"^(?:(?:ok(?:ay)?|so|and|please|also)[,\s]+)*(?:can you\s+|could you\s+|let's\s+)?(?P<act>add|bring in|invite|"
    r"drop|remove|dismiss|let go of)\s+(?:the\s+|our\s+)?(?P<who>[^.!?,]+?)(?:\s+(?:to|from)\s+(?:the\s+)?"
    r"(?:meeting|table|team|boardroom|board room))?[\s.!?]*$",
    re.I,
)


def would_like_to_ask(owner: str, agent: str) -> str:
    """§11.5: the owner taps a face during the meeting: "Sreedhar would like to ask the Librarian…"."""
    from app.conversation.agree import the

    return f"{owner or 'You'} would like to ask {the(name_of(agent))}\u2026"


def agenda_lines(
    result: Any,
    *,
    challenge: bool = True,
    owner: str = "",
    objective: str = "",
    depth: str = "quick",
    plan: Any = None,
    open_line: bool = True,
) -> list[Line]:
    """§11 agenda up to the owner's concurrence: open, findings round (one follow-up where it helps, raised hands
    served when the current speaker finishes), the challenge, "Anything to add before I sum up?", then the owner's
    "Do you agree with the findings…?". The options and the recommendation come after the owner's answer
    (`conclusion_lines`). [] when it is not a meeting."""
    frame = getattr(result, "decision_frame", None)
    if getattr(result, "status", "done") != "done" or frame is None:
        return []
    people = reporters(result)
    # B4-fix2 F22 (29 Dec): two agents at the table make a round, whether or not each has a finding: a seat with nothing
    # to present says why, and the round ends on her question (before: a summary, a promise, and then nothing)
    if len(people) + len(silent_seats(result, people, challenged=False)) < 2:
        return []
    currency = _currency(result)
    lines: list[Line] = []
    if open_line:
        the_charter = charter(objective or getattr(frame, "subject", "") or "", plan, frame, depth)
        lines.append(Line(HOST, the_charter.opening(owner), "open"))
    said: set[str] = set()
    for agent in people:
        said.update(finding(agent, currency))
    advocate = next(
        (a for a in getattr(result, "agents", []) or [] if a.type == "devils_advocate" and a.status == "done"), None
    )
    challenged = statements(advocate) if advocate is not None and challenge else []
    team = [a.type for a in people]
    target = (owner_of(challenged[0], team) or team[0]) if challenged and team else None
    followed = False
    reported: list[str] = []  # F120: a sentence an earlier agent reported is never said again by the next one
    for i, agent in enumerate(people):
        call = f"{agent.name}, what do we know?" if i == 0 else f"{agent.name}?"
        lines.append(Line(HOST, call, "call"))
        own = [x for x in finding(agent, currency) if not repeats(x, reported)]
        reported.extend(finding(agent, currency))
        report = " ".join(own) or nothing_because(agent)
        hand = "devils_advocate" if agent.type == target else None
        if hand is not None and repeats(challenged[0], reported):
            hand = target = None  # F120: its challenge was already said: it speaks in the round instead (F129)
        card = presenter_card(agent, report)
        if own:  # F165: the card lists the points; the agent explains them in other words, never reads them out
            report = " ".join(in_other_words(own, card, str(getattr(agent, "text", "") or "")))
        spoken = _said(report, currency)
        if agent.type == "financial_analyst" and own:
            # B3-fix2 item 13 (15 Dec: George read his card out, "$30,000.00 … $32,347.24 a month (assumption,
            # confirm) … -1.06 months in the low case"): said, the proposed option first, in rounded figures from the
            # engine; the full office only as the full model. The screen and the card keep the exact figures.
            spoken = spoken_options(result) or spoken
        lines.append(Line(agent.type, report, "report", spoken, hand=hand, card=card))
        rest = [s for s in statements(agent) if not repeats(s, said) and not _DISCLAIMER.search(s)]
        why = next((s for s in rest if what_would_change(s)), None)
        if why is not None and not followed and hand is None:
            # §11.5: one short follow-up question to that speaker, where it helps the objective.
            followed = True
            said.add(why)
            lines.append(Line(HOST, FOLLOW_UP.format(name=agent.name), "follow_up"))
            lines.append(Line(agent.type, why, "follow_answer", _said(why, currency)))
        if hand is not None:
            # The raised hand gets the floor when the current speaker finishes: the challenge, its reply, noted.
            lines.extend(_hand_challenge(agent, challenged[0], said, currency))
    # F129: every seated agent speaks in the round: one with nothing to present says in one line why.
    for agent in silent_seats(result, people, challenged=bool(target)):
        lines.append(Line(HOST, f"{agent.name}?", "call"))
        if agent.type == "devils_advocate" and challenged and not team:  # nobody to challenge: its point stands alone
            lines.append(Line(agent.type, challenged[0], "report", _said(challenged[0], currency)))
        else:
            lines.append(Line(agent.type, nothing_because(agent), "nothing"))
    lines.append(Line(HOST, ANYTHING_TO_ADD, "phase"))
    quiet = 0
    for agent in people:
        # F147: "<Agent>, you had a point?" only for a point not already made by anyone at the table (in other words or
        # by its figure); otherwise no hand goes up and the agent says it has nothing to add.
        heard = [*said, *(line.text for line in lines if line.speaker != HOST)]
        new = [
            s
            for s in statements(agent)
            if new_point(s, heard) and not _DISCLAIMER.search(s) and not borrowed_point(s, agent, people)
        ]
        if new:
            said.add(new[0])
            lines.append(Line(HOST, you_had_a_point(agent.type), "give", hand=agent.type, gives=agent.type))
            lines.append(Line(agent.type, new[0], "add", _said(new[0], currency)))
        else:
            lines.append(Line(agent.type, NOTHING_TO_ADD[quiet % len(NOTHING_TO_ADD)], "nothing"))
            quiet += 1
    lines.append(Line(HOST, CONCUR_ASK, "concur", CONCUR_ASK))
    # A hand goes up while the line before its turn is heard, so the owner sees it raised before she gives the floor.
    for i, line in enumerate(lines):
        if line.kind == "give" and line.hand and i > 0 and lines[i - 1].hand is None:
            lines[i - 1] = replace(lines[i - 1], hand=line.hand)
            lines[i] = replace(line, hand=None)
    return lines


SEATED_NOT_REPORTING = {HOST, "planner", "verifier", "memo_writer"}
# F129: why a seated agent has nothing to present, in its own words (code's, never a model's)
NOTHING_BECAUSE = {
    "librarian": "Nothing on record yet: no earlier decision or memo on this.",
    "prioritiser": "Nothing to rank yet; I'll weigh the options once they're on the table.",
    "devils_advocate": "No challenge from me yet; I'd want the costs confirmed first.",
    "perspective_lens": "Nothing new from me yet; I'd need to hear what your clients say.",
    "market_scout": "Nothing solid from me yet; I'd need local market data for this.",
    "financial_analyst": "No figures from me yet; I'd need the costs of this option modelled.",
    "regulatory_tax": "Nothing to flag yet; I'd need the setup and licence details.",
    "people_ops": "Nothing from me yet; I'd need the roles and salaries you have in mind.",
}
FAILED_ALONE = "I couldn't finish my answer; the model stopped part-way. Ask me again and I'll retry it."
NOTHING_FAILED = "I tried twice and couldn't finish my part, so I've nothing solid yet. Ask me again and I'll retry it."
NOTHING_NEW = "Nothing new from me beyond what I said earlier."  # F128: asked again, all its findings said
NOTHING_DEFAULT = "Nothing from me on this yet; I'd need more data to say something useful."


def silent_seats(result: Any, people: list[Any], *, challenged: bool) -> list[Any]:
    """F129: the agents seated at the table who have no finding to present (in seat order). Devil's Advocate counts
    when it has no challenge to raise."""
    reporting = {a.type for a in people}
    seated = [
        a
        for a in getattr(result, "agents", []) or []
        if a.type not in SEATED_NOT_REPORTING and a.type not in reporting
        and not (a.type == "devils_advocate" and challenged)
    ]  # fmt: skip
    seen: set[str] = set()
    seated = [a for a in seated if not (a.type in seen or seen.add(a.type))]
    order = role_cards.seat_order([a.type for a in seated])
    return sorted(seated, key=lambda a: order.index(a.type) if a.type in order else len(order))


def nothing_because(agent: Any) -> str:
    """F129: the one line a seated agent says when it has nothing to present: why, or what it would need."""
    if getattr(agent, "status", "done") != "done":
        return NOTHING_FAILED
    return NOTHING_BECAUSE.get(str(agent.type), NOTHING_DEFAULT)


def _hand_challenge(owner: Any, challenge: str, said: set[str], currency: str) -> list[Line]:
    rest = [s for s in statements(owner) if not repeats(s, said)]
    reply = next((s for s in rest if _REPLY_HINT.search(s)), rest[0] if rest else CHALLENGE_REPLY)
    said.update({challenge, reply})
    return [
        Line(HOST, you_had_a_point("devils_advocate"), "give", gives="devils_advocate"),
        Line("devils_advocate", challenge, "challenge", _said(challenge, currency)),
        Line(HOST, f"{owner.name}, your reply?", "call"),
        Line(owner.type, reply, "reply", _said(reply, currency)),
        Line(HOST, "Noted. That risk goes on the open points.", "note"),
    ]


def conclusion_lines(result: Any, *, depth: str = "quick") -> list[Line]:
    """§11.6: after the owner's answer: the options (always with "wait"), the pre-mortem (Thorough), the
    recommendation with its confidence, and "decide, ask more, or park it?"."""
    if getattr(result, "decision_frame", None) is None:
        return []
    currency = _currency(result)
    people = reporters(result)
    said = {s for a in people for s in finding(a, currency)}
    lines = list(options_lines(result))
    if depth == "thorough":
        lines.extend(pre_mortem(result, people, said, currency))
    recommendation = recommendation_line(result)
    if recommendation is not None:
        lines.append(recommendation)
    lines.append(Line(HOST, DECIDE_ASK, "decide", DECIDE_ASK))
    return lines


# B4-fix6 F48 (1 Jan evening: "Last time we found that i don't know; I'd need a note or document on it in the vault."):
# a line that says the speaker has nothing, could not finish or needs something first is no finding.
_NO_FINDING = re.compile(
    r"\bI (?:don't|do not) (?:know|have)\b|\bI'(?:d|ll) (?:need|want)\b|\bI would need\b|"
    r"\bI've (?:looked|got nothing|nothing)\b|\bI (?:couldn't|could not|can't|cannot|tried)\b|"
    r"^(?:sorry|nothing|no (?:figures|challenge|answer|data|notes?|record)\b)|"
    r"\bask me again\b|\b(?:timed out|went wrong|try again|an error|failed to (?:answer|load|finish))\b|"
    r"\b(?:found|have|has|there(?:'s| is)) nothing\b|\bnothing (?:on (?:record|file)|in the (?:vault|notes))\b",
    re.I,
)
# The words a sentence may open with that are written small inside another one; anything else may be a name
_SMALL_INSIDE = frozenset(
    ("a", "an", "the", "this", "that", "these", "those", "it", "its", "there", "we", "our", "you", "your", "they",
     "their",
     "no", "not", "most", "some", "all", "both", "each", "every", "one", "two", "three", "in", "on", "at", "by", "for",
     "with", "without", "from", "to", "if", "when", "while", "after", "before", "because", "as", "only", "about",
     "hiring",
     "opening", "waiting", "keeping", "cash", "runway", "burn", "revenue", "costs", "rent", "demand", "part-time")
)  # fmt: skip


def is_finding(sentence: str) -> bool:
    """Something the team found, as against a line that says why it has nothing (F48)."""
    said = sentence.strip().replace("\u2019", "'")
    fixed = {*NOTHING_TO_ADD, *NOTHING_BECAUSE.values(), FAILED_ALONE, NOTHING_FAILED, NOTHING_NEW, NOTHING_DEFAULT}
    return bool(said) and said not in fixed and not _NO_FINDING.search(said)


def in_a_sentence(said: str) -> str:
    """A quoted finding inside a sentence of hers: "The rent is…" -> "the rent is…"; a name keeps its capital ("People &
    Ops", "Dubai", "I")."""
    words = said.split(" ", 2)
    first = words[0].strip("\"'*_,")
    title = len(words) > 1 and (words[1] == "&" or words[1][:1].isupper())
    return said if title or first.lower() not in _SMALL_INSIDE else f"{said[:1].lower()}{said[1:]}"


def recap(result: Any) -> str:
    """§11.13: two sentences: "Welcome back. Last time we found … Shall we pick up from the options?". Nothing real
    found: the last step instead (F48)."""
    found = ""
    for agent in reporters(result):
        said = [s for s in finding(agent, _currency(result)) if is_finding(s)]
        if said:
            found = said[0].rstrip(".!")
            break
    step = "got as far as the options" if _options(getattr(result, "decision_frame", None)) else "heard from the team"
    middle = f"Last time we found that {in_a_sentence(found)}." if found else f"Last time we {step}."
    return f"{WELCOME_BACK} {middle} {PICK_UP}"


def closing_found(result: Any) -> list[str]:
    """§11.11: the summary without the next actions (they come after "memo or keep open")."""
    return closing_summary(result)[:-1]


# --- §11.45 (F127): the topic of "Let me bring in the team on …", in plain words --------------------------------------
_ASKS = re.compile(
    r"^(?:(?:so|ok(?:ay)?|well|and)[,\s]+)*(?:should|shall|can|could|do|would)\s+(?:we|i)\s+(?:be\s+)?"
    r"|^(?:is it time to|i'?m thinking (?:of|about)|i want to|i'd like to|we want to|we should|let's)\s+",
    re.I,
)
_ABOUT = re.compile(r"\b(?:decide|discuss|do|think|look at)\s+(?:about\s+|on\s+|with\s+)?(?P<what>.+)$", re.I)
_DOUBLE = {
    "cut", "stop", "plan", "run", "set", "get", "put", "shut", "quit", "drop", "ship", "swap", "let", "begin", "win",
}  # fmt: skip
_ALREADY = re.compile(r"^\w+ing\b", re.I)


def gerund(verb: str) -> str:
    """ "open" -> "opening", "hire" -> "hiring", "cut" -> "cutting"."""
    low = verb.lower()
    if low.endswith("ie"):
        return low[:-2] + "ying"
    if low.endswith("e") and not low.endswith(("ee", "ye", "oe")):
        return low[:-1] + "ing"
    if low in _DOUBLE:
        return low + low[-1] + "ing"
    return low + "ing"


def topic_words(question: str) -> str:
    """§11.45 (F127): the owner's question as a topic in plain words: "Should we open an office in Dubai?" ->
    "opening an office in Dubai"; "What should we decide about the hiring plan for Dubai?" -> "the hiring plan for
    Dubai". Never an option name or a placeholder ("A full Dubai office", "This hire"); "" when there is none."""
    text = re.split(r"(?<=[.!?])\s+", question.strip())[0].strip().rstrip("?.! ")
    if not text:
        return ""
    about = _ABOUT.search(text)
    if about is not None and re.match(r"(?i)^what\b", text):
        text = about["what"]
    else:
        asked = _ASKS.match(text)
        if asked is not None:
            rest = text[asked.end() :].strip()
            verb, _, tail = rest.partition(" ")
            text = rest if _ALREADY.match(verb) else f"{gerund(verb)} {tail}".strip()
    words = text.split()
    if words and words[0].lower() in ("a", "an", "the", "this", "that", "our", "my", "what", "how", "whether"):
        words[0] = words[0].lower()
    text = " ".join(words)
    if re.match(r"^(?:this|that|it)(?:\s+\w+)?$", text, re.I) or len(text) < 4:
        return ""
    return text if len(text) <= 70 else text[:67].rsplit(" ", 1)[0] + "…"


# --- B3 0.9 (14 Dec evening): every agent whose seat shows done is heard ----------------------------------------------
def done_agents(result: Any, *, without_finding: bool = False) -> list[str]:
    """The agents of a run whose seat shows done (status done), who report at the table, in seat order
    (`without_finding`: only those with nothing to present)."""
    done = [
        a.type
        for a in getattr(result, "agents", []) or []
        if getattr(a, "status", "") == "done" and a.type not in SEATED_NOT_REPORTING
        and not (without_finding and finding(a))
    ]  # fmt: skip
    done = list(dict.fromkeys(done))
    order = role_cards.seat_order(done)
    return sorted(done, key=lambda a: order.index(a) if a in order else len(order))


def with_missing(lines: list[Line], result: Any) -> list[Line]:
    """B3 0.9, B4-fix2 F22: the agenda with one line of its own for each agent marked done that has none in it: why it
    has nothing (before "Anything to add before I sum up?", else at the end). Nobody promises to come back to it."""
    speakers = {line.speaker for line in lines}
    seats = {a.type: a for a in getattr(result, "agents", []) or []}
    missing = [Line(a, nothing_because(seats[a]), "missing") for a in done_agents(result) if a not in speakers]
    if not missing or not lines:
        return lines
    at = next((i for i, line in enumerate(lines) if line.kind == "phase" and line.text == ANYTHING_TO_ADD), len(lines))
    return [*lines[:at], *missing, *lines[at:]]
