"""Speech to text (PRD F5): faster-whisper on the GPU, with a CPU fallback, behind an interface with a fake.

Sizes for the founder's PC (RTX 4080 Laptop, 12 GB, shared with qwen3:8b in Docker Ollama): `small.en` with
`int8_float16` on CUDA (about 0.5 GB of VRAM measured, see HANDOVER), `base.en` int8 on CPU as the fallback.
A CUDA load that fails, or that loads but cannot run (missing cuBLAS / cuDNN DLLs on Windows), falls back to CPU at
start-up, never in the middle of a turn.
"""

from __future__ import annotations

import contextlib
import math
import os
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import numpy as np
from loguru import logger

from app.voice.audio import IN_RATE
from app.voice.gpu_memory import OneThread, cap_whisper_cache


@dataclass
class Transcript:
    text: str
    ms: float
    audio_ms: float
    confidence: float = 1.0  # 0 to 1: how sure the recogniser is of these words (1.0 when it does not say)


class STT(Protocol):
    name: str
    device: str
    model: str
    note: str

    def transcribe(self, samples: np.ndarray) -> Transcript:
        """16 kHz mono float32 in; the words out. Blocking: callers run it in a thread."""
        ...


@dataclass
class FakeSTT:
    """Scripted transcripts, in order (the last one repeats). Tests feed WAV fixtures and read these back."""

    script: list[str] = field(default_factory=lambda: ["What is our runway?"])
    delay_s: float = 0.0
    name: str = "fake"
    device: str = "cpu"
    model: str = "fake"
    note: str = ""
    heard: list[int] = field(default_factory=list)  # sample counts, so tests can check what reached the STT
    confidences: list[float] = field(default_factory=list)  # one per script line; missing means sure
    terms: list[str] = field(default_factory=list)  # §11.33: the meeting's key terms, as the real recogniser gets them

    def transcribe(self, samples: np.ndarray) -> Transcript:
        started = time.perf_counter()
        # The script line is taken when the audio arrives, not after the delay: two utterances being transcribed at
        # once must not swap their words.
        index = min(len(self.heard), len(self.script) - 1)
        self.heard.append(int(samples.size))
        text = self.script[index] if self.script else ""
        if self.delay_s:
            time.sleep(self.delay_s)
        confidence = self.confidences[index] if index < len(self.confidences) else 1.0
        return Transcript(text, (time.perf_counter() - started) * 1000, samples.size * 1000 / IN_RATE, confidence)


def add_cuda_dll_dirs() -> list[str]:
    """Windows: make the CUDA DLLs from the `nvidia-cublas-cu12` and `nvidia-cudnn-cu12` wheels findable.

    CTranslate2 loads cublas64_12.dll and cuDNN 9 at run time; without them a CUDA model loads and then fails
    ("Library cublas64_12.dll is not found"). The wheels put them in site-packages/nvidia/*/bin, which Windows
    does not search. Nothing happens on other systems or when the wheels are absent.
    """
    if os.name != "nt":
        return []
    try:
        import nvidia
    except ImportError:
        return []
    added = []
    for root in getattr(nvidia, "__path__", []):
        for folder in sorted(Path(root).glob("*/bin")):
            with contextlib.suppress(OSError):
                os.add_dll_directory(str(folder))
            if str(folder) not in os.environ.get("PATH", ""):
                os.environ["PATH"] = str(folder) + os.pathsep + os.environ.get("PATH", "")
            added.append(str(folder))
    return added


