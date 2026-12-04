"""The meeting itself (M7g-2b, founder brief `docs/design/M7G2_BRIEF.md` §M7g-2b). Code only: no model writes a word.

- Agents report their own findings, one or two sentences each, in their own voice. A finding is taken from the
  agent's own checked answer, and a sentence with a figure is kept only when every figure in it is one the engine
  gave that agent (its tool results); it is then said the spoken way ("about 32 thousand dollars a month").
- The Advisor chairs: she calls on each agent, runs one challenge round (Devil's Advocate challenges a finding, the
  agent who owns it replies once) and sums up with the proposal and its trade-off. She no longer narrates the team.
- A team of one is not a meeting: that agent gives the answer itself, in its own voice (founder re-test R5).
- Closing the meeting (F50): a 2-3 sentence summary from the decision frame (findings, the leading option, what is
  still open), then "Shall I write the memo, or keep this open for later?".
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.agents.verifier import extract_figures, split_sentences, verify_numbers
from app.voice.cast import HOST, name_of
from app.voice.spoken import Spoken, spoken_text, summarise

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
NOT_CLOSED = "Okay, we'll carry on."
FINISH_OR_MOVE_ON = "Shall I finish the summary, or move on?"
_LEAD = (
    r"(?:(?:ok(?:ay)?|right|so|alright|good|great|thanks|thank you)[,.!\s]+)*"
    r"(?:(?:let's|let us|can we|could we|i'd like to|i want to|please|shall we)\s+)?"
)
CLOSE_MEETING = re.compile(
    rf"^{_LEAD}(?:"
    r"(?:end|close|conclude|finish|wrap up)\s+(?:the|this|our)\s+(?:discussion|meeting|session)"
    r"|conclude(?:\s+(?:this|it|here))?"
    r"|wrap(?:\s+(?:it|this|things))?\s+up"
    r"|close meeting"
    r")(?:\s+(?:here|now|for (?:now|today)))?[\s.!,?]*(?:please)?[\s.!?]*$",
    re.I,
)
# What a domain question is about, and so which agent at the table owns it ("That's one for the Financial Analyst").
_OWNERS: list[tuple[str, re.Pattern[str]]] = [
    ("regulatory_tax", re.compile(r"\b(tax|taxes|vat|gst|licen[cs]e|regulat\w*|visa|legal|compliance|permit)\b", re.I)),
    ("people_ops", re.compile(r"\b(hir\w+|staff\w*|people|talent|salar\w+|recruit\w*|headcount)\b", re.I)),
    ("market_scout", re.compile(r"\b(market|competitor\w*|competition|demand|rivals?|local players?)\b", re.I)),
    ("revenue_customer", re.compile(r"\b(customers?|churn|sales|pipeline|deals?|clients?)\b", re.I)),
    (
        "financial_analyst",
        re.compile(
            r"\b(cost\w*|runway|burn|cash|margin|budget|price\w*|spend\w*|afford\w*|money|revenue|numbers?)\b", re.I
        ),
    ),
    ("librarian", re.compile(r"\b(notes?|past decisions?|record|history|last time|before)\b", re.I)),
]
_REPLY_HINT = re.compile(r"\b(assum\w+|if\b|depends?|but\b|however|although|only\b|still\b|unless|even so)", re.I)


@dataclass(frozen=True)
class Line:
    """One line of the meeting: who says it, the words on screen, and the words said (figures the spoken way)."""

    speaker: str
    text: str
    kind: str  # call | report | challenge | reply | sum_up
    spoken: str = ""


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
    rf"^{_LEAD}(?:just\s+)?keep\s+(?:it|this|that|the\s+(?:decision|discussion|meeting))\s+open\b.*$", re.I
)
BACK_TO_ADVISOR = re.compile(
    r"^(?:(?:ok|okay|so|right|thanks|thank you)[,.!\s]+)*(?:(?:let's|let us|can we|take me|bring me)\s+)?(?:go\s+)?"
    r"back\s+to\s+(?:the\s+)?(?:advisor|adviser|whole team|team)\b[\s.,!?]*(?:please[\s.!?]*)?$",
    re.I,
)
ADDRESS_ADVISOR = re.compile(
    r"^(?:(?:hey|hi|ok|okay|so)[,\s]+)?(?:the\s+)?(?:advisor|adviser)\b[,.:!?\s]*(?P<rest>.*)$", re.I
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
    if BACK_TO_ADVISOR.match(text.strip()):
        return ""
    match = ADDRESS_ADVISOR.match(text.strip())
    return match["rest"].strip() if match else None


def owner_of(text: str, team: list[str]) -> str | None:
    """The agent at the table whose part `text` is about, or None."""
    for agent, pattern in _OWNERS:
        if agent in team and pattern.search(text):
            return agent
    return None


def _plain(sentence: str) -> str:
    """A sentence as it would be said: no markdown, no list marks, no citation brackets."""
    out = re.sub(r"\*\*|__|`|^#+\s*|^\s*[-*•]\s+|^\s*\d+[.)]\s+", "", sentence.strip(), flags=re.M)
    return re.sub(r"\s{2,}", " ", out).strip()


def _known(agent: Any) -> list[Any]:
    return [*list(getattr(agent, "facts", []) or []), *list(getattr(agent, "inherited", []) or [])]


def statements(agent: Any) -> list[str]:
    """The agent's own checked sentences that can be said: statements (no questions), short, and with a figure only
    when every figure is one the engine gave it."""
    known = _known(agent)
    out: list[str] = []
    for piece in split_sentences(str(getattr(agent, "text", "") or "")):
        sentence = _plain(piece)
        if len(sentence) < 12 or sentence.endswith("?") or sentence.endswith(":"):
            continue
        if len(sentence.split()) > MAX_WORDS:
            continue
        if extract_figures(sentence) and (not known or verify_numbers(sentence, known)):
            continue  # a figure the engine did not give this agent is never said
        out.append(sentence)
    return out


def _said(sentence: str, currency: str) -> str:
    return spoken_text(sentence, currency)


def finding(agent: Any, currency: str = "USD") -> list[str]:
    """What the agent reports at the table: its first one or two statements."""
    return statements(agent)[:2]


def reporters(result: Any) -> list[Any]:
    """The agents who report, in the order the team was put together, each with something to say."""
    agents = [a for a in getattr(result, "agents", []) or [] if a.status == "done" and a.type not in NOT_REPORTING]
    return [a for a in agents if finding(a)]


def _currency(result: Any) -> str:
    frame = getattr(result, "decision_frame", None)
    return getattr(frame, "currency", None) or "USD"


def _sum_up(spoken: Spoken) -> list[str]:
    """The Advisor's sum-up: the proposal, its trade-off, and what is unverified or assumed (all code's words)."""
    keep = [
        s
        for s in spoken.lead
        if s.startswith(("My proposal", "The trade-off", "Part of this is unverified", "The costs are assumptions"))
    ]
    lines = keep or spoken.lead[:2]
    if lines:
        lines = [f"To sum up: {lines[0][0].lower()}{lines[0][1:]}", *lines[1:]]
    return lines


def meeting_lines(result: Any, *, challenge: bool = True) -> list[Line]:
    """The spoken meeting for a finished decision run with two or more agents reporting: the Advisor calls on each
    agent, who reports in its own voice; one challenge round; the Advisor sums up. [] when it is not a meeting."""
    frame = getattr(result, "decision_frame", None)
    if getattr(result, "status", "done") != "done" or frame is None:
        return []
    people = reporters(result)
    if len(people) < 2:
        return []
    currency = _currency(result)
    lines: list[Line] = []
    for i, agent in enumerate(people):
        call = f"Let's hear what the team found. {agent.name}, you first." if i == 0 else f"{agent.name}?"
        lines.append(Line(HOST, call, "call"))
        report = " ".join(finding(agent, currency))
        lines.append(Line(agent.type, report, "report", _said(report, currency)))
    if challenge:
        lines.extend(challenge_round(result, people, currency))
    for s in _sum_up(summarise(result)):
        lines.append(Line(HOST, s, "sum_up", s))
    return lines


def challenge_round(result: Any, people: list[Any], currency: str = "USD") -> list[Line]:
    """One challenge per decision (brief item 3): Devil's Advocate challenges a finding, its owner replies once."""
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
        Line(HOST, "Devil's Advocate, what would you challenge?", "call"),
        Line("devils_advocate", challenge, "challenge", _said(challenge, currency)),
        Line(HOST, f"{owner.name}, your reply?", "call"),
        Line(owner.type, reply, "reply", _said(reply, currency)),
    ]


