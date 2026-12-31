"""B4-fix3: your own sentences of 31 December, typed to FounderOS on your own model. Run it before any voice test.

    python scripts/replay_meetings.py                    on Strata (start it first); about 10 minutes
    python scripts/replay_meetings.py --only priya       one part: home, pickup, priya, arjun or popup
    python scripts/replay_meetings.py --fake             with fake models, for the tests (says nothing about yours)

It starts a FounderOS of its own beside yours, with its own folder: your discussions, memos and vault are not touched.
It reads .env as FounderOS does (the Strata model and address), uses no cloud model, and prints no key. It loads no
voice models, so it takes no graphics memory from yours. If your FounderOS is open (run.bat), the graphics memory it
holds is written down at the start and at the end.

For every sentence: who answered, how long until the first word, PASS or FAIL and why. Then data/replay/<time>/report.md
(short: paste it). Exit code: 0 all passed, 1 something failed, 2 it could not run (Strata is not there).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from meeting_sim import ROOT, WORKSPACE, Backend, local_env, wait_for_strata

HOST = "advisor"
FIRST = {
    "advisor": "Meera", "financial_analyst": "George", "market_scout": "Leo", "librarian": "Emma",
    "people_ops": "Priya", "revenue_customer": "Ravi", "regulatory_tax": "Arjun", "prioritiser": "Sarah",
    "perspective_lens": "Isabel", "devils_advocate": "Victor", "memo_writer": "Alice",
}  # fmt: skip
CENTS = re.compile(r"\d\.\d{2}\b")
MUSIC = re.compile(r"\b(?:music|piano)\b", re.I)
GO_ON = re.compile(r"(?i)\b(?:should|shall) (?:we|i) (?:continue|go on|keep going)\b")
CONCUR = r"Do you agree with the findings|Would you like to decide|Shall we start there|Shall we pick up"
OPENS = r"Anyone else, or fewer\?"
ASKS_NEW = r"(?i)is this (?:something )?new|new question|finish the current one"
NOT_HEARD = r"(?i)didn't quite catch|say (?:it|that) again|didn't get that"


@dataclass
class Line:
    at: float
    who: str
    text: str


@dataclass
class Step:
    say: str
    who: str = ""  # who must answer first, and nobody but her or him; "" = not looked at
    must: str = ""  # a pattern that must be heard
    never: str = ""  # a pattern that must not be heard
    until: str = ""  # wait for this line (a meeting takes a while); else for the answer and a quiet moment
    stays: bool = False  # the meeting at the table is still the same one
    new_threads: int = 0  # how many discussions this may add
    others: bool = False  # others may speak after the answer (a meeting goes on)
    limit: float = 90.0


CFO = [
    Step("Should we hire a part-time CFO?", HOST, must="part-time CFO"),
    Step("Yes", HOST, until=OPENS),
    Step("That's fine", HOST, until=CONCUR, new_threads=1, others=True, limit=420.0),
]
PARK = [
    Step("Close the meeting", HOST, until=r"(?i)memo|keep (?:it|this) open", others=True),
    Step("Keep it open for later", HOST, others=True),
]
PARTS: dict[str, list[Step]] = {
    "home": [
        Step("Mira, do you have a recruitment manager?", HOST, must=r"(?i)recruitment manager", never=r"\bMira\b"),
        Step("Is Arjun around?", HOST, must="Arjun", never=r"(?i)don't have (?:anyone|an? \w+ named)|already here"),
        Step("No", HOST),
    ],
    "pickup": [
        Step("Should we open an office in Dubai?", HOST, must=r"Dubai office \(3\)"),
        Step("Yeah, three backup", HOST, must=r"Back to Dubai office \(3\)", never=NOT_HEARD, others=True, limit=240.0),
        *PARK,
        Step("Should we open an office in Dubai?", HOST, must=r"Dubai office \(3\)"),
        Step("Pick that.", HOST, must=r"Back to Dubai office \(3\)", never=NOT_HEARD, others=True, limit=240.0),
        *PARK,
    ],
    "priya": [
        *CFO,
        Step("I want to talk to Priya", others=True),
        Step("Do we have a recruitment manager?", "people_ops", never=ASKS_NEW, stays=True),
        Step("Park it and start this one. I'm asking Priya", "people_ops", never=ASKS_NEW, stays=True),
        Step("Do you have a recruitment manager?", "people_ops", never=ASKS_NEW, stays=True),
        Step("Meera, what do you think?", HOST, never=ASKS_NEW + "|(?i:pick (?:it|that) up)", stays=True),
        Step("Who is Priya?", HOST, must="Priya", never=r"(?i)not sure who|not one of", stays=True),
        *PARK,
    ],
    "arjun": [
        Step("Continue the part-time CFO discussion", HOST, until=CONCUR + "|Back to", others=True, limit=240.0),
        Step("Victor, what's your take?", "devils_advocate", stays=True),
        Step("Can we get Arjun in?", stays=True, must="Arjun|Regulatory", others=True),
        Step("Arjun, any tax issue with a part-time CFO?", "regulatory_tax", stays=True),
        Step("Meera, what are the options?", HOST, never=r"Hire 1 as asked|\ba full-time CFO", stays=True, others=True),
        *PARK,
    ],
    "popup": [
        Step("Continue the part-time CFO discussion", HOST, until=CONCUR + "|Back to", others=True, limit=240.0),
        Step("Can we do a pop-up store at a trade fair in Dubai?", HOST, must="new question"),
        Step("This is something which came up to my mind now", HOST, must=r"(?i)pop-up", never=NOT_HEARD),
        Step("Take that up", HOST, never=NOT_HEARD, until=OPENS),
        Step("That's fine", HOST, until=CONCUR, new_threads=1, others=True, limit=420.0),
        *PARK,
    ],
}  # fmt: skip


@dataclass
class Row:
    part: str
    say: str
    who: str = ""
    first_ms: float | None = None
    said: str = ""
    faults: list[str] = field(default_factory=list)


class Player:
    """One conversation over the voice socket, typed, as the text box in the boardroom does it."""

    def __init__(self, base: str, settle: float) -> None:
        self.base, self.settle = base, settle
        self.lines: list[Line] = []
        self.meeting: str | None = None
        self.outcomes = 0
        self.last = 0.0
        self.music_on_home = False

    def take(self, raw: str | bytes) -> None:
        if isinstance(raw, bytes):
            return
        msg = json.loads(raw)
        now = time.perf_counter()
        kind = msg.get("type")
        if kind == "say" and str(msg.get("text") or "").strip():
            starts = now + float(msg.get("starts_in_ms") or 0) / 1000
            self.lines.append(Line(starts, str(msg.get("speaker") or HOST), str(msg["text"])))
            self.last = max(self.last, starts)
        elif kind == "turn" and isinstance(msg.get("outcome"), dict):
            self.outcomes += 1
            table = msg["outcome"].get("open_meeting")
            self.meeting = table.get("run_id") if isinstance(table, dict) else None
        elif kind == "music" and msg.get("on") is True and self.meeting is None:
            self.music_on_home = True

    def titles(self) -> list[str]:
        view = httpx.get(f"{self.base}/api/threads", timeout=20).json()
        return [str(t["title"]) for t in view["threads"]]

    async def play(self, ws: Any, part: str, step: Step, limit: float) -> Row:
        row = Row(part, step.say)
        titles, table, mark, turns = await asyncio.to_thread(self.titles), self.meeting, len(self.lines), self.outcomes
        self.music_on_home = False
        sent = time.perf_counter()
        self.last = sent
        await ws.send(json.dumps({"type": "text", "text": step.say}))
        found = False
        while time.perf_counter() - sent < limit:
            await asyncio.sleep(0.1)
            heard = self.lines[mark:]
            found = any(re.search(step.until, x.text) for x in heard) if step.until else self.answered(step, heard)
            if found and self.outcomes > turns and time.perf_counter() - self.last > self.settle:
                break
        heard = self.lines[mark:]
        after = await asyncio.to_thread(self.titles)
        self.judge(row, step, heard, found, sent)
        if step.stays and self.meeting != table:
            row.faults.append("the meeting was left")
        if len(after) > len(titles) + step.new_threads:
            row.faults.append(f"a new discussion was made: {', '.join(t for t in after if t not in titles)}")
        keys = [re.sub(r"\W+", " ", re.sub(r"\s*\(\d+\)$", "", t)).strip().lower() for t in after]
        if len(keys) != len(set(keys)):
            row.faults.append(f"two discussions with one title: {', '.join(after)}")
        return row

    @staticmethod
    def answered(step: Step, heard: list[Line]) -> bool:
        real = [x for x in heard if not holding(x.text)]
        return any(x.who == step.who for x in real) if step.who else bool(real)

    def judge(self, row: Row, step: Step, heard: list[Line], found: bool, sent: float) -> None:
        if heard:
            row.first_ms = (heard[0].at - sent) * 1000
        real = [x for x in heard if not holding(x.text)]
        row.who = FIRST.get(real[0].who, real[0].who) if real else "nobody"
        row.said = real[0].text if real else ""
        said = "\n".join(x.text for x in heard)
        if not real:
            row.faults.append("no answer in time")
        elif not found:
            row.faults.append("she did not get there in time" if step.until else "the one asked did not answer")
        if step.who and real and real[0].who != step.who:
            row.faults.append(f"expected {FIRST.get(step.who, step.who)}")
        elif step.who and not step.others and any(x.who != step.who for x in real):
            others = {FIRST.get(x.who, x.who) for x in real if x.who != step.who}
            row.faults.append(f"{', '.join(sorted(others))} spoke too")
        if step.must and not re.search(step.must, said):
            row.faults.append("the expected words were not said")
        if step.never and (bad := re.search(step.never, said)):
            row.faults.append(f'said "{bad[0]}"')
        if cents := CENTS.search(said):
            row.faults.append(f"cents were said ({cents[0]})")
        if GO_ON.search(said):
            row.faults.append("asked whether to continue")
        if len([x for x in heard if MUSIC.search(x.text)]) > 1 or self.music_on_home:
            row.faults.append("music at the wrong moment")


def holding(line: str) -> bool:
    """No answer yet: "One moment.", somebody joins, her one line per visit about where the model runs."""
    from app.conversation.manager import is_hold

    return is_hold(line) or bool(re.search(r"is joining us\.$|has joined\.$|^Everything runs locally", line))


def fake_strata() -> Any:
    """For --fake: a small Strata on this computer whose understanding is as poor as on 31 December: every question is a
    new decision, "park" keeps the meeting, all the rest is unclear."""
    from tests.fake_strata import FakeStrata

    def reply(body: dict[str, Any]) -> str:
        words = str(body["messages"][-1]["content"])
        if "## The owner just said\n" not in words:
            return "It depends on two things: what it costs each month, and who will look after it."
        said = words.split("## The owner just said\n", 1)[1].split("\n\nReturn the JSON", 1)[0].strip()
        out: dict[str, Any] = {"action": "clarify", "reply": "Sorry, I didn't quite catch that. Say it again?"}
        if said.endswith("?"):
            out = {"action": "new_decision", "decision": said, "reply": ""}
        elif said.lower().startswith("that's fine"):
            out = {"action": "agree_team", "reply": ""}
        elif "park" in said.lower():
            out = {"action": "memo_or_keep_open", "memo": "keep", "reply": ""}
        return json.dumps({**out, "confidence": 0.95})

    return FakeStrata(reply=reply, schema=False).__enter__()


def seed_dubai(data_dir: Path) -> None:
    """The discussion that was open on 31 December: "Dubai office (3)"."""
    from app.conversation.threads import MeetingRef, ThreadStore

    store = ThreadStore(data_dir / WORKSPACE / "threads")
    thread = store.create("Should we open an office in Dubai?", ["financial_analyst", "librarian", "market_scout"])
    thread.title, thread.status = "Dubai office (3)", "kept"
    thread.meetings = [MeetingRef(run_id="run_before", ended="kept")]
    thread.stands = "the team leaned towards a travel-led pilot"
    thread.open_items = ["the costs are assumptions to confirm"]
    store.save(thread, retitle=True)


def graphics(app_url: str) -> dict[str, Any] | None:
    """What the open FounderOS holds on the card, or None when it is not open."""
    with contextlib.suppress(httpx.HTTPError, ValueError):
        found = httpx.get(f"{app_url.rstrip('/')}/api/voice/gpu", timeout=10, trust_env=False)
        if found.status_code == 200:
            return dict(found.json())
    return None


def graphics_line(when: str, view: dict[str, Any] | None) -> str:
    if view is None:
        return f"Graphics memory at the {when}: your FounderOS is not open, so not measured."

    def gb(key: str) -> str:
        value = view.get(key)
        return "?" if value is None else f"{float(value):.2f} GB"

    return f"Graphics memory at the {when}: FounderOS {gb('process_gb')}, card {gb('used_gb')} of {gb('total_gb')}."


async def play_all(base: str, parts: list[str], settle: float, limit: float, show: Any) -> list[Row]:
    import websockets  # uvicorn[standard] installs it

    rows: list[Row] = []
    for part in parts:
        player = Player(base, settle)
        async with websockets.connect(f"ws{base[4:]}/ws/voice?mode=ptt", max_size=None) as ws:

            async def listen(ws: Any = ws, player: Player = player) -> None:
                async for raw in ws:
                    player.take(raw)

            reader = asyncio.create_task(listen())
            await asyncio.sleep(0.5)
            for step in PARTS[part]:
                if reader.done():
                    break
                row = await player.play(ws, part, step, min(step.limit, limit))
                rows.append(row)
                show(table_line(row))
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await reader
    return rows


def table_line(row: Row) -> str:
    ms = "-" if row.first_ms is None else f"{row.first_ms:.0f}"
    result = "PASS" if not row.faults else "FAIL: " + "; ".join(row.faults)
    return f"{row.say[:50]:<50}  {row.who:<8}  {ms:>7}  {result}"


def write_report(out: Path, model: str, rows: list[Row], memory: list[str]) -> Path:
    failed = [r for r in rows if r.faults]
    times = sorted(r.first_ms for r in rows if r.first_ms is not None)
    lines = [
        f"# Meeting replay, {datetime.now().astimezone():%d %b %Y %H:%M}",
        "",
        f"Model: {model}. {len(rows) - len(failed)} of {len(rows)} sentences passed.",
        *([f"First word: {times[len(times) // 2]:.0f} ms in the middle, {times[-1]:.0f} ms at most."] if times else []),
        *memory,
        "",
        "| Part | Sentence | Who answered | First word (ms) | Result |",
        "|---|---|---|---:|---|",
    ]
    for r in rows:
        ms = "-" if r.first_ms is None else f"{r.first_ms:.0f}"
        result = "PASS" if not r.faults else "**FAIL**: " + "; ".join(r.faults).replace("|", "/")
        lines.append(f"| {r.part} | {r.say} | {r.who} | {ms} | {result} |")
    if failed:
        lines += ["", "## What was said in the ones that failed", ""]
        lines += [f'- "{r.say}" -> {r.who}: {r.said or "nothing"}' for r in failed]
    path = out / "report.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", choices=list(PARTS), help="one part (arjun and popup first hold the CFO meeting)")
    parser.add_argument("--app", default="http://127.0.0.1:8000", help="your open FounderOS, for its graphics memory")
    parser.add_argument("--fake", action="store_true", help="fake models (for the tests)")
    parser.add_argument("--out", type=Path, help="output folder (default: data/replay/<time>)")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(AttributeError, ValueError):
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    sys.path.insert(0, str(ROOT / "backend"))
    from loguru import logger

    from app.config import Settings

    logger.remove()  # the app's own log goes to backend.log
    out: Path = args.out or ROOT / "data" / "replay" / f"{datetime.now():%Y%m%d-%H%M%S}"
    if (out / "data").exists():
        parser.error(f"{out} holds an earlier replay: give another folder")
    out.mkdir(parents=True, exist_ok=True)
    parts = [args.only] if args.only else list(PARTS)
    if args.only in ("arjun", "popup"):
        PARTS["cfo"] = [*CFO, *PARK]  # the discussion they continue
        parts.insert(0, "cfo")
    seed_dubai(out / "data")
    strata = fake_strata() if args.fake else None
    local = local_env("strata", url=strata.url if strata else "")
    backend = Backend(out / "data", out / "backend.log", fake=False, approval="always", local=local)
    model = "fake models" if args.fake else f"Strata, {Settings().local_llm_model}"

    def show(line: str) -> None:
        print(line, flush=True)

    print(f"Starting a FounderOS of its own ({model}). Your discussions are not touched.", flush=True)
    settle, limit = (0.8, 25.0) if args.fake else (2.5, 420.0)
    rows: list[Row] = []
    try:
        backend.start()
        print(f"Strata: {wait_for_strata(backend.base)}", flush=True)
        httpx.put(f"{backend.base}/api/profile", json={"first_name": "Sreedhar"}, timeout=10).raise_for_status()
        memory = [graphics_line("start", graphics(args.app))]
        print(memory[0], flush=True)
        print(f"\n{'Sentence':<50}  {'Answered':<8}  {'1st ms':>7}  Result", flush=True)
        rows = asyncio.run(play_all(backend.base, parts, settle, limit, show))
        memory.append(graphics_line("end", graphics(args.app)))
    except (SystemExit, RuntimeError, OSError, httpx.HTTPError) as exc:
        print(f"Could not run: {exc}", flush=True)
        return 2
    finally:
        backend.stop()
        if strata is not None:
            strata.__exit__(None, None, None)
    path = write_report(out, model, rows, memory)
    failed = sum(bool(r.faults) for r in rows)
    print(f"\n{memory[1]}\n{len(rows) - failed} of {len(rows)} passed. Report: {path}", flush=True)
    return 1 if failed or len(rows) < sum(len(PARTS[p]) for p in parts) else 0


if __name__ == "__main__":
    raise SystemExit(main())
