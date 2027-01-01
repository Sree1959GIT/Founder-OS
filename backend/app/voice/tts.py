"""Text to speech (PRD F5): Kokoro-82M (ONNX) sentence by sentence, behind an interface with a fake.

Kokoro runs on the CPU by default: it is fast enough there for one sentence at a time, and it leaves the shared GPU
to qwen3:8b and Whisper. Short fixed lines (acknowledgements) are cached, so they cost nothing after the first time.
Licence note (PRD §12): the weights are Apache-2.0 and kokoro-onnx is MIT, but its phonemizer and espeak-ng are GPL-3.0.
"""

from __future__ import annotations

import re
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import numpy as np
from loguru import logger

from app.voice.audio import OUT_RATE, resample
from app.voice.gpu_memory import OneThread, Shrinking, arena_options, is_out_of_memory

CACHE_CHARS = 80  # lines up to this length are kept once synthesised
CACHE_SIZE = 64


class TTS(Protocol):
    name: str
    device: str
    model: str
    note: str

    def synthesize(self, text: str, voice: str | None = None) -> np.ndarray:
        """float32 samples at OUT_RATE. Blocking: callers run it in a thread. `voice`: a Kokoro voice id (M7g-1, one
        per agent); None is the engine's own voice (the Advisor's)."""
        ...


def warm(tts: Any, text: str) -> None:
    """Make a line ready without saying it (B2 part 0): an engine with its own `warm` (the fake, the cache) uses it,
    any other synthesises once. Warming is never speech: the fake records it apart from what reached the speaker."""
    own = getattr(tts, "warm", None)
    if callable(own):
        own(text)
    else:
        tts.synthesize(text)


