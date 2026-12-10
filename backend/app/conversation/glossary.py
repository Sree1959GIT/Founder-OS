"""F131 (founder test 8 Dec): "What does runway mean?" always gets an answer, also when the understanding step is down
(keyword mode, local fallback). The Advisor answers from this glossary in plain words, or from what an agent at the
table has written about the term (its brain). No figure is ever worked out here: a definition, never arithmetic."""

from __future__ import annotations

import re
from collections.abc import Iterable

from app.conversation.classifier import plain

# "what does X mean", "what is meant by X", "what's X mean", "define X", "meaning of X", "explain X to me"
_ASK = re.compile(
    r"^(?:(?:hang on|hold on|wait|sorry|sorry,? but|ok(?:ay)?|so|quick question|just a sec(?:ond)?)[,.!:;\s]+)*"
    r"(?:(?:can|could) you (?:tell me |explain )?|tell me |explain )?"
    r"(?:"
    r"what (?:does|do|did) (?:the (?:word|term) )?(?P<a>.+?) (?:actually )?mean"
    r"|what(?:'s| is) (?:meant by|the meaning of) (?P<b>.+?)"
    r"|what(?:'s| is) (?P<c>.+?) mean"
    r"|(?:define|the meaning of|meaning of) (?P<d>.+?)"
    r"|what (?:is|are) (?:a |an )?(?P<e>.+?) (?:in plain words|in plain english|exactly)"
    r")"
    r"(?: (?:here|again|exactly|in plain words|please|to me))*\s*[?.!]*$",
    re.I,
)

# Plain-words definitions (MEETING_SPEC §11.7: spoken short, no jargon).
GLOSSARY: dict[str, str] = {
    "runway": "Runway is how many months our cash lasts at the current burn, if nothing else changes.",
    "burn": "Burn is how much cash we spend each month, net of what comes in.",
    "burn rate": "Burn rate is how much cash we spend each month, net of what comes in.",
    "net burn": "Net burn is what we spend each month minus what comes in.",
    "gross burn": "Gross burn is everything we spend in a month, before any income.",
    "cash flow": "Cash flow is the money coming in minus the money going out over a period.",
    "revenue": "Revenue is the money customers pay us, before any costs.",
    "mrr": "MRR is monthly recurring revenue: what subscriptions bring in each month.",
    "arr": "ARR is annual recurring revenue: the monthly recurring revenue times twelve.",
    "gross margin": "Gross margin is what is left of revenue after the direct cost of delivering it, as a share.",
    "margin": "Margin is the share of revenue we keep after costs.",
    "ebitda": "EBITDA is profit before interest, tax, depreciation and amortisation: a rough view of operating profit.",
    "profit": "Profit is what is left after all costs are taken from revenue.",
    "break even": "Break even is the point where revenue covers all costs, so we neither make nor lose money.",
    "breakeven": "Break even is the point where revenue covers all costs, so we neither make nor lose money.",
    "payback": "Payback is how long it takes for something to earn back what it cost.",
    "cac": "CAC is customer acquisition cost: what we spend to win one new customer.",
    "ltv": "LTV is lifetime value: what one customer is worth to us over the whole time they stay.",
    "churn": "Churn is the share of customers, or revenue, we lose in a period.",
    "headcount": "Headcount is the number of people we employ.",
    "opex": "Opex is operating expense: the running costs of the business, like salaries and rent.",
    "capex": "Capex is capital expense: one-off spending on things that last, like equipment or a fit-out.",
    "up front": "Up front means the one-off cost at the start, before the monthly costs.",
    "one way door": "A one-way door is a decision that is hard to undo, so we take more care over it.",
    "two way door": "A two-way door is a decision we can easily reverse, so we can move faster on it.",
    "free zone": (
        "A free zone is an area in the UAE with its own licences and tax rules, often with full foreign ownership."
    ),
    "free zone desk": (
        "A free-zone desk is a small licensed desk in a UAE free zone: a legal presence without a full office."
    ),
    "travel led pilot": (
        "A travel-led pilot means serving the market by flying people in, before opening anything there."
    ),
    "pilot": "A pilot is a small, time-boxed trial to test something before committing to it.",
    "scenario": "A scenario is one version of the future we model, such as a low, base or high case.",
    "base case": "The base case is the outcome we think most likely, between the low and high cases.",
    "low case": "The low case is the cautious version of the numbers, where things go worse than expected.",
    "high case": "The high case is the optimistic version of the numbers, where things go better than expected.",
    "assumption": "An assumption is a figure we take as given for now, to confirm before we commit.",
    "vat": "VAT is value-added tax: a tax on sales that businesses collect and pass on.",
    "corporate tax": "Corporate tax is the tax a company pays on its profit.",
}

_PRONOUNS = {"it", "that", "this", "those", "these", "them", "you", "he", "she", "they", "all that", "all this"}
_ARTICLES = re.compile(r"^(?:the|a|an|our|this|that|your)\s+", re.I)


def _key(term: str) -> str:
    words = plain(term).replace("-", " ").replace("\u2019", "'").strip(" ?.!'\"")
    words = re.sub(r"\s+", " ", words)
    return _ARTICLES.sub("", words).strip()


def term_asked(text: str) -> str | None:
    """The term in a "what does X mean?" question, or None. "What is our runway?" is a question about the figure,
    not the word: it is not matched (the Financial Analyst answers it)."""
    found = _ASK.match(" ".join(text.replace("\u2019", "'").split()))
    if found is None:
        return None
    term = next((g for g in found.groups() if g), "")
    term = _key(term)
    if not term or len(term.split()) > 5 or term in _PRONOUNS:
        return None
    return term


def define(term: str) -> str | None:
    """The glossary's plain-words definition (singular or plural), or None."""
    key = _key(term)
    for candidate in (key, key.removesuffix("s"), key.replace(" ", "")):
        if candidate in GLOSSARY:
            return GLOSSARY[candidate]
    return None


def from_brains(term: str, found: Iterable[tuple[str, str]]) -> str | None:
    """From what an agent at the table has written (agent name, its finding): the first sentence that uses the term."""
    key = _key(term)
    if not key:
        return None
    pattern = re.compile(rf"\b{re.escape(key)}\b", re.I)
    for name, text in found:
        for sentence in re.split(r"(?<=[.!?])\s+", " ".join(text.split())):
            if pattern.search(sentence) and len(sentence.split()) >= 4:
                return f"The {name} put it this way: {sentence.rstrip('.')}."
    return None


def answer(term: str, found: Iterable[tuple[str, str]] = ()) -> str:
    """Always an answer: the glossary, else an agent's own words, else a plain line that says so."""
    return (
        define(term)
        or from_brains(term, found)
        or f"I don't have a plain definition of {term} to hand. I'll note it, and the team can explain it after this."
    )
