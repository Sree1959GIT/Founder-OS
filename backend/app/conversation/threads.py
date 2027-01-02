"""B3 Parts A-B (design part 4, MEETING_SPEC §8, 11.47, 11.48): threads and the agents' memory across meetings.

A thread is one topic over days, saved as `data/<ws>/threads/<id>.json`: its status (open, kept, decided, dropped),
the decision line, the intent (what, why, limits), the team, who was introduced, the meetings and memos, the open
items, where it stands, and each agent's own memory on it (what it found, what it said, what the owner asked it, what
was decided), each entry dated. The last meeting's result and plan are kept as JSON so "Continue a discussion" works
after a restart.

Figures in memory are the engine's sentences as they were said; a model never re-computes them.
"""

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal

from loguru import logger
from pydantic import BaseModel, Field

Status = Literal["open", "kept", "proposed", "decided", "dropped"]  # B3-fix2 item 6: a memo proposes
KEEP_PER_KIND = 12  # entries kept per agent and kind (newest)
PROMPT_CHARS = 2400  # ~600 tokens of an agent's own memory in its prompt (inside the record's ~1,200-token budget)


def today() -> str:
    return date.today().isoformat()


class Entry(BaseModel):
    text: str
    on: str = Field(default_factory=today, description="ISO date")


class AgentMemory(BaseModel):
    found: list[Entry] = Field(default_factory=list)
    said: list[Entry] = Field(default_factory=list)
    asked: list[Entry] = Field(default_factory=list)
    decided: list[Entry] = Field(default_factory=list)

    def add(self, kind: str, text: str, on: str | None = None) -> bool:
        items: list[Entry] = getattr(self, kind)
        text = " ".join(text.split())
        if not text or any(e.text == text for e in items):
            return False
        items.append(Entry(text=text, on=on or today()))
        del items[:-KEEP_PER_KIND]
        return True


class Intent(BaseModel):
    what: str = ""
    why: str = ""
    limits: str = ""


class MeetingRef(BaseModel):
    run_id: str
    on: str = Field(default_factory=today)
    ended: str = ""  # closed | kept | decided | dropped | ""


class TopicThread(BaseModel):
    id: str = Field(default_factory=lambda: f"thr_{uuid.uuid4().hex[:10]}")
    title: str
    question: str = ""
    status: Status = "open"
    decision: str = ""  # the decision line once decided ("Start with a travel-led pilot.")
    proposed: str = ""  # B3-fix2 item 6: the option a memo proposes ("Travel-led pilot"), until he decides
    intent: Intent = Field(default_factory=Intent)
    team: list[str] = Field(default_factory=list)
    introduced: list[str] = Field(default_factory=list)
    meetings: list[MeetingRef] = Field(default_factory=list)
    memos: list[str] = Field(default_factory=list)
    open_items: list[str] = Field(default_factory=list)
    owners: dict[str, str] = Field(default_factory=dict)  # B3-fix4 A2: open item -> the agent it belongs to
    context: list[str] = Field(default_factory=list)  # B4b (6.4): his own words about it, never the decision
    asked: list[str] = Field(default_factory=list)  # B4b (7.6): what she already asked about it (never twice)
    later: bool = False  # saved in basic mode, never discussed yet
    stands: str = ""  # where it stands, one sentence
    created: str = Field(default_factory=lambda: datetime.now(UTC).isoformat(timespec="seconds"))
    updated: str = Field(default_factory=lambda: datetime.now(UTC).isoformat(timespec="seconds"))
    memory: dict[str, AgentMemory] = Field(default_factory=dict)
    result: dict[str, Any] | None = None  # the last meeting's ChatResult (JSON), to continue after a restart
    plan: dict[str, Any] | None = None  # …and its plan

    # --- reading ---------------------------------------------------------------------------------------------------
    def status_line(self) -> str:
        """One line for the Home list: "Kept open on 14 Dec: the travel-led pilot leads." """
        when = _day(self.updated)
        how = {"open": "Open", "kept": "Kept open", "proposed": "Proposed", "decided": "Decided", "dropped": "Dropped"}[
            self.status
        ]
        rest = self.decision if self.status == "decided" and self.decision else self.stands
        if self.status == "proposed" and self.proposed:
            rest = f"the memo proposes {self.proposed}; not decided yet"
        return f"{how} on {when}" + (f": {rest.rstrip('.')}." if rest else ".")

    def last_meeting(self) -> MeetingRef | None:
        return self.meetings[-1] if self.meetings else None

    def of(self, agent: str) -> AgentMemory:
        return self.memory.setdefault(agent, AgentMemory())

    def agent_block(self, agent: str) -> str:
        """B1: the agent's own memory on this thread, for its prompt (compact, newest first)."""
        mem = self.memory.get(agent) or AgentMemory()
        parts: list[str] = []
        for kind, label in (("found", "You found"), ("said", "You said"), ("asked", "The owner asked you"),
                            ("decided", "Decided")):  # fmt: skip
            items = list(reversed(getattr(mem, kind)))[:4]
            parts.extend(f"- {label} ({e.on}): {e.text}" for e in items)
        decided = [] if mem.decided else [f"- Decided ({_day(self.updated)}): {self.decision}"] if self.decision else []
        lines = [*parts, *decided]
        # B3-fix2 item 18: what the other agents found and said in earlier meetings of this thread (their last point)
        from app.conversation.record import called

        for other, theirs in self.memory.items():
            if other == agent:
                continue
            last = [*theirs.found, *theirs.said][-1:] if (theirs.found or theirs.said) else []
            lines.extend(f"- {called(other)} said ({e.on}): {e.text}" for e in last)
        if self.context:
            lines.append(
                "- The owner's own words about it (context, not the decision): " + " / ".join(self.context[-3:])
            )
        if not lines:
            return ""
        head = f'Your memory of the thread "{self.title}" (from earlier meetings; figures as the engine gave them):'
        block = "\n".join([head, *lines])
        return block[:PROMPT_CHARS]

    def words(self) -> set[str]:
        return content_words(f"{self.title} {self.question} {self.intent.what}")


