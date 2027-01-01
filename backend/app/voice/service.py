"""Builds and holds the voice engines (VAD, STT, TTS) for the app, loads them off the event loop, and measures VRAM.

Real engines load once in a worker thread at start-up, so the first spoken turn does not wait for a model. Each one
falls back on its own: Whisper on CUDA to Whisper on CPU, Silero to the energy detector, Kokoro to nothing (the
answer is still shown; the reason is in `/api/voice/status`). VRAM is read through NVML before and after loading:
the GPU is shared with Docker Ollama, so the difference is what the voice models added.
"""

from __future__ import annotations

import asyncio
import importlib
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from loguru import logger

from app.config import Settings
from app.profile import ProfileStore
from app.voice.audio import IN_RATE, OUT_RATE, resample
from app.voice.domain import HOTWORDS, PROMPT
from app.voice.gpu_memory import Timed, process_gpu_gb
from app.voice.meeting import Meeting
from app.voice.metrics import VoiceMetrics
from app.voice.session import VoiceConfig
from app.voice.stt import STT, FakeSTT, FasterWhisperSTT
from app.voice.tts import TTS, CachedTTS, FakeTTS, KokoroTTS
from app.voice.vad import VAD, EnergyVAD, build_vad


def vram_used_gb() -> float | None:
    """Memory in use on GPU 0, every process included (Ollama's too), or None without NVML or a GPU."""
    try:
        nvml = importlib.import_module("pynvml")
        nvml.nvmlInit()
        try:
            info = nvml.nvmlDeviceGetMemoryInfo(nvml.nvmlDeviceGetHandleByIndex(0))
            return round(info.used / 2**30, 3)
        finally:
            nvml.nvmlShutdown()
    except Exception:
        return None


def free_vram_gb() -> float | None:
    """§11.33: video memory still free on GPU 0 (None without NVML or a GPU)."""
    used, total = vram_used_gb(), vram_total_gb()
    return None if used is None or total is None else round(total - used, 3)


def vram_total_gb() -> float | None:
    try:
        nvml = importlib.import_module("pynvml")
        nvml.nvmlInit()
        try:
            return round(nvml.nvmlDeviceGetMemoryInfo(nvml.nvmlDeviceGetHandleByIndex(0)).total / 2**30, 3)
        finally:
            nvml.nvmlShutdown()
    except Exception:
        return None


@dataclass
class VoiceEngines:
    vad: VAD
    stt: STT | None
    tts: TTS | None
    notes: list[str] = field(default_factory=list)


