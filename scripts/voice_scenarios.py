"""Scripted end-to-end voice and text scenarios on this PC (M5 founder re-test RZ, 2026-11-15).

    python scripts/voice_scenarios.py                       every scenario, typed and spoken
    python scripts/voice_scenarios.py --only S4 S5 --typed  some scenarios, one channel
    python scripts/voice_scenarios.py --report out.md       where the markdown report goes

It starts the real backend on a free port with a fresh data folder (the Northwind sample data, approval at Never,
the real Ollama, faster-whisper and Kokoro; the voice models are read from data/models). Each step is either typed,
through `/api/conversation/turn` as the UI's text box does, or spoken: the founder's exact phrase is synthesised with
the installed Kokoro (a different voice from FounderOS's) and played into `/ws/voice` in real time, hands-free.
For every step it records what was heard, what FounderOS said, the change cards, the runs started or cancelled,
the final figures and the badge, checks the expected outcome and writes a PASS/FAIL report.

Without Ollama or the voice models it says why and exits 0 (so CI, which has neither, skips it cleanly).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

OFFER = "That changes the decision. Restart with your change?"
REMINDER = "Your change to three hires isn't in this answer yet. Say yes to restart with it."
GREETING = "Hello. What would you like to look at?"
DUBAI = "Should we start a Dubai office?"
CHANGE = "Assume three hires."
FOUNDER_VOICE = "am_michael"  # FounderOS speaks af_heart (and one voice per agent): the founder's phrases use another
# M7g-1: the member's name, spelled and said (Settings → You).
NAME, SAY_AS = "Sreedhar", "Shreedhar"
GO_AHEAD = f"Yes, {NAME}, go ahead."
RESUMED = "As I was saying"


# --- the backend ----------------------------------------------------------------------------------------------------
def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def ollama_up(url: str = "http://127.0.0.1:11434") -> bool:
    try:
        return httpx.get(f"{url}/api/tags", timeout=3).status_code == 200
    except httpx.HTTPError:
        return False


class Backend:
    def __init__(self, data_dir: Path, log: Path, *, agree: bool = False, approval: str = "never") -> None:
        self.agree = agree  # M7g-2a: the team is agreed first (the earlier scenarios expect it to start at once)
        self.approval = approval  # M7g-2b: "always" stands for the founder's PC (cloud_only with a verified key)
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.data_dir, self.log = data_dir, log
        self.proc: subprocess.Popen[bytes] | None = None

    def start(self) -> None:
        # F54 (founder, M7g-2a gate): the log's own subfolder ("agree", "earlier", "meeting") may not exist yet.
        self.log.parent.mkdir(parents=True, exist_ok=True)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env.update(
            DATA_DIR=str(self.data_dir),
            VOICE_MODELS_DIR=str(ROOT / "data" / "models"),
            TEAM_APPROVAL=self.approval,
            CONVERSATION_AGREE_TEAM="true" if self.agree else "false",
            # Founder RL2: a short pause before each stage, so a step can be said while a chosen stage runs.
            FOUNDEROS_STAGE_DELAY_S=os.environ.get("FOUNDEROS_STAGE_DELAY_S", "2"),
            PYTHONUTF8="1",
        )
        python = ROOT / ".venv" / "Scripts" / "python.exe"
        exe = str(python if python.is_file() else sys.executable)
        args = [exe, "-m", "uvicorn", "--factory", "app.main:create_app", "--host", "127.0.0.1"]
        self.proc = subprocess.Popen(
            [*args, "--port", str(self.port)],
            cwd=ROOT / "backend",
            env=env,
            stdout=self.log.open("wb"),
            stderr=subprocess.STDOUT,
        )
        deadline = time.time() + 180
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"backend exited, see {self.log}")
            with contextlib.suppress(httpx.HTTPError):
                if httpx.get(f"{self.base}/api/health", timeout=5).status_code == 200:
                    break
            time.sleep(1)
        else:
            raise RuntimeError("backend did not start in 180 s")
        httpx.post(f"{self.base}/api/data/load-sample", timeout=120).raise_for_status()

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                self.proc.wait(15)
            if self.proc.poll() is None:
                self.proc.kill()


# --- events ---------------------------------------------------------------------------------------------------------
class Events:
    """Every event on `/api/events`, as the Activity panel sees them."""

    def __init__(self, base: str) -> None:
        self.base = base
        self.items: list[dict[str, Any]] = []
        self.task: asyncio.Task[None] | None = None

    async def _read(self) -> None:
        async with (
            httpx.AsyncClient(timeout=None) as client,
            client.stream("GET", f"{self.base}/api/events") as response,
        ):
            async for line in response.aiter_lines():
                if line.startswith("data:"):
                    with contextlib.suppress(json.JSONDecodeError):
                        self.items.append(json.loads(line[5:]))

    def start(self) -> None:
        self.task = asyncio.create_task(self._read())

    def mark(self) -> int:
        return len(self.items)

    def since(self, mark: int, **match: Any) -> list[dict[str, Any]]:
        out = []
        for e in self.items[mark:]:
            if all((e.get(k) if k in ("type", "run_id") else e.get("data", {}).get(k)) == v for k, v in match.items()):
                out.append(e)
        return out

    def working(self, run_id: str) -> list[str]:
        """The names of the agents of this run that have started and not ended."""
        names: dict[str, str] = {}
        ended: set[str] = set()
        for e in self.items:
            if e.get("run_id") != run_id or not e.get("agent_id"):
                continue
            if e["type"] == "agent.spawned":
                names[e["agent_id"]] = str(e["data"].get("name") or e["data"].get("type"))
            elif e["type"] == "agent.done" or (
                e["type"] == "agent.status" and e["data"].get("status") in ("cancelled", "failed")
            ):
                ended.add(e["agent_id"])
        return [n for a, n in names.items() if a not in ended]

    def finished(self, run_id: str) -> dict[str, Any] | None:
        return next((e for e in self.items if e["type"] == "run.finished" and e.get("run_id") == run_id), None)


# --- channels: typed and spoken -------------------------------------------------------------------------------------
@dataclass
class Step:
    said: str
    heard: str = ""
    lines: list[str] = field(default_factory=list)  # what FounderOS said (spoken) or showed in the lane (typed)
    run_started: str | None = None
    cards: int = 0
    notes: list[str] = field(default_factory=list)
    checks: list[tuple[str, bool]] = field(default_factory=list)

    def check(self, what: str, ok: bool) -> bool:
        self.checks.append((what, bool(ok)))
        return bool(ok)


class Channel:
    kind = ""

    def __init__(self, base: str, events: Events) -> None:
        self.base, self.events = base, events
        self.session_id = ""
        self.http = httpx.AsyncClient(base_url=base, timeout=120)

    async def open(self) -> None: ...

    async def close(self) -> None:
        await self.http.aclose()

    async def state(self) -> dict[str, Any]:
        if not self.session_id:
            return {}
        r = await self.http.get(f"/api/conversation/{self.session_id}")
        return r.json() if r.status_code == 200 else {}

    async def say(self, text: str, *, settle: float = 4.0) -> Step: ...

    async def lines_since(self, mark: int) -> list[str]:
        """The lane's lines for this session since `mark` (typed: what the panel shows)."""
        out = []
        for e in self.events.items[mark:]:
            d = e.get("data", {})
            lane = e["type"] in ("narration", "recap", "reply", "amendment.offered")
            if d.get("session_id") == self.session_id and lane:
                out.append(f"[{e['type']}] {d.get('text') or d.get('reply') or ''}")
        return out

    async def wait_finished(self, run_id: str, timeout: float = 600) -> dict[str, Any] | None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            done = self.events.finished(run_id)
            if done is not None:
                return done
            await asyncio.sleep(0.5)
        return None

    async def wait_quiet(self) -> None:
        """Spoken only: until FounderOS has finished talking."""

    async def after_answer(self, run_id: str) -> None:
        """Spoken only: until the run's summary has been said (it starts a few seconds after the run ends)."""


class Typed(Channel):
    kind = "typed"

    async def say(self, text: str, *, settle: float = 4.0) -> Step:
        step = Step(said=text, heard=text)
        before = (await self.state()).get("run_id")
        mark = self.events.mark()
        r = await self.http.post("/api/conversation/turn", json={"session_id": self.session_id or None, "text": text})
        r.raise_for_status()
        out = r.json()
        self.session_id = out["session_id"]
        if out.get("reply"):
            step.lines.append(f"[reply] {out['reply']}")
        await asyncio.sleep(settle)
        step.lines += await self.lines_since(mark)
        after = (await self.state()).get("run_id")
        if out.get("started_run") or (after and after != before):
            step.run_started = out.get("run_id") or after
        step.cards = len(self.events.since(mark, type="amendment.offered", session_id=self.session_id))
        return step


