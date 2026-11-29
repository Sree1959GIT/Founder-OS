"""Founder F28 (M7b re-test 2026-11-28): only a real decision question names the topic or opens a decision.

"Should we open a Dubai office?" does. Small talk ("But right now I want him…"), questions about the app or the team
("why are you speaking for the Financial Analyst?") and requests ("introduce the team") never do: the topic stays as
it was. The same rule runs in the browser (`isDecisionQuestion` in frontend/src/lib/format.ts).
"""

from __future__ import annotations

import re

# "Should we …", "Can we afford …", "Is it worth …", "What if we …", "How much would it cost to …".
_ASKS = re.compile(
    r"^(?:(?:so|ok|okay|and|now|right|alright|hey|please)[,\s]+)*"
    r"(?:(?:should|shall|can|could|would|do|does|must|will)\s+(?:we|i|the company|our company)\b"
    r"|(?:is|would)\s+it\s+(?:worth|wise|smart|a good idea|better)\b"
    r"|(?:are|am)\s+(?:we|i)\s+(?:ready|able)\s+to\b"
    r"|what\s+if\s+we\b|how\s+much\s+(?:would|will|does|do)\s+it\s+cost\s+(?:us\s+)?to\b"
    r"|which\s+(?:option|one|market|city|country|hire|plan)\s+should\b)",
    re.I,
)
# An instruction about the business itself: "Open a Dubai office", "Hire two engineers in Q2".
_ACTS = re.compile(
    r"^(?:let'?s\s+)?(?:open|hire|launch|raise|cut|expand|enter|buy|build|start|close|move|increase|lower|drop|"
    r"invest|sign|acquire|outsource|relocate|fundraise)\s+(?!you\b|yourself\b|him\b|her\b|them\b|me\b)",
    re.I,
)
# About the app, its team or the conversation: never a decision.
# A noun like "agent" or "advisor" on its own is not meta: "Should we hire a sales agent?" is a decision.
_META = re.compile(
    r"\b(?:(?:are|do|did|can|could|will|would|why)\s+you|introduce|speaking for|speak for|the agents|"
    r"team members?|this app|founderos|microphone)\b",
    re.I,
)
_CHANGE_SPLIT = re.compile(r"\s*(?:\n\s*The founder then added:|· changed:)\s*", re.I)


def question_root(message: str) -> str:
    """The question itself, without the changes stacked on it."""
    return (_CHANGE_SPLIT.split(message)[0] if message else "").strip()


def is_decision_question(message: str) -> bool:
    text = question_root(message)
    words = text.split()
    if len(words) < 3:
        return False
    if _META.search(text):
        return False
    return bool(_ASKS.search(text) or _ACTS.search(text))