@dataclass
class FakeTTS:
    """A quiet tone, 60 ms a word: tests hear audio frames without a model."""

    ms_per_word: float = 60.0
    delay_s: float = 0.0
    name: str = "fake"
    device: str = "cpu"
    model: str = "fake"
    note: str = ""
    spoken: list[str] = field(default_factory=list)
    voices: list[str | None] = field(default_factory=list)  # the voice of each line in `spoken`
    warmed: list[str] = field(default_factory=list)  # lines made ready at start, never said (B2 part 0)

    def warm(self, text: str) -> None:
        """Warm-up (the session's acknowledgements, in a background thread) is not speech: `spoken` holds only lines
        synthesised to be said, so a test that clears it after `start()` never races the warm-up."""
        if self.delay_s:
            time.sleep(self.delay_s)  # as slow as a real line: a slow runner's warm-up outlives a test's first steps
        self.warmed.append(text)

    def make(self, text: str, voice: str | None = None) -> np.ndarray:
        """The audio of a line made ready in advance: like `warm`, it is not speech."""
        self.warm(text)
        return self._tone(text)

    def synthesize(self, text: str, voice: str | None = None) -> np.ndarray:
        if self.delay_s:
            time.sleep(self.delay_s)
        self.spoken.append(text)
        self.voices.append(voice)
        return self._tone(text)

    def _tone(self, text: str) -> np.ndarray:
        words = max(1, len(text.split()))
        n = int(OUT_RATE * words * self.ms_per_word / 1000)
        t = np.arange(n, dtype=np.float32) / OUT_RATE
        return (0.05 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


# M6b, measured on the founder's PC (RTX 4080 Laptop): Kokoro fp32 on CUDA makes a line about 3.5x faster than 8 CPU
# threads (a 100-character clause 1.1 s against 4.2 s). The default "EXHAUSTIVE" cuDNN search re-tunes every new input
# length for seconds, so it is HEURISTIC. The int8 model is not for the GPU: most of its operators fall back to the CPU
# with copies (10 to 30 s a line), so it always runs on the CPU. The options are in voice/gpu_memory.py (B4-fix3 F29).
GPU_LIMIT_MB = 1536
CUDA_PROVIDER = ("CUDAExecutionProvider", arena_options(GPU_LIMIT_MB))
# B4-fix3 F29: the memory a line needs grows with its length, so a longer one is made in pieces of at most this
PIECE_CHARS = 240


def gpu_wanted(device: str, model_name: str, available: list[str]) -> bool:
    """Kokoro goes on the GPU only when asked for ("cuda") or allowed ("auto"), onnxruntime-gpu is installed, and the
    model is not the int8 one."""
    return device in ("auto", "cuda") and "CUDAExecutionProvider" in available and "int8" not in model_name


class KokoroTTS:
    name = "kokoro"

    def __init__(
        self,
        model_path: Path,
        voices_path: Path,
        voice: str = "af_heart",
        speed: float = 1.0,
        threads: int = 8,
        device: str = "cpu",
        gpu_limit_mb: int = GPU_LIMIT_MB,
    ) -> None:
        self._on_thread = OneThread("kokoro")  # B4-fix3 F29: loaded and called on one thread, always the same
        self._on_thread(self._load, model_path, voices_path, voice, speed, threads, device, gpu_limit_mb)

    def _load(
        self,
        model_path: Path,
        voices_path: Path,
        voice: str,
        speed: float,
        threads: int,
        device: str,
        gpu_limit_mb: int,
    ) -> None:
        from kokoro_onnx import Kokoro

        if not model_path.is_file() or not voices_path.is_file():
            raise FileNotFoundError(
                f"Kokoro files missing ({model_path.name}, {voices_path.name}): "
                "run python scripts/download_voice_models.py"
            )
        import onnxruntime as ort

        started = time.perf_counter()
        self.voice, self.speed = voice, speed
        self.model = model_path.name
        self.note = ""

        def session_on(providers: list[Any], on_gpu: bool = False) -> Any:
            options = ort.SessionOptions()
            if on_gpu:  # the weights stay outside the arena, so that all of the arena can be given back after a line
                options.add_session_config_entry("session.use_device_allocator_for_initializers", "1")
                options.enable_mem_pattern = False  # a plan per sentence length would keep memory for each length
            options.intra_op_num_threads = threads  # measured on an i9-13900HX: 8 threads 1.2 s, the default 1.8 s
            options.inter_op_num_threads = 1
            return ort.InferenceSession(str(model_path), sess_options=options, providers=providers)

        self.device = "cpu"
        if gpu_wanted(device, model_path.name, ort.get_available_providers()):
            from app.voice.stt import add_cuda_dll_dirs

            add_cuda_dll_dirs()  # cuBLAS, cuDNN, cuFFT, cuRAND and the CUDA runtime come from the nvidia-* wheels
            try:
                session = session_on(
                    [(CUDA_PROVIDER[0], arena_options(gpu_limit_mb)), "CPUExecutionProvider"], on_gpu=True
                )
                if session.get_providers()[0] != "CUDAExecutionProvider":
                    raise RuntimeError("the CUDA provider did not load")
                self._kokoro = Kokoro.from_session(Shrinking(session, ort.RunOptions), str(voices_path))
                self.device = "cuda"
                self.synthesize("Ready.")  # a test line: missing CUDA DLLs fail here, not on the founder's first turn
            except Exception as exc:  # any CUDA failure means the CPU, as before
                self.device = "cpu"
                self.note = f"Kokoro on the GPU failed, using the CPU: {exc}"
                logger.warning(self.note)
        elif device == "cuda":
            self.note = "VOICE_TTS_DEVICE=cuda, but onnxruntime-gpu is not installed (or the model is int8): CPU"
            logger.warning(self.note)
        if self.device == "cpu":
            self._kokoro = Kokoro.from_session(session_on(["CPUExecutionProvider"]), str(voices_path))
            self.synthesize("Ready.")
        logger.info(
            "TTS Kokoro {} on {} ready in {:.0f} ms", self.model, self.device, (time.perf_counter() - started) * 1000
        )

    def synthesize(self, text: str, voice: str | None = None) -> np.ndarray:
        return self._on_thread(self._synthesize, text, voice)

    def _synthesize(self, text: str, voice: str | None) -> np.ndarray:
        made = [self._piece(piece, voice) for piece in pieces(text)]
        return level(np.concatenate(made) if len(made) > 1 else made[0])

    def _piece(self, text: str, voice: str | None) -> np.ndarray:
        """One piece. With the card nearly full it is made in two halves, rather than not said at all."""
        try:
            return self._create(text, voice)
        except Exception as exc:
            halves = pieces(text, max(20, len(text) // 2 + 10))
            if not is_out_of_memory(exc) or len(halves) < 2:
                raise
            logger.warning("TTS: not enough graphics memory for {} characters, in {} parts", len(text), len(halves))
            return np.concatenate([self._create(half, voice) for half in halves])

    def _create(self, text: str, voice: str | None) -> np.ndarray:
        chosen = voice or self.voice
        # Kokoro's British voices start with "b": their words are phonemised as British English.
        lang = "en-gb" if chosen.startswith("b") else "en-us"
        samples, rate = self._kokoro.create(text, voice=chosen, speed=self.speed, lang=lang)
        return resample(np.asarray(samples, dtype=np.float32), int(rate), OUT_RATE)


def pieces(text: str, limit: int = PIECE_CHARS) -> list[str]:
    """B4-fix3 F29: a line in parts of at most `limit` characters, cut at a sentence, else at a comma, else at a
    space."""
    out: list[str] = []
    rest = text.strip()
    while len(rest) > limit:
        head = rest[:limit]
        cut = max(head.rfind(mark) + 1 for mark in (". ", "? ", "! "))
        if cut < limit // 3:
            cut = max(cut, max(head.rfind(mark) + 1 for mark in (", ", "; ", ": ")))
        if cut < limit // 3:
            cut = max(cut, head.rfind(" "))
        cut = cut if cut > 0 else limit
        out.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    return [*out, rest] if rest or not out else out


TARGET_RMS = 0.08  # §11.29 (F104): every voice at about the same loudness (Kokoro's voices differ by up to ~2x)
PEAK = 0.95


def level(audio: np.ndarray, target: float = TARGET_RMS) -> np.ndarray:
    """One line brought to the common loudness: scaled to `target` RMS over its voiced part, never clipping. Silence
    (or near-silence) is returned as it is."""
    if audio.size == 0:
        return audio
    voiced = audio[np.abs(audio) > 0.01]
    if voiced.size < 32:
        return audio
    rms = float(np.sqrt(np.mean(np.square(voiced, dtype=np.float64))))
    peak = float(np.max(np.abs(audio)))
    if rms <= 0 or peak <= 0:
        return audio
    gain = min(target / rms, PEAK / peak, 8.0)
    return (audio * gain).astype(np.float32)


class CachedTTS:
    """Short lines are synthesised once. Everything else passes straight through."""

    def __init__(self, inner: TTS) -> None:
        self.inner = inner
        self._cache: OrderedDict[tuple[str | None, str], np.ndarray] = OrderedDict()
        # B4-fix5 F45: the holding lines, made once at the start and never pushed out by other lines
        self._kept: dict[tuple[str | None, str], np.ndarray] = {}

    def keep(self, text: str, voice: str | None = None) -> None:
        """Make this line in this voice now and keep it for as long as the app runs."""
        key = (voice, text.strip())
        if key not in self._kept:
            make = getattr(self.inner, "make", None) or self.inner.synthesize
            self._kept[key] = make(key[1], voice) if voice else make(key[1])

    def ready(self, text: str, voice: str | None = None) -> np.ndarray | None:
        """The audio of a line kept ready, at once and without the engine (it may be busy). None: not kept."""
        return self._kept.get((voice, text.strip()))

    @property
    def name(self) -> str:
        return self.inner.name

    @property
    def device(self) -> str:
        return self.inner.device

    @property
    def model(self) -> str:
        return self.inner.model

    @property
    def note(self) -> str:
        return self.inner.note

    def warm(self, text: str) -> None:
        """Fill the cache for a short line without it counting as said (the inner engine's own `warm`, if any)."""
        line = text.strip()
        if (None, line) in self._cache or len(line) > CACHE_CHARS:
            return
        own = getattr(self.inner, "warm", None)
        if callable(own):
            own(line)  # a fake: nothing to cache, nothing said
            return
        self.synthesize(line)

    def synthesize(self, text: str, voice: str | None = None) -> np.ndarray:
        line = text.strip()
        key = (voice, line)
        if key in self._kept:
            return self._kept[key]
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        audio = self.inner.synthesize(line, voice) if voice else self.inner.synthesize(line)
        if len(line) <= CACHE_CHARS:
            self._cache[key] = audio
            while len(self._cache) > CACHE_SIZE:
                self._cache.popitem(last=False)
        return audio


_SPOKEN_FIXES = [
    (re.compile(r"\[[^\]]*\]"), ""),  # source paths in brackets are for the screen
    (re.compile(r"\*\*|__|`"), ""),
    (re.compile(r"\s*&\s*"), " and "),
    (re.compile(r"\s+%"), " percent"),
    (re.compile(r"%"), " percent"),
    (re.compile(r"\s{2,}"), " "),
]


_CLAUSE = re.compile(r"(?<=[,;:])\s+")
FIRST_CHUNK_CHARS = 60


def speech_chunks(text: str) -> list[str]:
    """A long sentence is synthesised clause by clause, so its first words play while the rest is being made."""
    if len(text) <= FIRST_CHUNK_CHARS:
        return [text]
    chunks: list[str] = []
    for clause in _CLAUSE.split(text):
        if chunks and len(chunks[-1]) < 25:
            chunks[-1] = f"{chunks[-1]} {clause}"  # a clause of two words alone sounds clipped
        else:
            chunks.append(clause)
    return [c for c in chunks if c.strip()]


def for_speech(text: str) -> str:
    """What the screen shows, made sayable: no source brackets or markdown; "%" said as "percent"."""
    out = text
    for pattern, repl in _SPOKEN_FIXES:
        out = pattern.sub(repl, out)
    return out.strip()