class VoiceService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.metrics = VoiceMetrics()
        # M7g-1: the member's name and the introductions heard, per workspace; the cast of voices.
        self.meeting = Meeting(ProfileStore(settings.workspace_data_dir()))
        self.engines: VoiceEngines | None = None
        self.loading = False
        self.load_ms: float | None = None
        self.vram_before_gb: float | None = None
        self.vram_after_gb: float | None = None
        self.stt_vram_gb: float | None = None  # measured around the Whisper load only (Kokoro and VAD use the CPU)
        self._lock = threading.Lock()
        self._ready = asyncio.Event()

    def config(self) -> VoiceConfig:
        s = self.settings
        return VoiceConfig(
            mode=s.voice_mode,
            vad_threshold=s.voice_vad_threshold,
            end_silence_ms=s.voice_end_silence_ms,
            barge_in_ms=s.voice_barge_in_ms,
            partial_interval_ms=s.voice_partial_interval_ms,
            echo_gate=s.voice_echo_gate_level,
            still_working_s=s.voice_still_working_s,
            confirm_below=s.voice_confirm_below,
            cloud_stt_below=s.voice_stt_cloud_below,
            intros=s.voice_intros,
            meeting=s.voice_meeting,
            read_back=s.voice_read_back,
            spec11=s.voice_spec11,
            silence_ask_s=s.voice_silence_ask_s,
            floor_back_s=s.voice_floor_back_s,
            one_to_one_s=s.voice_one_to_one_s,
            time_box_s=s.voice_time_box_s,
        )

    def settled(self) -> bool:
        """Its models have taken their GPU memory (or never will: voice is off, or they failed)."""
        return self.engines is not None or not self.settings.voice_enabled

    def uses_gpu(self) -> bool:
        """B4-fix1 F3: is speech meant to run on the GPU? (With a full GPU it can be on the CPU: just as slow.)"""
        return self.settings.voice_enabled and self.settings.voice_stt_device != "cpu"

    # ---------------------------------------------------------------------------------------------------- loading
    async def ensure_loaded(self) -> VoiceEngines:
        if self.engines is not None:
            return self.engines
        await asyncio.to_thread(self.load)
        assert self.engines is not None
        return self.engines

    def load(self) -> VoiceEngines:
        with self._lock:
            if self.engines is not None:
                return self.engines
            self.loading = True
            started = time.perf_counter()
            self.vram_before_gb = vram_used_gb()
            s = self.settings
            notes: list[str] = []
            vad, note = build_vad(s.voice_vad) if s.voice_vad != "energy" else (EnergyVAD(), "")
            if note:
                notes.append(note)
            stt: STT | None
            if s.voice_stt == "fake":
                stt = FakeSTT()
            else:
                try:
                    stt_before = vram_used_gb()
                    stt = FasterWhisperSTT(
                        s.voice_stt_model,
                        s.voice_stt_device,
                        s.voice_stt_compute_type,
                        cpu_model=s.voice_stt_cpu_model,
                        download_root=s.voice_models_path() / "whisper",
                        prompt=PROMPT if s.voice_stt_vocabulary else "",
                        hotwords=HOTWORDS if s.voice_stt_vocabulary else "",
                        larger_model=s.voice_stt_larger_model,
                        free_gb=free_vram_gb(),
                        larger_min_free_gb=s.voice_stt_larger_min_free_gb,
                    )
                    stt_after = vram_used_gb()
                    if stt_before is not None and stt_after is not None:
                        self.stt_vram_gb = round(stt_after - stt_before, 3)
                    if stt.note:
                        notes.append(f"STT {stt.note}")
                except Exception as exc:
                    stt = None
                    notes.append(f"STT unavailable: {exc}")
            tts: TTS | None
            if s.voice_tts == "fake":
                tts = CachedTTS(FakeTTS())  # as the real one: the holding lines are kept ready (B4-fix5 F45)
            else:
                try:
                    folder = s.voice_models_path() / "kokoro"
                    tts = CachedTTS(
                        KokoroTTS(
                            folder / s.voice_tts_model,
                            folder / "voices-v1.0.bin",
                            voice=s.voice_tts_voice,
                            device=s.voice_tts_device,
                            gpu_limit_mb=s.voice_tts_gpu_limit_mb,
                        )
                    )
                    if tts.note:
                        notes.append(f"TTS {tts.note}")
                except Exception as exc:
                    tts = None
                    notes.append(f"TTS unavailable: {exc}")
            self.engines = VoiceEngines(vad=vad, stt=stt, tts=tts, notes=notes)
            self.vram_after_gb = vram_used_gb()
            self.load_ms = round((time.perf_counter() - started) * 1000, 1)
            self.loading = False
            for line in notes:
                logger.warning("Voice: {}", line)
            logger.info("Voice engines ready in {} ms", self.load_ms)
            return self.engines

    # ------------------------------------------------------------------------------------------------ the soak check
    def cycle(self, text: str, voice: str | None = None) -> dict[str, Any]:
        """B4-fix3 F29: one line made and heard again on the engines the meetings use, and what this process then
        holds on the graphics card (`scripts/measure_strata.py --soak`). Nothing is said, shown or kept."""
        e = self.engines
        if e is None or e.stt is None or e.tts is None:
            raise RuntimeError("; ".join(e.notes) if e and e.notes else "the voice models are not loaded")
        with Timed() as tts:
            audio = e.tts.synthesize(text, voice)
        with Timed() as stt:
            heard = e.stt.transcribe(resample(audio, OUT_RATE, IN_RATE))
        return {
            "tts_ms": tts.ms,
            "stt_ms": stt.ms,
            "audio_ms": round(audio.size * 1000 / OUT_RATE, 1),
            "words_heard": len(heard.text.split()),
            "devices": {"stt": e.stt.device, "tts": e.tts.device},
            **self.gpu(),
        }

    def gpu(self) -> dict[str, float | None]:
        """What this process holds on the card (None: this PC does not say), and the card's own figures, in GB."""
        return {"process_gb": process_gpu_gb(), "used_gb": vram_used_gb(), "total_gb": vram_total_gb()}

    # ---------------------------------------------------------------------------------------------------- status
    def status(self) -> dict[str, Any]:
        e = self.engines

        def engine(x: Any) -> dict[str, Any] | None:
            if x is None:
                return None
            return {"name": x.name, "model": x.model, "device": x.device, "note": x.note}

        added = (
            round(self.vram_after_gb - self.vram_before_gb, 3)
            if self.vram_after_gb is not None and self.vram_before_gb is not None
            else None
        )
        return {
            "enabled": self.settings.voice_enabled,
            "ready": e is not None and e.stt is not None and e.tts is not None,
            "loading": self.loading,
            "load_ms": self.load_ms,
            "mode": self.settings.voice_mode,
            "vad": {"name": e.vad.name} if e else None,
            "stt": engine(e.stt) if e else None,
            "tts": engine(e.tts) if e else None,
            "notes": e.notes if e else [],
            "vram_gb": {
                "total": vram_total_gb(),
                "used_now": vram_used_gb(),
                "before_voice": self.vram_before_gb,
                "after_voice": self.vram_after_gb,
                "added_by_voice": added,
                # Narrower: around the Whisper load alone. Ollama loading a model at the same moment still inflates it.
                "whisper": self.stt_vram_gb,
            },
            "settings": {
                "end_silence_ms": self.settings.voice_end_silence_ms,
                "barge_in_ms": self.settings.voice_barge_in_ms,
                "vad_threshold": self.settings.voice_vad_threshold,
            },
        }
