"""Basic mode (B4b, design section 7.6): no chat model answers at all.

She says so once and does not pretend: no interview, no team, no sum-up in her words. What the code can do still works
(figures, threads, past decisions, seating, close, "keep it open"); a decision said plainly is saved as an open thread
for when the model is back. She never asks a question in this mode, so she can never ask one twice.

A slow or limited model is not this: that is `intent.LIMITED`, as before.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

from loguru import logger

from app.agents.runtime import metrics_named, single_metric
from app.conversation import gate
from app.conversation.classifier import Classified, plain
from app.conversation.decision_text import clean
from app.conversation.threads import content_words, spoken_day

if TYPE_CHECKING:
    from app.conversation.manager import ConversationManager, Session, TurnOutcome
    from app.conversation.threads import TopicThread

UNAVAILABLE = gate.app_line(
    "My full model isn't available right now, so I can show your numbers, past decisions and open threads, but I can't "
    "discuss them properly."
)
BACK = gate.app_line("My full model is back.")
BADGE = "Basic mode · no chat model"
ONE_LINE = "If you have a decision in mind, give it to me in one line that starts with Should we, and I'll keep it."
WHAT_WORKS = "What does work now: a number from your books, a past decision, your open threads, and saving a decision."
RETRY_S = 15.0  # how long "no model" is believed before the next turn tries again
_NOTED = ("I've noted that with {t}.", "I've added that to {t}.", "That's on {t} too.", "Kept with {t}.")
_WAITS = ("That has to wait for my full model.", "I'll need my full model for that.",
          "I can't take that further without my full model.")  # fmt: skip
IN_ROOM = "We're in the boardroom already."
NO_ROOM = "The boardroom needs my full model, so we'll go there when it's back."
LATER = "The findings are on the screen. We'll go through them when my full model is back."
CLOSED = "The meeting is closed, and your decision stays open."
CLOSED_DECIDED = "The meeting is closed, and that's on record."
# B4-fix1 F9 (b): any number from the books. The question he asked, in the words the routine answers.
_ASKS = re.compile(
    r"^\W*(?:(?:and|so|ok|okay|well|please|now)\W+)*(?:what|how|show|tell|give|can you|could you|do you know|"
    r"do we know|where|why|our|my|current|i want to know|i'd like to know)\b|\?\s*$",
    re.I,
)
_SUPPOSES = re.compile(r"\b(?:should|would|could|will|if|might|shall)\b", re.I)
_BOOKS = (
    ("cash", r"cash|money|bank balance|in the bank", "What's our cash balance?"),
    ("customers", r"how many (?:\w+ )?(?:customers|clients)|customer count|number of (?:\w+ )?(?:customers|clients)",
     "How many customers do we have?"),
    ("revenue", r"revenues?|sales|turnover|income", "What's our revenue?"),
    ("headcount_cost", r"salar(?:y|ies)|wages|staff costs?", "What's our payroll?"),
    ("gross_burn", r"costs?|expenses|spend(?:ing)?|outgoings", "What's our gross burn?"),
)  # fmt: skip
# F9 (c): what was decided before, also as the recogniser hears it ("What do we decide last week?")
_DECIDED = re.compile(
    r"\b(?:what|which|when|did|have|has)\b.*\b(?:decided?|agreed?|decisions?)\b|"
    r"\b(?:past|last|previous|earlier|recent|made|our)\s+decisions?\b",
    re.I,
)
_WHEN_SAID = (
    (r"\btoday\b", "today", 0, 0),
    (r"\byesterday\b", "yesterday", 1, 1),
    (r"\b(?:last|past|this) week\b", "in the last two weeks", 14, 0),
    (r"\b(?:last|past|this) month\b", "in the last two months", 62, 0),
)
_THREADS = re.compile(r"\b(?:open|kept|saved|my|our|the)\s+(?:threads|discussions|topics|decisions)\b", re.I)


_ROOM = re.compile(r"\b(?:go|move|take|get|head|switch|back)\b.*\bboard\s?room\b", re.I)


@dataclass
class Basic:
    """What basic mode keeps for one session."""

    said: bool = False  # UNAVAILABLE was said
    unclear: int = 0
    notes: int = 0
    thread: str = ""  # the thread saved last: his next statements are kept with it


def statements(text: str) -> str:
    """A line without its questions (F9 (a)): nothing is asked while no model could follow the answer."""
    return " ".join(s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s and not s.rstrip("\"')").endswith("?"))


def figure_asked(text: str) -> str:
    """The one-number question this line asks, in words a routine answers ("What's our gross burn?"); "" for none."""
    said = " ".join(text.replace("\u2019", "'").split())
    if single_metric(said):
        return said
    if not _ASKS.search(said) or _SUPPOSES.search(said) or _DECIDED.search(said):
        return ""
    named = metrics_named(said)
    if named:
        return f"What's our {named[0][0]}?"
    return next((ask for _, words, ask in _BOOKS if re.search(rf"\b(?:{words})\b", said, re.I)), "")


def asks_what_was_decided(text: str) -> bool:
    return bool(_DECIDED.search(text)) and not clean(text).startswith("Should we")


def decided_line(manager: ConversationManager, text: str, today: date | None = None) -> str:
    """What was decided before, from the threads and the decision notes, by code."""
    today = today or date.today()
    found: dict[str, tuple[str, str]] = {}  # title -> (day, what)
    for t in manager.threads.all():
        if t.status == "decided":
            found[t.title] = (t.updated[:10], t.decision)
    for r in manager.decision_notes():
        if r.is_decided:
            found.setdefault(r.title, (str(r.decided or r.drafted_on() or "")[:10], r.decision))
    rows = sorted(((day, title, what) for title, (day, what) in found.items()), reverse=True)
    about = content_words(
        re.sub(r"(?i)\b(?:decided?|decisions?|agreed?|last|past|week|month|today|yesterday)\b", " ", text)
    )
    on_it = [r for r in rows if about & content_words(f"{r[1]} {r[2]}")]
    when = ""
    for pattern, words, oldest, newest in _WHEN_SAID:
        if re.search(pattern, text, re.I):
            first, last = today - timedelta(days=oldest), today - timedelta(days=newest)
            inside = [r for r in on_it or rows if r[0] and first.isoformat() <= r[0] <= last.isoformat()]
            when, on_it = words, inside
            break
    chosen = on_it or ([] if when else rows)
    lead = ""
    if not chosen:
        if not rows:
            return "I have no past decisions on record yet."
        lead, chosen = f"I have no decision on record from {when.removeprefix('in ')}. ", rows[:1]
    told = [f"{_day_of(day)}{title}{': ' + what.rstrip('.') if what else ''}" for day, title, what in chosen[:3]]
    return f"{lead}{'The latest is' if lead else 'On record'}: {'; '.join(told)}."


def _day_of(day: str) -> str:
    try:
        return f"on {spoken_day(day)}, "
    except ValueError:
        return ""


def note_of(text: str) -> str:
    """His statement worth keeping with the saved thread, in his own words; "" for a question, a bare yes or a
    remark with nothing in it."""
    said = " ".join(text.split())
    if said.endswith("?") or len(plain(said).split()) < 5:
        return ""
    asks = re.match(r"(?i)\W*(?:tell|show|give|what|who|how|why|when|so what|can you|could you)\b", said)
    return "" if asks else said


def save_decision(manager: ConversationManager, session: Session, question: str) -> tuple[TopicThread, bool]:
    """The decision as an open thread, saved for later: (thread, new). A thread already about it is not doubled."""
    from app.conversation.threads import TopicThread, match

    known = manager.threads.open_twin(question) or match(manager.threads.all(), question)
    if known is not None:
        return known, False
    counsel = session.counsel
    said = list(session.context)
    thread = TopicThread(
        title=manager.threads.distinct_title(question),
        question=question,
        context=said[-6:],
        asked=list(counsel.asked) if counsel is not None else [],
        later=True,
    )
    session.context = []
    manager.threads.save(thread)
    logger.info("Basic mode: {!r} saved as an open thread for later", thread.title)
    return thread, True


def turn(manager: ConversationManager, session: Session, text: str) -> TurnOutcome:
    """One owner turn that needs the chat model, with none there."""
    basic = session.basic
    rules = Classified(kind="answerable_now", by="rules")
    lines: list[str] = []
    if not basic.said:
        basic.said = True
        lines.append(UNAVAILABLE)
    if asks_what_was_decided(text):
        basic.unclear = min(basic.unclear, 1)
        session.asked = None
        lines.append(decided_line(manager, text))
        return manager._reply(session, rules, " ".join(lines), session.run_id)
    if _ROOM.search(text):
        lines.append(IN_ROOM if session.floor.in_meeting else NO_ROOM)
        return manager._reply(session, rules, " ".join(lines), session.run_id)
    question = clean(text, session.explored)
    if not question:  # what was on the table when the model went away is kept, not lost
        pending = session.floor.pending
        counsel = session.counsel
        question = (pending.question if pending is not None else "") or (counsel.decision() if counsel else "")
    note = note_of(text)
    if question:
        thread, new = save_decision(manager, session, question)
        basic.thread, basic.unclear = thread.id, min(basic.unclear, 1)
        if new:
            lines.append(f"I've saved {thread.title} as an open thread for when it's back.")
        else:
            lines.append(f"{thread.title} is already one of your open threads, so it's kept.")
    elif _THREADS.search(text) and (waiting := manager.threads.waiting()):
        basic.unclear = min(basic.unclear, 1)
        lines.append(f"Your open threads: {', '.join(t.title for t in waiting[:5])}.")
    elif note and (kept := manager.threads.get(basic.thread or session.thread_id)) is not None:
        if note not in kept.context:
            kept.context = [*kept.context, note][-6:]
            manager.threads.save(kept, touch=True)
        lines.append(_NOTED[basic.notes % len(_NOTED)].format(t=kept.title))
        basic.notes += 1
    else:
        basic.unclear += 1
        if basic.unclear == 1:
            lines.append(ONE_LINE)
        elif basic.unclear == 2:
            lines.append(WHAT_WORKS)
        else:  # never silent, never a question: a short line, in turn
            lines.append(_WAITS[basic.unclear % len(_WAITS)])
    session.counsel = session.asked = None
    running = manager._running(session)
    if manager._pending_agreement(running) and running is not None:
        manager._drop_proposal(session, running)
    session.floor.pending = None
    return manager._reply(session, rules, " ".join(lines), session.run_id)


def back_line(manager: ConversationManager, session: Session) -> tuple[str, Any]:
    """What she says once when the model is back, and the thread it offers (None: nothing saved, or no place to ask)."""
    thread = manager.threads.get(session.basic.thread)
    session.basic = Basic()
    if thread is None or thread.status not in ("open", "kept", "proposed") or session.floor.in_meeting:
        return BACK, None
    return f"{BACK} Shall we pick up {thread.title}?", thread
