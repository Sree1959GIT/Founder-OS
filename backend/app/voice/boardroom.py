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
from app.agents.decision_frame import cost_phrase
from app.agents.verifier import extract_figures, format_money, split_sentences, verify_numbers
from app.voice.cast import HOST, name_of
from app.voice.spoken import spoken_text, summarise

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
    """The agent at the table whose part `text` is about, by the role cards' topics (§3), or None."""
    return role_cards.owner_of(text, team)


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


MAX_CARD_FIGURES = 3
MAX_CARD_POINTS = 3
HEADLINE_WORDS = 12
BULLET_WORDS = 12
# §11.34: a slide bullet is the main clause of a sentence; the reasoning after these is what the agent says aloud.
_CLAUSE_END = re.compile(
    r";|\s[\u2013\u2014]\s|,\s(?:so|which|because|but|while|and that)\s|\s(?:because|whereas)\s", re.I
)


def slide_text(sentence: str, words: int = BULLET_WORDS) -> str:
    """§11.34 (F109): a sentence as a short slide line: its main clause, no closing full stop, at most `words` words.
    A figure stays as the sentence had it (the sentence was already checked against the engine)."""
    text = sentence.strip()
    cut = _CLAUSE_END.search(text)
    if cut is not None and cut.start() > 12:
        text = text[: cut.start()]
    text = text.rstrip(" .,;:")
    parts = text.split()
    if len(parts) > words:
        text = " ".join(parts[:words]).rstrip(" ,;:") + "…"
    return text


def presenter_card(agent: Any) -> dict[str, Any] | None:
    """§11.18 (F81): what the agent presents while it speaks: its figures exactly as the engine gave them (value and
    unit, from its metric cards, never from the model's words), their source, and up to three key points (its own
    checked sentences). None when it has nothing to show."""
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
    for citation in getattr(agent, "citations", []) or []:
        label = str(getattr(citation, "heading", "") or getattr(citation, "path", ""))
        if label and label not in sources:
            sources.append(label)
    said = [s for s in statements(agent) if not _DISCLAIMER.search(s)]
    if not figures and not said:
        return None
    # §11.34 (F109): a small slide. A one-line headline, the key figure (exact, from the engine) and up to three short
    # bullets; the agent explains what they mean rather than reading them out.
    headline = slide_text(said[0], HEADLINE_WORDS) if said else str(figures[0]["label"])
    points = [slide_text(s) for s in said[1 : 1 + MAX_CARD_POINTS]]
    return {
        "speaker": getattr(agent, "type", ""),
        "title": getattr(agent, "name", ""),
        "headline": headline,
        "key": figures[0] if figures else None,
        "figures": figures,
        "source": " · ".join(sources[:2]) if sources else "",
        "points": points,
    }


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


def door(reversibility: str | None, decision_type: str | None) -> str:
    """One-way or two-way door: the planner's reversibility, else the decision type (an office, a hire, a raise)."""
    if reversibility in ("one_way", "two_way"):
        return "one-way door" if reversibility == "one_way" else "two-way door"
    return "one-way door" if decision_type in _ONE_WAY_TYPES else "two-way door"


def charter(objective: str, plan: Any = None, frame: Any = None, depth: str = "quick") -> Charter:
    depth = depth if depth in DEPTHS else "quick"
    goals = [str(getattr(g, "goal", g)) for g in (getattr(frame, "goals", None) or [])]
    return Charter(
        objective=objective.strip() or "the decision",
        decision_type=door(getattr(plan, "reversibility", None), getattr(frame, "type", None)),
        done_when=DONE_WHEN,
        time_box=DEPTHS[depth],
        depth=depth,
        constraints=tuple(goals[:3]),
    )


def _options(frame: Any) -> list[Any]:
    return list(getattr(frame, "options", None) or [])