# --- matching a new topic against the threads ----------------------------------------------------------------------
_STOP = frozenset(
    [
        "the",
        "a",
        "an",
        "to",
        "of",
        "in",
        "on",
        "for",
        "and",
        "or",
        "we",
        "our",
        "us",
        "i",
        "my",
        "is",
        "are",
        "be",
        "should",
        "would",
        "could",
        "can",
        "do",
        "does",
        "with",
        "at",
        "by",
        "it",
        "this",
        "that",
        "what",
        "how",
        "why",
        "when",
        "where",
        "which",
        "open",
        "start",
        "get",
        "have",
        "make",
        "new",
        "more",
        "about",
        "there",
        "their",
        "them",
        "they",
        "you",
        "your",
        "from",
        "into",
        "whether",
        "if",
        "not",
        "now",
        "next",
        "let",
        "lets",
        "let's",
        "need",
        "want",
        "think",
        "thinking",
        "considering",
        "exploring",
    ]
)


_PARTED = re.compile(r"\b(part|full|pop)[\s-](time|up)\b", re.I)  # "part time", "part-time" -> "parttime" (F52)


def content_words(text: str) -> set[str]:
    words = re.findall(r"[a-z][a-z'-]+", _PARTED.sub(r"\1\2", text.lower()))
    return {w.rstrip("s") if len(w) > 4 else w for w in words if w not in _STOP and len(w) > 2}


def match(threads: list[TopicThread], question: str) -> TopicThread | None:
    """A3: the open or kept thread this new topic is about (shares a place or most of its content words), or None.
    Never a decided or dropped thread."""
    asked = content_words(question)
    if not asked:
        return None
    best: tuple[float, TopicThread] | None = None
    for thread in threads:
        if thread.status not in ("open", "kept", "proposed"):
            continue
        have = thread.words()
        if not have:
            continue
        shared = asked & have
        places = {w for w in shared if w in _PLACES}
        score = len(shared) / max(1, min(len(asked), len(have)))
        if places:
            score = max(score, 0.75)
        if score >= 0.6 and (best is None or score > best[0]):
            best = (score, thread)
    return best[1] if best is not None else None


def places_in(words: set[str]) -> set[str]:
    return {w for w in words if w in _PLACES}


# Places the workspace talks about; a shared place name is the same topic ("Dubai office" / "a Dubai pilot")
_PLACES = frozenset(
    [
        "dubai",
        "london",
        "singapore",
        "india",
        "bangalore",
        "bengaluru",
        "mumbai",
        "delhi",
        "chennai",
        "hyderabad",
        "pune",
        "berlin",
        "paris",
        "amsterdam",
        "riyadh",
        "doha",
        "abudhabi",
        "abu",
        "dhabi",
        "uae",
        "usa",
        "us",
        "america",
        "canada",
        "toronto",
        "sydney",
        "melbourne",
        "tokyo",
        "jakarta",
        "nairobi",
        "lagos",
        "europe",
        "asia",
        "africa",
    ]
)