class Spoken(Channel):
    kind = "spoken"

    def __init__(self, base: str, events: Events, tts: Any) -> None:
        super().__init__(base, events)
        self.tts = tts
        self.ws: Any = None
        self.inbox: list[dict[str, Any]] = []
        self.audio_until = 0.0
        self.reader: asyncio.Task[None] | None = None
        self.change_mark = 0

    async def open(self) -> None:
        import websockets

        url = self.base.replace("http", "ws", 1) + "/ws/voice?mode=duplex"
        self.ws = await websockets.connect(url, max_size=None)
        ready = json.loads(await self.ws.recv())
        if ready.get("type") != "ready":
            raise RuntimeError(f"voice socket: {ready}")
        self.session_id = ready["session_id"]
        self.reader = asyncio.create_task(self._read())

    async def _read(self) -> None:
        with contextlib.suppress(Exception):
            async for raw in self.ws:
                now = time.time()
                if isinstance(raw, bytes):
                    # 24 kHz int16: this much audio plays from now (or from the end of what is queued)
                    self.audio_until = max(self.audio_until, now) + len(raw) / 48000
                    continue
                message = json.loads(raw)
                message["_t"] = now
                self.inbox.append(message)
                if message.get("type") == "interrupt":
                    self.audio_until = now

    async def close(self) -> None:
        if self.reader is not None:
            self.reader.cancel()
        if self.ws is not None:
            with contextlib.suppress(Exception):
                await self.ws.close()
        await super().close()

    async def wait_quiet(self, extra: float = 0.8, timeout: float = 120) -> None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if time.time() > self.audio_until + extra:
                return
            await asyncio.sleep(0.2)

    def _pcm(self, text: str) -> bytes:
        from app.voice.audio import IN_RATE, OUT_RATE, float_to_pcm16, resample

        samples = self.tts.synthesize(text)
        return float_to_pcm16(resample(samples, OUT_RATE, IN_RATE))

    async def _play(self, data: bytes) -> None:
        from app.voice.audio import FRAME, IN_RATE

        step = FRAME * 2
        frames = [data[i : i + step] for i in range(0, len(data), step)] + [bytes(step)] * 40
        started = time.perf_counter()
        for n, frame in enumerate(frames):
            await self.ws.send(frame)
            delay = started + (n + 1) * FRAME / IN_RATE - time.perf_counter()
            if delay > 0:
                await asyncio.sleep(delay)

    async def say(self, text: str, *, settle: float = 4.0, over_voice: bool = False) -> Step:
        step = Step(said=text)
        if not over_voice:
            await self.wait_quiet()
        before = (await self.state()).get("run_id")
        mark, inbox_mark = self.events.mark(), len(self.inbox)
        await self._play(self._pcm(text))
        await asyncio.sleep(settle)
        await self.wait_quiet(timeout=30)
        for m in self.inbox[inbox_mark:]:
            if m.get("type") == "transcript":
                step.heard = (step.heard + " | " if step.heard else "") + str(m.get("text"))
            elif m.get("type") == "say":
                step.lines.append(f"[{m.get('lane')}] {m.get('text')}")
            elif m.get("type") in ("turn", "error"):
                step.notes.append(json.dumps({k: v for k, v in m.items() if k != "_t"})[:300])
        after = (await self.state()).get("run_id")
        if after and after != before:
            step.run_started = after
        step.cards = len(self.events.since(mark, type="amendment.offered", session_id=self.session_id))
        return step

    async def after_answer(self, run_id: str, timeout: float = 40) -> None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            said = [m for m in self.inbox if m.get("type") == "say" and m.get("lane") == "answer"]
            if any(m.get("run_id") == run_id for m in said):
                break
            await asyncio.sleep(0.5)
        await self.wait_quiet(extra=2.5)

    def timeline(self, inbox_mark: int) -> str:
        """What the socket said since `inbox_mark`, with seconds from the first message: state, vad, say, interrupt."""
        items = self.inbox[inbox_mark:]
        t0 = items[0]["_t"] if items else 0.0
        keep = ("state", "vad", "say", "interrupt", "pause", "resume", "echo", "unsure", "missed")
        parts = []
        for m in items:
            if m.get("type") in keep:
                what = m.get("state") or m.get("speech") or (m.get("text") or "")[:40] or m.get("reason") or ""
                parts.append(f"{m['_t'] - t0:.1f}s {m['type']}={what}")
        return "; ".join(parts)

    def said_since(self, inbox_mark: int) -> list[str]:
        return [str(m.get("text")) for m in self.inbox[inbox_mark:] if m.get("type") == "say"]

    async def control(self, message: dict[str, Any]) -> None:
        """What a button sends (Join in, the stop under a face, Skip intro, the Boardroom's greeting)."""
        await self.ws.send(json.dumps(message))

    def of(self, kind: str, inbox_mark: int = 0) -> list[dict[str, Any]]:
        return [m for m in self.inbox[inbox_mark:] if m.get("type") == kind]

    async def until_said(self, inbox_mark: int, start: str, timeout: float = 60) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if any(s.startswith(start) for s in self.said_since(inbox_mark)):
                return True
            await asyncio.sleep(0.25)
        return False


# --- scenarios ------------------------------------------------------------------------------------------------------
@dataclass
class Result:
    scenario: str
    channel: str
    steps: list[Step] = field(default_factory=list)
    error: str = ""

    @property
    def passed(self) -> bool:
        return not self.error and all(ok for s in self.steps for _, ok in s.checks)


def _has(lines: list[str], text: str) -> int:
    return sum(text.lower() in line.lower() for line in lines)


async def _until_only_devil(ch: Channel, run_id: str, timeout: float = 400) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        working = ch.events.working(run_id)
        if working and all("devil" in w.lower() for w in working):
            return True
        if ch.events.finished(run_id):
            return False
        await asyncio.sleep(0.25)
    return False


async def _dubai_with_change(ch: Channel, r: Result) -> tuple[str | None, Step | None]:
    """S1: the Dubai question, and the change said when only the Devil's Advocate is still working."""
    s = await ch.say(DUBAI, settle=2)
    r.steps.append(s)
    if not s.check("a team started", s.run_started):
        return None, None
    run_id = s.run_started
    assert run_id is not None
    alone = await _until_only_devil(ch, run_id)
    s.check("the Devil's Advocate was the last agent working", alone)
    mark = ch.events.mark()
    if isinstance(ch, Spoken):
        ch.change_mark = len(ch.inbox)
    c = (
        await ch.say(CHANGE, settle=3, over_voice=True)  # type: ignore[call-arg]
        if isinstance(ch, Spoken)
        else await ch.say(CHANGE, settle=3)
    )
    r.steps.append(c)
    offered = ch.events.since(mark, type="amendment.offered", session_id=ch.session_id)
    done_before = ch.events.finished(run_id)
    offered_seq = offered[0]["seq"] if offered else None
    early = offered_seq is not None and (done_before is None or offered_seq < done_before["seq"])
    c.check("the offer came before the run finished", early)
    c.check(f'FounderOS said "{OFFER}"', _has(c.lines, OFFER) >= 1)
    c.check('no "Did you say" read-back', _has(c.lines, "did you say") == 0)
    c.check("no new run started", c.run_started is None)
    c.check("one card", c.cards == 1)
    return run_id, c


async def s1_s2(ch: Channel, r: Result) -> None:
    run_id, change = await _dubai_with_change(ch, r)
    if run_id is None or change is None:
        return
    inbox_mark = len(ch.inbox) if isinstance(ch, Spoken) else 0
    mark = ch.events.mark()
    finished = await ch.wait_finished(run_id)
    await ch.wait_quiet()
    await asyncio.sleep(3)
    await ch.wait_quiet()
    wait = Step(said="(says nothing until the answer is over)")
    r.steps.append(wait)
    wait.check("the first run finished", finished is not None)
    if isinstance(ch, Spoken):
        deadline = time.time() + 45  # the summary and its reminder, however slowly they come
        while time.time() < deadline and _has(ch.said_since(inbox_mark), REMINDER) == 0:
            await asyncio.sleep(0.5)
        await ch.wait_quiet()
        wait.notes.append("timeline from the change: " + ch.timeline(ch.change_mark))
        said = ch.said_since(inbox_mark)
        wait.lines = said
        wait.check("the reminder was said exactly once", _has(said, REMINDER) == 1)
    else:
        wait.lines = await ch.lines_since(mark)
    state = await ch.state()
    open_cards = [a for a in state.get("amendments", []) if a.get("status") == "offered"]
    wait.check("the change is still on offer (one open card)", len(open_cards) == 1)
    wait.check("one card in all", len(ch.events.since(0, type="amendment.offered", session_id=ch.session_id)) == 1)
    yes = await ch.say("yes", settle=3)
    r.steps.append(yes)
    if not yes.check("yes restarted the run", yes.run_started):
        return
    assert yes.run_started is not None
    await ch.wait_finished(yes.run_started)
    await ch.wait_quiet()
    run = (await ch.http.get(f"/api/runs/{yes.run_started}")).json()
    result = run.get("result") or {}
    blob = json.dumps(result)
    yes.notes.append(f"answer: {(result.get('answer') or '')[:400]}")
    impact = result.get("decision_impact") or {}
    yes.notes.append(f"decision_impact: {json.dumps(impact)[:600]}")
    verification = result.get("verification") or {}
    yes.notes.append(f"badge: {verification.get('state')}; reasons: {verification.get('reasons')}")
    yes.check("$43,770.86 a month", "43,770.86" in blob or "43770.86" in blob)
    yes.check("runway falls by 2.58 months (11.23 to 8.65)", "2.58" in blob)
    r.notes = verification  # type: ignore[attr-defined]