def solo_speaker(result: Any) -> str | None:
    """A decision answered by one agent alone: that agent gives the answer, in its own voice (R5)."""
    done = [a for a in getattr(result, "agents", []) or [] if a.status == "done" and a.type not in NOT_REPORTING]
    everyone = [a for a in getattr(result, "agents", []) or [] if a.type not in (HOST, "planner", "verifier")]
    if len(done) == 1 and len(everyone) == 1:
        return str(done[0].type)
    return None


def closing_summary(result: Any) -> list[str]:
    """2-3 sentences from code (F50): what the team found, the leading option, what is still open."""
    frame = getattr(result, "decision_frame", None)
    spoken = summarise(result)
    proposal = next((s for s in spoken.lead if s.startswith("My proposal")), "")
    findings = [
        s
        for s in spoken.lead
        if not s.startswith(("My proposal", "The trade-off", "Part of this", "The costs are", "One warning"))
    ]
    lines: list[str] = []
    if findings:
        lines.append(f"The team found that {findings[0][0].lower()}{findings[0][1:]}")
    if frame is not None and frame.options:
        leading = next((o for o in frame.options if o.name == frame.default_option), frame.options[0])
        lines.append(f"The leading option is {leading.name}.")
    elif proposal:
        lines.append(proposal)
    state = getattr(getattr(result, "verification", None), "state", "verified")
    if state == "not_verified":
        lines.append(STILL_OPEN_UNVERIFIED)
    elif getattr(result, "assumptions_to_confirm", 0):
        lines.append(STILL_OPEN_ASSUMED)
    else:
        lines.append(STILL_OPEN_NOTHING)
    return lines[:3]


def focus_line(topic: str, agent: str | None) -> str:
    """After about four one-to-one turns, or an off-topic turn (brief item 2)."""
    who = f"the {name_of(agent)}" if agent and "advocate" not in agent else name_of(agent) if agent else "the team"
    subject = topic.strip().rstrip(".?") or "the decision"
    if re.match(r"(?i)^(a|an)\s", subject):
        subject = "the " + subject.split(" ", 1)[1]
    return f"Let's stay focused on {subject}. Anything else you'd like to ask {who} before we move on?"


def hand_over(agent: str) -> str:
    """The founder's interruption goes to the Advisor first; she hands it to its owner (brief item 2)."""
    name = name_of(agent)
    return f"That's one for {name}." if "advocate" in agent else f"That's one for the {name}."


def still_working(names: list[str]) -> str:
    """Closing while the team works (F50)."""
    if not names:
        return "The team is still working. Shall I stop and close with what we have?"
    who = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
    verb = "is" if len(names) == 1 else "are"
    return f"{who} {verb} still working. Shall I stop and close with what we have?"
