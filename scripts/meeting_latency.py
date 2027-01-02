"""For `measure_strata.py --meeting` (B4b hardening B3): a meeting of ten sentences on Strata, and its waits.

For every sentence, from its end: how long until the first sound (a holding line such as "One moment" counts), how long
until the first word of the reply to that very sentence (a late line that answers an earlier one never counts), and the
longest silence: no voice and no music. The quiet after a question to him is his own time to think and does not count.
No reply: the turn fails. Not run by itself.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from dataclasses import dataclass
from typing import Any

import httpx
from meeting_sim import Backend, local_env, wait_for_strata
from replay_meetings import CONCUR, HOST, OPENS, Player, Row, Step, holding

LIMIT_S = 3.0  # the founder's mark (1 Jan), for the first sound and for a silence
SETTLE_S = 4.0  # how long it listens after the last sound: longer than the mark, or a silence at the end is missed
TURNS = [
    Step("Should we hire a part-time CFO?", HOST),
    Step("Yes", HOST, until=OPENS),
    Step("That's fine", HOST, until=CONCUR, limit=420.0),
    Step("What are the options?", HOST),
    Step("George, can we afford it?", "financial_analyst"),
    Step("I want to talk to Priya"),
    Step("Do we have a recruitment manager?", "people_ops"),
    Step("I would like to hear more from the team", all_seats=True, limit=240.0),
    Step("Meera, what do you think?", HOST),
    Step("Close the meeting", HOST, until=r"(?i)memo|keep (?:it|this) open"),
]


@dataclass
class Sound:
    start: float
    end: float


def longest_silence(sent: float, until: float, sounds: list[Sound], his: list[float]) -> float:
    return silence(sent, until, sounds, his)[0]


def silence(sent: float, until: float, sounds: list[Sound], his: list[float]) -> tuple[float, float]:
    """The longest stretch between `sent` and `until` with no sound, and when it began. `his`: the moments a line that
    hands him the floor ended; the quiet that follows one is not counted."""
    longest, began, quiet_from, last_end = 0.0, sent, sent, None
    for sound in [*sorted(sounds, key=lambda s: s.start), Sound(until, until)]:
        his_own = last_end is not None and any(abs(at - last_end) < 0.05 for at in his)
        if not his_own and min(sound.start, until) - quiet_from > longest:
            longest, began = min(sound.start, until) - quiet_from, quiet_from
        if last_end is None or sound.end >= last_end:
            quiet_from = last_end = max(sound.end, sent)
    return longest, began


class Listener(Player):
    """The replay's player, which also keeps when there was a voice and when the piano played."""

    def __init__(self, base: str, settle: float) -> None:
        super().__init__(base, settle)
        self.sounds: list[Sound] = []
        self.piano: Sound | None = None
        self.words: list[tuple[int, str]] = []  # (the number of sounds before the line, its words)

    def take(self, raw: str | bytes) -> None:
        now = time.perf_counter()
        if isinstance(raw, bytes):
            start = max(self.last, now)
            super().take(raw)
            self.sounds.append(Sound(start, self.last))
            return
        super().take(raw)
        message = json.loads(raw)
        if message.get("type") == "say" and str(message.get("text") or "").strip():
            self.words.append((len(self.sounds), str(message["text"])))
        elif message.get("type") == "music":
            if message.get("on") and self.piano is None:
                self.piano = Sound(now, float("inf"))
                self.sounds.append(self.piano)
            elif not message.get("on") and self.piano is not None:
                self.piano.end, self.piano = now, None

    def waiting(self, since: int) -> str:
        """B4-fix7 D1: the waiting lines said from the line number `since` on, and how long each one was."""
        said = []
        for i, (first, text) in enumerate(self.words[since:], since):
            after = self.words[i + 1][0] if i + 1 < len(self.words) else len(self.sounds)
            voice = [s for s in self.sounds[first:after] if s.end != float("inf")]
            if holding(text) and voice:
                said.append(f'"{text}" {max(s.end for s in voice) - min(s.start for s in voice):.1f} s')
        return ", ".join(said) or "none"

    def his(self) -> list[float]:
        """When the lines that ask him something, or tell him to go ahead, had been said."""
        from app.conversation.floor_back import hands_over

        ends: list[float] = []
        for i, (first, text) in enumerate(self.words):
            after = self.words[i + 1][0] if i + 1 < len(self.words) else len(self.sounds)
            said = [s for s in self.sounds[first:after] if s.end != float("inf")]
            if said and hands_over(text):
                ends.append(max(s.end for s in said))
        return ends


