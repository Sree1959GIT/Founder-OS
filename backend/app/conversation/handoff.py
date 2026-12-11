"""F150 (founder test 9 Dec, meeting run_9756a7242a): what the Advisor is doing lives in app state, not in a model.

- `explain_request`: "Can somebody explain more about the runway?" names no agent, only a topic. The topic goes
  straight to the agent whose role card owns it (runway: the Financial Analyst), with no "Does that sound good?".
- `offered_agent`: a reply of hers (written by whichever model answered) that offers one agent ("The Financial Analyst
  can walk you through it. Does that sound good?"). The offer becomes her open question (`Asked(kind="offer")`), so a
  yes answers that offer, whichever model (cloud or local) takes the next turn, and never an earlier question.
"""

from __future__ import annotations

import re

from app.voice.cast import first_names

_LEAD = r"^\W*(?:(?:so|ok|okay|and|but|hey|right|sorry|actually|well|now|then|also)[,\s]+)*"
_WHO = (
    r"(?:some(?:body|one)|any(?:body|one)|one of you|some of you|the team|someone here|"
    r"someone at the table|any of you|one of the team)"
)
_TELL = (
    r"(?:explain|tell (?:me|us)|talk (?:me|us) through|walk (?:me|us) through|go (?:over|through)|"
    r"say (?:a (?:bit|little|word) )?more|clarify|unpack|break down)"
)
_REST = (
    r"(?:\s+(?:a (?:bit|little)|some))?(?:\s+more)?(?:\s+(?:about|on|regarding|of))?\s+(?P<topic>.+?)"
    r"(?:\s+(?:to|for) (?:me|us))?(?:\s+please)?[\s?.!]*$"
)
EXPLAIN = re.compile(
    _LEAD
    + r"(?:(?:can|could|would|will|may)\s+"
    + _WHO
    + r"\s+(?:please\s+)?"
    + _TELL
    + r"|who\s+(?:can|could|would|will)\s+(?:please\s+)?"
    + _TELL
    + r"|i(?:'d| would) like\s+"
    + _WHO
    + r"\s+to\s+"
    + _TELL
    + r")"
    + _REST,
    re.I,
)
# F150 (fix round 9): "I want to understand more on the runway", "Explain the runway", "Tell me about the runway",
# "Help me understand the runway": no agent named, only a topic, which goes to the agent who owns it.
DIRECT = re.compile(
    _LEAD + r"(?:(?:i|we)\s+(?:want|wanna|would\s+like|'d\s+like|need|wish)\s+to\s+(?:understand|know|learn|hear)"
    r"|(?:can|could|would)\s+you\s+(?:please\s+)?(?:help\s+me\s+understand|" + _TELL + r")"
    r"|(?:please\s+)?help\s+(?:me|us)\s+understand|(?:please\s+)?" + _TELL + r")" + _REST,
    re.I,
)
_VAGUE = re.compile(
    r"^(?:it|this|that|them|those|these|more|everything|anything|something|what (?:you|they|he|she) (?:said|meant))$",
    re.I,
)


def explain_request(text: str) -> str | None:
    """The topic of "Can somebody explain (more about) X?" (no agent named), or None."""
    said = text.strip().replace("\u2019", "'")
    match = EXPLAIN.match(said) or DIRECT.match(said)
    if match is None:
        return None
    topic = match["topic"].strip(" ,.;:?!")
    topic = re.sub(r"^(?:more|a\s+bit\s+more|a\s+little\s+more)\s+(?:about|on|regarding|of)\s+", "", topic, flags=re.I)
    if not topic or _VAGUE.match(topic) or len(topic.split()) > 10 or named_agents(topic):
        return None
    return topic


# Long names only: "finance", "tax" or "people" alone in her sentence is a topic, not an agent.
_NAMES: dict[str, tuple[str, ...]] = {
    "financial_analyst": ("financial analyst", "finance analyst"),
    "librarian": ("librarian",),
    "market_scout": ("market scout",),
    "revenue_customer": ("revenue and customer", "revenue & customer"),
    "people_ops": ("people and ops", "people & ops", "people and operations", "people ops"),
    "regulatory_tax": ("regulatory and tax", "regulatory & tax"),
    "prioritiser": ("prioritiser", "prioritizer"),
    "perspective_lens": ("perspective lens",),
    "devils_advocate": ("devil's advocate", "devils advocate"),
}
# B2a: and its first name ("George", "Victor")
_NAMES = {a: (*names, *([first_names()[a].lower()] if a in first_names() else [])) for a, names in _NAMES.items()}


def named_agents(text: str) -> list[str]:
    said = text.lower().replace("\u2019", "'")
    return [agent for agent, names in _NAMES.items() if any(re.search(rf"\b{re.escape(n)}\b", said) for n in names)]


def offered_agent(reply: str) -> str | None:
    """The one agent her reply offers to bring in, when the reply ends on a question to the owner; else None."""
    said = reply.strip()
    if "?" not in said:
        return None
    last = re.split(r"(?<=[.!])\s+", said)[-1]
    if "?" not in last:
        return None
    agents = named_agents(said)
    return agents[0] if len(agents) == 1 else None


# F146 (9 Dec): the one switch line is the fixed "I'm switching to local mode for now."; a model never says its own
# ("Got it, I'll switch over to local mode", "Switching to the cloud model now").
SWITCH_TALK = re.compile(
    r"\b(?:switch\w*|mov\w*|go(?:ing)?|fall\w*|chang\w*)\b(?:\s+\w+){0,3}?\s+(?:to\s+|back\s+to\s+|over\s+to\s+)?"
    r"(?:the\s+)?(?:local|cloud|offline|online|groq|gemini|openai|qwen)\s+(?:mode|model|ai)\b"
    r"|\b(?:switch\w*|mov\w*)\s+over\s+to\s+(?:local|cloud)\b"
    # B1b item 3 (11 Dec): "Yes, we've switched over and are now running on the local LLM model." while the header
    # said Cloud: the model status is the record's (the badge, a status answer), never a model's claim
    r"|\b(?:switched|changed|moved)\s+(?:it\s+)?over\b|\b(?:running|now|we'?re|i'?m|we\s+are|i\s+am)\s+(?:\w+\s+){0,2}?on\s+"
    r"(?:the\s+)?(?:local|cloud|offline|groq|gemini|qwen|ollama)\b|\blocal\s+llm\b",
    re.I,
)


def without_switch_talk(text: str) -> str:
    """`text` without its sentences about switching models or modes (the badge shows a switch; F146)."""
    if not SWITCH_TALK.search(text):
        return text
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    return " ".join(s for s in sentences if not SWITCH_TALK.search(s)).strip()
