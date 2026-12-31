"""The pure parts: when a turn ends, how wrong a transcript is, and what the numbers mean. No model, clock or file."""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

import common  # noqa: F401  (puts backend/ on the path)

from app.voice.audio import FRAME_MS
from app.voice.vad import Endpointer, VadEvent

THRESHOLD = 0.5  # Silero's threshold in the app (voice_vad_threshold)
START_FRAMES = 3  # the app's Endpointer: 96 ms of speech starts a turn


# --- 1. End of turn ---------------------------------------------------------------------------------------------------
class SemanticEndpointer(Endpointer):
    """The app's Endpointer (its fixed silence is the ceiling) plus one question per pause: after `check_ms` of quiet,
    does the sentence sound finished? Yes ends the turn there; no waits for more speech or for the ceiling."""

    def __init__(self, is_complete: Callable[[], bool], check_ms: float = 200, ceiling_ms: float = 1200) -> None:
        super().__init__(THRESHOLD, silence_ms=ceiling_ms)
        self.is_complete = is_complete
        self.check_frames = max(1, round(check_ms / FRAME_MS))

    def push(self, probability: float) -> VadEvent | None:
        event = super().push(probability)
        if event is not None or not self.in_speech:
            return event
        if self._quiet == self.check_frames and self.is_complete():
            self.in_speech, self._voiced = False, 0
            return VadEvent("end", self.last_voiced_index)
        return None


def speech_bounds(probabilities: Sequence[float], threshold: float = THRESHOLD) -> tuple[int, int] | None:
    """First and last frame of speech in a whole clip, by the app's rule (3 voiced frames in a row are speech). Voiced
    frames within 3 frames of a run belong to it; a lone blip later on does not count as speech."""
    runs: list[list[int]] = []
    for i, p in enumerate(probabilities):
        if p < threshold:
            continue
        if runs and i - runs[-1][1] <= START_FRAMES:
            runs[-1][1] = i
            runs[-1][2] += 1
        else:
            runs.append([i, i, 1])
    real = [r for r in runs if r[2] >= START_FRAMES]
    return (real[0][0], real[-1][1]) if real else None


def longest_pause_ms(probabilities: Sequence[float], bounds: tuple[int, int], threshold: float = THRESHOLD) -> float:
    longest = run = 0
    for p in probabilities[bounds[0] : bounds[1] + 1]:
        run = 0 if p >= threshold else run + 1
        longest = max(longest, run)
    return longest * FRAME_MS


@dataclass
class TurnEnd:
    frame: int  # the frame that was being handled when the policy said "finished"
    at_ms: float  # when it said so, measured from the start of the clip (real time, model time included)


def judge_turn(ends: Sequence[TurnEnd], last_speech_frame: int) -> dict[str, Any]:
    """Every end said before the speaker's last speech frame is a cut-off. The wait is that of the last end."""
    cuts = [e for e in ends if e.frame <= last_speech_frame]
    final = [e for e in ends if e.frame > last_speech_frame]
    wait = final[0].at_ms - (last_speech_frame + 1) * FRAME_MS if final else None
    return {"cut_offs": len(cuts), "wait_ms": None if wait is None else round(wait, 1)}


# --- 2. Words ---------------------------------------------------------------------------------------------------------
_UNITS = {w: i for i, w in enumerate([
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
    "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"])}  # fmt: skip
_TENS = {w: 10 * i for i, w in enumerate(
    ["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"], 2)}  # fmt: skip
_SAME = {
    "lakhs": "lakh", "lacs": "lakh", "lac": "lakh", "crores": "crore", "adviser": "advisor", "advisers": "advisors",
    "prioritizer": "prioritiser", "okay": "ok", "program": "programme",
}  # fmt: skip
_DROPPED = {"rupees", "rupee", "rs", "inr"}  # "₹25 lakh" and "twenty five lakh rupees" are the same words said


def _numbers(tokens: list[str]) -> list[str]:
    """Spoken numbers to digits: "twenty five" is 25, "one point five" is 1.5, "two hundred and ten" is 210."""
    out: list[str] = []
    i = 0
    while i < len(tokens):
        if tokens[i] not in _UNITS and tokens[i] not in _TENS:
            out.append(tokens[i])
            i += 1
            continue
        total, current, last = 0, 0, ""
        while i < len(tokens):
            t = tokens[i]
            following = tokens[i + 1] if i + 1 < len(tokens) else ""
            if t in _TENS and last in ("", "hundred", "thousand"):
                current, last = current + _TENS[t], "tens"
            elif t in _UNITS and (last in ("", "hundred", "thousand") or (last == "tens" and 0 < _UNITS[t] < 10)):
                current, last = current + _UNITS[t], "unit"
            elif t == "hundred" and last == "unit":
                current, last = current * 100, "hundred"
            elif t == "thousand" and last:
                total, current, last = total + current * 1000, 0, "thousand"
            elif t == "and" and last in ("hundred", "thousand") and (following in _UNITS or following in _TENS):
                pass
            else:
                break
            i += 1
        number = str(total + current)
        if i + 1 < len(tokens) and tokens[i] == "point" and tokens[i + 1] in _UNITS and _UNITS[tokens[i + 1]] < 10:
            number += "."
            i += 1
            while i < len(tokens) and tokens[i] in _UNITS and _UNITS[tokens[i]] < 10:
                number += str(_UNITS[tokens[i]])
                i += 1
        out.append(number)
    return out


