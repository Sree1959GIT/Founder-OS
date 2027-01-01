"""What the Advisor says aloud (founder decision 2026-11-13, PRD §12). Code only: no model writes a spoken word here.

- Spoken numbers are rounded and colloquial, made from the verified figure: "around 10 thousand dollars", "about 1.8
  million dollars", "about ten and a half months", "about four in five". Exact figures and lineage stay on screen.
- A team run gets ONE opening turn: who is on the team, and that they look at the question from different angles.
  Then the voice is silent while they work (founder decision R4, 2026-11-13, replacing the line a stage).
- The answer is never read aloud. The spoken turn is a summary: the team's two or three key findings, the outcome
  (the proposal and its main trade-off), then always an offer of more ("Want me to go through the risks?"), which
  the founder accepts or declines.
"""

from __future__ import annotations

import calendar
import contextlib
import re
from dataclasses import dataclass, field
from typing import Any

from app.agents.verifier import split_sentences
from app.conversation.raw_text import without_raw

_ONES = [
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
]
_TENS = ["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
_CURRENCY_WORDS = {"USD": "dollars", "INR": "rupees", "EUR": "euros", "GBP": "pounds", "AED": "dirhams"}
_SYMBOLS = {"$": "USD", "₹": "INR", "€": "EUR", "£": "GBP"}
_INDIAN = {"INR"}
_SCALES = [(1e9, "billion"), (1e6, "million"), (1e3, "thousand")]
_INDIAN_SCALES = [(1e7, "crore"), (1e5, "lakh"), (1e3, "thousand")]
_WRITTEN_SCALES = {
    "k": 1e3,
    "thousand": 1e3,
    "m": 1e6,
    "mn": 1e6,
    "million": 1e6,
    "bn": 1e9,
    "billion": 1e9,
    "lakh": 1e5,
    "lakhs": 1e5,
    "crore": 1e7,
    "crores": 1e7,
}
# Shares that read better as a fraction, said only of a share "of" something (never of a price change or a rate).
_SHARES = [
    (10, "one in ten"),
    (20, "one in five"),
    (25, "a quarter"),
    (33.3, "a third"),
    (40, "two in five"),
    (50, "half"),
    (60, "three in five"),
    (66.7, "two thirds"),
    (75, "three quarters"),
    (80, "four in five"),
    (90, "nine in ten"),
]


def words(n: int) -> str:
    """0 to 99 in words; anything else as digits."""
    if 0 <= n < 20:
        return _ONES[n]
    if 20 <= n < 100:
        tens, ones = divmod(n, 10)
        return _TENS[tens - 2] + (f"-{_ONES[ones]}" if ones else "")
    return str(n)


def _trim(value: float) -> str:
    return f"{value:.1f}".rstrip("0").rstrip(".")


def _rounded(value: float, indian: bool = False) -> tuple[str, bool]:
    """A size in words ("1.8 million", "10 thousand", "12.5 lakh") and whether that is the exact value."""
    v = abs(value)
    for size, name in _INDIAN_SCALES if indian else _SCALES:
        if v >= size * 0.95:
            n = v / size
            # "12.5 lakh" keeps its half: a lakh is a large step. "172 thousand" is said as "170 thousand".
            whole_from = 100 if indian else 10
            shown = round(n, -1) if n >= 100 else round(n) if n >= whole_from else round(n, 1)
            return f"{_trim(shown)} {name}", abs(shown * size - v) <= 0.0005 * v
    shown = round(v, -1) if v >= 100 else round(v) if v >= 10 else round(v, 1)
    return _trim(shown), abs(shown - v) <= 0.0005 * max(v, 1.0)


def _about(text: str, exact: bool, word: str = "about") -> str:
    return text if exact else f"{word} {text}"


def say_money(value: float, currency: str = "USD") -> str:
    """ "around 10 thousand dollars", "about 1.8 million dollars", "about 12.5 lakh rupees"."""
    unit = _CURRENCY_WORDS.get(currency.upper(), currency.upper())
    if abs(value) < 0.005:
        return f"zero {unit}"
    size, exact = _rounded(value, indian=currency.upper() in _INDIAN)
    small = not re.search(r"million|billion|crore", size)
    sign = "minus " if value < 0 else ""
    return f"{sign}{_about(size, exact, 'around' if small else 'about')} {unit}"


def say_percent(value: float, share: bool = False) -> str:
    """ "about 72 percent"; of a share, "about four in five"."""
    v = abs(value)
    sign = "minus " if value < 0 else ""
    if share:
        near, phrase = min(_SHARES, key=lambda s: abs(s[0] - v))
        if abs(near - v) <= 2.5:
            return sign + _about(phrase, abs(near - v) < 0.4)
    shown = round(v) if v >= 10 else round(v, 1)
    return f"{sign}{_about(_trim(shown), abs(shown - v) < 0.005)} percent"


def say_months(value: float) -> str:
    """ "about ten and a half months", "about a week", "two months"."""
    v = abs(value)
    if v < 0.15:
        return "a few days"
    if v < 0.875:
        return "about a week" if v < 0.4 else "about two weeks" if v < 0.6 else "about three weeks"
    half_steps = round(v * 2)
    whole, half = divmod(half_steps, 2)
    exact = abs(half_steps / 2 - v) < 0.02
    if whole > 36:
        return _about(f"{round(v)} months", abs(round(v) - v) < 0.02)
    if half:
        return _about(f"{words(whole)} and a half months", exact)
    return _about("a month" if whole == 1 else f"{words(whole)} months", exact)


def _ordinal(day: int) -> str:
    suffix = "th" if 10 <= day % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    return f"{day}{suffix}"


def say_date(iso: str) -> str:
    """ "2027-09" as "September 2027"; "2026-12-08" as "the 8th of December 2026". Anything else unchanged."""
    match = re.fullmatch(r"(\d{4})-(0[1-9]|1[0-2])(?:-(0[1-9]|[12]\d|3[01]))?", iso.strip())
    if match is None:
        return iso
    year, month, day = match.group(1), calendar.month_name[int(match.group(2))], match.group(3)
    return f"the {_ordinal(int(day))} of {month} {year}" if day else f"{month} {year}"


_NUM = r"\d[\d,]*(?:\.\d+)?"
_MONEY = re.compile(
    rf"(?P<sign>[-+]?)(?P<sym>[$₹€£])\s?(?P<num>{_NUM})"
    r"(?:\s?(?P<scale>k|mn|m|bn|thousand|million|billion|lakhs?|crores?)\b)?"
)
_MONEY_CODE = re.compile(rf"(?P<sign>[-+]?)(?P<num>{_NUM})\s(?P<code>USD|INR|EUR|GBP|AED)\b")
_PERCENT = re.compile(r"(?P<sign>[-+]?)(?P<num>\d+(?:\.\d+)?)\s?(?:%|percent\b)(?P<of>\s+of\b)?")
_MONTH_RANGE = re.compile(r"(?P<a>\d+(?:\.\d+)?)\s+to\s+(?P<b>\d+(?:\.\d+)?)\s+months\b")
_MONTHS = re.compile(r"(?P<sign>[-+]?)(?P<num>\d+(?:\.\d+)?)[\s-]+months?\b")
_ISO_DATE = re.compile(r"\b\d{4}-(?:0[1-9]|1[0-2])(?:-(?:0[1-9]|[12]\d|3[01]))?\b")
_BIG_NUMBER = re.compile(r"(?<![\w.])(?P<num>\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d{4,}(?:\.\d+)?)(?![\w%])")
_SIGNED_ASIDE = re.compile(r"\s*\((?:[-+]\d[\d.,]*|removed:[^)]*)\)")
_YEAR = re.compile(r"(?:19|20)\d{2}")


def _number(text: str) -> float:
    return float(text.replace(",", ""))


_CENTS = re.compile(
    r"[$₹€£]\s?\d[\d,]*\.\d{2}(?!\d)"
    r"|\b\d[\d,]*\.\d{2}\s(?:USD|INR|EUR|GBP|AED|dollars|rupees|euros|pounds)\b"
)
_UNIT_OF = {"dollars": "USD", "rupees": "INR", "euros": "EUR", "pounds": "GBP"}


def no_cents(line: str) -> str:
    """B4-fix3 F24: an amount with cents in a line being said ("$11,423.62 a month") as it is spoken ("about 11 thousand
    dollars a month"), in her caption too. The exact figure stays on the card."""

    def said(m: re.Match[str]) -> str:
        shown = m.group(0)
        num = _number(re.search(r"\d[\d,]*\.\d{2}", shown)[0])  # type: ignore[index]
        if num < 10:
            return shown  # the price of a small model call ("about ₹0.35"): the decimals are the amount
        word = shown.split()[-1] if " " in shown.strip() else ""
        return say_money(num, _SYMBOLS.get(shown[0]) or _UNIT_OF.get(word, word))

    return _CENTS.sub(said, line)


_WORD_MONTHS = r"(?:about |around )?(?:[a-z]+(?:-[a-z]+)?(?: and a half)?|\d+) months?"
_SAME_MONTHS = re.compile(
    rf"(?P<verb>\b\w+(?:ing|es|s|e|ed)\b\s+)?(?P<what>(?:(?:the|our|your|projected)\s+)*runway\s+)?"
    rf"(?P<goes>\b(?:would\s+)?(?:go|goes|going|move|moves|fall|falls|drop|drops|change|changes)\s+)?"
    rf"from (?P<a>{_WORD_MONTHS}) to (?P<b>{_WORD_MONTHS})",
    re.I,
)


def same_months(line: str) -> str:
    """B4-fix5 F41 (1 Jan: "moving projected runway from about eleven months to eleven months"): two runways that round
    to the same words are said once, as staying there."""

    def once(m: re.Match[str]) -> str:
        bare = [re.sub(r"(?i)^(?:about|around) ", "", m[k]).lower() for k in ("a", "b")]
        if bare[0] != bare[1]:
            return m.group(0)
        verb, what = m["verb"] or "", (m["what"] or "").strip()
        stays = f"about {bare[0]}"
        if what and m["goes"]:
            return f"{verb}{what} stays at {stays}"
        if what and verb:
            ing = verb.strip().lower().endswith("ing")
            return f"with {what} staying at {stays}" if ing else f"leaves {what} at {stays}"
        return f"stays at {stays}" if verb or m["goes"] else f"{what} at {stays}".strip()

    return _SAME_MONTHS.sub(once, line)


def spoken_text(text: str, currency: str = "USD") -> str:
    """Any sentence with its figures said the spoken way. Words are untouched; only the numbers change."""

    def money(m: re.Match[str]) -> str:
        value = _number(m["num"]) * _WRITTEN_SCALES.get((m["scale"] or "").lower(), 1.0)
        said = say_money(value, _SYMBOLS.get(m["sym"], currency))
        return f"minus {said}" if m["sign"] == "-" else said

    def money_code(m: re.Match[str]) -> str:
        said = say_money(_number(m["num"]), m["code"])
        return f"minus {said}" if m["sign"] == "-" else said

    def percent(m: re.Match[str]) -> str:
        said = say_percent(float(m["num"]), share=bool(m["of"]))
        sign = "minus " if m["sign"] == "-" else ""
        return f"{sign}{said}{' of' if m['of'] else ''}"

    def months(m: re.Match[str]) -> str:
        said = say_months(float(m["num"]))
        return f"down {said}" if m["sign"] == "-" else f"up {said}" if m["sign"] == "+" else said

    def big(m: re.Match[str]) -> str:
        if "," not in m["num"] and _YEAR.fullmatch(m["num"]):
            return m["num"]  # a year is said as it is
        size, exact = _rounded(_number(m["num"]), indian=currency.upper() in _INDIAN)
        return _about(re.sub(r"^1 (?=[a-z])", "a ", size), exact)

    out = _SIGNED_ASIDE.sub("", text.replace(chr(0x2212), "-"))  # a typeset minus sign reads as a hyphen
    out = re.sub(r"\[[^\]]*\]", "", out)
    # B3-fix2 item 13: the card's tags are for the screen ("(assumption, confirm)"); said, they read the card out
    out = re.sub(r"\s*\((?:an?\s+)?assumptions?(?:,\s*(?:to\s+)?confirm)?\)", "", out, flags=re.I)
    out = _MONEY.sub(money, out)
    out = _MONEY_CODE.sub(money_code, out)
    out = _PERCENT.sub(percent, out)
    out = _MONTH_RANGE.sub(lambda m: f"{say_months(float(m['a']))} to {say_months(float(m['b']))}", out)
    out = _MONTHS.sub(months, out)
    out = _ISO_DATE.sub(lambda m: say_date(m.group(0)), out)
    out = _BIG_NUMBER.sub(big, out)
    out = re.sub(r"\babout (about|around)\b", r"\1", out)
    return same_months(re.sub(r"\s{2,}", " ", out).replace(" ,", ",").replace(" .", ".").strip())


# --- the team, at the start and stage by stage -----------------------------------------------------------------------
def _joined(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else f"{', '.join(parts[:-1])} and {parts[-1]}"


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def _member(name: str, first: bool) -> str:
    said = name.replace("&", "and")
    if "advocate" in said.lower():
        return f"a {said}"
    return f"the {said}" if first else said


def _topic_words(topic: str) -> str:
    """ "A Dubai office" as "the Dubai office"; no topic, or one with a figure in it, as "it"."""
    topic = topic.strip().rstrip(".")
    if not topic or re.search(r"\d", topic):
        return "it"
    if re.match(r"(?i)^(a|an|the)\s", topic):
        rest = topic.split(" ", 1)[1]
        return "the " + (rest[5:] if rest.lower().startswith("full ") else rest)  # "A full Dubai office"
    return topic[0].lower() + topic[1:] if topic.startswith("This ") else topic


def team_line(team: list[dict[str, Any]], topic: str = "") -> str:
    """The one opening turn of a team run (founder decision R4): who is on the team, and why there are several.
    Nothing for a one-agent lookup. After this the voice is silent until the summary."""
    names = [str(m.get("name", "an agent")) for m in team]
    if len(names) < 2:
        return ""
    members = [_member(name, i == 0) for i, name in enumerate(names)]
    return (
        f"I've put together a team of {words(len(members))}: {_joined(members)}. "
        f"They're looking at {_topic_words(topic)} from different angles so the decision holds up."
    )


# --- the answer, as a short spoken summary ---------------------------------------------------------------------------
@dataclass
class Segment:
    """More, on offer: the question that offers it, and the two or three sentences said if the founder accepts."""

    key: str  # risks | options | detail | rest
    offer: str
    lines: list[str]


@dataclass
class Spoken:
    lead: list[str]
    more: list[Segment] = field(default_factory=list)


def _label_words(label: str) -> tuple[str, str]:
    """ "Net burn (monthly)" as ("net burn", " a month"); an acronym keeps its capitals."""
    suffix = " a month" if re.search(r"\(monthly\)", label, re.I) else ""
    name = re.sub(r"\s*\([^)]*\)", "", label).strip()
    first = name.split(" ", 1)[0] if name else ""
    if first and not (first.isupper() or "/" in first):
        name = name[0].lower() + name[1:]
    return name, suffix


def metric_lead(label: str, value: float | None, unit: str, metric: str = "") -> str:
    """The outcome of a one-metric question, from the routine's own figure."""
    name, suffix = _label_words(label)
    if value is None:
        return f"I can't work out your {name} from the data."
    if re.fullmatch(r"[A-Z]{3}", unit):
        said = say_money(float(value), unit)
    elif unit == "months":
        said = say_months(float(value))
    elif unit == "ratio":
        said = f"about {_trim(float(value))} to one" if metric == "ltv_cac" else say_percent(float(value) * 100)
    elif unit == "percent":
        said = say_percent(float(value))
    elif unit == "count":
        said = _rounded(float(value))[0]
    elif unit == "date":
        said = say_date(str(value))
    else:
        said = f"{value} {unit}".strip()
    return f"Your {name} is {said}{suffix}."


def cash_risk_line(probability: float) -> str:
    return (
        f"One warning: in {say_percent(probability * 100, share=True)} of the simulated futures, cash runs out "
        "within a year."
    )


def _cost_words(option: Any, currency: str) -> str:
    if not getattr(option, "modelled", True):
        return "it is not priced yet"  # B4-fix2 F24
    one_off, monthly = float(option.one_off or 0), float(option.monthly or 0)
    if one_off and monthly:
        return f"{say_money(one_off, currency)} up front and {say_money(monthly, currency)} a month"
    if monthly:
        return f"{say_money(monthly, currency)} a month"
    return f"{say_money(one_off, currency)} up front" if one_off else "no new cost"


def _runway_words(change: float | None) -> str:
    if change is None:
        return ""
    if abs(change) < 0.02:
        return ", with no real change to your runway"
    if change < 0:
        return f", which shortens your runway by {say_months(change)}"
    return f", which adds {say_months(change)} to your runway"


def _sentences(text: str) -> list[str]:
    return [p.strip() for p in split_sentences(text) if p.strip()]


def _chunks(lines: list[str], size: int = 3, limit: int = 2) -> list[list[str]]:
    return [lines[i : i + size] for i in range(0, len(lines), size)][:limit]


_PERIOD_TAIL = re.compile(r"\b(?:for|in|as of) [A-Z][a-z]+ [^.:]*$")


def _metric_detail(sentences: list[str], currency: str) -> list[str]:
    """What stands behind a metric, when the founder asks for it: the parts of the checked answer that the lead did
    not say (what it is made of, or its period), then the Advisor's question. The figure itself is not said again."""
    if not sentences:
        return []
    first = sentences[0].rstrip(". ")
    lines: list[str] = []
    if ": " in first:
        lines.append(_capital(spoken_text(first.split(": ", 1)[1], currency)) + ".")
    else:
        period = _PERIOD_TAIL.search(first)
        if period is not None:
            lines.append(f"That is {period.group(0)}.")
    lines.extend(spoken_text(s, currency) for s in sentences[1:] if "simulated futures" not in s)
    return lines[:3]


def summarise(result: Any) -> Spoken:
    """The spoken turn for a finished run: the outcome and the one thing that matters, then offers of more.

    `result` is a `ChatResult`. Figures come from its metrics, decision frame and cash-risk check (all code), said
    through the normaliser. Only an answer with neither a metric nor a frame is taken from the checked text, and then
    only its first two sentences.
    """
    answer = without_raw(str(getattr(result, "answer", "") or ""))  # B4-fix2 F20
    if getattr(result, "status", "done") != "done":
        return Spoken(lead=_sentences(answer)[:2])
    frame = getattr(result, "decision_frame", None)
    metrics = list(getattr(result, "metrics", []) or [])
    risk = getattr(result, "cash_risk", None)
    state = getattr(getattr(result, "verification", None), "state", "verified")
    currency = getattr(frame, "currency", None) or "USD"
    sentences = _sentences(answer)
    lead: list[str] = []
    more: list[Segment] = []
    if frame is not None and frame.options:
        # Founder decision R4: first the team's two or three key findings, then the outcome (the proposal and its
        # main trade-off), then an offer. Every figure is code's, said through the normaliser.
        proposed = next((o for o in frame.options if o.name == frame.default_option), frame.options[0])
        full = next((o for o in frame.options if o.is_full and o.name != proposed.name and o.modelled), None)
        away = next((g.goal for g in frame.goals if g.status == "moves_away"), "")
        findings: list[str] = []
        if full is not None:
            # "Full office" is said as "The full office"; any other name is said as it is written.
            name = f"The {full.name[0].lower()}{full.name[1:]}" if full.name.startswith("Full ") else full.name
            findings.append(
                f"{name} would cost {_cost_words(full, currency)}{_runway_words(full.runway_change_months)}."
            )
        if away:
            what = "That" if full is not None else "It"
            findings.append(f"{what} moves you away from your goal, {spoken_text(away, currency).rstrip('.')}.")
        if risk is not None:
            findings.append(cash_risk_line(risk.probability))
        caveat = ""
        if state == "not_verified":
            caveat = "Part of this is unverified, so check the screen."
        elif getattr(result, "assumptions_to_confirm", 0):
            caveat = "The costs are assumptions for you to confirm."
        # Three at most, and what is unverified or assumed is always one of them.
        lead.extend([*findings[:2], caveat] if caveat else findings[:3])
        lead.append(
            f"My proposal is {proposed.name}: {_cost_words(proposed, currency)}"
            f"{_runway_words(proposed.runway_change_months if proposed.modelled else None)}."
        )
        gives_up = str(getattr(proposed, "trade_off", "") or "").strip().rstrip(".")
        if gives_up:
            lead.append(f"The trade-off: {spoken_text(gives_up, currency)}.")
        advocate = next(
            (a for a in getattr(result, "agents", []) if a.type == "devils_advocate" and a.status == "done"), None
        )
        # Statements only (founder re-test R7): a question about a target or a stop rule is not a risk to read
        # out, and the one question the founder is asked is on screen.
        stated = [s for s in _sentences(advocate.text) if not s.rstrip().endswith("?")] if advocate is not None else []
        risks = [spoken_text(s, currency) for s in stated][:3]
        if risks:
            more.append(Segment("risks", "Want me to go through the risks?", risks))
        others = [o for o in frame.options if o.name != proposed.name][:4]
        if others:
            listed = "; ".join(f"{o.name}, {_cost_words(o, currency)}" for o in others)
            more.append(Segment("options", "Want the other options?", [f"The other options: {listed}."]))
        if not more:
            # Founder re-test R5: the summary always ends with an offer, even with no risks and one option.
            costs = spoken_text(frame.cost_sentence(), currency) if frame.cost_model is not None else ""
            more.append(Segment("detail", "Want me to go through the costs?", [costs] if costs else []))
        return Spoken(lead=lead, more=_offer_always(more, sentences, lead, frame, currency))
    elif metrics and getattr(result, "intent", "") == "finance":
        first = metrics[0]
        lead.append(metric_lead(first.label, first.value, first.unit, first.metric))
        if risk is not None:
            lead.append(cash_risk_line(risk.probability))
        if state == "not_verified":
            lead.append("Part of this is unverified, so check the screen.")
        detail = _metric_detail(sentences, currency)
        if detail:
            more.append(Segment("detail", "Want the detail?", detail))
    else:
        said = [spoken_text(s, currency) for s in sentences]
        lead.extend(said[:2])
        if state == "not_verified" and lead:
            lead.append("Part of this is unverified, so check the screen.")
        for chunk in _chunks(said[2:]):
            more.append(Segment("rest", "Want me to go on?", chunk))
    if frame is not None:
        more = _offer_always(more, sentences, lead[:3], frame, currency)
    return Spoken(lead=lead[:3], more=more)


def _offer_always(
    more: list[Segment], sentences: list[str], lead: list[str], frame: Any, currency: str
) -> list[Segment]:
    """Founder Y1 (M6a, 2026-11-17): a decision answer always ends on an offer that has something behind it, even
    an answer that ends on the Advisor's own question, with no options in its frame or no costs to read out. The
    lines are code's cost sentence, or the answer's own statements (checked text) that the lead did not say."""
    if more and more[0].lines:
        return more
    costs = ""
    if getattr(frame, "cost_model", None) is not None:
        with contextlib.suppress(Exception):
            costs = spoken_text(frame.cost_sentence(), currency)
    if costs:
        return [Segment("detail", "Want me to go through the costs?", [costs])]
    said = {s.strip() for s in lead}
    rest = [spoken_text(s, currency) for s in sentences if not s.rstrip().endswith("?")]
    rest = [s for s in rest if s.strip() and s.strip() not in said][:3]
    if rest:
        return [Segment("rest", "Want me to go on?", rest)]
    return [Segment("rest", "Want me to go on?", ["That is all I have on it. The detail is on the screen."])]


# --- §11.31 (F106) and the simulator transcripts of 6 Dec: what is spoken is speech, never read-out text -------------
_SOURCE_TAG = re.compile(r"\s*\[(?:[^\[\]]*?/)?[^\[\]\s]+\.(?:md|csv|json|txt|pdf|xlsx?)(?:[#:][^\[\]]*)?\]")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s*", re.M)
_BULLET = re.compile(r"^\s*(?:[-*•‣▪\u2013]|\d{1,2}[.)])\s+", re.M)
_EMPHASIS = re.compile(r"(\*\*|__|\*|_|`)(?=\S)(.+?)(?<=\S)\1")
_INTERNAL = (
    re.compile(r"\s*\(Answer assembled without the language model\.?\)", re.I),
    re.compile(r",\s*written without the language model(?=[:,.])", re.I),
    re.compile(r"\bwritten without the language model(?:\.\s*|,\s*(?:and|so)?\s*)([a-z])?", re.I),
)
_ORDINAL_LEAD = re.compile(r"\b(?:Firstly|Secondly|Thirdly|Lastly|Finally),\s*([a-z])?", re.I)
# §11.38 (F113): "ranks the options as follows: 1. Pilot 2. Wait" is never read out as a numbered list.
_AS_FOLLOWS = re.compile(r"\s+as follows\s*:", re.I)
_INLINE_NUMBER = re.compile(r"(?:(?<=[\s:;,.!?])|^)\s*\(?(?P<n>\d{1,2})[.)]\s+(?=[A-Za-z])")
# Emoji and keycaps ("2\ufe0f\u20e3", "✅", "👉"): never said.
_EMOJI = re.compile(r"\d?\ufe0f?\u20e3|[\u2600-\u27bf\u2b00-\u2bff\U0001f000-\U0001faff]\ufe0f?")
# §11.37 (F112): memo labels at the start of a sentence ("Owner: You…", "Trade-off: …", "First steps: …").
_MEMO_LABEL = re.compile(
    r"(?:(?<=[.!?])\s+|^)(?:owner|trade-?offs?|first steps?|next steps?|recommendation|bottom line|risks?|summary|"
    r"answer|option[s]?|why|decision|verdict|cost|timing|so what)\s*:\s*",
    re.I,
)


def _upper(match: re.Match[str]) -> str:
    return (match.group(1) or "").upper() if match.re.groups else ""


def speakable(text: str) -> str:
    """A line as it is said aloud: no source tags ("[decisions/x.md]"), no markdown (*…*, **…**, `…`, links), no list
    or heading marks, no internal notes ("written without the language model"), no "Firstly/Secondly"; list items
    become plain sentences. The screen keeps the full text; only what is spoken goes through here."""
    if not text:
        return text
    from app.conversation import gate  # F170, F172 (fix round 10): tables as sentences, no inline source notes

    out = _LINK.sub(r"\1", gate.prose(text))
    out = _SOURCE_TAG.sub("", out)
    out = _EMOJI.sub("", out)
    out = _AS_FOLLOWS.sub(":", out)
    for internal in _INTERNAL:
        out = internal.sub(lambda m: "" if m.group(0).startswith(",") else " " + _upper(m), out)
    out = _HEADING.sub("", out)
    lines = [ln.strip() for ln in _BULLET.sub("", out).splitlines()]
    joined: list[str] = []
    for line in lines:
        if not line:
            continue
        if joined and not re.search(r"[.!?:;,]$", joined[-1]):
            joined[-1] += "."
        joined.append(line[:1].upper() + line[1:] if joined else line)
    out = " ".join(joined)
    for _ in range(2):
        out = _EMPHASIS.sub(r"\2", out)
    out = out.replace("*", "").replace("`", "")
    out = _ORDINAL_LEAD.sub(lambda m: (m.group(1) or "").upper(), out)
    numbers = {m["n"] for m in _INLINE_NUMBER.finditer(out)}
    if {"1", "2"} <= numbers:  # an inline list: "1. Pilot 2. Wait" -> "Pilot. Wait"
        out = _INLINE_NUMBER.sub(lambda m: " " if m["n"] == "1" else ". ", out)
        out = re.sub(r"([.!?:;])\s*\.\s", r"\1 ", out)
        out = re.sub(r"\.\s+([a-z])", lambda m: ". " + m.group(1).upper(), out)
    out = re.sub(r"\s+([.,!?;:])", r"\1", out)
    out = re.sub(r"([.!?])[.!?]+", r"\1", out)
    out = re.sub(r":\s*\.", ".", out)
    out = re.sub(r"\s{2,}", " ", out).strip()
    return out[:1].upper() + out[1:] if out else out


def meeting_turn(text: str, limit: int = 3) -> str:
    """§11.37 (F112): an agent's answer inside an open meeting, as a spoken turn: no memo labels ("Owner:",
    "Trade-off:", "First steps:"), lists, emoji or markdown, and at most `limit` sentences."""
    natural = field_sentences(text)  # F153: labelled fields become natural sentences, never read out raw
    if natural:
        return " ".join(natural[: min(limit, 2)])
    out = speakable(text)
    if not out:
        return out
    out = _MEMO_LABEL.sub(lambda m: " " if m.group(0)[:1].isspace() else "", out).strip()
    out = re.sub(r"(^|[.!?]\s+)([a-z])", lambda m: m.group(1) + m.group(2).upper(), out)
    sentences = [p.strip() for p in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'])", out) if p.strip()]
    kept = " ".join(s[:1].upper() + s[1:] for s in sentences[:limit])
    return kept if re.search(r"[.!?]$", kept) else f"{kept}."


# --- F153 (fix round 7): People & Ops answers in labelled fields ---------------------------------------------------
# "Owner: You (People & Ops)\nTrade-off: …\nKey person: …\nFirst steps: 1. … 2. … 3. …". Said aloud they were read out
# raw and stopped at "First steps: 1.". Spoken: one or two natural sentences. On the card: whole points, never cut
# mid-field.
_FIELD = re.compile(
    r"(?:^|(?<=[\s.!?;]))\**\s*(?P<label>owner|trade-?offs?|key[- ]person(?: risk| dependency)?|first steps?|"
    r"next steps?)\s*\**\s*:\s*",
    re.I,
)
_STEP = re.compile(r"(?:^|\s)\(?\d{1,2}[.)]\s+|\n\s*[-*•]\s+")


def fields(text: str) -> list[tuple[str, str]]:
    """The labelled fields of a memo-style answer, in order: [("owner", "You"), ("trade-off", "…"), …]. Fewer than two
    labels: [] (an ordinary answer)."""
    found = list(_FIELD.finditer(_EMOJI.sub("", text or "")))
    if len(found) < 2:
        return []
    clean = _EMOJI.sub("", text)
    out: list[tuple[str, str]] = []
    for i, match in enumerate(found):
        end = found[i + 1].start() if i + 1 < len(found) else len(clean)
        value = clean[match.end() : end].strip().replace("**", "")
        label = match["label"].lower().replace(" ", "-")
        label = "key-person" if label.startswith("key") else "trade-off" if label.startswith("trade") else label
        label = "steps" if "step" in label else label
        out.append((label, " ".join(value.split())))
    return [(k, v) for k, v in out if v]


def _steps(value: str) -> list[str]:
    parts = [p.strip(" .;,") for p in _STEP.split(" " + value) if p.strip(" .;,")]
    return parts or [value.strip(" .")]


def _clause(value: str) -> str:
    value = re.sub(r"\s*\((?:people\s*(?:&|and)\s*ops|you)\)", "", value.strip(), flags=re.I).strip(" .;")
    return value[:1].lower() + value[1:] if value[:2] != value[:2].upper() else value


# B2b-fix item 4 (14 Dec): a risk card ("Risk: … Likelihood: medium. Impact: high. Mitigation: …") is said as natural
# sentences, never its labels: the risk as a sentence, likelihood and impact dropped, the mitigation as "To reduce
# that risk, we could …" (MITIGATION_LEAD: how a raised hand knows a mitigation from a risk).
MITIGATION_LEAD = "To reduce that risk, we could"
_RISK_LABEL = re.compile(
    r"\**\s*(?P<label>risk|likelihood|probability|impact|severity|mitigation|mitigations)\s*\**\s*:\s*\**\s*", re.I
)
_RATING = re.compile(
    r"^(?:very\s+)?(?:low|medium|moderate|high|critical|unlikely|likely|possible)\b[^.;\n]*[.;]?\s*", re.I
)
_DETERMINER = frozenset(("a", "an", "the", "some", "more", "fewer", "fixed", "clear", "one", "two", "three"))


def _mitigation(value: str) -> str:
    what = value.strip().rstrip(".").strip()
    if not what:
        return ""
    first = what.split()[0].lower()
    lead = what[:1].lower() + what[1:]
    if first in _DETERMINER or ("-" in first and not first.startswith(("pre-", "re-", "co-"))):
        return f"{MITIGATION_LEAD} look at {lead}."
    if first.endswith("ing"):
        return f"{MITIGATION_LEAD} do that by {lead}."
    return f"{MITIGATION_LEAD} {lead}."


def risk_prose(text: str) -> str:
    """B2b-fix item 4: the text with every risk card said as sentences ("Risk: contractor costs run above plan.
    Likelihood: medium. Impact: high. Mitigation: pre-negotiate fixed rates." -> "Contractor costs run above plan. To
    reduce that risk, we could pre-negotiate fixed rates."). Text with no risk card comes back as it was."""
    if not re.search(r"\b(?:risk|mitigation)\s*\**\s*:", text or "", re.I):
        return text
    out: list[str] = []
    for line in text.splitlines():
        found = list(_RISK_LABEL.finditer(line))
        if not found:
            out.append(line)
            continue
        said: list[str] = []
        head = line[: found[0].start()].strip(" -*•\t")
        if head:
            said.append(head)
        for i, match in enumerate(found):
            end = found[i + 1].start() if i + 1 < len(found) else len(line)
            value = " ".join(line[match.end() : end].replace("**", "").split())
            label = match["label"].lower()
            if label in ("likelihood", "probability", "impact", "severity"):
                rest = _RATING.sub("", value, count=1).strip()
                if rest:
                    said.append(rest)
                continue
            if label.startswith("mitigation"):
                said.append(_mitigation(value))
                continue
            value = value.strip().rstrip(".")
            if value:
                said.append(f"{value[:1].upper()}{value[1:]}.")
        out.append(" ".join(x for x in said if x))
    return "\n".join(out)


def field_sentences(text: str) -> list[str]:
    """F153: the fields as natural sentences ("You would own this.", "The trade-off is that …", "The first step
    would be to …"), whole: never a raw label, never a list cut after "1."."""
    out: list[str] = []
    for label, value in fields(text):
        if label == "owner":
            who = _clause(value).rstrip(".")
            if who.lower() in ("you", "the owner", "you, the owner"):
                out.append("You would own this.")
            elif len(who.split()) > 4:  # a sentence of its own ("You want three support hires in Dubai")
                out.append(f"{who[:1].upper()}{who[1:]}.")
            else:
                out.append(f"{who[:1].upper()}{who[1:]} would own this.")
        elif label == "trade-off":
            what = _clause(value).rstrip(".")
            subject = re.match(r"(?:you|we|it|they|this|that|the)\b", what, re.I)
            out.append(f"The trade-off is that {what}." if subject else f"The trade-off: {what}.")
        elif label == "key-person":
            out.append(f"The key-person risk: {_clause(value).rstrip('.')}.")
        elif label == "steps":
            first = _clause(_steps(value)[0]).rstrip(".")
            out.append(f"The first step: {first}.")
    return out


def field_points(text: str) -> list[str]:
    """F153: the card's points, one whole field each ("Owner: You", "Trade-off: …", "First step: …")."""
    points: list[str] = []
    for label, value in fields(text):
        if label == "steps":
            for n, step in enumerate(_steps(value)[:3], start=1):
                points.append(f"Step {n}: {step.rstrip('.')}")
            continue
        name = {"owner": "Owner", "trade-off": "Trade-off", "key-person": "Key person"}.get(label, label.title())
        points.append(f"{name}: {_clause(value).rstrip('.')}" if label != "owner" else f"Owner: {value.rstrip('.')}")
    return [re.sub(r"\s*\((?:people\s*(?:&|and)\s*ops)\)", "", p, flags=re.I) for p in points]