def known_place(text: str) -> str:
    """A place named in lower case ("the one in dubai" -> "Dubai"), or ""."""
    return next((w.title() for w in re.findall(r"[a-z]+", text.lower()) if w in _PLACES and w not in ("us", "abu")), "")


_WHEN = re.compile(
    r"\b(?:before|by|after|until|in|within|this|next)\s+(?:the\s+)?(?:january|february|march|april|may|june|july|"
    r"august|september|october|november|december|q[1-4]|spring|summer|autumn|winter|year|quarter|month|\d{4})\b",
    re.I,
)


def short_title(question: str) -> str:
    """ "Should we open an office in Dubai?" -> "Opening an office in Dubai" is too long for a list; keep the content:
    "Dubai office"; falls back to the question cut to 6 words."""
    # B4-fix1 F9: an amount is content too: "Raise prices by 10%", never "Raise prices by"
    words = re.findall(r"[A-Za-z][\w'&-]*|[$€£₹]?\d+(?:[.,]\d+)*(?:%|[kKmM]\b)?", question)
    places = [w for w in words if w.lower() in _PLACES]
    nouns = [w for w in words if w.lower() not in _STOP and w.lower() not in _PLACES and len(w) > 2 and w[0].isalpha()]
    if places and nouns:
        noun = next((n for n in nouns if n.lower() not in ("small", "full", "local", "remote")), nouns[0])
        lower = [w.lower() for w in words]
        if noun.lower() != "office" and "office" in lower and lower.index("office") == lower.index(noun.lower()) + 1:
            noun = f"{noun} office"  # "a sales office in Dubai" -> "Dubai sales office", never "Dubai sales"
        return f"{places[0]} {noun.lower()}"
    # B3-fix item 15: "Should we hire a CFO?" -> "Hire a CFO" (never "Should we hire a CFO" as a title)
    while words and words[0].lower() in _ASKING:
        words = words[1:]
    out = " ".join(words[:6]).strip()
    return out[:1].upper() + out[1:] if out else "A discussion"


_CUT_SHORT = re.compile(r"\b(?:by|to|for|of|with|at|in|on|from|than|about|over|under)$", re.I)


_NUMBER = re.compile(r"\s*\(\d+\)\s*$")


def title_key(title: str) -> str:
    """Two titles with the same key are the same discussion: case, hyphens, articles and the "(3)" aside. B4-fix7 F52:
    word endings and word breaks too ("Hiring a parttime CFO" is "Hire a part-time CFO")."""
    words = re.findall(r"[a-z0-9$%€£₹&]+", _NUMBER.sub("", title.strip()).lower().replace("'", ""))
    kept = [w for w in words if w not in ("a", "an", "the", "our", "now")]
    return "".join(re.sub(r"(?:ing|ed|es|e|s)$", "", w) if len(w) > 3 else w for w in kept)


def broken_title(title: str) -> bool:
    """B3-fix5 C1: a title made from a line that is no decision: "Go ahead with sorry I didn't" (her echo), "Go ahead
    with it running before" (B3-fix4 A1), "Sorry I didn't follow"."""
    from app.conversation.agree import about_the_meeting, apology, broken_decision

    rest = re.sub(r"(?i)^(?:should\s+we\s+|whether\s+to\s+)?go\s+ahead\s+with\s+", "", (title or "").strip())
    wrapped = rest != title.strip()
    raw = broken_decision(f"go ahead with {rest}") if wrapped else about_the_meeting(rest)
    return bool(rest) and (apology(rest) or raw)


_ASKING = frozenset(
    [
        "should",
        "shall",
        "can",
        "could",
        "would",
        "will",
        "do",
        "does",
        "is",
        "are",
        "we",
        "i",
        "i'm",
        "im",
        "us",
        "our",
        "you",
        "it",
        "it's",
        "worth",
        "thinking",
        "of",
        "about",
        "whether",
        "to",
        "maybe",
    ]
)


def _day(iso: str) -> str:
    try:
        d = datetime.fromisoformat(iso).date()
    except ValueError:
        try:
            d = date.fromisoformat(iso[:10])
        except ValueError:
            return iso
    return f"{d.day} {d.strftime('%b')}"


