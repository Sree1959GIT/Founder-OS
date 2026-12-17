"""B3-fix2 item 15: a figure an agent says aloud comes from the engine.

15 Dec (local model): George said the travel pilot would "reduce the projected runway by about one and a half months,
from about nine and a half months to about eight" and that one remote rep costs "about two weeks"; his card said -0.79
months (about 3 and a half weeks). The verifier checks digits in an agent's written answer; a spoken line can carry its
figures in words, which it never sees. This check reads both: every quantity said in months, weeks, money or percent
must match a figure of the run (the engine's facts, metrics and cost model), within the rounding a spoken figure has.
A sentence with a figure the engine did not compute is not said.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from loguru import logger

WEEKS_A_MONTH = 4.345

_UNITS = {
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
_ONES = "|".join(list(_UNITS)[1:10])
_ALL = "|".join(sorted(_UNITS, key=len, reverse=True))  # "seventeen" before "seven"
_WORD = rf"(?:(?:{'|'.join(_TENS)})(?:[-\s](?:{_ONES})\b)?|(?:{_ALL}))\b"
_DIGITS = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_NUMBER = rf"(?P<num>{_DIGITS}|{_WORD})(?P<frac>\s*½|\s+and\s+a\s+half|\s+and\s+a\s+quarter)?"
_QUANTITY = re.compile(
    rf"(?<![\w.])(?P<cur>[$€£₹])?\s?{_NUMBER}\s*"
    r"(?P<unit>months?|weeks?|thousand|million|k\b|m\b|percent|%|dollars?|euros?|pounds?|rupees?)?",
    re.I,
)


@dataclass(frozen=True)
class Said:
    text: str
    value: float
    unit: str  # months | weeks | money | percent


def _number(raw: str) -> float:
    raw = raw.lower().replace(",", "")
    try:
        return float(raw)
    except ValueError:
        pass
    parts = re.split(r"[-\s]", raw)
    return float(sum(_TENS.get(p, _UNITS.get(p, 0)) for p in parts))


def quantities(line: str) -> list[Said]:
    """The figures said in `line` with their unit: "about one and a half months", "3½ weeks", "about 12 thousand
    dollars a month", "$30,000", "15%". A bare number with no unit ("about eight", "two options") is not a figure."""
    found: list[Said] = []
    for m in _QUANTITY.finditer(line):
        unit = (m["unit"] or "").lower()
        if not unit and not m["cur"]:
            continue
        value = _number(m["num"])
        frac = (m["frac"] or "").lower()
        value += 0.5 if ("half" in frac or "½" in frac) else 0.25 if "quarter" in frac else 0.0
        if unit.startswith("month"):
            found.append(Said(m.group(0).strip(), value, "months"))
        elif unit.startswith("week"):
            found.append(Said(m.group(0).strip(), value, "weeks"))
        elif unit in ("percent", "%"):
            found.append(Said(m.group(0).strip(), value, "percent"))
        else:
            scale = 1e3 if unit in ("thousand", "k") else 1e6 if unit in ("million", "m") else 1.0
            if scale == 1.0 and not m["cur"] and value < 100:
                continue  # "2 dollars", "five euros": no figure of a decision
            found.append(Said(m.group(0).strip(), value * scale, "money"))
    return found


Known = float | tuple[float, str]  # a figure, or (figure, kind): months | money | percent | ratio | count | unknown
_KINDS = {
    "months": ("months", "any"),
    "weeks": ("months", "any"),
    "percent": ("percent", "ratio", "unknown", "any"),
    "money": ("money", "unknown", "any"),
}


def _typed(known: Iterable[Known]) -> list[tuple[float, str]]:
    return [(float(k[0]), k[1]) if isinstance(k, tuple) else (float(k), "any") for k in known]


def _matches(said: Said, known: list[tuple[float, str]]) -> bool:
    values = [abs(v) for v, kind in known if kind in _KINDS[said.unit]]
    if said.unit == "months":
        return any(abs(said.value - v) <= max(0.3, 0.1 * v) for v in values)
    if said.unit == "weeks":
        return any(abs(said.value - v * WEEKS_A_MONTH) <= max(1.0, 0.15 * v * WEEKS_A_MONTH) for v in values)
    if said.unit == "percent":
        return any(abs(said.value - v) <= 1.0 or abs(said.value - v * 100) <= 1.0 for v in values)
    return any(abs(said.value - v) <= 0.1 * v for v in values if v > 0)


def unbacked(line: str, known: Iterable[Known]) -> list[str]:
    """The figures in `line` that match no figure the engine computed for this run."""
    values = _typed(known)
    return [s.text for s in quantities(line) if not _matches(s, values)]


def backed(line: str, known: Iterable[Known], speaker: str = "") -> str:
    """`line` without the sentences that state a figure the engine did not compute ("" if none is left)."""
    values = _typed(known)
    if not values or not quantities(line):
        return line
    sentences = [x for x in re.split(r"(?<=[.!?])\s+", line.strip()) if x.strip()]
    kept = [x for x in sentences if not unbacked(x, values)]
    if len(kept) != len(sentences):
        dropped = [x for x in sentences if x not in kept]
        logger.info("Spoken figure not from the engine ({}): {} not said", speaker or "agent", dropped)
    return " ".join(kept)