async def s3(ch: Channel, r: Result) -> None:
    run_id, _ = await _dubai_with_change(ch, r)
    if run_id is None:
        return
    await ch.wait_finished(run_id)
    await ch.after_answer(run_id)
    for sound in ("mm", "hmm", "uh-huh"):
        s = await ch.say(sound, settle=3)
        r.steps.append(s)
        state = await ch.state()
        s.check("no run started", s.run_started is None)
        s.check("nothing said", not [ln for ln in s.lines if ln.strip()])
        s.check("the card is still open", any(a.get("status") == "offered" for a in state.get("amendments", [])))
    ok = await ch.say("okay", settle=3)
    r.steps.append(ok)
    ok.check("okay restarted with the change", ok.run_started)
    ok.check('"Restarting with your change."', _has(ok.lines, "restarting with your change") >= 1)
    if ok.run_started:
        await ch.http.post(f"/api/runs/{ok.run_started}/cancel")


async def s4(ch: Channel, r: Result) -> None:
    # Founder W4 (2026-11-16): "Okay, I will leave it as it is." now keeps things as they are (scenario W4); an
    # unclear turn is never read back (M7g-2a, brief item 4): the founder is asked to say it again.
    s = await ch.say("Dubai office maybe.", settle=4)
    r.steps.append(s)
    s.check("no team started", s.run_started is None)
    s.check('no "Did you say"', _has(s.lines, "did you say") == 0)
    s.check('"Sorry, I missed that. Could you say it again?"', _has(s.lines, "could you say it again") >= 1)


async def s5(ch: Channel, r: Result) -> None:
    s = await ch.say("Hello? Yes?", settle=4)
    r.steps.append(s)
    s.check(f'"{GREETING}"', _has(s.lines, GREETING) >= 1)
    s.check("no team started", s.run_started is None)
    y = await ch.say("yes", settle=4)
    r.steps.append(y)
    y.check("nothing happens (no run, nothing said)", y.run_started is None and not y.lines)


async def s6(ch: Channel, r: Result) -> None:
    s = await ch.say(DUBAI, settle=2)
    r.steps.append(s)
    if not s.check("a team started", s.run_started):
        return
    assert s.run_started is not None
    await ch.wait_finished(s.run_started)
    await ch.after_answer(s.run_started)
    a = await ch.say("Re-run the analyst", settle=2)
    r.steps.append(a)
    if a.check("a re-run started", a.run_started):
        assert a.run_started is not None
        await ch.wait_finished(a.run_started)
        await ch.after_answer(a.run_started)
        ran = _reran(ch, a.run_started)
        a.notes.append(f"agents that worked again: {ran}")
        a.check("only the Financial Analyst ran", ran == ["Financial Analyst"])
        lane = [e["data"].get("text", "") for e in ch.events.since(0, type="narration", run_id=a.run_started)]
        a.notes.append(f"lane lines: {lane}")
        repeated = [t for t in lane if t.startswith(("Team:", "While the team works")) or " done; " in t]
        a.check("no team line, inputs question or stage line for a one-agent re-run", not repeated)
    lb = await ch.say("Re-run the librarain", settle=3)
    r.steps.append(lb)
    if "librarian" in lb.heard.lower():
        # The recogniser wrote the name right (its vocabulary has the agents' names): an exact re-run is correct.
        lb.notes.append("heard the name exactly, so this is a plain re-run of the Librarian")
        lb.check("a re-run of only the Librarian started", lb.run_started)
        if lb.run_started:
            await ch.wait_finished(lb.run_started)
            await ch.after_answer(lb.run_started)
            ran = _reran(ch, lb.run_started)
            lb.notes.append(f"agents that worked again: {ran}")
            run = (await ch.http.get(f"/api/runs/{lb.run_started}")).json()
            lb.notes.append(f"answer: {((run.get('result') or {}).get('answer') or '')[:500]}")
            lb.check("only the Librarian ran", ran == ["Librarian"])
    else:
        lb.check('"Did you mean re-run the Librarian?"', _has(lb.lines, "did you mean re-run the librarian") >= 1)
        lb.check("no run started", lb.run_started is None)


async def s7(ch: Channel, r: Result) -> None:
    s = await ch.say(DUBAI, settle=2)
    r.steps.append(s)
    if not s.check("a team started", s.run_started):
        return
    assert s.run_started is not None
    await asyncio.sleep(6)
    st = await ch.say("stop", settle=3, **({"over_voice": True} if isinstance(ch, Spoken) else {}))
    r.steps.append(st)
    if isinstance(ch, Spoken):
        y = await ch.say("yes", settle=3, over_voice=True)
        r.steps.append(y)
    else:
        y = st
    done = await ch.wait_finished(s.run_started, timeout=30)
    y.check("the run was cancelled", done is not None and done["data"].get("status") == "cancelled")
    await asyncio.sleep(3)
    after = Step(said="(silence after the stop)")
    if isinstance(ch, Spoken):
        mark = len(ch.inbox)
        await asyncio.sleep(5)
        after.lines = ch.said_since(mark)
        after.check("silent afterwards (at most the stop line)", len(after.lines) <= 1)
    r.steps.append(after)


def _reran(ch: Channel, run_id: str) -> list[str]:
    """The agents of a run that worked again, not those whose findings were kept from the run before."""
    steps = ch.events.since(0, type="agent.step", run_id=run_id)
    kept = {e["agent_id"] for e in steps if "kept" in str(e["data"].get("step"))}
    spawned = ch.events.since(0, type="agent.spawned", run_id=run_id)
    return [str(e["data"].get("name")) for e in spawned if e["agent_id"] not in kept]


async def _say_change(ch: Channel, settle: float = 3) -> Step:
    if isinstance(ch, Spoken):
        inbox_mark = len(ch.inbox)
        step = await ch.say(CHANGE, settle=settle, over_voice=True)
        step.notes.append("timeline: " + ch.timeline(inbox_mark))
        return step
    return await ch.say(CHANGE, settle=settle)


