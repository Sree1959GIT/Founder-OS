"""B4-fix3 F29: does FounderOS keep its graphics memory over a long meeting?

`scripts/measure_strata.py --soak 20` runs this on the founder's PC with FounderOS and Strata open. One round is one
spoken line made and heard again by the models the running app uses (`POST /api/voice/cycle`: text to speech, then
speech to text) and one short chat answer from Strata. After each minute the app says what its own process holds on the
card. The first minute is the warm-up; from then on it may not grow by more than 200 MB. All lines are made up here.
"""

from __future__ import annotations

import asyncio
import statistics
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

GROW_LIMIT_MB = 200

# Of very different lengths on purpose, in several voices: a new length is what used to take new memory.
LINES = (
    ("advisor", "One moment."),
    ("financial_analyst", "Our cash lasts about fourteen months at the way we spend now, so there is time to decide."),
    ("people_ops", "Yes."),
    (
        "devils_advocate",
        "I would not sign this yet. Nobody has shown what the second month costs, the notice period is long, and if "
        "the first customer is late we pay for three people who wait. Ask for a trial, put an end date on it, and "
        "write down now what would make us stop, because later we will find a reason to go on.",
    ),
    ("market_scout", "Two of the four competitors raised their prices this spring, and one left the market."),
    ("regulatory_tax", "A part-time contract needs its own terms: hours, notice, and who owns the work."),
    (
        "librarian",
        "The board paper from March says the same: hire slowly, keep nine months of cash, and review every quarter.",
    ),
    ("advisor", "Shall we look at the options one by one, or do you already lean towards one of them?"),
)

Cycle = Callable[[str, str], Awaitable[dict[str, Any]]]  # (speaker, line) -> what the app answers
Chat = Callable[[int], Awaitable[float | None]]  # (round) -> seconds to the first word, None: no answer


@dataclass
class Minute:
    number: int
    rounds: int
    errors: int
    process_gb: float | None
    used_gb: float | None
    total_gb: float | None
    tts_ms: float | None
    stt_ms: float | None
    chat_s: float | None

    def line(self) -> str:
        def gb(value: float | None) -> str:
            return "?" if value is None else f"{value:.2f} GB"

        def ms(value: float | None) -> str:
            return "?" if value is None else f"{value:.0f} ms"

        chat = "?" if self.chat_s is None else f"{self.chat_s:.2f} s"
        return (
            f"FounderOS {gb(self.process_gb)}, card {gb(self.used_gb)} of {gb(self.total_gb)}; {self.rounds} rounds, "
            f"{self.errors} errors; speaking {ms(self.tts_ms)}, hearing {ms(self.stt_ms)}, chat first word {chat}"
        )


@dataclass
class SoakResult:
    minutes: list[Minute] = field(default_factory=list)
    devices: dict[str, str] = field(default_factory=dict)
    limit_mb: float = GROW_LIMIT_MB

    @property
    def whose(self) -> str:
        """Whose memory is judged: FounderOS's own, or the whole card's when this PC does not say it per program."""
        own = any(m.process_gb is not None for m in self.minutes)
        card = any(m.used_gb is not None for m in self.minutes)
        return "FounderOS" if own else "the whole card" if card else ""

    def readings(self) -> list[float]:
        own = self.whose == "FounderOS"
        values = [m.process_gb if own else m.used_gb for m in self.minutes]
        return [v for v in values if v is not None]

    @property
    def grew_mb(self) -> float | None:
        """The highest reading after the first minute, over the first minute's."""
        seen = self.readings()
        return None if len(seen) < 2 else round((max(seen[1:]) - seen[0]) * 1024, 1)

    @property
    def errors(self) -> int:
        return sum(m.errors for m in self.minutes)

    @property
    def passed(self) -> bool | None:
        if self.minutes and not sum(m.rounds for m in self.minutes):
            return False
        if self.grew_mb is None:
            return None  # nothing to judge: no NVIDIA card, or shorter than two minutes
        return self.grew_mb <= self.limit_mb and not self.errors

    def summary(self) -> list[str]:
        lines = [f"{len(self.minutes)} minutes, {sum(m.rounds for m in self.minutes)} rounds, {self.errors} errors."]
        if self.devices:
            lines.append(f"Hearing on {self.devices.get('stt', '?')}, speaking on {self.devices.get('tts', '?')}.")
        seen = self.readings()
        if self.grew_mb is None:
            lines.append("Graphics memory not measured.")
        else:
            lines.append(
                f"Graphics memory of {self.whose}: {seen[0]:.2f} GB after the first minute, at most "
                f"{max(seen[1:]):.2f} GB later, {self.grew_mb:+.0f} MB (limit +{self.limit_mb:g} MB)."
            )
        return lines


def _median(values: list[float]) -> float | None:
    return round(statistics.median(values), 3) if values else None


async def soak(
    cycle: Cycle,
    chat: Chat,
    minutes: int,
    *,
    say: Callable[[str], None] = print,
    minute_s: float = 60.0,
    gap_s: float = 0.5,
    result: SoakResult | None = None,
) -> SoakResult:
    """Rounds without a stop for `minutes` minutes. `result` fills as it goes: Ctrl+C keeps what there is."""
    out = result if result is not None else SoakResult()
    start, turn = time.perf_counter(), 0
    for number in range(1, minutes + 1):
        spoken: list[dict[str, Any]] = []
        chats: list[float] = []
        errors = 0
        while (not spoken and not errors) or time.perf_counter() - start < number * minute_s:
            speaker, line = LINES[turn % len(LINES)]
            try:
                spoken.append(await cycle(speaker, line))
            except httpx.HTTPError as exc:
                errors += 1
                say(f"  speech failed: {type(exc).__name__}")
                if errors >= 5 and not spoken:
                    break  # the app is gone: the minute says so
            first = await chat(turn)
            errors += first is None
            if first is not None:
                chats.append(first)
            turn += 1
            await asyncio.sleep(gap_s)
        last = spoken[-1] if spoken else {}
        out.devices = last.get("devices") or out.devices
        out.minutes.append(
            Minute(
                number, len(spoken), errors, last.get("process_gb"), last.get("used_gb"), last.get("total_gb"),
                _median([s["tts_ms"] for s in spoken]), _median([s["stt_ms"] for s in spoken]), _median(chats),
            )
        )  # fmt: skip
        say(f"  minute {number} of {minutes}: {out.minutes[-1].line()}")
    return out


def app_cycle(client: httpx.AsyncClient, app_url: str) -> Cycle:
    """A round of speech on the running FounderOS (its own loaded models)."""

    async def cycle(speaker: str, line: str) -> dict[str, Any]:
        answer = await client.post(f"{app_url.rstrip('/')}/api/voice/cycle", json={"speaker": speaker, "text": line})
        answer.raise_for_status()
        return dict(answer.json())

    return cycle