def option_line(option: Any, currency: str) -> str:
    """ "Small office: $5,000.00 up front and $3,000.00 a month, runway down 0.5 months" (engine figures only)."""
    cost = cost_phrase(float(option.one_off or 0), float(option.monthly or 0), lambda v: format_money(v, currency))
    months = getattr(option, "runway_change_months", None)
    if months is None or abs(months) < 0.05:
        runway = "runway unchanged"
    else:
        runway = f"runway {'down' if months < 0 else 'up'} {abs(months):.1f} months"
    return f"{option.name}: {cost}, {runway}"


def options_lines(result: Any) -> list[Line]:
    """§4 phase 4: 2-4 options, always including "wait / do nothing", each with cost and runway effect."""
    frame = getattr(result, "decision_frame", None)
    currency = _currency(result)
    named = _options(frame)[:3]
    parts = [option_line(o, currency) for o in named]
    if not any(re.match(r"(?i)^(wait|do nothing|hold|not now)", o.name) for o in named):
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
    if len(people) < 2:
        return []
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


def closing_summary(result: Any) -> list[str]:
    """§7: a 2-3 sentence summary from code (what was found, the leading option, what is still open), then up to
    three next actions with owners."""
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
    leading = leading_option(result)
    if leading is not None:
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
    return [*lines[:3], next_actions(result)]


def next_actions(result: Any) -> str:
    """§7: up to three next actions with owners ("Confirm the rent quote: you; review in 30 days: me")."""
    actions: list[str] = []
    assumed = _assumptions(result)
    if assumed:
        actions.append(f"confirm the {assumed[0]}: you")
    state = getattr(getattr(result, "verification", None), "state", "verified")
    if state == "not_verified":
        actions.append("check the unverified figures on screen: you")
    actions.append("review in 30 days: me")
    return "Next: " + "; ".join(actions[:3]) + "."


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


# --- MEETING_SPEC §11: dialogue, raised hands, concurrence before conclusions --------------------------------------
_FOLLOW_HINT = re.compile(r"\b(if|unless|depends?|assum\w+|provided)\b", re.I)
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
    if len(people) < 2:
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
    target = (owner_of(challenged[0], team) or team[0]) if challenged else None
    followed = False
    for i, agent in enumerate(people):
        call = f"{agent.name}, what do we know?" if i == 0 else f"{agent.name}?"
        lines.append(Line(HOST, call, "call"))
        report = " ".join(finding(agent, currency))
        hand = "devils_advocate" if agent.type == target else None
        lines.append(Line(agent.type, report, "report", _said(report, currency), hand=hand, card=presenter_card(agent)))
        rest = [s for s in statements(agent) if s not in said and not _DISCLAIMER.search(s)]
        why = next((s for s in rest if _FOLLOW_HINT.search(s)), None)
        if why is not None and not followed and hand is None:
            # §11.5: one short follow-up question to that speaker, where it helps the objective.
            followed = True
            said.add(why)
            lines.append(Line(HOST, FOLLOW_UP.format(name=agent.name), "follow_up"))
            lines.append(Line(agent.type, why, "follow_answer", _said(why, currency)))
        if hand is not None:
            # The raised hand gets the floor when the current speaker finishes: the challenge, its reply, noted.
            lines.extend(_hand_challenge(agent, challenged[0], said, currency))
    lines.append(Line(HOST, ANYTHING_TO_ADD, "phase"))
    quiet = 0
    for agent in people:
        new = [s for s in statements(agent) if s not in said and not _DISCLAIMER.search(s)]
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


def _hand_challenge(owner: Any, challenge: str, said: set[str], currency: str) -> list[Line]:
    rest = [s for s in statements(owner) if s not in said]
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


def recap(result: Any) -> str:
    """§11.13: two sentences: "Welcome back. Last time we found … Shall we pick up from the options?"."""
    found = ""
    for agent in reporters(result):
        said = finding(agent, _currency(result))
        if said:
            found = said[0].rstrip(".!")
            break
    middle = f"Last time we found that {found[0].lower()}{found[1:]}." if found else "Last time we heard the findings."
    return f"{WELCOME_BACK} {middle} {PICK_UP}"


def closing_found(result: Any) -> list[str]:
    """§11.11: the summary without the next actions (they come after "memo or keep open")."""
    return closing_summary(result)[:-1]