async def _until_stage(ch: Channel, run_id: str, step: int, timeout: float = 400) -> bool:
    """Until the run's progress line says it is on `step` (founder RL2's "Step N of M")."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if ch.events.since(0, type="run.progress", run_id=run_id, step=step):
            return True
        if ch.events.finished(run_id):
            return False
        await asyncio.sleep(0.2)
    return False


def _check_offer_now(c: Step, ch: Channel, run_id: str, mark: int, line: str) -> None:
    offered = ch.events.since(mark, type="amendment.offered", session_id=ch.session_id)
    c.check("one card", len(offered) == 1)
    c.check(f'"{line}" {"said" if ch.kind == "spoken" else "shown"} once', _has(c.lines, line) == 1)
    c.check("no new run started", c.run_started is None)


async def _run_to_stage(ch: Channel, r: Result, last: bool) -> str | None:
    s = await ch.say(DUBAI, settle=1)
    r.steps.append(s)
    if not s.check("a team started", s.run_started):
        return None
    run_id = s.run_started
    assert run_id is not None
    if last:
        ok = await _until_only_devil(ch, run_id)
        s.check("the Devil's Advocate was the last agent working", ok)
    else:
        ok = await _until_stage(ch, run_id, 1)
        second = ch.events.since(0, type="run.progress", run_id=run_id, step=2)
        s.check("the first stage was running", ok and not second)
    lines = [e["data"].get("text") for e in ch.events.since(0, type="run.progress", run_id=run_id)]
    s.notes.append(f"progress so far: {lines}")
    return run_id


async def c_first(ch: Channel, r: Result) -> None:
    """RL2a: the change said in the first stage is offered aloud at once."""
    run_id = await _run_to_stage(ch, r, last=False)
    if run_id is None:
        return
    mark = ch.events.mark()
    c = await _say_change(ch)
    r.steps.append(c)
    second = bool(ch.events.since(0, type="run.progress", run_id=run_id, step=2))
    c.notes.append(f"stage 2 begun by the end of the step: {second}")
    _check_offer_now(c, ch, run_id, mark, OFFER)
    await ch.http.post(f"/api/runs/{run_id}/cancel")


async def c_last(ch: Channel, r: Result) -> None:
    """RL2b: the change said in the last stage is offered aloud at once."""
    run_id = await _run_to_stage(ch, r, last=True)
    if run_id is None:
        return
    mark = ch.events.mark()
    c = await _say_change(ch)
    r.steps.append(c)
    c.check("the run had not finished by the end of the step", ch.events.finished(run_id) is None)
    _check_offer_now(c, ch, run_id, mark, OFFER)
    await ch.http.post(f"/api/runs/{run_id}/cancel")


async def c_summary(ch: Channel, r: Result) -> None:
    """RL2c: the change said while the summary is being spoken stops it, and the reminder is said once."""
    if not isinstance(ch, Spoken):
        r.steps.append(Step(said="(spoken only: the typed box has no speech to cut off)"))
        return
    s = await ch.say(DUBAI, settle=1)
    r.steps.append(s)
    if not s.check("a team started", s.run_started):
        return
    run_id = s.run_started
    assert run_id is not None
    await ch.wait_finished(run_id)
    deadline = time.time() + 40
    while time.time() < deadline:
        if any(m.get("type") == "say" and m.get("lane") == "answer" and m.get("run_id") == run_id for m in ch.inbox):
            break
        await asyncio.sleep(0.1)
    await asyncio.sleep(1.0)  # well into the first sentence of the summary
    s.check("the summary was being said", time.time() < ch.audio_until)
    inbox_mark, mark = len(ch.inbox), ch.events.mark()
    c = await ch.say(CHANGE, settle=4, over_voice=True)
    r.steps.append(c)
    c.notes.append("timeline: " + ch.timeline(inbox_mark))
    later = ch.inbox[inbox_mark:]
    cut = next((i for i, m in enumerate(later) if m.get("type") == "interrupt"), None)
    c.check("the summary was stopped (interrupt)", cut is not None)
    after = [str(m.get("text")) for m in later[(cut or 0) :] if m.get("type") == "say"]
    c.notes.append(f"said after the change: {after}")
    c.check(f'"{REMINDER}" said once', _has(after, REMINDER) == 1)
    c.check("nothing else said after the change", len(after) == 1)
    offered = ch.events.since(mark, type="amendment.offered", session_id=ch.session_id)
    c.check("one card", len(offered) == 1)
    y = await ch.say("yes", settle=3)
    r.steps.append(y)
    y.check("yes restarted the run", y.run_started)
    if y.run_started:
        await ch.http.post(f"/api/runs/{y.run_started}/cancel")


async def c_after(ch: Channel, r: Result) -> None:
    """RL2d: the change said after the run and its summary: the reminder, once."""
    s = await ch.say(DUBAI, settle=1)
    r.steps.append(s)
    if not s.check("a team started", s.run_started):
        return
    run_id = s.run_started
    assert run_id is not None
    await ch.wait_finished(run_id)
    await ch.after_answer(run_id)
    lines = [e["data"].get("text") for e in ch.events.since(0, type="run.progress", run_id=run_id)]
    s.notes.append(f"progress lines: {lines}")
    s.check('progress ends on "Done"', bool(lines) and lines[-1] == "Done")
    mark = ch.events.mark()
    c = await ch.say(CHANGE, settle=4)
    r.steps.append(c)
    _check_offer_now(c, ch, run_id, mark, REMINDER)
    c.check(f'not "{OFFER}"', _has(c.lines, OFFER) == 0)


RISKS_OFFER = "Want me to go through the risks?"
LEAVE = "Okay, leaving it as it is."


async def _answered_dubai(ch: Channel, r: Result) -> str | None:
    s = await ch.say(DUBAI, settle=1)
    r.steps.append(s)
    if not s.check("a team started", s.run_started):
        return None
    assert s.run_started is not None
    await ch.wait_finished(s.run_started)
    await ch.after_answer(s.run_started)
    await asyncio.sleep(3)
    await ch.wait_quiet()
    return s.run_started


async def w1(ch: Channel, r: Result) -> None:
    """Founder W1: the same change said twice after the reminder never says "Restarted." without a run."""
    run_id = await _answered_dubai(ch, r)
    if run_id is None:
        return
    first = await ch.say(CHANGE, settle=4)
    r.steps.append(first)
    first.check(f'"{REMINDER}"', _has(first.lines, REMINDER) == 1)
    again = await ch.say(CHANGE, settle=4)
    r.steps.append(again)
    state = await ch.state()
    marks = [a.get("status") for a in state.get("amendments", [])]
    again.notes.append(f"cards: {marks}")
    if again.run_started:
        again.check('a restart is said as "Restarting with your change."', _has(again.lines, "restarting") >= 1)
    else:
        again.check("the reminder is said once more", _has(again.lines, REMINDER) == 1)
        again.check('no card says "Restarted." (none accepted)', "accepted" not in marks)
        again.check("the card is still open", marks.count("offered") == 1)
    if again.run_started:
        await ch.http.post(f"/api/runs/{again.run_started}/cancel")


async def w2(ch: Channel, r: Result) -> None:
    """Founder W2: a restart with the founder's change is "Figures verified · N assumptions", not "Not verified"."""
    run_id = await _answered_dubai(ch, r)
    if run_id is None:
        return
    c = await ch.say(CHANGE, settle=4)
    r.steps.append(c)
    yes = await ch.say("yes", settle=3)
    r.steps.append(yes)
    if not yes.check("yes restarted", yes.run_started):
        return
    assert yes.run_started is not None
    await ch.wait_finished(yes.run_started)
    await ch.after_answer(yes.run_started)
    run = (await ch.http.get(f"/api/runs/{yes.run_started}")).json()
    result = run.get("result") or {}
    v = result.get("verification") or {}
    yes.notes.append(f"badge: {v.get('state')}; reasons: {v.get('reasons')}")
    for a in result.get("agents") or []:
        yes.notes.append(f"{a.get('name')}: status={a.get('status')} verified={a.get('verified')}")
    lane = [e["data"].get("text", "") for e in ch.events.since(0, type="narration", run_id=yes.run_started)]
    yes.notes.append(f"lane: {lane}")
    yes.check("$43,770.86 a month", "43770.86" in json.dumps(result) or "43,770.86" in json.dumps(result))
    yes.check("badge: figures verified with assumptions", v.get("state") == "assumptions")


async def w3(ch: Channel, r: Result) -> None:
    """Founder W3: after a decision answer, ONE offer said and shown; yes walks through the risks; no does nothing."""
    run_id = await _answered_dubai(ch, r)
    if run_id is None:
        return
    s = r.steps[-1]
    if isinstance(ch, Spoken):
        said = ch.said_since(0)
        s.notes.append(f"said: {said}")
        s.check(f'"{RISKS_OFFER}" said once', _has(said, RISKS_OFFER) == 1)
    shown = [e["data"].get("text", "") for e in ch.events.since(0, session_id=ch.session_id) if e["type"] == "recap"]
    s.notes.append(f"recap shown: {shown}")
    s.check(f'"{RISKS_OFFER}" shown in the chat once', _has(shown, RISKS_OFFER) == 1)
    y = await ch.say("yes", settle=5)
    r.steps.append(y)
    y.check("no run started", y.run_started is None)
    y.check("the risks were gone through (at least one line)", len([ln for ln in y.lines if ln.strip()]) >= 1)
    y.check("nothing asked again", _has(y.lines, RISKS_OFFER) == 0)
    n = await ch.say("no", settle=3)
    r.steps.append(n)
    n.check("no does nothing (no run)", n.run_started is None)


async def w4(ch: Channel, r: Result) -> None:
    """Founder W4: "Ok, I will leave it as it is." after an answer: "Okay, leaving it as it is.", no read-back."""
    run_id = await _answered_dubai(ch, r)
    if run_id is None:
        return
    for phrase in ("Ok, I will leave it as it is.", "Keep it as is.", "That's fine."):
        s = await ch.say(phrase, settle=3)
        r.steps.append(s)
        s.check("no team started", s.run_started is None)
        s.check('no "Did you say"', _has(s.lines, "did you say") == 0)
        s.check(f'"{LEAVE}"', _has(s.lines, LEAVE) == 1)


async def w5(ch: Channel, r: Result) -> None:
    """Founder W5: "Re-run the Analyst." after a team without one uses the last decision team that had one."""
    run_id = await _answered_dubai(ch, r)
    if run_id is None:
        return
    lb = await ch.say("Re-run the Librarian.", settle=2)
    r.steps.append(lb)
    if lb.run_started:
        await ch.wait_finished(lb.run_started)
        await ch.after_answer(lb.run_started)
        lb.notes.append(
            f"team: {[e['data'].get('name') for e in ch.events.since(0, type='agent.spawned', run_id=lb.run_started)]}"
        )
    past = await ch.say("What did we decide before about Dubai?", settle=2)
    r.steps.append(past)
    if past.run_started:
        await ch.wait_finished(past.run_started)
        await ch.after_answer(past.run_started)
        names = [e["data"].get("name") for e in ch.events.since(0, type="agent.spawned", run_id=past.run_started)]
        past.notes.append(f"team: {names}")
    a = await ch.say("Re-run the Analyst.", settle=3)
    r.steps.append(a)
    a.check('no "not on this team"', _has(a.lines, "not on this team") == 0)
    a.check('"Re-running only the Financial Analyst on the Dubai question"', _has(a.lines, "on the Dubai") >= 1)
    if a.check("a re-run started", a.run_started):
        assert a.run_started is not None
        await ch.wait_finished(a.run_started)
        ran = _reran(ch, a.run_started)
        a.notes.append(f"agents that worked again: {ran}")
        a.check("only the Financial Analyst ran", ran == ["Financial Analyst"])


