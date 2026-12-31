"""What is said in the test: the bake-off's phrases, lines with a pause in the middle, lines with money."""

from __future__ import annotations

import ast
from dataclasses import dataclass

from common import ROOT

# (first part, pause in seconds, second part). A comma ends the first part so that Kokoro keeps the voice "open".
# The last three first parts are whole sentences by themselves: the hard case, where only the speaker knows.
PAUSED: list[tuple[str, float, str]] = [
    ("I'm thinking of hiring,", 0.5, "three people for the support team."),
    ("What happens to our runway if,", 0.6, "we lose our biggest customer?"),
    ("Can you ask the Financial Analyst to,", 0.7, "check the burn again?"),
    ("Assume that revenue grows by,", 0.8, "five percent a month."),
    ("I want to open the Dubai office, but,", 0.9, "only after we close the round."),
    ("The biggest risk for me is,", 1.0, "losing the key engineer."),
    ("Our monthly burn is about,", 0.7, "twenty five lakh rupees."),
    ("Let's compare the cost of,", 0.5, "an agency and a full time hire."),
    ("If we raise prices in April, then,", 0.8, "what happens to churn?"),
    ("Should we hire three people,", 0.6, "or wait until June?"),
    ("Re-run the analyst,", 0.8, "with two hires instead of four."),
    ("Close the meeting,", 1.0, "after the Devil's Advocate has spoken."),
]

DOMAIN: list[str] = [
    "We have one point five crore in the bank.",
    "The new office will cost forty lakh a year.",
    "Our MRR is eighteen lakh and our CAC is twelve thousand rupees.",
    "I want to speak to the Prioritiser.",
    "Ask Priya and Victor about the kill criteria.",
    "Bring in the Market Scout and the Librarian.",
    "What is our net revenue retention and our logo churn?",
    "Raise two hundred and fifty lakh at a gross margin of seventy percent.",
]

# First sentences the way the Advisor speaks them. Each has a comma, so there is a first clause to compare with.
SPOKEN: list[str] = [
    "At today's burn, the company has about eleven months of runway left before the next round.",
    "Opening the Dubai office is possible, but it would shorten the runway by almost three months.",
    "Two of the three advisers agree, and the Devil's Advocate thinks the timing is wrong.",
    "If you hire three people in March, the monthly burn goes up by six lakh rupees.",
    "Churn is the number to watch here, because it has gone up for two months in a row.",
    "The Market Scout found four competitors, and only one of them sells to small teams.",
]

# What record.py asks the founder to read: (text shown, has a pause). "..." marks the place to stop and think.
PROMPTED: list[tuple[str, bool]] = [
    ("Should we open a Dubai office?", False),
    ("Re-run the analyst, assume three hires.", False),
    ("What is our runway?", False),
    ("Our monthly burn is about twenty five lakh rupees.", False),
    ("We have one point five crore in the bank.", False),
    ("I want to speak to the Prioritiser.", False),
    ("I'm thinking of hiring ... three people for the support team.", True),
    ("What happens to our runway if ... we lose our biggest customer?", True),
    ("The biggest risk for me is ... losing the key engineer.", True),
    ("Assume that revenue grows by ... five percent a month.", True),
    ("Should we raise prices ... or wait until June?", True),
    ("Can you ask the Devil's Advocate to ... comment on the gross margin?", True),
]

VOICES = ["af_heart", "am_michael", "bf_emma", "bm_george"]


@dataclass(frozen=True)
class Line:
    id: str
    group: str  # phrase, paused, domain
    parts: tuple[str, ...]
    pause_s: float = 0.0

    @property
    def text(self) -> str:
        return " ".join(self.parts)


def bakeoff_phrases() -> list[str]:
    """PHRASES of scripts/stt_bakeoff.py, read from the file: importing it would pull in the whole voice service."""
    tree = ast.parse((ROOT / "scripts" / "stt_bakeoff.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "PHRASES":
            return list(ast.literal_eval(node.value))
    raise RuntimeError("PHRASES not found in scripts/stt_bakeoff.py")


def all_lines() -> list[Line]:
    out = [Line(f"phrase{i:02d}", "phrase", (t,)) for i, t in enumerate(bakeoff_phrases(), 1)]
    out += [Line(f"paused{i:02d}", "paused", (a, b), s) for i, (a, s, b) in enumerate(PAUSED, 1)]
    out += [Line(f"domain{i:02d}", "domain", (t,)) for i, t in enumerate(DOMAIN, 1)]
    return out


def casting(lines: list[Line], voices_per_line: int = 2) -> list[tuple[Line, str]]:
    """Each line in `voices_per_line` voices, going round the voices so that every voice says some of everything."""
    out = []
    for i, line in enumerate(lines):
        for k in range(voices_per_line):
            out.append((line, VOICES[(i + k * 2 + i // len(VOICES)) % len(VOICES)]))
    return out