def _substance(thread: TopicThread) -> str:
    """B4b (A10): what makes a thread's date move: the decision, what is open, the team, and what the agents found or
    was decided. Opening it, looking, talking and closing it as it was do not ("open" and "kept" are the same)."""
    status = "open" if thread.status in ("open", "kept") else thread.status
    kept = {a: [[e.text for e in m.found], [e.text for e in m.decided]] for a, m in sorted(thread.memory.items())
            if m.found or m.decided}  # fmt: skip
    return json.dumps(
        [thread.question, thread.decision, thread.proposed, status, thread.open_items, sorted(thread.team), kept]
    )


def spoken_day(iso: str) -> str:
    """ "14 Dec" """
    return _day(iso)


def _take_over(main: TopicThread, other: TopicThread) -> None:
    """F52: what `other` (older) holds goes to `main`; where both say something, the newer one counts."""
    main.meetings = [*(m for m in other.meetings if m.run_id not in {x.run_id for x in main.meetings}), *main.meetings]
    for name in ("team", "introduced", "memos", "open_items", "asked"):
        setattr(main, name, list(dict.fromkeys([*getattr(main, name), *getattr(other, name)])))
    main.context = list(dict.fromkeys([*other.context, *main.context]))[-6:]
    main.owners = {**other.owners, **main.owners}
    main.created = min(main.created, other.created)
    main.later = main.later and other.later
    for name in ("question", "stands", "proposed", "result", "plan"):
        if not getattr(main, name):
            setattr(main, name, getattr(other, name))
    for name in ("what", "why", "limits"):
        if not getattr(main.intent, name):
            setattr(main.intent, name, getattr(other.intent, name))
    for agent, theirs in other.memory.items():
        mine = main.of(agent)
        for kind in ("found", "said", "asked", "decided"):
            own = getattr(mine, kind)
            own[:0] = [e for e in getattr(theirs, kind) if e.text not in {x.text for x in own}]
            own.sort(key=lambda e: e.on)
            del own[:-KEEP_PER_KIND]