# --- M6a: the carry-overs from the M5 gate (founder, 2026-11-16) -----------------------------------------------------
ALREADY = "That's already in this answer: it assumes two local hires. Nothing to restart."
YES_FORMS = ("Yes.", "Yes, please.", "Yeah.", "Yes, go ahead.")


async def x1(ch: Channel, r: Result) -> None:
    """X1 closing offer sometimes missing: two decision answers in a row, each ends on exactly one offer."""
    for question in (DUBAI, "Should we hire two more engineers?"):
        mark = len(ch.inbox) if isinstance(ch, Spoken) else 0
        s = await ch.say(question, settle=1)
        r.steps.append(s)
        if not s.check("a team started", s.run_started):
            return
        assert s.run_started is not None
        await ch.wait_finished(s.run_started)
        await ch.after_answer(s.run_started)
        await asyncio.sleep(3)
        await ch.wait_quiet()
        shown = [e["data"].get("text", "") for e in ch.events.since(0, type="recap", run_id=s.run_started)]
        s.notes.append(f"recap shown: {shown}")
        s.check("the chat line ends on one offer", len(shown) == 1 and shown[0].rstrip().endswith("?"))
        if isinstance(ch, Spoken):
            said = ch.said_since(mark)
            s.notes.append(f"said: {said}")
            s.check('one "Want ...?" said', sum(ln.rstrip().endswith("?") and "want" in ln.lower() for ln in said) == 1)


async def x2(ch: Channel, r: Result) -> None:
    """X2 "Ok, I will leave as it is." (no "it") after an answer: kept as it is, no read-back."""
    if await _answered_dubai(ch, r) is None:
        return
    for phrase in ("Ok, I will leave as it is.", "Leave that as it is.", "Keep as is."):
        s = await ch.say(phrase, settle=3)
        r.steps.append(s)
        s.check("no team started", s.run_started is None)
        s.check('no "Did you say"', _has(s.lines, "did you say") == 0)
        s.check(f'"{LEAVE}"', _has(s.lines, LEAVE) == 1)


async def x3(ch: Channel, r: Result) -> None:
    """X3 a change that is already in the answer (two local hires is the base case): no restart offered."""
    if await _answered_dubai(ch, r) is None:
        return
    s = await ch.say("Assume two hires.", settle=4)
    r.steps.append(s)
    state = await ch.state()
    s.notes.append(f"cards: {[a.get('status') for a in state.get('amendments', [])]}")
    s.check("no restart offered", _has(s.lines, "restart with") == 0 and _has(s.lines, "isn't in this answer") == 0)
    s.check(f'"{ALREADY}"', _has(s.lines, ALREADY) == 1)
    s.check("no card", s.cards == 0)
    s.check("no run started", s.run_started is None)
    c = await ch.say(CHANGE, settle=4)  # a real change still gets its reminder
    r.steps.append(c)
    c.check(f'"{REMINDER}"', _has(c.lines, REMINDER) == 1)


async def x4(ch: Channel, r: Result) -> None:
    """X4 "yes" in its usual forms answers the offer (spoken: what Whisper wrote is in the report)."""
    for form in YES_FORMS:
        run_id = await _answered_dubai(ch, r)
        if run_id is None:
            return
        y = await ch.say(form, settle=5)
        r.steps.append(y)
        y.check("no run started", y.run_started is None)
        y.check('no "Did you say"', _has(y.lines, "did you say") == 0)
        y.check("the risks were gone through", len([ln for ln in y.lines if ln.strip()]) >= 1)


# --- M6a fix: founder PK7 (2026-11-17) -------------------------------------------------------------------------------
async def y1_y2(ch: Channel, r: Result) -> None:
    """Y1 the closing offer comes after every decision answer, even one that ends on the Advisor's own question.
    Y2 "Yeah." after it is never met with silence (said twice, as the founder did)."""
    for attempt in range(2):
        mark = len(ch.inbox) if isinstance(ch, Spoken) else 0
        run_id = await _answered_dubai(ch, r)
        if run_id is None:
            return
        s = r.steps[-1]
        run = (await ch.http.get(f"/api/runs/{run_id}")).json()
        answer = str((run.get("result") or {}).get("answer") or "").strip()
        s.notes.append(f"answer ends: …{answer[-160:]}")
        s.notes.append(f"answer ends on a question: {answer.endswith('?')}")
        shown = [e["data"].get("text", "") for e in ch.events.since(0, type="recap", run_id=run_id)]
        s.notes.append(f"recap shown: {shown}")
        s.check("the chat line ends on one offer", len(shown) == 1 and "want" in shown[0].lower())
        if isinstance(ch, Spoken):
            said = ch.said_since(mark)
            s.check('one "Want ...?" said', sum("want" in ln.lower() and ln.rstrip().endswith("?") for ln in said) == 1)
        for _ in range(2):
            y = await ch.say("Yeah.", settle=6)
            r.steps.append(y)
            y.check("no run started", y.run_started is None)
            y.check("not silent", any(ln.strip() for ln in y.lines))
        if answer.endswith("?") or attempt:
            return


# --- M6 gate fix round (founder run 2026-11-18/19) --------------------------------------------------------------------
WHAT_IF = "What if we raise prices 10% and churn goes up two points?"


async def d2(ch: Channel, r: Result) -> None:
    """D2: the what-if is its own question (also right after a Dubai answer), and it applies and says both levers."""
    if await _answered_dubai(ch, r) is None:
        return
    s = await ch.say(WHAT_IF, settle=2)
    r.steps.append(s)
    s.check('no "already"', _has(s.lines, "already") == 0 and _has(s.lines, "nothing to restart") == 0)
    s.check("no change card", s.cards == 0)
    if not s.check("a team started", s.run_started):
        return
    await ch.wait_finished(s.run_started)
    run = (await ch.http.get(f"/api/runs/{s.run_started}")).json()
    answer = str((run.get("result") or {}).get("answer") or "")
    s.notes.append(f"answer: {answer[:300]}")
    s.check("the answer names both levers", "+10 % with churn +2 pts" in answer)


async def d3(ch: Channel, r: Result) -> None:
    """D3: "Wait, stop there." said over the spoken summary stops it and listens: no change card, nothing said."""
    if not isinstance(ch, Spoken):
        s = await ch.say("Wait, stop there.", settle=2)
        r.steps.append(s)
        s.check("no change card", s.cards == 0)
        s.check("no team started", s.run_started is None)
        return
    s = await ch.say(DUBAI, settle=1)
    r.steps.append(s)
    if not s.check("a team started", s.run_started):
        return
    run_id = s.run_started
    assert run_id is not None
    await ch.wait_finished(run_id)
    deadline = time.time() + 40
    while time.time() < deadline:
        if any(m.get("type") == "say" and m.get("lane") == "answer" and m.get("run_id") == run_id for m in ch.inbox):
            break
        await asyncio.sleep(0.1)
    await asyncio.sleep(1.0)
    inbox_mark, mark = len(ch.inbox), ch.events.mark()
    c = await ch.say("Wait, stop there.", settle=4, over_voice=True)
    r.steps.append(c)
    c.notes.append("timeline: " + ch.timeline(inbox_mark))
    later = ch.inbox[inbox_mark:]
    cut = next((i for i, m in enumerate(later) if m.get("type") == "interrupt"), None)
    c.check("the summary was stopped (interrupt)", cut is not None)
    after = [str(m.get("text")) for m in later[(cut or 0) :] if m.get("type") == "say"]
    c.notes.append(f"said after the stop: {after}")
    c.check("nothing said after the stop", not after)
    offered = ch.events.since(mark, type="amendment.offered", session_id=ch.session_id)
    c.check("no change card", not offered)


# --- M7g-1: the greeting, Join in, skip, a bare "stop" (founder brief docs/design/M7G_BRIEF.md) --------------------
async def _named(ch: Channel) -> None:
    r = await ch.http.put("/api/profile", json={"first_name": NAME, "say_as": SAY_AS})
    r.raise_for_status()


async def _summary_playing(ch: Spoken, r: Result) -> tuple[str | None, int]:
    """The Dubai question, then until the run's summary has begun to play."""
    s = await ch.say(DUBAI, settle=2)
    r.steps.append(s)
    if not s.check("a team started", s.run_started) or s.run_started is None:
        return None, 0
    deadline = time.time() + 600
    while time.time() < deadline:
        if any(m.get("lane") == "answer" and m.get("run_id") == s.run_started for m in ch.of("say")):
            break
        await asyncio.sleep(0.1)
    await asyncio.sleep(0.6)  # a little way into its first sentence
    return s.run_started, len(ch.inbox)


