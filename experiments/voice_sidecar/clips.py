"""The test audio: Kokoro lines with room noise, plus whatever is in recordings/. Made once, then reused."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
from common import AUDIO, MODELS, RECORDINGS
from lines import Line, all_lines, casting
from logic import longest_pause_ms, speech_bounds

from app.voice.audio import FRAME, IN_RATE, OUT_RATE, read_wav, resample, rms, write_wav

LEAD_S = 0.5
TAIL_S = 1.7  # longer than the 1200 ms ceiling, so that every policy gets to its end
NOISE_RMS = 0.01  # as in scripts/stt_bakeoff.py (the app levels speech to about 0.08)


@dataclass
class Clip:
    id: str
    source: str  # "synthetic" or "founder"
    group: str  # phrase, paused, domain, other
    text: str | None  # None: no transcript known, so only the end-of-turn test uses it
    path: str
    first: int  # first and last speech frame, by Silero over the whole clip
    last: int
    pause_ms: float  # longest quiet inside the speech

    def samples(self) -> np.ndarray:
        return load(Path(self.path))


def load(path: Path) -> np.ndarray:
    audio, rate = read_wav(path)
    audio = resample(audio, rate, IN_RATE)
    return np.pad(audio, (0, -audio.size % FRAME)).astype(np.float32)


def frames(audio: np.ndarray) -> list[np.ndarray]:
    return [audio[i : i + FRAME] for i in range(0, audio.size - FRAME + 1, FRAME)]


def trimmed(part: np.ndarray, start: bool, end: bool) -> np.ndarray:
    """Without the quiet edge Kokoro leaves on a part, so that the pause at a join is the length asked for. Quiet here
    is anything the room noise would cover."""
    step = IN_RATE // 100
    loud = [i for i in range(0, part.size, step) if rms(part[i : i + step]) > NOISE_RMS]
    if not loud:
        return part
    return part[loud[0] if start else 0 : loud[-1] + step if end else part.size]


def mix(parts: list[np.ndarray], pause_s: float, rng: np.random.Generator) -> np.ndarray:
    """Speech parts (16 kHz) with the pause between them, over one unbroken layer of room noise."""
    gap = np.zeros(round(pause_s * IN_RATE), dtype=np.float32)
    parts = [trimmed(p, start=i > 0, end=i < len(parts) - 1) for i, p in enumerate(parts)]
    speech = parts[0]
    for part in parts[1:]:
        speech = np.concatenate([speech, gap, part])
    out = rng.normal(0, NOISE_RMS, speech.size + round((LEAD_S + TAIL_S) * IN_RATE)).astype(np.float32)
    start = round(LEAD_S * IN_RATE)
    out[start : start + speech.size] += speech
    return out


def with_tail(audio: np.ndarray, last_frame: int) -> np.ndarray:
    """A recording that stops soon after the last word gets more of its own room tone, so every policy can finish."""
    after = audio.size - (last_frame + 1) * FRAME
    lacking = round(TAIL_S * IN_RATE) - after
    if lacking <= 0:
        return audio
    tone = audio[-min(max(after, FRAME), IN_RATE // 4) :]
    extra = np.tile(tone, lacking // tone.size + 1)[: lacking + (-lacking % FRAME)]
    return np.concatenate([audio, extra]).astype(np.float32)


def synthesize(voices_per_line: int, say: Callable[[str, str], np.ndarray] | None = None) -> list[tuple[Line, Path]]:
    AUDIO.mkdir(parents=True, exist_ok=True)
    out = []
    for n, (line, voice) in enumerate(casting(all_lines(), voices_per_line)):
        key = json.dumps([2, line.parts, line.pause_s, voice, NOISE_RMS, LEAD_S, TAIL_S])
        path = AUDIO / f"{line.id}_{voice}.wav"
        note = path.with_suffix(".json")
        if not (path.is_file() and note.is_file() and note.read_text(encoding="utf-8") == key):
            if say is None:
                from app.voice.tts import KokoroTTS

                folder = MODELS / "kokoro"
                tts = KokoroTTS(folder / "kokoro-v1.0.onnx", folder / "voices-v1.0.bin")
                say = tts.synthesize
            parts = [resample(say(part, voice), OUT_RATE, IN_RATE) for part in line.parts]
            write_wav(path, mix(parts, line.pause_s, np.random.default_rng(1000 + n)), IN_RATE)
            note.write_text(key, encoding="utf-8")
        out.append((line, path))
    return out


def recorded() -> list[tuple[Path, str | None, str]]:
    """(file, what was said or None, group). record.py writes a .json beside each take; a .txt beside a WAV of your
    own also works."""
    out = []
    for path in sorted(RECORDINGS.glob("*.wav")) if RECORDINGS.is_dir() else []:
        note, plain = path.with_suffix(".json"), path.with_suffix(".txt")
        if note.is_file():
            said = json.loads(note.read_text(encoding="utf-8"))
            out.append((path, said["text"], "paused" if said["paused"] else "phrase"))
        else:
            out.append((path, plain.read_text(encoding="utf-8").strip() if plain.is_file() else None, "other"))
    return out


def build(voices_per_line: int = 2) -> tuple[list[Clip], list[str]]:
    """Every clip with its speech marked, and the files that had to be left out."""
    from app.voice.vad import SileroVAD

    vad = SileroVAD()

    def mark(audio: np.ndarray) -> tuple[list[float], tuple[int, int] | None]:
        vad.reset()
        probabilities = [vad.probability(f) for f in frames(audio)]
        return probabilities, speech_bounds(probabilities)

    clips, left_out = [], []
    todo = [(p, line.text, line.group, "synthetic") for line, p in synthesize(voices_per_line)]
    todo += [(p, text, group, "founder") for p, text, group in recorded()]
    for path, text, group, source in todo:
        try:
            audio = load(path)
        except Exception as exc:
            left_out.append(f"{path.name}: cannot be read ({exc})")
            continue
        probabilities, bounds = mark(audio)
        if bounds is None:
            left_out.append(f"{path.name}: Silero hears no speech in it")
            continue
        if source == "founder":
            longer = with_tail(audio, bounds[1])
            if longer.size != audio.size:
                AUDIO.mkdir(parents=True, exist_ok=True)
                path = AUDIO / f"padded_{path.name}"
                write_wav(path, longer, IN_RATE)
        pause = round(longest_pause_ms(probabilities, bounds))
        clips.append(Clip(path.stem, source, group, text, str(path), *bounds, pause))
    return clips, left_out


def to_json(clips: list[Clip]) -> list[dict]:
    return [asdict(c) for c in clips]
