"""Makes the quiet piano loop the app plays while the team works (B4-fix1 F16).

    python scripts/make_piano_loop.py            # writes frontend/public/audio/piano-loop.wav

Every sound is computed here: a few slow chords, each note a handful of decaying sine partials (a soft "felt" piano).
No recording, sample, melody or model of anyone else's is used. The tail of the last notes is folded into the start,
so the loop has no seam. It is kept soft and low (no energy where speech has its consonants), so that it does not
sound like someone speaking to the voice detector.
"""

from __future__ import annotations

import argparse
import wave
from pathlib import Path

import numpy as np

RATE = 16000
BEAT_S = 1.0
OUT = Path(__file__).resolve().parents[1] / "frontend" / "public" / "audio" / "piano-loop.wav"
PEAK = 0.5
# (beat, MIDI note, strength): four slow bars of six beats: C, A minor, F, G, each broken upwards
NOTES: tuple[tuple[float, int, float], ...] = (
    *((0, 48, 0.9), (0, 55, 0.5), (1, 64, 0.5), (2, 67, 0.45), (3, 72, 0.4), (4.5, 67, 0.3)),
    *((6, 45, 0.9), (6, 52, 0.5), (7, 60, 0.5), (8, 64, 0.45), (9, 69, 0.4), (10.5, 64, 0.3)),
    *((12, 41, 0.9), (12, 48, 0.5), (13, 57, 0.5), (14, 60, 0.45), (15, 65, 0.4), (16.5, 60, 0.3)),
    *((18, 43, 0.9), (18, 50, 0.5), (19, 59, 0.5), (20, 62, 0.45), (21, 67, 0.4), (22.5, 62, 0.3)),
)
BEATS = 24


def note(midi: int, strength: float) -> np.ndarray:
    """One struck string: partials that fade the faster the higher they are, with a soft start."""
    base = 440.0 * 2 ** ((midi - 69) / 12)
    seconds = 7.0
    t = np.arange(int(seconds * RATE)) / RATE
    out = np.zeros_like(t)
    for k, level in enumerate((1.0, 0.32, 0.12, 0.05, 0.02), start=1):
        pitch = base * k * np.sqrt(1 + 0.0004 * k * k)  # strings are a little sharp in their upper partials
        if pitch < 2500:
            out += level * np.exp(-t * (0.55 + 0.45 * k)) * np.sin(2 * np.pi * pitch * t)
    out *= np.minimum(1.0, t / 0.02)  # a soft hammer: no click
    out *= np.minimum(1.0, (seconds - t) / 0.5)
    return strength * out


def loop() -> np.ndarray:
    """The whole loop as float samples; what rings past the end is added to the start."""
    total = int(BEATS * BEAT_S * RATE)
    out = np.zeros(total)
    for beat, midi, strength in NOTES:
        sound = note(midi, strength)
        at = (int(beat * BEAT_S * RATE) + np.arange(sound.size)) % total
        np.add.at(out, at, sound)
    # even out the loudness slowly (over about a second, round the seam too), so no struck note stands out
    width = int(1.2 * RATE)
    window = np.hanning(width) / np.hanning(width).sum()
    around = np.concatenate([out[-width:], out, out[:width]]) ** 2
    level = np.sqrt(np.convolve(around, window, mode="same")[width : width + total])
    out *= (level.mean() / level) ** 0.7
    return out * (PEAK / np.max(np.abs(out)))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=OUT)
    out = parser.parse_args().out
    out.parent.mkdir(parents=True, exist_ok=True)
    pcm = np.round(loop() * 32767).astype("<i2")
    with wave.open(str(out), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(RATE)
        f.writeframes(pcm.tobytes())
    print(f"{out}: {pcm.size / RATE:.0f} s, {out.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