async def g1(ch: Channel, r: Result) -> None:
    """The opening: entering the Boardroom with nothing open, the Advisor greets by name with the time of day."""
    await _named(ch)
    s = Step(said="(enters the Boardroom at 3 pm)")
    r.steps.append(s)
    expected = f"Good afternoon, {NAME}. Would you like to meet the team, or shall we get started on a decision?"
    if not isinstance(ch, Spoken):
        shown = (await ch.http.get("/api/profile/opening", params={"hour": 15})).json()
        s.lines.append(f"[screen] {shown.get('text')}")
        s.check("the screen shows the greeting with the spelling", shown.get("text") == expected)
        return
    mark = len(ch.inbox)
    await ch.control({"type": "greet", "hour": 15})
    s.check("the Advisor greeted by name", await ch.until_said(mark, "Good afternoon,"))
    s.lines += ch.said_since(mark)
    s.check("the caption has the spelling", expected in s.lines)
    s.check("the Advisor said it, in her voice", all(m.get("speaker") == "advisor" for m in ch.of("say", mark)))
    await ch.wait_quiet()
    again = len(ch.inbox)
    await ch.control({"type": "greet", "hour": 15})
    await asyncio.sleep(2)
    s.check("never greeted twice", not ch.said_since(again))


async def j1(ch: Channel, r: Result) -> None:
    """Join in over the summary: a polite pause, the member is answered, then "As I was saying…"."""
    if not isinstance(ch, Spoken):
        r.steps.append(Step(said="(spoken only: the typed box has no speech to join)"))
        return
    await _named(ch)
    run_id, mark = await _summary_playing(ch, r)
    if run_id is None:
        return
    j = Step(said="(✋ Join in, or Space)")
    r.steps.append(j)
    await ch.control({"type": "join_in"})
    j.check(f'the Advisor said "{GO_AHEAD}"', await ch.until_said(mark, GO_AHEAD, timeout=10))
    j.check("the speech stopped for it", any(m.get("reason") == "join_in" for m in ch.of("interrupt", mark)))
    await ch.wait_quiet()
    q = await ch.say("What is our runway?", settle=3)
    r.steps.append(q)
    q.check("the summary carried on after the answer", await ch.until_said(mark, RESUMED, timeout=90))
    q.lines = ch.said_since(mark)
    q.check("the run was never cancelled", not ch.events.since(0, type="recap", status="cancelled", run_id=run_id))


async def j2(ch: Channel, r: Result) -> None:
    """A Join in phrase ("Excuse me.") said over the voice does the same as the button."""
    if not isinstance(ch, Spoken):
        r.steps.append(Step(said="(spoken only)"))
        return
    await _named(ch)
    run_id, mark = await _summary_playing(ch, r)
    if run_id is None:
        return
    c = await ch.say("Excuse me.", settle=2, over_voice=True)
    r.steps.append(c)
    c.check(f'the Advisor said "{GO_AHEAD}"', await ch.until_said(mark, GO_AHEAD, timeout=10))
    c.check("no new run started", c.run_started is None)


async def k1(ch: Channel, r: Result) -> None:
    """The stop under a face (or Esc) skips the line being said; the rest is still said."""
    if not isinstance(ch, Spoken):
        r.steps.append(Step(said="(spoken only)"))
        return
    run_id, mark = await _summary_playing(ch, r)
    if run_id is None:
        return
    first = ch.said_since(mark - 1)[-1:] if mark else []
    k = Step(said="(the stop under the speaking face)")
    r.steps.append(k)
    after = len(ch.inbox)
    await ch.control({"type": "skip"})
    await asyncio.sleep(6)
    await ch.wait_quiet()
    k.lines = ch.said_since(after)
    k.notes.append(f"skipped: {first}")
    k.check("the line stopped", any(m.get("reason") == "skip" for m in ch.of("interrupt", after)))
    k.check("the next line was still said", bool(k.lines) and k.lines[0] not in first)


async def h1(ch: Channel, r: Result) -> None:
    """A bare "stop" said while the voice speaks stops the speech only; "stop the team" stops the work."""
    if not isinstance(ch, Spoken):
        r.steps.append(Step(said="(spoken only: a typed stop stops the team at once, as before)"))
        return
    s = await ch.say(DUBAI, settle=1)
    r.steps.append(s)
    if not s.check("a team started", s.run_started) or s.run_started is None:
        return
    run_id = s.run_started
    mark = len(ch.inbox)
    while time.time() < ch.audio_until - 0.5 or not ch.of("say", mark):  # the team's introductions are playing
        await asyncio.sleep(0.1)
    c = await ch.say("Stop.", settle=3, over_voice=True)
    r.steps.append(c)
    c.check("the speech stopped (hushed)", bool(ch.of("hushed", mark)))
    c.check('no "Stop the team?" question', _has(c.lines, "stop the team?") == 0)
    c.check("the team kept working", not ch.events.since(0, type="recap", status="cancelled", run_id=run_id))
    w = await ch.say("Stop the team.", settle=4)
    r.steps.append(w)
    w.check("the work stopped", bool(ch.events.since(0, type="recap", status="cancelled", run_id=run_id)))


# --- M7g-2a: the conversation (founder brief docs/design/M7G2_BRIEF.md items 2, 3, 5, 6) --------------------------
ANYONE_ELSE = "Anyone else, or fewer?"
TO_BOARDROOM = "Let's take this to the boardroom."


def _lane_kind(ch: Channel, kind: str, mark: int = 0) -> list[dict[str, Any]]:
    return [
        e["data"]
        for e in ch.events.items[mark:]
        if e.get("type") == "narration"
        and e["data"].get("kind") == kind
        and e["data"].get("session_id") == ch.session_id
    ]


async def _until_lane(ch: Channel, kind: str, mark: int, timeout: float = 120) -> list[dict[str, Any]]:
    deadline = time.time() + timeout
    while time.time() < deadline and not _lane_kind(ch, kind, mark):
        await asyncio.sleep(0.2)
    return _lane_kind(ch, kind, mark)


async def a2(ch: Channel, r: Result) -> None:
    """Item 2: explore (a short answer and ONE question back, no team), then a decision restated in one line, the
    team proposed ("Anyone else, or fewer?"), and the founder's choice wins ("Just the Financial Analyst")."""
    mark = ch.events.mark()
    e = await ch.say("What's the situation in Dubai?", settle=2)
    r.steps.append(e)
    e.check("no team proposal", _has(e.lines, ANYONE_ELSE) == 0)
    if not e.check("the data and the vault were read", e.run_started) or e.run_started is None:
        return
    await ch.wait_finished(e.run_started)
    asked = await _until_lane(ch, "explore_question", mark, 30)
    e.notes.append(f"asked back: {[a.get('text') for a in asked]}")
    e.check("ONE question back", len(asked) == 1 and str(asked[0].get("text", "")).endswith("?"))
    team = [x["data"].get("name") for x in ch.events.since(0, type="agent.spawned", run_id=e.run_started)]
    e.notes.append(f"who read: {team}")
    await ch.wait_quiet()
    mark = ch.events.mark()
    d = await ch.say("I'm thinking of a small office", settle=2)
    r.steps.append(d)
    offered = await _until_lane(ch, "deeper", mark, 120)  # MEETING_SPEC §1.2: the offer comes first
    line = str(offered[0].get("text", "")) if offered else ""
    d.notes.append(f"offer: {line}")
    d.check(
        'restated: "So the question is whether to open a small office in Dubai."',
        line.startswith("So the question is whether to open a small office in Dubai."),
    )
    d.check(f'"{DEEPER} …"', DEEPER in line)
    await ch.wait_quiet()
    mark = ch.events.mark()
    yes = await ch.say("Yes.", settle=2)
    r.steps.append(yes)
    proposed = await _until_lane(ch, "agree", mark, 120)
    line = str(proposed[0].get("text", "")) if proposed else ""
    yes.check(f'"{ANYONE_ELSE}"', line.endswith(ANYONE_ELSE))
    run_id = d.run_started
    early = ch.events.since(0, type="agent.spawned", run_id=run_id) if run_id else []
    d.check("nothing runs before it is agreed", run_id is not None and not early)
    await ch.wait_quiet()
    j = await ch.say("Just the Financial Analyst", settle=3)
    r.steps.append(j)
    just = "Just the Financial Analyst, then."
    j.check(f'"{just} {TO_BOARDROOM}"', _has(j.lines, just) >= 1)
    if run_id is None:
        return
    await ch.wait_finished(run_id)
    team = [x["data"].get("name") for x in ch.events.since(0, type="agent.spawned", run_id=run_id)]
    j.notes.append(f"team: {team}")
    j.check("only the Financial Analyst worked (the founder's choice)", team == ["Financial Analyst"])