async def play(base: str, measure: Any) -> list[tuple[Row, float]]:
    import websockets  # uvicorn[standard] installs it

    player, rows = Listener(base, SETTLE_S), list[tuple[Row, float]]()
    async with websockets.connect(f"ws{base[4:]}/ws/voice?mode=ptt", max_size=None) as ws:

        async def listen() -> None:
            async for raw in ws:
                player.take(raw)

        reader = asyncio.create_task(listen())
        await asyncio.sleep(0.5)
        for step in TURNS:
            if reader.done():
                raise RuntimeError("FounderOS closed the connection")
            sent, said = time.perf_counter(), len(player.words)
            row = await player.play(ws, "meeting", step, step.limit)
            quiet, began = silence(sent, time.perf_counter(), player.sounds, player.his())
            rows.append((row, quiet))
            measure.say(turn_line(len(rows), row, quiet))
            measure.say(
                f"     waiting line: {player.waiting(said)}; the longest silence began after {began - sent:.1f} s"
            )
        reader.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await reader
    return rows


def _seconds(ms: float | None) -> str:
    return "none" if ms is None else f"{ms / 1000:.1f} s"


def faults(row: Row, quiet: float) -> list[str]:
    found = []
    if row.answer_ms is None:
        found.append("no reply")
    if row.first_ms is not None and row.first_ms > LIMIT_S * 1000:
        found.append("slow first sound")
    if quiet > LIMIT_S:
        found.append("silence")
    return found


def turn_line(number: int, row: Row, quiet: float) -> str:
    result = ", ".join(faults(row, quiet)).upper() or "ok"
    return (
        f'  {number}. "{row.say}": {row.who}, first sound {_seconds(row.first_ms)}, '
        f"first word of the reply {_seconds(row.answer_ms)}, longest silence {quiet:.1f} s: {result}"
    )


def measure_meeting(measure: Any, url: str, model: str) -> None:
    from app.evals.strata_measure import Shot

    backend = Backend(measure.out / "data", measure.out / "backend.log", fake=False, approval="always",
                      local=local_env("strata", model=model, url=url))  # fmt: skip
    measure.say("meeting ... (a FounderOS of its own starts first)")
    try:
        backend.start()
        measure.say(f"  Strata: {wait_for_strata(backend.base)}")
        httpx.put(f"{backend.base}/api/profile", json={"first_name": "Sreedhar"}, timeout=10).raise_for_status()
        rows = asyncio.run(play(backend.base, measure))
    finally:
        backend.stop()
    for number, (row, quiet) in enumerate(rows, 1):
        first = None if row.answer_ms is None else row.answer_ms / 1000
        measure.row("meeting", f"turn {number}", Shot(first_s=first), note=turn_line(number, row, quiet).strip())
    slowest = max(rows, key=lambda r: float("inf") if r[0].first_ms is None else r[0].first_ms)
    longest = max(rows, key=lambda r: r[1])
    measure.verdict(
        "meeting",
        not any(faults(row, quiet) for row, quiet in rows),
        f'{len(rows)} turns. Slowest first sound: {_seconds(slowest[0].first_ms)} ("{slowest[0].say}").',
        f'Longest silence: {longest[1]:.1f} s ("{longest[0].say}"). The mark is {LIMIT_S:.0f} s for both.',
        "<br>" + "<br>".join(turn_line(i, row, quiet).strip() for i, (row, quiet) in enumerate(rows, 1)),
    )
