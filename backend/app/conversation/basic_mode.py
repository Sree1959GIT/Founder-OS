"""Basic mode (B4b, design section 7.6): no chat model answers at all.

She says so once and does not pretend: no interview, no team, no sum-up in her words. What the code can do still works
(figures, threads, past decisions, seating, close, "keep it open"); a decision said plainly is saved as an open thread
for when the model is back. She never asks a question in this mode, so she can never ask one twice.

A slow or limited model is not this: that is `intent.LIMITED`, as before.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from loguru import logger

from app.conversation import gate
from app.conversation.classifier import Classified, plain
from app.conversation.decision_text import clean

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
_THREADS = re.compile(r"\b(?:open|kept|saved|my|our|the)\s+(?:threads|discussions|topics|decisions)\b", re.I)


@dataclass
class Basic:
    """What basic mode keeps for one session."""

    said: bool = False  # UNAVAILABLE was said
    unclear: int = 0
    notes: int = 0
    thread: str = ""  # the thread saved last: his next statements are kept with it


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

    known = match(manager.threads.all(), question)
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
