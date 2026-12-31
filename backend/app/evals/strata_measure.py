"""B4a (design docs/design/B4_MEETING_ENGINE.md, section 8.2): how fast and how steady is Strata on this PC?

`scripts/measure_strata.py` runs these on the founder's PC. Each test sends its requests as the app does (the same
provider, thinking off, only to this computer), writes one CSV row per answer or per minute as it goes, and ends in a
short report with a verdict against the design's pass marks. Every prompt is made up here: no company data is sent,
and the report holds only times, counts and settings.
"""

from __future__ import annotations

import asyncio
import contextlib
import csv
import functools
import importlib
import json
import math
import random
import shutil
import statistics
import subprocess
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from app.evals.voice_soak import Cycle, SoakResult
from app.evals.voice_soak import soak as voice_soak
from app.llm.base import LLMError, Message, ToolSpec
from app.llm.local_gate import LocalGate, Rank
from app.llm.local_openai import LocalOpenAIProvider

PROMPT_SENTENCE = "The team reviews cash, costs, hiring, customers and open risks before it decides anything. "
PROMPT_WORDS = 1500  # about 2,000 tokens: the start of a meeting's prompt
TESTS = ("calibration", "features", "speed", "cancel", "two", "soak")
COLUMNS = ["time", "test", "item", "first_word_s", "total_s", "tokens", "tokens_per_s", "gpu_gb", "note"]