async def a3(ch: Channel, r: Result) -> None:
    """Item 3: talk to one agent. Only that agent comes, opens in its own role and voice; not a decision."""
    s = await ch.say("I just want to speak to the Financial Analyst", settle=3)
    r.steps.append(s)
    s.check('"Sure, here\'s the Financial Analyst."', _has(s.lines, "Sure, here's the Financial Analyst.") >= 1)
    s.check("not a decision: no team", s.run_started is None)
    if isinstance(ch, Spoken):
        own = any(m.get("speaker") == "financial_analyst" for m in ch.of("say"))
        s.check("the Analyst spoke in its own voice", own)
    await ch.wait_quiet()
    mark = len(ch.inbox) if isinstance(ch, Spoken) else 0
    d = await ch.say("I want to speak to Devil's Advocate", settle=3)
    r.steps.append(d)
    d.check(
        '"Devil\'s Advocate here. What would you like me to challenge?"',
        _has(d.lines, "What would you like me to challenge?") >= 1,
    )
    d.check("no team", d.run_started is None)
    if isinstance(ch, Spoken):
        d.check("in its own voice", any(m.get("speaker") == "devils_advocate" for m in ch.of("say", mark)))
    await ch.wait_quiet()
    q = await ch.say("Is a Dubai office a good idea?", settle=2)
    r.steps.append(q)
    if q.check("Devil's Advocate answers", q.run_started) and q.run_started:
        await ch.wait_finished(q.run_started)
        team = [x["data"].get("name") for x in ch.events.since(0, type="agent.spawned", run_id=q.run_started)]
        q.check("only Devil's Advocate worked", team == ["Devil's Advocate"])


async def a5(ch: Channel, r: Result) -> None:
    """Item 5: one voice at a time. "Meet the team" twice while the intro plays never starts a second copy."""
    if not isinstance(ch, Spoken):
        r.steps.append(Step(said="(spoken only)"))
        return
    s = Step(said="(Meet the team, twice)")
    r.steps.append(s)
    mark = len(ch.inbox)
    await ch.control({"type": "meet_team"})
    await asyncio.sleep(1.5)
    await ch.control({"type": "meet_team"})
    await ch.wait_quiet()
    s.lines = ch.said_since(mark)
    s.check("one introduction", sum(ln.startswith("Let me bring in the team") for ln in s.lines) == 1)


async def a6(ch: Channel, r: Result) -> None:
    """Item 6: ask the name once; a Join in while she waits for it is never Join in. Run on a fresh backend."""
    if not isinstance(ch, Spoken):
        r.steps.append(Step(said="(spoken only)"))
        return
    s = Step(said="(enters with no name stored)")
    r.steps.append(s)
    mark = len(ch.inbox)
    await ch.control({"type": "greet", "hour": 10})
    if not s.check('"What should I call you?"', await ch.until_said(mark, "What should I call you?")):
        return
    await ch.control({"type": "join_in"})  # the member presses Join in (or Space) while she waits
    n = await ch.say(f"Call me {NAME}.", settle=3)
    r.steps.append(n)
    n.check('"Did I say it right, …?"', await ch.until_said(mark, "Did I say it right"))
    n.check(f'never "{GO_AHEAD}"', GO_AHEAD not in ch.said_since(mark))
    no = await ch.say("No.", settle=3)
    r.steps.append(no)
    no.check('"How do you say it?"', await ch.until_said(mark, "Sorry. How do you say it?"))
    say_as = await ch.say(SAY_AS, settle=3)
    r.steps.append(say_as)
    yes = await ch.say("Yes.", settle=3)
    r.steps.append(yes)
    profile = (await ch.http.get("/api/profile")).json()
    yes.notes.append(f"profile: {profile}")
    yes.check("the name is stored", bool(profile.get("first_name")))


# --- M7g-2b: the meeting (MEETING_SPEC §1-7), with team approval on ----------------------------------------------
OPEN_LINE = "Our objective:"  # §4 phase 1: the charter in two sentences
DEEPER = "Want a deeper look?"  # §1.2: the team only on a yes
CLOSE_ASK = "Shall I write the memo, or keep this open for later?"


async def _agreed_decision(ch: Channel, r: Result, question: str = "Should we open an office in Dubai?") -> str | None:
    """A decision, "Want a deeper look?", yes, the team proposed, agreed ("Go ahead") and answered: the meeting."""
    mark = ch.events.mark()
    d = await ch.say(question, settle=2)
    r.steps.append(d)
    offered = await _until_lane(ch, "deeper", mark, 120)
    d.check(f'the Advisor offers a deeper look ("{DEEPER}")', bool(offered))
    await ch.wait_quiet()
    mark = ch.events.mark()
    y = await ch.say("Yes.", settle=2)
    r.steps.append(y)
    proposed = await _until_lane(ch, "agree", mark, 120)
    d.check(f'the team is proposed ("{ANYONE_ELSE}")', bool(proposed))
    run_id = d.run_started
    await ch.wait_quiet()
    g = await ch.say("Go ahead.", settle=3)
    r.steps.append(g)
    g.check(f'"{TO_BOARDROOM}"', any(TO_BOARDROOM in ln for ln in g.lines))
    if run_id is None:
        return None
    done = await ch.wait_finished(run_id)
    g.check("the team finished", done is not None and done.get("status") in (None, "done"))
    await ch.after_answer(run_id, timeout=90)
    return run_id


async def b1(ch: Channel, r: Result) -> None:
    """§4 agenda: the charter, each agent's findings in its own voice, one challenge round, the options with "wait",
    the Advisor's recommendation with a confidence, and the decide question. She never reads their findings."""
    if not isinstance(ch, Spoken):
        r.steps.append(Step(said="(spoken only)"))
        return
    mark = len(ch.inbox)
    run_id = await _agreed_decision(ch, r)
    if run_id is None:
        return
    s = Step(said="(the meeting)")
    r.steps.append(s)
    said = [m for m in ch.of("say", mark) if m.get("lane") == "answer"]
    s.lines = [f"[{m.get('speaker')}] {m.get('text')}" for m in said]
    s.check(
        f'the Advisor opens with the charter ("{OPEN_LINE} …")',
        any(str(m.get("text", "")).startswith(OPEN_LINE) for m in said),
    )
    agents = {m.get("speaker") for m in said if m.get("speaker") not in (None, "advisor")}
    s.notes.append(f"agents who spoke: {sorted(a for a in agents if a)}")
    s.check("two or more agents spoke in their own voice", len(agents) >= 2)
    s.check("Devil's Advocate challenged a finding", "devils_advocate" in agents)
    s.check("the options include waiting", any("Wait, or do nothing" in str(m.get("text")) for m in said))
    s.check(
        "the Advisor recommends with a confidence",
        any(m.get("speaker") == "advisor" and "confidence" in str(m.get("text")) for m in said),
    )


async def b2(ch: Channel, r: Result) -> None:
    """Item 2: during the meeting, a question goes to the Advisor first; she hands it over and that agent answers."""
    run_id = await _agreed_decision(ch, r)
    if run_id is None:
        return
    await ch.wait_quiet()
    q = await ch.say("What would the office cost us?", settle=3)
    r.steps.append(q)
    q.check(
        '"That\'s one for the Financial Analyst."', any("That's one for the Financial Analyst." in ln for ln in q.lines)
    )
    if not q.check("the Financial Analyst answers", q.run_started) or q.run_started is None:
        return
    await ch.wait_finished(q.run_started)
    team = [x["data"].get("name") for x in ch.events.since(0, type="agent.spawned", run_id=q.run_started)]
    q.notes.append(f"team: {team}")
    q.check("only the Financial Analyst worked, with no approval wait", team == ["Financial Analyst"])


async def b3(ch: Channel, r: Result) -> None:
    """Item 4 (F50): closing the meeting: a short summary, memo or keep open, the team thanked; nothing is lost."""
    run_id = await _agreed_decision(ch, r)
    if run_id is None:
        return
    await ch.wait_quiet()
    c = await ch.say("Let's end the discussion.", settle=3)
    r.steps.append(c)
    c.check(f'the summary ends "{CLOSE_ASK}"', any(CLOSE_ASK in ln for ln in c.lines))
    c.check('"The leading option is …"', any("The leading option is" in ln for ln in c.lines))
    await ch.wait_quiet()
    k = await ch.say("Keep it open for later.", settle=3)
    r.steps.append(k)
    k.check('"Thank you, everyone."', any("Thank you, everyone." in ln for ln in k.lines))
    state = await ch.state()
    k.check("the decision is still there to continue", bool(state.get("snapshot") or state.get("run_id")))