def words(text: str) -> list[str]:
    """What was said, whatever the spelling style: case, punctuation, digits against words and ₹ do not count."""
    t = text.lower().replace("\u2019", "'").replace("%", " percent ").replace("&", " and ").replace("₹", " ")
    t = re.sub(r"(?<=\d),(?=\d)", "", t)
    t = re.sub(r"\bper cent\b", "percent", t)
    t = re.sub(r"\bre[\s-]+(run|do)\b", r"re\1", t)
    t = t.replace("'", "")
    t = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", t)  # keep the point of 1.5
    t = re.sub(r"[^a-z0-9. ]+", " ", t)
    t = re.sub(r"\b(?:[a-z] ){2,}[a-z]\b", lambda m: m.group(0).replace(" ", ""), " ".join(t.split()))  # "m r r"
    t = re.sub(r"(?<=\d)(?=[a-z])", " ", t)
    tokens = [_SAME.get(w, w) for w in t.split()]
    return [w for w in _numbers(tokens) if w not in _DROPPED]


def word_errors(reference: Sequence[str], heard: Sequence[str]) -> int:
    """Levenshtein distance over words: substitutions + deletions + insertions."""
    row = list(range(len(heard) + 1))
    for i, r in enumerate(reference, 1):
        previous, row[0] = row[0], i
        for j, h in enumerate(heard, 1):
            previous, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, previous + (r != h))
    return row[-1]


def domain_items(reference: Sequence[str], terms: Iterable[str]) -> list[tuple[str, ...]]:
    """The figures and vocabulary terms in a line, longest term first, each word used once."""
    wanted = sorted({tuple(words(t)) for t in terms} - {()}, key=lambda t: (-len(t), t))
    used = [False] * len(reference)
    found: list[tuple[str, ...]] = []
    for term in wanted:
        n = len(term)
        for i in range(len(reference) - n + 1):
            if tuple(reference[i : i + n]) == term and not any(used[i : i + n]):
                used[i : i + n] = [True] * n
                found.append(term)
    found += [(w,) for w, u in zip(reference, used, strict=True) if not u and w[0].isdigit()]
    return found


def missed_items(items: Sequence[tuple[str, ...]], heard: Sequence[str]) -> list[str]:
    """Which of them the transcript does not contain (each occurrence has to be there)."""
    used = [False] * len(heard)
    missed = []
    for term in items:
        n = len(term)
        for i in range(len(heard) - n + 1):
            if tuple(heard[i : i + n]) == term and not any(used[i : i + n]):
                used[i : i + n] = [True] * n
                break
        else:
            missed.append(" ".join(term))
    return missed


# --- Numbers ----------------------------------------------------------------------------------------------------------
def percentile(values: Iterable[float | None], q: float) -> float | None:
    """Linear interpolation between ranks; None when there is nothing to measure."""
    xs = sorted(v for v in values if v is not None)
    if not xs:
        return None
    at = (len(xs) - 1) * q / 100
    low = math.floor(at)
    high = min(low + 1, len(xs) - 1)
    return round(xs[low] + (xs[high] - xs[low]) * (at - low), 1)


# --- Verdict (SPEC.md "Verdict rules") --------------------------------------------------------------------------------
EOT_SAVING_MS = 400
STT_SAVING_MS = 200


def eot_passes(fixed: dict[str, Any], candidate: dict[str, Any]) -> bool:
    """At least 400 ms saved at p50 with no more cut-off lines than the fixed 1200 ms."""
    if fixed.get("wait_p50") is None or candidate.get("wait_p50") is None:
        return False
    saved = fixed["wait_p50"] - candidate["wait_p50"]
    return saved >= EOT_SAVING_MS and candidate["cut_lines"] <= fixed["cut_lines"]


def stt_passes(gpu: dict[str, Any], candidate: dict[str, Any]) -> bool:
    """At least 200 ms faster to the final text than small.en on the GPU, and no worse word error rate."""
    if any(row.get(k) is None for row in (gpu, candidate) for k in ("final_p50", "wer")):
        return False
    return gpu["final_p50"] - candidate["final_p50"] >= STT_SAVING_MS and candidate["wer"] <= gpu["wer"]