LIVE_LINES = (
    "In one short sentence, what should we look at first?",
    "In one short sentence, what could go wrong here?",
    "In one short sentence, who should answer that?",
    "In one short sentence, sum up where we are.",
)
DEEP_ASK = "Write a detailed plan of about 600 words for opening a small bakery, step by step."
THINK_ASK = "A train leaves at 9:40 and arrives at 11:15. How long is the trip? Think it through, then answer."
WEATHER = ToolSpec(
    name="get_weather",
    description="The weather in a city now",
    parameters={"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]},
)
CHOICES = ["accept", "decline", "other"]
CHOICE_SCHEMA = {
    "type": "object",
    "properties": {"choice": {"type": "string", "enum": CHOICES}},
    "required": ["choice"],
    "additionalProperties": False,
}


# --- the graphics card ----------------------------------------------------------------------------------------------
def _smi(field_name: str) -> str | None:
    exe = shutil.which("nvidia-smi")  # comes with the driver, on Windows too
    if exe is None:
        return None
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        done = subprocess.run(
            [exe, "--id=0", f"--query-gpu={field_name}", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10, check=True,
        )  # fmt: skip
        return done.stdout.strip().splitlines()[0].strip() or None
    return None


def _nvml(read: Callable[[Any, Any], Any]) -> Any | None:
    try:
        nvml = importlib.import_module("pynvml")
        nvml.nvmlInit()
        try:
            return read(nvml, nvml.nvmlDeviceGetHandleByIndex(0))
        finally:
            nvml.nvmlShutdown()
    except Exception:  # NVML raises its own types; any failure means "ask nvidia-smi"
        return None


def gpu_used_gb() -> float | None:
    """Memory in use on GPU 0 (every program), or None without an NVIDIA card."""
    used = _nvml(lambda n, h: n.nvmlDeviceGetMemoryInfo(h).used / 2**30)
    if used is None:
        with contextlib.suppress(TypeError, ValueError):
            used = float(_smi("memory.used") or "") / 1024
    return None if used is None else round(used, 2)


def gpu_name() -> str:
    """ "NVIDIA GeForce RTX 4070 (12.0 GB)": it settles which card a PC has."""

    def read(n: Any, h: Any) -> str:
        name = n.nvmlDeviceGetName(h)
        name = name.decode("utf-8", "replace") if isinstance(name, bytes) else name
        return f"{name} ({n.nvmlDeviceGetMemoryInfo(h).total / 2**30:.1f} GB)"

    found = _nvml(read)
    if found is None:
        name, total = _smi("name"), _smi("memory.total")
        with contextlib.suppress(TypeError, ValueError):
            found = f"{name} ({float(total or '') / 1024:.1f} GB)"
    return found or "no NVIDIA card found"


# --- the plan and the results ---------------------------------------------------------------------------------------
@dataclass
class Plan:
    """How much of each test. The defaults are the design's; tests use small ones."""

    repeats: int = 5
    prompt_words: int = PROMPT_WORDS
    speed_tokens: int = 300
    deep_tokens: int = 600
    live_tokens: int = 60
    live_lines: int = 20
    live_gap_s: tuple[float, float] = (0.5, 4.0)
    calibration_s: float = 240.0
    probe_gap_s: float = 1.0
    cancels: int = 3
    line_s: float = 1.0  # from the owner's first half second of speech to his whole line, at the quickest
    soak_minutes: float = 30.0
    minute_s: float = 60.0
    soak_gap_s: tuple[float, float] = (2.0, 8.0)
    deep_every_s: float = 45.0
    gpu_every_s: float = 5.0
    good_s: float = 0.4
    good_share: float = 0.5
    # the pass marks of section 8.2
    live_limit_s: float = 1.0
    beside_limit_s: float = 2.5  # the first live word beside a long job (the live-turn target, B4-fix1)
    gpu_limit_gb: float = 11.8
    drift: float = 0.2
    gpu_flat_gb: float = 0.3
    slow_turn_s: float = 2.5


@dataclass
class Shot:
    """One answer."""

    first_s: float | None = None
    total_s: float = 0.0
    tokens: int = 0
    text: str = ""
    thinking: int = 0  # characters of thinking that came although it was switched off
    calls: list[dict[str, Any]] = field(default_factory=list)
    logprobs: bool = False
    error: str = ""

    @property
    def per_s(self) -> float | None:
        """Tokens per second after the first word."""
        if self.first_s is None or self.tokens < 2 or self.total_s <= self.first_s:
            return None
        return (self.tokens - 1) / (self.total_s - self.first_s)


@dataclass
class Verdict:
    test: str
    passed: bool | None  # None: nothing to judge (reported only)
    lines: list[str]


def nine_in_ten(values: list[float]) -> float:
    return sorted(values)[math.ceil(0.9 * len(values)) - 1]


def _s(value: float | None) -> str:
    return "none" if value is None else f"{value:.2f} s"


def _median(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


class Measure:
    def __init__(
        self,
        provider: LocalOpenAIProvider,
        out: Path,
        plan: Plan | None = None,
        *,
        gpu: Callable[[], float | None] = gpu_used_gb,
        say: Callable[[str], None] = print,
        seed: int = 4,
    ) -> None:
        self.provider, self.out, self.plan = provider, out, plan or Plan()
        self.gpu, self.say = gpu, say
        self.random = random.Random(seed)
        self.verdicts: list[Verdict] = []
        self.settings: dict[str, str] = {}  # what the results say .env should hold
        self.gpu_seen: list[float] = []
        self.thinking = 0
        self.stopped = False  # Ctrl+C
        out.mkdir(parents=True, exist_ok=True)
        self.csv = out / "measurements.csv"
        with self.csv.open("w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerow(COLUMNS)

    # ----------------------------------------------------------------------------------------------- one request
    def prompt(self, *, fresh: bool = True) -> str:
        """About 2,000 tokens. `fresh`: new first words, so nothing of it can be in the cache."""
        start = f"[{uuid.uuid4().hex[:8] if fresh else 'meeting'}] "
        return start + PROMPT_SENTENCE * max(1, self.plan.prompt_words // len(PROMPT_SENTENCE.split()))

    async def ask(
        self,
        messages: list[Message],
        max_tokens: int,
        *,
        stop_after: int | None = None,
        extra: dict[str, Any] | None = None,
    ) -> Shot:
        """One request, as the app sends it. `stop_after`: close the connection after that many pieces."""
        body = {**self.provider.body(messages, None, None), "max_tokens": max_tokens, **(extra or {})}
        shot, pieces, started = Shot(), 0, time.perf_counter()
        try:
            async with (
                self.provider._client() as client,
                contextlib.aclosing(self.provider._events(client, body)) as events,  # type: ignore[type-var]
            ):
                async for event in events:
                    if event.get("usage"):
                        shot.tokens = int(event["usage"].get("completion_tokens") or 0)
                    for choice in (event.get("choices") or [])[:1]:
                        delta = choice.get("delta") or {}
                        thought = str(delta.get("reasoning_content") or delta.get("reasoning") or "")
                        text = str(delta.get("content") or "")
                        shot.thinking += len(thought)
                        shot.text += text
                        shot.calls += [c.get("function") or {} for c in delta.get("tool_calls") or []]
                        shot.logprobs = shot.logprobs or bool((choice.get("logprobs") or {}).get("content"))
                        if text or thought or delta.get("tool_calls"):
                            pieces += 1
                            if shot.first_s is None:
                                shot.first_s = time.perf_counter() - started
                    if stop_after is not None and pieces >= stop_after:
                        break
        except Exception as exc:  # a failed request is a result, not the end of the measurement
            shot.error = str(exc if isinstance(exc, LLMError) else self.provider._error(exc))[:200]
        shot.total_s = time.perf_counter() - started
        shot.tokens = shot.tokens or pieces
        if "<think>" in shot.text or "</think>" in shot.text:
            shot.thinking += len(shot.text.split("</think>")[0])
        self.thinking += shot.thinking
        return shot

    async def gpu_now(self) -> float | None:
        used = await asyncio.to_thread(self.gpu)
        if used is not None:
            self.gpu_seen.append(used)
        return used

    def row(self, test: str, item: str, shot: Shot | None = None, *, gpu: float | None = None, note: str = "") -> None:
        def number(value: float | None) -> str:
            return "" if value is None else f"{value:.3f}"

        shot = shot or Shot()
        with self.csv.open("a", encoding="utf-8", newline="") as f:
            csv.writer(f).writerow([
                datetime.now().isoformat(timespec="seconds"), test, item, number(shot.first_s),
                number(shot.total_s or None), shot.tokens or "", number(shot.per_s), number(gpu), shot.error or note,
            ])  # fmt: skip

    def verdict(self, test: str, passed: bool | None, *lines: str) -> None:
        self.verdicts.append(Verdict(test, passed, list(lines)))
        word = {True: "PASS", False: "FAIL", None: "INFO"}[passed]
        self.say(f"  {word}: " + " ".join(lines))

    def _live(self, line: int, prefix: str) -> list[Message]:
        return [Message.system(prefix), Message.user(LIVE_LINES[line % len(LIVE_LINES)])]

    # ----------------------------------------------------------------------------------------------- the tests
    async def calibration(self) -> None:
        """The same prompt again and again until its first word is quick twice in a row (design 4.2)."""
        plan, prompt, firsts, times = self.plan, self.prompt(), [], []
        started, steady_at, good = time.perf_counter(), None, 0
        while time.perf_counter() - started < plan.calibration_s:
            shot = await self.ask([Message.user(prompt)], 1)
            self.row("calibration", f"probe {len(firsts) + 1}", shot, gpu=await self.gpu_now())
            if shot.error:
                self.verdict("calibration", False, f"The probe failed: {shot.error}")
                return
            firsts.append(shot.first_s if shot.first_s is not None else shot.total_s)
            times.append(time.perf_counter() - started)
            cached = firsts[-1] <= plan.good_share * firsts[0] or firsts[0] <= plan.good_s
            good = good + 1 if len(firsts) > 1 and firsts[-1] <= plan.good_s and cached else 0
            if good >= 2:
                steady_at = times[-2]
                break
            await asyncio.sleep(plan.probe_gap_s)
        shown = ", ".join(f"{f:.2f}" for f in firsts[:12]) + (" ..." if len(firsts) > 12 else "")
        if steady_at is None:
            self.verdict(
                "calibration", False,
                f"Not steady after {plan.calibration_s:.0f} s; first words: {shown} s. Is another program using it?",
            )  # fmt: skip
            return
        if len(firsts) == 3:
            what = "Already calibrated (to record a warm-up, start this right after Strata has loaded)."
        else:
            what = f"Steady {steady_at:.0f} s after the first probe."
        self.verdict("calibration", True, what, f"First words: {shown} s.")

    async def features(self) -> None:
        """What the server honours: tools, a JSON schema, token probabilities, thinking off. Three tries each."""
        choice = {"name": "respond", "strict": True, "schema": CHOICE_SCHEMA}
        schema = {"response_format": {"type": "json_schema", "json_schema": choice}}
        weather = "What is the weather in Paris now? Use the function."
        poem = "Write two lines about rain."  # nothing here asks for JSON: only an enforced schema gives it
        tools = {"tools": [WEATHER.openai_style()]}
        got = {"tools": 0, "schema": 0, "probabilities": 0, "thinking off": 0}
        for i in range(1, 4):
            shot = await self.ask([Message.user(weather)], 100, extra=tools)
            ok = _called_paris(shot)
            got["tools"] += ok
            self.row("features", f"native tools {i}", shot, note="ok" if ok else f"no call: {shot.text[:80]!r}")
            shot = await self.ask([Message.user(poem)], 60, extra=schema)
            ok = _is_choice(shot.text)
            got["schema"] += ok
            self.row("features", f"JSON schema {i}", shot, note="ok" if ok else f"not honoured: {shot.text[:80]!r}")
            shot = await self.ask([Message.user("Say yes or no.")], 3, extra={"logprobs": True, "top_logprobs": 3})
            got["probabilities"] += shot.logprobs
            self.row("features", f"token probabilities {i}", shot, note="ok" if shot.logprobs else "none sent")
            shot = await self.ask([Message.user(THINK_ASK)], 200)
            ok = not shot.thinking and not shot.error
            got["thinking off"] += ok
            self.row("features", f"thinking off {i}", shot, note="ok" if ok else f"{shot.thinking} characters leaked")
        self.settings["LOCAL_LLM_TOOLS"] = "native" if got["tools"] == 3 else "prompt"
        self.settings["LOCAL_LLM_JSON"] = "schema" if got["schema"] == 3 else "prompt"
        self.verdict(
            "features", None,
            "; ".join(f"{name}: {'yes' if n == 3 else 'no' if not n else f'{n} of 3'}" for name, n in got.items())
            + ". The app works without them (tools and JSON go into the prompt).",
        )  # fmt: skip

    async def speed(self) -> None:
        plan = self.plan
        cold: list[float] = []
        cached: list[float] = []
        rates: list[float] = []
        errors = 0
        for i in range(1, plan.repeats + 1):
            prompt = self.prompt()
            for kind, into in (("cold", cold), ("cached", cached)):
                shot = await self.ask(self._live(i, prompt), plan.live_tokens)
                self.row("speed", f"{kind} {i}", shot, gpu=await self.gpu_now())
                errors += bool(shot.error)
                if shot.first_s is not None:
                    into.append(shot.first_s)
        for i in range(1, min(3, plan.repeats) + 1):
            shot = await self.ask([Message.user(DEEP_ASK)], plan.speed_tokens)
            self.row("speed", f"writing {i}", shot, gpu=await self.gpu_now())
            errors += bool(shot.error)
            if shot.per_s is not None:
                rates.append(shot.per_s)
        rate = _median(rates)
        good = bool(cached) and not errors and nine_in_ten(cached) <= plan.live_limit_s
        self.verdict(
            "speed", good,
            f"First word cold {_s(_median(cold))}, cached {_s(_median(cached))} (middle of {plan.repeats}).",
            f"Writing speed {'none' if rate is None else f'{rate:.0f}'} tokens a second. Errors: {errors}.",
        )  # fmt: skip

    async def cancel(self) -> None:
        """Close an answer part-way, then send a live line: quick only if the work really stopped.

        As in the app (B4-fix2 F6): the answer is closed when the owner has started to speak, and his line is there
        `line_s` later. One line straight after the cut is measured too, for the record: that is a typed line."""
        plan, prefix = self.plan, self.prompt(fresh=False)
        await self.ask(self._live(0, prefix), 5)  # the shared start is in the cache, as in a meeting
        firsts: list[float] = []
        errors = 0
        for i in range(1, plan.cancels + 1):
            cut = await self.ask([Message.user(DEEP_ASK)], plan.deep_tokens, stop_after=10)
            await asyncio.sleep(plan.line_s)
            live = await self.ask(self._live(i, prefix), plan.live_tokens)
            self.row("cancel", f"cut after 10 pieces {i}", cut)
            self.row("cancel", f"live line after the cut {i}", live, gpu=await self.gpu_now())
            errors += bool(cut.error) + bool(live.error)
            if live.first_s is not None:
                firsts.append(live.first_s)
        cut = await self.ask([Message.user(DEEP_ASK)], plan.deep_tokens, stop_after=10)
        at_once = await self.ask(self._live(0, prefix), plan.live_tokens)
        self.row("cancel", "live line at once after the cut", at_once, gpu=await self.gpu_now())
        errors += bool(cut.error) + bool(at_once.error)
        good = len(firsts) == plan.cancels and not errors and max(firsts) <= plan.live_limit_s
        shown = ", ".join(f"{f:.2f}" for f in firsts)
        self.verdict("cancel", good, f"First word after a cut, with {plan.line_s:g} s to say the line: "
                     f"{shown or 'none'} s (limit {plan.live_limit_s:g} s).",
                     f"A line sent at once after the cut: {_s(at_once.first_s)} (no limit).",
                     f"Errors: {errors}.")  # fmt: skip

    async def two(self) -> None:
        """One long job always running, and live lines at random moments, as the app does it (B4-fix1, live turn
        first): a live line cuts the job, and the job starts again after it."""
        plan, prefix = self.plan, self.prompt(fresh=False)
        await self.ask(self._live(0, prefix), 5)
        deep: list[Shot] = []
        gate = LocalGate()
        stop = asyncio.Event()

        async def jobs() -> None:
            while not stop.is_set():
                ask = f"[{uuid.uuid4().hex[:6]}] {DEEP_ASK}"
                job = functools.partial(self.ask, [Message.user(ask)], plan.deep_tokens)
                shot = await gate.run(job, cuttable=True, rank=Rank.WORK)
                deep.append(shot)
                self.row("two", f"long job {len(deep)}", shot)
                if shot.error:
                    await asyncio.sleep(0.5)

        firsts: list[float] = []
        errors = 0
        used: list[float] = []
        running = asyncio.create_task(jobs())
        try:
            for i in range(1, plan.live_lines + 1):
                await asyncio.sleep(self.random.uniform(*plan.live_gap_s))
                line = functools.partial(self.ask, self._live(i, prefix), plan.live_tokens)
                shot = await gate.run(line, cuttable=True, rank=Rank.LIVE)
                now = await self.gpu_now()
                used += [now] if now is not None else []
                self.row("two", f"live line {i}", shot, gpu=now)
                errors += bool(shot.error)
                if shot.first_s is not None:
                    firsts.append(shot.first_s)
        finally:
            stop.set()
            running.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await running
        whole = sum(not s.error for s in deep)
        errors += sum(bool(s.error) for s in deep)
        late = nine_in_ten(firsts) if firsts else None
        gpu = max(used) if used else None
        good = late is not None and late <= plan.beside_limit_s and not errors
        good = good and (gpu is None or gpu <= plan.gpu_limit_gb)
        self.verdict(
            "two", good,
            f"Live first word beside a long job: middle {_s(_median(firsts))}, 9 in 10 within {_s(late)} "
            f"(limit {plan.beside_limit_s:g} s).",
            f"The long job was cut {gate.cuts} times and started again; {whole} finished.",
            f"GPU memory at most {'not measured' if gpu is None else f'{gpu:.1f} GB'} (limit {plan.gpu_limit_gb} GB). "
            f"Errors: {errors}. Use 1 slot.",
        )  # fmt: skip

    async def soak(self) -> None:
        """A meeting's load for 30 minutes: live lines, a long job now and then; one row a minute."""
        plan, prefix = self.plan, self.prompt(fresh=False)
        whole = max(1, round(plan.soak_minutes))
        minutes: list[dict[str, Any]] = []
        shots: list[Shot] = []
        errors = slow_in_a_row = reloads = 0
        start = time.perf_counter()

        async def long_jobs() -> None:
            nonlocal errors
            while True:
                await asyncio.sleep(plan.deep_every_s)
                shot = await self.ask([Message.user(f"[{uuid.uuid4().hex[:6]}] {DEEP_ASK}")], plan.deep_tokens)
                self.row("soak", "long job", shot)
                errors += bool(shot.error)

        background = asyncio.create_task(long_jobs())
        try:
            for minute in range(1, whole + 1):
                shots, minute_errors = [], errors
                while time.perf_counter() - start < minute * plan.minute_s:
                    shot = await self.ask(self._live(self.random.randrange(100), prefix), plan.live_tokens)
                    self.row("soak", "live line", shot)
                    shots.append(shot)
                    errors += bool(shot.error)
                    slow = shot.first_s is None or shot.first_s > plan.slow_turn_s
                    slow_in_a_row = slow_in_a_row + 1 if slow else 0
                    reloads += slow_in_a_row == 2  # what the app's badge calls slow
                    await asyncio.sleep(self.random.uniform(*plan.soak_gap_s))
                gpu = await self.gpu_now()
                first = _median([s.first_s for s in shots if s.first_s is not None])
                rate = _median([s.per_s for s in shots if s.per_s is not None])
                minutes.append({"first": first, "rate": rate, "gpu": gpu})
                note = f"lines {len(shots)}, errors {errors - minute_errors}, first word {_s(first)}, " \
                       f"{'no' if rate is None else f'{rate:.0f}'} tokens/s"  # fmt: skip
                self.row("soak", f"minute {minute}", gpu=gpu, note=note)
                self.say(f"  minute {minute} of {whole}: {note}, GPU {'?' if gpu is None else f'{gpu:.1f}'} GB")
        finally:
            background.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await background
        window = max(1, min(5, whole // 2))
        head, tail = minutes[:window], minutes[-window:]

        def middle(rows: list[dict[str, Any]], key: str) -> float | None:
            return _median([m[key] for m in rows if m[key] is not None])

        rate_a, rate_b = middle(head, "rate"), middle(tail, "rate")
        first_a, first_b = middle(head, "first"), middle(tail, "first")
        steady = (
            rate_a is not None and rate_b is not None and rate_b >= (1 - plan.drift) * rate_a
            and first_a is not None and first_b is not None
            and first_b <= max((1 + plan.drift) * first_a, first_a + 0.05)  # 50 ms is not a slowdown
        )  # fmt: skip
        used = [m["gpu"] for m in minutes if m["gpu"] is not None]
        spread = max(used) - min(used) if used else None
        flat = spread is None or spread <= plan.gpu_flat_gb
        fits = not used or max(used) <= plan.gpu_limit_gb

        def rate_text(value: float | None) -> str:
            return "none" if value is None else f"{value:.0f}"

        self.verdict(
            "soak", steady and flat and fits and not errors and not reloads,
            f"{whole} minutes. Writing speed {rate_text(rate_a)} -> {rate_text(rate_b)} tokens a second, first word "
            f"{_s(first_a)} -> {_s(first_b)} (first {window} minutes -> last {window}; limit 20%).",
            "GPU memory not measured." if spread is None else
            f"GPU memory {min(used):.1f} to {max(used):.1f} GB (limits: {plan.gpu_flat_gb} GB apart, "
            f"{plan.gpu_limit_gb} GB).",
            f"Errors: {errors}. Slow twice in a row: {reloads}.",
        )  # fmt: skip

    async def speech(self, cycle: Cycle, minutes: int) -> None:
        """B4-fix3 F29 (`--soak`): speech and chat round after round; FounderOS's graphics memory must stay flat."""
        if self.provider.model not in await self.provider.models():
            raise LLMError(f"Strata does not list {self.provider.model}.")
        prefix, result = self.prompt(fresh=False), SoakResult()

        async def chat(turn: int) -> float | None:
            shot = await self.ask(self._live(turn, prefix), self.plan.live_tokens)
            self.row("speech", "chat line", shot)
            return None if shot.error else shot.first_s

        try:
            await voice_soak(
                cycle, chat, minutes, say=self.say, minute_s=self.plan.minute_s, gap_s=self.plan.soak_gap_s[0],
                result=result,
            )  # fmt: skip
        finally:  # Ctrl+C: what was measured still counts
            for m in result.minutes:
                self.row("speech", f"minute {m.number}", gpu=m.process_gb or m.used_gb, note=m.line())
            self.verdict("speech", result.passed, *result.summary())

    # ----------------------------------------------------------------------------------------------- all of it
    async def run(self, tests: tuple[str, ...] = TESTS) -> None:
        """The chosen tests, in order. Raises LLMError when the server or the model is not there."""
        have = await self.provider.models()
        if self.provider.model not in have:
            raise LLMError(f"Strata does not list {self.provider.model}. It lists: {', '.join(have) or 'nothing yet'}.")
        steps: dict[str, Callable[[], Awaitable[None]]] = {
            "calibration": self.calibration, "features": self.features, "speed": self.speed,
            "cancel": self.cancel, "two": self.two, "soak": self.soak,
        }  # fmt: skip
        for name in tests:
            self.say(f"{name} ...")
            await steps[name]()

    def report(self, about: dict[str, str]) -> str:
        """The short report to paste. `about`: what was measured (model, address, GPU, Strata's version, slots)."""
        lines = ["# Strata measurements", ""]
        lines += [f"- {k}: {v}" for k, v in about.items() if v]
        lines += ["", "| Test | Result | Details |", "|---|---|---|"]
        for v in self.verdicts:
            word = {True: "PASS", False: "**FAIL**", None: "-"}[v.passed]
            lines.append(f"| {v.test} | {word} | {' '.join(v.lines).replace('|', '/')} |")
        if self.stopped:
            lines += ["", "Stopped before the end: the last test is not in the table."]
        lines += ["", f"- Thinking that leaked: {self.thinking} characters"]
        if self.gpu_seen:
            lines.append(f"- GPU memory seen: {min(self.gpu_seen):.1f} to {max(self.gpu_seen):.1f} GB")
        if self.settings:
            lines += ["", "What these results say `.env` should hold (nothing was changed):", "", "```"]
            lines += [f"{k}={v}" for k, v in self.settings.items()]
            lines.append("```")
        text = "\n".join(lines) + "\n"
        (self.out / "report.md").write_text(text, encoding="utf-8")
        return text


def _called_paris(shot: Shot) -> bool:
    name = "".join(str(c.get("name") or "") for c in shot.calls)
    with contextlib.suppress(ValueError, AttributeError):
        arguments = json.loads("".join(str(c.get("arguments") or "") for c in shot.calls))
        return name == WEATHER.name and "paris" in str(arguments.get("city", "")).lower()
    return False


def _is_choice(text: str) -> bool:
    with contextlib.suppress(ValueError, AttributeError):
        return json.loads(text).get("choice") in CHOICES
    return False