async def b4(ch: Channel, r: Result) -> None:
    """Item 5 (F47): after Skip intro, "introduce the rest of the team" introduces only the ones not met yet."""
    if not isinstance(ch, Spoken):
        r.steps.append(Step(said="(spoken only)"))
        return
    s = Step(said="(Meet the team, then Skip intro)")
    r.steps.append(s)
    mark = len(ch.inbox)
    await ch.control({"type": "meet_team"})
    await asyncio.sleep(4)
    await ch.control({"type": "skip_intro"})
    await asyncio.sleep(1)
    left = ch.of("intro_skipped", mark)
    s.notes.append(f"left: {left[-1].get('left') if left else None}")
    s.check("the skip remembers who is left", bool(left and left[-1].get("left")))
    rest = await ch.say("Introduce the rest of the team.", settle=3)
    r.steps.append(rest)
    rest.check('"Let me introduce the rest of the team."', await ch.until_said(mark, "Let me introduce the rest"))


async def b5(ch: Channel, r: Result) -> None:
    """Founder re-test R5: talking to the Financial Analyst, a decision, "No." to more people: the Analyst answers."""
    if not isinstance(ch, Spoken):
        r.steps.append(Step(said="(spoken only)"))
        return
    t = await ch.say("I just want to speak to the Financial Analyst", settle=3)
    r.steps.append(t)
    mark = ch.events.mark()
    d = await ch.say("Should we open an office in Dubai?", settle=2)
    r.steps.append(d)
    await _until_lane(ch, "agree", mark, 120)
    await ch.wait_quiet()
    inbox = len(ch.inbox)
    n = await ch.say("No.", settle=3)
    r.steps.append(n)
    if d.run_started is None:
        return
    await ch.wait_finished(d.run_started)
    await ch.after_answer(d.run_started, timeout=90)
    answer = [m for m in ch.of("say", inbox) if m.get("lane") == "answer"]
    n.lines += [f"[{m.get('speaker')}] {m.get('text')}" for m in answer]
    n.check(
        "the Financial Analyst gives the answer, not the Advisor",
        bool(answer)
        and all(
            m.get("speaker") == "financial_analyst" for m in answer if not str(m.get("text", "")).startswith("Want ")
        ),
    )


SCENARIOS = {
    "D2": d2,
    "D3": d3,
    "S1+S2": s1_s2,
    "S3": s3,
    "S4": s4,
    "S5": s5,
    "S6": s6,
    "S7": s7,
    "RL2a": c_first,
    "RL2b": c_last,
    "RL2c": c_summary,
    "RL2d": c_after,
    "W1": w1,
    "W2": w2,
    "W3": w3,
    "W4": w4,
    "W5": w5,
    "X1": x1,
    "X2": x2,
    "X3": x3,
    "X4": x4,
    "X5": w3,  # "yes" walks through the risks, "no" does nothing (founder W3, confirmed again in M6a)
    "Y1+Y2": y1_y2,
    "G1": g1,  # M7g-1: the greeting by name
    "J1": j1,  # M7g-1: Join in, answered, then "As I was saying…"
    "J2": j2,  # M7g-1: "Excuse me." over the voice
    "K1": k1,  # M7g-1: skip the line being said
    "H1": h1,  # M7g-1: a bare "stop" stops the speech only
    "A6": a6,  # M7g-2a item 6: the name, asked once (first: before anything else greets on that backend)
    "A2": a2,  # M7g-2a item 2: explore, then decide, then agree the team
    "A3": a3,  # M7g-2a item 3: talk to one agent
    "A5": a5,  # M7g-2a item 5: one voice at a time
    "B1": b1,  # M7g-2b items 1, 3: own findings in own voices, one challenge round, the Advisor sums up
    "B2": b2,  # M7g-2b item 2: she hands a question over
    "B3": b3,  # M7g-2b item 4 (F50): closing the meeting
    "B4": b4,  # M7g-2b item 5 (F47): continue the intros
    "B5": b5,  # M7g-2b founder re-test R5: after "No." the Financial Analyst answers
}
AGREE = {"A2", "A3", "A5", "A6"}  # run on a backend with CONVERSATION_AGREE_TEAM=true (and no name stored)
MEETING = {"B1", "B2", "B3", "B4", "B5"}  # agreed teams with team approval ON (as on the founder's PC)


# --- report ---------------------------------------------------------------------------------------------------------
def report(results: list[Result], path: Path, started: float) -> str:
    rows = ["| Scenario | Typed | Spoken |", "|---|---|---|"]
    names = list(dict.fromkeys(r.scenario for r in results))
    for name in names:
        cells = []
        for kind in ("typed", "spoken"):
            r = next((x for x in results if x.scenario == name and x.channel == kind), None)
            cells.append("-" if r is None else ("PASS" if r.passed else "FAIL"))
        rows.append(f"| {name} | {cells[0]} | {cells[1]} |")
    out = [f"# Voice scenarios, {time.strftime('%Y-%m-%d %H:%M')} ({time.time() - started:.0f} s)", "", *rows, ""]
    for r in results:
        out.append(f"## {r.scenario} ({r.channel}): {'PASS' if r.passed else 'FAIL'}")
        if r.error:
            out.append(f"- ERROR: {r.error}")
        for s in r.steps:
            out.append(f"- **Said:** {s.said!r}; **heard:** {s.heard!r}; run: {s.run_started}; cards: {s.cards}")
            for line in s.lines:
                out.append(f"  - {line}")
            for note in s.notes:
                out.append(f"  - _{note}_")
            for what, ok in s.checks:
                out.append(f"  - {'PASS' if ok else '**FAIL**'}: {what}")
        out.append("")
    text = "\n".join(out)
    path.write_text(text, encoding="utf-8")
    return "\n".join(rows)


async def run_all(base: str, names: list[str], kinds: list[str], tts: Any) -> list[Result]:
    events = Events(base)
    events.start()
    await asyncio.sleep(1)
    results = []
    for name in names:
        for kind in kinds:
            ch: Channel = Spoken(base, events, tts) if kind == "spoken" else Typed(base, events)
            r = Result(name, kind)
            print(f"{name} ({kind}) ...", flush=True)
            try:
                await ch.open()
                await asyncio.wait_for(SCENARIOS[name](ch, r), timeout=900)
            except Exception as exc:  # the report says what broke, and the next scenario still runs
                r.error = f"{type(exc).__name__}: {exc}"
            finally:
                state = await ch.state()
                if state.get("running") and state.get("run_id"):
                    await ch.http.post(f"/api/runs/{state['run_id']}/cancel")
                await ch.close()
            print(f"  {'PASS' if r.passed else 'FAIL'} {r.error}", flush=True)
            results.append(r)
    if events.task is not None:
        events.task.cancel()
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", nargs="*", help="scenario names, e.g. S1+S2 S4")
    parser.add_argument("--typed", action="store_true", help="typed steps only")
    parser.add_argument("--spoken", action="store_true", help="spoken steps only")
    parser.add_argument("--report", type=Path, default=Path(tempfile.gettempdir()) / "voice_scenarios.md")
    parser.add_argument("--backend", help="use a backend that is already running (its data, its settings)")
    args = parser.parse_args()
    models = ROOT / "data" / "models"
    if not ollama_up():
        print("SKIP: Ollama is not running on this machine.")
        return 0
    if not (models / "kokoro").is_dir():
        print(f"SKIP: no voice models in {models} (python scripts/download_voice_models.py).")
        return 0
    kinds = ["typed"] if args.typed else ["spoken"] if args.spoken else ["typed", "spoken"]
    names = [n for n in SCENARIOS if not args.only or n in args.only]
    tts = None
    if "spoken" in kinds:
        from app.voice.tts import KokoroTTS

        folder = models / "kokoro"
        model = next(iter(sorted(folder.glob("*.onnx"))))
        tts = KokoroTTS(model, folder / "voices-v1.0.bin", voice=FOUNDER_VOICE)
    started = time.time()
    work = Path(tempfile.mkdtemp(prefix="founderos_scenarios_"))
    results: list[Result] = []
    # M7g-2a: the earlier scenarios run with the team starting at once; the M7g-2a ones on their own fresh backend.
    # M7g-2b: the meeting scenarios on a third backend, with team approval ON ("always", as cloud_only with a key).
    groups = [
        ("earlier", False, "never", [n for n in names if n not in AGREE | MEETING]),
        ("agree", True, "never", [n for n in names if n in AGREE]),
        ("meeting", True, "always", [n for n in names if n in MEETING]),
    ]
    for label, agree, approval, group in groups:
        if not group:
            continue
        backend = None
        if args.backend:
            base = args.backend.rstrip("/")
        else:
            folder = work / label
            backend = Backend(folder / "data", folder / "backend.log", agree=agree, approval=approval)
            print(f"Starting the backend on {backend.base} (log: {backend.log}) ...", flush=True)
            backend.start()
            base = backend.base
        try:
            results += asyncio.run(run_all(base, group, kinds, tts))
        finally:
            if backend is not None:
                backend.stop()
    args.report.parent.mkdir(parents=True, exist_ok=True)  # F54: the report's folder too
    table = report(results, args.report, started)
    print(table)
    print(f"Report: {args.report}")
    return 0 if all(r.passed for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