class ThreadStore:
    """`directory` None: memory only (tests). Every write is atomic (a temp file, then replace)."""

    def __init__(self, directory: Path | None = None) -> None:
        self.directory = directory
        self._lock = threading.Lock()
        self._cache: dict[str, TopicThread] = {}
        self._marks: dict[str, str] = {}  # B4b (A10): each thread's substance as last read or saved
        self._titles: dict[str, str] = {}  # B3-fix5 C1: each thread's title as first framed (set once)

    def _path(self, thread_id: str) -> Path | None:
        if self.directory is None or not re.fullmatch(r"thr_[0-9a-f]{6,32}", thread_id):
            return None
        return self.directory / f"{thread_id}.json"

    def save(self, thread: TopicThread, *, touch: bool | None = None, retitle: bool = False) -> TopicThread:
        """`touch` None: the date moves when the thread's substance changed since it was last read or saved (B4b, A10;
        `_substance`); True: it moves (a new meeting, a note); False: it never does (B3-fix4 B3: opening it).
        B3-fix5 C1: the title is set once, when the decision is first framed; a later save never
        changes it (`retitle`: the startup repair and the dev control only)."""
        known = self._titles.get(thread.id)
        if known is not None and thread.title != known and not retitle:
            logger.warning("Thread {}: title {!r} kept; a later line never renames it (was given {!r})", thread.id,
                           known, thread.title)  # fmt: skip
            thread.title = known
        elif known is None:
            logger.info("Thread {} created: {!r} (question {!r})", thread.id, thread.title, thread.question)
        elif thread.title != known:
            logger.info("Thread {} title changed: {!r} -> {!r}", thread.id, known, thread.title)
        self._titles[thread.id] = thread.title
        now, before = _substance(thread), self._marks.get(thread.id)
        self._marks[thread.id] = now
        if touch or (touch is None and now != before):
            thread.updated = datetime.now(UTC).isoformat(timespec="seconds")
        self._cache[thread.id] = thread
        path = self._path(thread.id)
        if path is None:
            return thread
        try:
            with self._lock:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(".tmp")
                tmp.write_text(thread.model_dump_json(indent=1), encoding="utf-8")
                os.replace(tmp, path)
        except OSError as exc:  # a thread helps the next meeting; it never stops this one
            logger.warning("Thread {} not saved: {}", thread.id, exc)
        return thread

    def get(self, thread_id: str | None) -> TopicThread | None:
        if not thread_id:
            return None
        if thread_id in self._cache:
            return self._cache[thread_id]
        path = self._path(thread_id)
        if path is None or not path.exists():
            return None
        try:
            thread = TopicThread.model_validate(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError) as exc:
            logger.warning("Thread {} not read: {}", thread_id, exc)
            return None
        self._cache[thread.id] = thread
        self._marks[thread.id] = _substance(thread)
        self._titles.setdefault(thread.id, thread.title)
        return thread

    def all(self) -> list[TopicThread]:
        """Every thread, newest first."""
        if self.directory is not None and self.directory.exists():
            for path in self.directory.glob("thr_*.json"):
                self.get(path.stem)
        return sorted(self._cache.values(), key=lambda t: t.updated, reverse=True)

    def repair_titles(self) -> list[tuple[str, str, str]]:
        """B3-fix5 C1 (d): once at startup, a thread whose title came from a line that is no decision ("Go ahead with
        sorry I didn't", "Go ahead with it running before") gets its original decision's title back: from its own
        first-framed question, its last meeting's question, or else the decision it interrupted (the thread changed
        last before it was made). Returns (id, old title, new title) for each one repaired."""
        repaired: list[tuple[str, str, str]] = []
        threads = self.all()
        for thread in threads:
            if not broken_title(thread.title):
                if self._repair_inside(thread, thread.title):
                    self.save(thread, touch=False)
                    repaired.append((thread.id, thread.title, thread.title))
                whole = short_title(thread.question) if thread.question else ""
                if _CUT_SHORT.search(thread.title) and whole.startswith(f"{thread.title} "):
                    old, thread.title = thread.title, self.distinct_title(thread.question)  # F9: "Raise prices by"
                    self.save(thread, touch=False, retitle=True)
                    repaired.append((thread.id, old, thread.title))
                continue
            earlier = [t for t in threads if t.id != thread.id and t.updated <= thread.created
                       and not broken_title(t.title)]  # fmt: skip
            sources = [thread.question, thread.intent.what, str((thread.result or {}).get("message") or "")]
            if earlier:
                sources.append(max(earlier, key=lambda t: t.updated).question)
            clean = next((q for q in sources if q.strip() and not broken_title(short_title(q))), "")
            old = thread.title
            if not clean:  # B4-fix1 F7: nothing clean to name it by: its day, never the raw words
                made = datetime.fromisoformat(thread.created)
                day = f"{made.day} {made:%B}"
                clean, thread.title = f"What did we discuss on {day}?", self._free(f"Discussion on {day}")
            else:
                thread.title = self.distinct_title(clean)
            if not thread.question.strip() or broken_title(short_title(thread.question)):
                thread.question = clean
            self._repair_inside(thread, thread.title)
            self.save(thread, touch=False, retitle=True)
            logger.info("Thread {} repaired at startup: {!r} -> {!r}", thread.id, old, thread.title)
            repaired.append((thread.id, old, thread.title))
        return repaired

    @staticmethod
    def _repair_inside(thread: TopicThread, title: str) -> bool:
        """B4-fix2 F20 (29 Dec: the table still said "Go ahead with it's a local…" after the title was repaired): the
        raw words in the thread's question, and in its saved result and plan, which name the table's topic. True when
        something was changed."""
        from app.conversation.decision_text import clean
        from app.conversation.raw_text import raw_inside, without_raw

        before = thread.model_dump_json()
        question = thread.question
        if raw_inside(question):
            sources = [thread.intent.what, *thread.context]
            question = next((q for q in map(clean, sources) if q), "") or f"What should we decide about {title}?"

        def mend(value: Any, key: str = "") -> Any:
            if isinstance(value, dict):
                return {k: mend(v, k) for k, v in value.items()}
            if isinstance(value, list):
                return [mend(v, key) for v in value]
            if not isinstance(value, str) or not raw_inside(value):
                return value
            if key in ("message", "question", "objective"):
                return question
            return title if key in ("subject", "title", "name") else without_raw(value)

        fixed = mend({"result": thread.result, "plan": thread.plan})
        thread.question, thread.result, thread.plan = question, fixed["result"], fixed["plan"]
        thread.stands = without_raw(thread.stands)
        thread.open_items = [x for x in thread.open_items if not raw_inside(x)]
        for memory in thread.memory.values():
            memory.found = [e for e in memory.found if not raw_inside(e.text)]
        return thread.model_dump_json() != before

    def by_run(self, run_id: str | None) -> TopicThread | None:
        if not run_id:
            return None
        return next((t for t in self.all() if any(m.run_id == run_id for m in t.meetings)), None)

    def open_twin(self, question: str) -> TopicThread | None:
        """B4-fix3 F18 (founder rule, 31 Dec): the open thread this question's title already belongs to ("Dubai office"
        and "Dubai office (3)", "Hire a part time CFO" and "Hire a part-time CFO"). A second one is never made: what is
        new about it goes on that thread. None: a title of its own ("Dubai office (before March)" included).
        B4-fix7 F52: with none open, the one he dropped (raised again, it is the same discussion)."""
        key = title_key(short_title(question))
        candidates = [*self.waiting(), *(t for t in self.all() if t.status == "dropped")]
        twin = next((t for t in candidates if title_key(t.title) == key), None)
        if twin is None or title_key(self.distinct_title(question)) != key:
            return None
        return twin

    def create(self, question: str, team: list[str] | None = None) -> TopicThread:
        return self.save(TopicThread(title=self.distinct_title(question), question=question, team=list(team or [])))

    def waiting(self) -> list[TopicThread]:
        return [x for x in self.all() if x.status in ("open", "kept", "proposed")]

    def distinct_title(self, question: str) -> str:
        """B3-fix4 B4 (17 Dec: two threads both titled "Dubai office"): a title no other thread has; a second thread
        on the same topic says what sets it apart ("Dubai office (before March)"), else is numbered."""
        title = short_title(question)
        taken = {t.title.lower() for t in self.all()}
        if title_key(title) in {title_key(t) for t in taken if not _NUMBER.search(t)}:
            taken.add(title.lower())  # F52: "Hire a part time CFO" next to "Hire a part-time CFO"
        when = _WHEN.search(question)
        if title.lower() in taken and when is not None and f"{title} ({when.group(0)})".lower() not in taken:
            return f"{title} ({when.group(0)[:1].lower()}{when.group(0)[1:]})"
        return self._free(title, taken)

    def merge_twins(self) -> list[tuple[str, str]]:
        """B4-fix7 F52 (2 Jan: "Hire a part time CFO" and "Hire a part-time CFO" on Home, next to "Hire a CFO (2)"):
        once at startup, the open threads with near-identical titles, made by earlier versions, become one: the newest,
        with every meeting, memo and note of the others. Their files are not deleted: they move to `threads/merged`. A
        number that sets nothing apart any more goes. Returns (old title, title it is now under)."""
        done: list[tuple[str, str]] = []
        groups: dict[str, list[TopicThread]] = {}
        for thread in self.waiting():  # newest first
            groups.setdefault(title_key(thread.title), []).append(thread)
        for twins in groups.values():
            main, *others = twins
            changed = False
            for other in others:
                if not self._set_aside(other):
                    continue
                _take_over(main, other)
                changed = True
                done.append((other.title, main.title))
                logger.info("Thread {} ({!r}) is the same as {} ({!r}): one discussion now", other.id, other.title,
                            main.id, main.title)  # fmt: skip
            plain = _NUMBER.sub("", main.title)
            alone = plain.lower() not in {t.title.lower() for t in self._cache.values() if t.id != main.id}
            if alone and plain != main.title:
                done.append((main.title, plain))
                main.title, changed = plain, True
            if changed:
                self.save(main, touch=False, retitle=True)
        return done

    def _set_aside(self, thread: TopicThread) -> bool:
        path = self._path(thread.id)
        if path is not None and path.exists():
            try:
                (path.parent / "merged").mkdir(parents=True, exist_ok=True)
                os.replace(path, path.parent / "merged" / path.name)
            except OSError as exc:  # both stay, as they were
                logger.warning("Thread {} not merged: {}", thread.id, exc)
                return False
        for known in (self._cache, self._marks, self._titles):
            known.pop(thread.id, None)
        return True

    def _free(self, title: str, taken: set[str] | None = None) -> str:
        taken = {t.title.lower() for t in self.all()} if taken is None else taken
        if title.lower() not in taken:
            return title
        n = 2
        while f"{title} ({n})".lower() in taken:
            n += 1
        return f"{title} ({n})"
