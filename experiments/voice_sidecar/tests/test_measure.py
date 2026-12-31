"""The measurements themselves, with a fake clock, a fake detector and fake engines."""

import json

import numpy as np
import pytest
from clips import TAIL_S, Clip, casting, mix, with_tail
from lines import DOMAIN, PAUSED, PROMPTED, VOICES, all_lines, bakeoff_phrases
from measure import (
    FIXED_400,
    FIXED_1200,
    SMART_200,
    SMART_400,
    RealTime,
    end_of_turn,
    first_audio,
    summarise_eot,
    summarise_stt,
    transcribe,
)

from app.voice.audio import FRAME, IN_RATE, write_wav


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds

    def live(self):
        return RealTime(self, self.sleep)


class LevelVad:
    name = "level"

    def probability(self, frame):
        return 1.0 if np.abs(frame).max() > 0.1 else 0.0

    def reset(self):
        pass


def make_clip(tmp_path, spans, total, **kw):
    """`spans`: (first, last) frames that carry sound."""
    audio = np.zeros(total * FRAME, dtype=np.float32)
    for a, b in spans:
        audio[a * FRAME : (b + 1) * FRAME] = 0.5
    path = tmp_path / "clip.wav"
    write_wav(path, audio, IN_RATE)
    fields = {"group": "phrase", "text": "What is our runway?", **kw}
    return Clip("clip", "synthetic", path=str(path), first=spans[0][0], last=spans[-1][1], pause_ms=0, **fields)


def test_frames_arrive_in_real_time_and_a_slow_consumer_falls_behind():
    clock = Clock()
    live = clock.live()
    seen = []
    for i, _ in live.play([np.zeros(FRAME)] * 4):
        seen.append(round(live.now_ms()))
        if i == 1:
            clock.sleep(0.05)
    assert seen == [32, 64, 114, 128]


def test_waits_and_cut_offs_of_every_policy(tmp_path):
    clip = make_clip(tmp_path, [(10, 30), (50, 70)], 130, group="paused")  # 19 quiet frames, 608 ms, in the middle
    clock = Clock()

    def finished(turn):
        clock.sleep(0.010)  # the model takes 10 ms
        return 0.9 if turn.size > 45 * FRAME else 0.1  # finished only once the second part has been said

    turn = end_of_turn(clip, LevelVad(), finished, clock.live())
    p = turn["policies"]
    assert p[FIXED_1200] == {"cut_offs": 0, "wait_ms": pytest.approx(1216, abs=40)}
    assert p[FIXED_400]["cut_offs"] == 1
    assert p[SMART_200] == {"cut_offs": 0, "wait_ms": pytest.approx(192 + 10, abs=1)}
    assert p[SMART_400]["cut_offs"] == 0
    rows = {r["policy"]: r for r in summarise_eot([turn])}
    assert (rows[FIXED_400]["cut_lines"], rows[FIXED_400]["cut_paused"], rows[FIXED_400]["paused_clips"]) == (1, 1, 1)
    assert (rows[SMART_200]["ends_right"], rows[SMART_200]["ends_asked"]) == (1, 1)
    assert (rows[SMART_200]["pauses_right"], rows[SMART_200]["pauses_asked"]) == (1, 1)


class FakeStt:
    name, where = "fake", "CPU"

    def __init__(self, clock, text, finish_s):
        self.clock, self.text, self.finish_s = clock, text, finish_s

    def start(self):
        self.frames = 0

    def feed(self, frame):
        self.frames += 1

    def finish(self):
        self.clock.sleep(self.finish_s)
        return self.text


def test_transcribing_starts_the_clock_when_the_turn_is_called_over(tmp_path):
    clip = make_clip(tmp_path, [(20, 60)], 130, text="Our burn is ten lakh")
    clock = Clock()
    stt = FakeStt(clock, "our burn is 10 lack", 0.25)
    turn = transcribe(clip, stt, clock.live())
    assert turn["final_ms"] == pytest.approx(250, abs=0.2)
    assert stt.frames == 41 + 6 + 6  # speech, 192 ms before it and 192 ms after it
    assert (turn["words"], turn["errors"], turn["domain_missed"]) == (5, 1, ["lakh"])
    row = summarise_stt([turn])[0]
    assert (row["wer"], row["right"], row["domain"], row["domain_missed"]) == (20.0, 0, 3, 1)


def test_first_audio_times_the_sentence_and_its_first_clause():
    said = []
    line = "At today's burn, the company has eleven months of runway left, which is enough for now."
    out = first_audio(lambda text: said.append(text) or np.zeros(1), [line], repeats=2)
    assert said[0] == line and len(said) == 4
    assert line.startswith(said[-1]) and len(said[-1]) < len(line)
    assert out["clause"]["texts"] == [said[-1]]


def test_the_lines_cover_what_the_brief_asks_for():
    assert len(bakeoff_phrases()) == 16
    assert len(PAUSED) >= 10 and all(0.5 <= s <= 1.0 for _, s, _ in PAUSED)
    assert len(PROMPTED) == 12 and 0 < sum(paused for _, paused in PROMPTED) < 12
    assert any("lakh" in t for t in DOMAIN) and any("crore" in t for t in DOMAIN)
    cast = casting(all_lines(), 2)
    assert {v for _, v in cast} == set(VOICES)
    assert len(set(cast)) == 2 * len(all_lines())  # never the same voice twice for a line


def test_a_pause_is_as_long_as_asked_and_a_short_recording_gets_a_tail():
    quiet, loud = np.zeros(IN_RATE // 2, np.float32), np.full(IN_RATE, 0.3, np.float32)
    part = np.concatenate([quiet, loud, quiet])
    out = mix([part, part], 0.7, np.random.default_rng(1))
    strong = np.flatnonzero(np.abs(out) > 0.2)
    assert np.diff(strong).max() / IN_RATE == pytest.approx(0.7, abs=0.03)
    short = np.concatenate([loud, quiet[:FRAME]])
    longer = with_tail(short, IN_RATE // FRAME)
    assert longer.size / IN_RATE >= 1 + TAIL_S and np.array_equal(longer[: short.size], short)


def test_recordings_are_found_with_and_without_a_transcript(tmp_path, monkeypatch):
    import clips

    for name in ("a", "b", "c"):
        write_wav(tmp_path / f"{name}.wav", np.zeros(FRAME, np.float32), IN_RATE)
    (tmp_path / "a.json").write_text(json.dumps({"text": "Hello", "paused": True}), encoding="utf-8")
    (tmp_path / "b.txt").write_text("₹5 lakh\n", encoding="utf-8")
    monkeypatch.setattr(clips, "RECORDINGS", tmp_path)
    assert [(p.name, t, g) for p, t, g in clips.recorded()] == [
        ("a.wav", "Hello", "paused"), ("b.wav", "₹5 lakh", "other"), ("c.wav", None, "other")]  # fmt: skip
