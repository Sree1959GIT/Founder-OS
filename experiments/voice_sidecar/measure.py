"""The three measurements. Audio is played to them in real time, one 32 ms frame at a time."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Iterator
from typing import Any

import numpy as np
from clips import Clip, frames
from engines import SpeechToText
from logic import (
    SemanticEndpointer,
    TurnEnd,
    domain_items,
    judge_turn,
    missed_items,
    percentile,
    word_errors,
    words,
)

from app.voice.audio import FRAME, FRAME_MS, IN_RATE
from app.voice.domain import HOTWORDS, corrected
from app.voice.vad import VAD, Endpointer

PRE_SPEECH = round(500 / FRAME_MS)  # frames before the first speech frame that Smart Turn hears (pipecat: 500 ms)
PREROLL = round(200 / FRAME_MS)  # frames before the first speech frame that the recogniser hears (the app: 200 ms)
SIGNAL = round(200 / FRAME_MS)  # the turn is called over this many frames after the last word (6 = 192 ms)

FIXED_1200, FIXED_400 = "Fixed 1200 ms (the app today)", "Fixed 400 ms"
SMART_200, SMART_400 = "Smart Turn asked at 200 ms, ceiling 1200 ms", "Smart Turn asked at 400 ms, ceiling 1200 ms"


class RealTime:
    """Hands out each frame at the moment a microphone would. `now_ms` is the time since the clip began."""

    def __init__(self, clock: Callable[[], float] = time.perf_counter, sleep: Callable[[float], None] = time.sleep):
        self._clock, self._sleep = clock, sleep
        self._start = clock()

    def now_ms(self) -> float:
        return (self._clock() - self._start) * 1000

    def play(self, items: Iterable[np.ndarray]) -> Iterator[tuple[int, np.ndarray]]:
        self._start = self._clock()
        for i, frame in enumerate(items):
            wait = (i + 1) * FRAME_MS - self.now_ms()
            if wait > 0:
                self._sleep(wait / 1000)
            yield i, frame


# --- 1. End of turn ---------------------------------------------------------------------------------------------------
def end_of_turn(clip: Clip, vad: VAD, finished: Callable[[np.ndarray], float], live: RealTime) -> dict[str, Any]:
    """One clip through every policy at once (they share Silero). `finished` is Smart Turn's probability."""
    audio = clip.samples()
    asked: list[dict[str, Any]] = []
    now = 0  # the frame being handled
    policies: dict[str, Endpointer] = {}

    def ask(name: str) -> bool:
        started = time.perf_counter()
        first = max(0, policies[name].speech_started_index - PRE_SPEECH)
        p = finished(audio[first * FRAME : (now + 1) * FRAME])
        ms = (time.perf_counter() - started) * 1000
        asked.append({"policy": name, "at_end": now > clip.last, "p": round(p, 3), "ms": round(ms, 1)})
        return p > 0.5

    policies[FIXED_1200] = Endpointer(0.5, silence_ms=1200)
    policies[FIXED_400] = Endpointer(0.5, silence_ms=400)
    policies[SMART_200] = SemanticEndpointer(lambda: ask(SMART_200), 200, 1200)
    policies[SMART_400] = SemanticEndpointer(lambda: ask(SMART_400), 400, 1200)
    ends: dict[str, list[TurnEnd]] = {name: [] for name in policies}
    vad.reset()
    for i, frame in live.play(frames(audio)):
        now = i
        p = vad.probability(frame)
        for name, policy in policies.items():
            event = policy.push(p)
            if event is not None and event.kind == "end":
                ends[name].append(TurnEnd(i, live.now_ms()))
    return {
        "clip": clip.id, "source": clip.source, "group": clip.group, "text": clip.text, "pause_ms": clip.pause_ms,
        "policies": {name: judge_turn(e, clip.last) for name, e in ends.items()}, "asked": asked,
    }  # fmt: skip