class FasterWhisperSTT:
    name = "faster_whisper"

    def __init__(
        self,
        model: str = "small.en",
        device: str = "auto",
        compute_type: str = "auto",
        cpu_model: str = "base.en",
        download_root: Path | None = None,
        cpu_threads: int = 8,
        prompt: str = "",
        hotwords: str = "",
        larger_model: str = "",
        free_gb: float | None = None,
        larger_min_free_gb: float = 2.5,
    ) -> None:
        cap_whisper_cache()  # B4-fix3 F29: before CTranslate2 is loaded
        self._on_thread = OneThread("whisper")  # and one thread for it, always the same

        self.note = ""
        # Founder re-test R6: the recogniser is told what it is likely to hear (agent and metric names, "Dubai",
        # "hires", "runway"). Empty strings turn that off. §11.33: the meeting's own key terms are added per turn.
        self.prompt, self.hotwords = prompt.strip(), hotwords.strip()
        self.terms: list[str] = []
        if device in ("auto", "cuda"):
            add_cuda_dll_dirs()
        attempts: list[tuple[str, str, str]] = []
        gpu_type = "int8_float16" if compute_type == "auto" else compute_type
        if device in ("auto", "cuda") and fits_larger(larger_model, model, free_gb, larger_min_free_gb):
            attempts.append((larger_model, "cuda", gpu_type))  # §11.33 (F108): the next larger model, when it fits
        if device in ("auto", "cuda"):
            attempts.append((model, "cuda", gpu_type))
        if device in ("auto", "cpu"):
            attempts.append((cpu_model if device == "auto" else model, "cpu", "int8"))
        self._on_thread(self._load, attempts, download_root, cpu_threads)

    def _load(self, attempts: list[tuple[str, str, str]], download_root: Path | None, cpu_threads: int) -> None:
        from faster_whisper import WhisperModel

        errors: list[str] = []
        for size, dev, ctype in attempts:
            try:
                started = time.perf_counter()
                engine = WhisperModel(
                    size,
                    device=dev,
                    compute_type=ctype,
                    download_root=str(download_root) if download_root else None,
                    cpu_threads=cpu_threads,
                )
                self._model, self.model, self.device, self.compute_type = engine, size, dev, ctype
                self.transcribe(np.zeros(IN_RATE // 2, dtype=np.float32))  # a CUDA DLL problem shows up here
                logger.info(
                    "STT {} on {} ({}) ready in {:.0f} ms", size, dev, ctype, (time.perf_counter() - started) * 1000
                )
                break
            except Exception as exc:
                errors.append(f"{size} on {dev}: {exc}")
                logger.warning("STT {} on {} unavailable: {}", size, dev, exc)
        else:
            raise RuntimeError("; ".join(errors) or "no device to try")
        if errors:
            self.note = f"fell back to {self.device}: {errors[0]}"

    def transcribe(self, samples: np.ndarray) -> Transcript:
        on_thread = getattr(self, "_on_thread", None)
        return self._transcribe(samples) if on_thread is None else on_thread(self._transcribe, samples)

    def _transcribe(self, samples: np.ndarray) -> Transcript:
        started = time.perf_counter()
        segments, _ = self._model.transcribe(
            np.asarray(samples, dtype=np.float32),
            language="en",
            beam_size=1,
            vad_filter=False,  # our own VAD already cut the utterance
            condition_on_previous_text=False,
            without_timestamps=True,
            initial_prompt=self.prompt or None,
            hotwords=with_terms(self.hotwords, getattr(self, "terms", [])) or None,
        )
        parts = _iter(segments)
        text = " ".join(s.text.strip() for s in parts).strip()
        return Transcript(
            text, (time.perf_counter() - started) * 1000, samples.size * 1000 / IN_RATE, confidence_of(parts)
        )


def fits_larger(larger: str, model: str, free_gb: float | None, min_free_gb: float) -> bool:
    """§11.33: try the larger Whisper model only on a GPU with room for it beside Ollama (unknown memory: no)."""
    return bool(larger) and larger != model and free_gb is not None and free_gb >= min_free_gb


def with_terms(hotwords: str, terms: list[str]) -> str:
    """The standing vocabulary plus the meeting's key terms (§11.33), each once, in that order."""
    words = [w.strip() for w in hotwords.split(",") if w.strip()]
    return ", ".join(dict.fromkeys([*words, *(t.strip() for t in terms if t.strip())]))


def confidence_of(segments: list[object]) -> float:
    """The recogniser's own confidence, 0 to 1: the mean token probability over the segments, weighted by length,
    and lowered when it thinks there was no speech at all. Segments without these fields count as sure."""
    total, weight, no_speech = 0.0, 0.0, 0.0
    for segment in segments:
        logprob = getattr(segment, "avg_logprob", None)
        if logprob is None:
            continue
        size = max(1, len(str(getattr(segment, "text", "")).split()))
        total += math.exp(min(0.0, float(logprob))) * size
        weight += size
        no_speech = max(no_speech, float(getattr(segment, "no_speech_prob", 0.0) or 0.0))
    if not weight:
        return 1.0
    return round((total / weight) * (1.0 - no_speech if no_speech > 0.6 else 1.0), 3)


def _iter(segments: Iterable[object]) -> list[object]:
    return list(segments)  # faster-whisper decodes lazily: the work happens here


# --- MEETING_SPEC §12.8: cloud transcription, offered when the local Whisper keeps mishearing -----------------------
# Hosts whose OpenAI-compatible API also transcribes audio, and the Whisper model to ask for there.
TRANSCRIBE_MODELS = {"api.groq.com": "whisper-large-v3", "api.openai.com": "whisper-1"}


def wav_bytes(samples: np.ndarray, rate: int = IN_RATE) -> bytes:
    """16-bit mono PCM WAV of float32 samples in [-1, 1]."""
    import io
    import wave

    pcm = (np.clip(np.asarray(samples, dtype=np.float32), -1.0, 1.0) * 32767).astype("<i2").tobytes()
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return out.getvalue()


class CloudWhisperSTT:
    """Whisper on the member's own cloud provider (OpenAI-compatible `audio/transcriptions`, e.g. Groq's
    whisper-large-v3). Only used after the owner says yes to the offer, and only when the privacy setting allows
    cloud. Blocking, like the local recogniser: callers run it in a thread."""

    device = "cloud"

    def __init__(self, base_url: str, api_key: str, model: str, *, provider: str = "cloud", prompt: str = "",
                 timeout_s: float = 20.0, transport: Any = None) -> None:  # fmt: skip
        self.name = f"{provider} {model}"
        self.provider = provider
        self.model = model
        self.note = ""
        self.prompt = prompt
        self.terms: list[str] = []
        self._url = base_url.rstrip("/") + "/audio/transcriptions"
        self._key = api_key
        self._timeout = timeout_s
        self._transport = transport

    def transcribe(self, samples: np.ndarray) -> Transcript:
        import httpx

        started = time.perf_counter()
        prompt = ", ".join([p for p in (self.prompt, ", ".join(self.terms)) if p])
        with httpx.Client(timeout=self._timeout, transport=self._transport) as client:
            response = client.post(
                self._url,
                headers={"Authorization": f"Bearer {self._key}"},
                files={"file": ("turn.wav", wav_bytes(samples), "audio/wav")},
                data={
                    "model": self.model,
                    "language": "en",
                    "response_format": "json",
                    **({"prompt": prompt} if prompt else {}),
                },
            )
            response.raise_for_status()
            text = str(response.json().get("text", "")).strip()
        return Transcript(text, (time.perf_counter() - started) * 1000, samples.size * 1000 / IN_RATE)


def cloud_stt_from(provider: Any, prompt: str = "") -> CloudWhisperSTT | None:
    """The member's cloud provider, when it can transcribe (Groq, OpenAI): else None, and nothing is offered."""
    from urllib.parse import urlparse

    from app.llm.cloud import OpenAICompatibleProvider

    if not isinstance(provider, OpenAICompatibleProvider):
        return None
    base = str(getattr(provider, "_base_url", ""))
    model = TRANSCRIBE_MODELS.get(urlparse(base).hostname or "")
    if model is None:
        return None
    label = "Groq" if "groq" in base else "OpenAI"
    return CloudWhisperSTT(base, str(provider._key), model, provider=label, prompt=prompt)