def summarise_eot(turns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for source in dict.fromkeys(t["source"] for t in turns):
        mine = [t for t in turns if t["source"] == source]
        for name in mine[0]["policies"]:
            judged = [(t, t["policies"][name]) for t in mine]
            asked = [a for t in mine for a in t["asked"] if a["policy"] == name]
            whole = [j["wait_ms"] for t, j in judged if t["group"] != "paused"]
            rows.append({
                "source": source, "policy": name, "clips": len(mine),
                "paused_clips": sum(t["group"] == "paused" for t in mine),
                "wait_p50": percentile((j["wait_ms"] for _, j in judged), 50),
                "wait_p95": percentile((j["wait_ms"] for _, j in judged), 95),
                "whole_p50": percentile(whole, 50), "whole_p95": percentile(whole, 95),
                "cut_lines": sum(j["cut_offs"] > 0 for _, j in judged),
                "cut_paused": sum(j["cut_offs"] > 0 for t, j in judged if t["group"] == "paused"),
                "ends_right": sum(a["p"] > 0.5 for a in asked if a["at_end"]),
                "ends_asked": sum(a["at_end"] for a in asked),
                "pauses_right": sum(a["p"] <= 0.5 for a in asked if not a["at_end"]),
                "pauses_asked": sum(not a["at_end"] for a in asked),
                "model_p50": percentile((a["ms"] for a in asked), 50),
                "model_p95": percentile((a["ms"] for a in asked), 95),
            })  # fmt: skip
    return rows


# --- 2. Speech to text ------------------------------------------------------------------------------------------------
def transcribe(clip: Clip, engine: SpeechToText, live: RealTime) -> dict[str, Any]:
    """One turn, spoken in real time; the clock starts when the turn is called over (192 ms after the last word)."""
    heard = frames(clip.samples())[max(0, clip.first - PREROLL) : clip.last + 1 + SIGNAL]
    engine.start()
    for _, frame in live.play(heard):
        engine.feed(frame)
    raw = engine.finish()
    final_ms = live.now_ms() - len(heard) * FRAME_MS
    said, got = words(clip.text or ""), words(corrected(raw))
    items = domain_items(said, [*HOTWORDS.split(","), "lakh", "crore", *_first_names()])
    return {
        "clip": clip.id, "source": clip.source, "group": clip.group, "text": clip.text, "heard": raw,
        "final_ms": round(final_ms, 1), "audio_s": round(len(heard) * FRAME / IN_RATE, 2),
        "words": len(said), "errors": word_errors(said, got),
        "domain": len(items), "domain_missed": missed_items(items, got),
    }  # fmt: skip


def _first_names() -> list[str]:
    from app.voice.cast import first_names

    return list(first_names().values())


def summarise_stt(turns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for source in dict.fromkeys(t["source"] for t in turns):
        mine = [t for t in turns if t["source"] == source]
        said, domain = sum(t["words"] for t in mine), sum(t["domain"] for t in mine)
        rows.append({
            "source": source, "clips": len(mine),
            "final_p50": percentile((t["final_ms"] for t in mine), 50),
            "final_p95": percentile((t["final_ms"] for t in mine), 95),
            "wer": round(100 * sum(t["errors"] for t in mine) / said, 1) if said else None,
            "right": sum(t["errors"] == 0 for t in mine),
            "domain": domain, "domain_missed": sum(len(t["domain_missed"]) for t in mine),
        })  # fmt: skip
    return rows


# --- 3. Kokoro --------------------------------------------------------------------------------------------------------
def first_audio(say: Callable[[str], np.ndarray], lines: list[str], repeats: int = 3) -> dict[str, Any]:
    """Kokoro gives a piece of text back whole, so its first audio is ready when that piece is finished."""
    from app.voice.tts import speech_chunks

    out: dict[str, Any] = {}
    for kind, pieces in (("sentence", lines), ("clause", [speech_chunks(line)[0] for line in lines])):
        times = []
        for _ in range(repeats):
            for piece in pieces:
                started = time.perf_counter()
                say(piece)
                times.append((time.perf_counter() - started) * 1000)
        out[kind] = {"p50": percentile(times, 50), "p95": percentile(times, 95), "texts": pieces}
    return out
