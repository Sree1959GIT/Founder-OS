"""B4-fix3 F29: FounderOS keeps its graphics memory over a long meeting. No GPU here: these check what the two speech
libraries are told, that each is only ever called on its own thread, and that the soak check can fail."""

from __future__ import annotations

import os
import sys
import threading
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.api.health import GPU_FULL, gpu_warning
from app.evals.voice_soak import LINES, SoakResult, soak
from app.probes import DependencyState, DependencyStatus
from app.voice import gpu_memory
from app.voice.gpu_memory import SHRINK_KEY, WHISPER_CACHE_ENV, OneThread, Shrinking, windows_query
from app.voice.service import VoiceService
from app.voice.stt import FasterWhisperSTT
from app.voice.tts import PIECE_CHARS, KokoroTTS, pieces


def _from_many_threads(call: Any, times: int = 12) -> None:
    """As asyncio.to_thread does over a meeting: every call from another worker thread."""
    for _ in range(times):
        worker = threading.Thread(target=call)
        worker.start()
        worker.join()


class FakeOrt(types.ModuleType):
    """onnxruntime as Kokoro uses it. It records the threads and what the session was told."""

    def __init__(self, fail_over: int = 10_000) -> None:
        super().__init__("onnxruntime")
        ort = self
        self.threads: set[int] = set()
        self.sessions: list[dict[str, Any]] = []
        self.runs: list[dict[str, str]] = []

        class SessionOptions:
            def __init__(self) -> None:
                self.entries: dict[str, str] = {}
                self.enable_mem_pattern = True

            def add_session_config_entry(self, key: str, value: str) -> None:
                self.entries[key] = value

        class RunOptions:
            def __init__(self) -> None:
                self.entries: dict[str, str] = {}

            def add_run_config_entry(self, key: str, value: str) -> None:
                self.entries[key] = value

        class InferenceSession:
            _model_path = "kokoro.onnx"

            def __init__(self, path: str, sess_options: SessionOptions, providers: list[Any]) -> None:
                ort.threads.add(threading.get_ident())
                ort.sessions.append({"options": sess_options, "providers": providers})

            def get_providers(self) -> list[str]:
                return ["CUDAExecutionProvider", "CPUExecutionProvider"]

            def run(self, outputs: Any, inputs: dict[str, Any], options: Any = None) -> list[np.ndarray]:
                ort.threads.add(threading.get_ident())
                ort.runs.append(dict(options.entries) if options else {})
                if len(inputs["text"]) > fail_over:
                    raise RuntimeError("BFCArena: Failed to allocate memory for requested buffer")
                return [np.full(len(inputs["text"]) * 10, 0.1, dtype=np.float32)]

        self.SessionOptions, self.RunOptions, self.InferenceSession = SessionOptions, RunOptions, InferenceSession

    def get_available_providers(self) -> list[str]:
        return ["CUDAExecutionProvider", "CPUExecutionProvider"]


class FakeKokoro:
    @classmethod
    def from_session(cls, session: Any, voices: str) -> FakeKokoro:
        made = cls()
        made.sess, made.path = session, session._model_path
        return made

    def create(self, text: str, voice: str, speed: float, lang: str) -> tuple[np.ndarray, int]:
        return self.sess.run(None, {"text": text})[0], 24_000


def _kokoro(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **ort: Any) -> tuple[KokoroTTS, FakeOrt]:
    fake, module = FakeOrt(**ort), types.ModuleType("kokoro_onnx")
    module.Kokoro = FakeKokoro  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "onnxruntime", fake)
    monkeypatch.setitem(sys.modules, "kokoro_onnx", module)
    for name in ("kokoro-v1.0.onnx", "voices.bin"):
        (tmp_path / name).write_bytes(b"x")
    return KokoroTTS(tmp_path / "kokoro-v1.0.onnx", tmp_path / "voices.bin", device="cuda", gpu_limit_mb=1024), fake


def test_kokoro_runs_on_one_thread_and_gives_its_memory_back_after_every_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tts, ort = _kokoro(monkeypatch, tmp_path)
    assert tts.device == "cuda" and not tts.note
    _from_many_threads(lambda: tts.synthesize("What do we do first?"))
    assert len(ort.threads) == 1 and threading.get_ident() not in ort.threads
    assert len(ort.sessions) == 1  # the model is loaded once
    provider, options = ort.sessions[0]["providers"][0]
    assert provider == "CUDAExecutionProvider"
    assert options["arena_extend_strategy"] == "kSameAsRequested"  # not in doubling steps
    assert options["gpu_mem_limit"] == str(1024 * 2**20)
    assert options["cudnn_conv_algo_search"] == "HEURISTIC"  # M6b
    assert ort.sessions[0]["options"].enable_mem_pattern is False
    assert len(ort.runs) == 13 and all(run == {SHRINK_KEY: "gpu:0"} for run in ort.runs)


def test_a_long_line_is_made_in_pieces_and_nothing_of_it_is_lost(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    line = max((text for _, text in LINES), key=len)
    parts = pieces(line)
    assert len(parts) > 1 and all(len(p) <= PIECE_CHARS for p in parts) and " ".join(parts) == line
    assert pieces("Yes.") == ["Yes."] and all(len(p) <= PIECE_CHARS for p in pieces("a" * 1000))
    tts, ort = _kokoro(monkeypatch, tmp_path, fail_over=150)  # a nearly full card: long pieces do not fit
    audio = tts.synthesize(line)
    assert audio.size >= sum(len(p) for p in parts) * 10 - 100  # said to the end, in smaller pieces
    assert len(ort.runs) > len(parts) + 1


def test_whisper_runs_on_one_thread_with_a_small_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    threads: set[int] = set()
    seen: list[str] = []

    class WhisperModel:
        def __init__(self, *_: Any, **__: Any) -> None:
            threads.add(threading.get_ident())
            seen.append(os.environ.get(WHISPER_CACHE_ENV, ""))

        def transcribe(self, *_: Any, **__: Any) -> tuple[list[Any], None]:
            threads.add(threading.get_ident())
            return [types.SimpleNamespace(text=" Hello.")], None

    module = types.ModuleType("faster_whisper")
    module.WhisperModel = WhisperModel  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "faster_whisper", module)
    monkeypatch.setenv(WHISPER_CACHE_ENV, "")  # so that it is put back after the test
    monkeypatch.delenv(WHISPER_CACHE_ENV)
    stt = FasterWhisperSTT("medium.en", "cuda")
    _from_many_threads(lambda: stt.transcribe(np.zeros(16_000, dtype=np.float32)))
    assert stt.transcribe(np.zeros(16_000, dtype=np.float32)).text == "Hello."
    assert len(threads) == 1 and threading.get_ident() not in threads
    assert seen == [f"4,3,12,{64 * 2**20}"]  # set before the model was made; CTranslate2's own default is 200 MB


def test_one_thread_passes_errors_on_and_can_call_itself() -> None:
    run = OneThread("t")
    assert run(lambda: run(threading.get_ident)) == run(threading.get_ident)
    with pytest.raises(ZeroDivisionError):
        run(lambda: 1 // 0)
    session = types.SimpleNamespace(get_inputs=lambda: ["tokens"], run=lambda *_: 1)
    options = types.SimpleNamespace(add_run_config_entry=lambda *_: None)
    assert Shrinking(session, lambda: options).get_inputs() == ["tokens"]


def test_windows_is_asked_for_this_process_only() -> None:
    query = windows_query(1234)
    assert "pid[_]1234[_]%" in query  # "_" alone would match any character: also process 12345
    assert "GPUProcessMemory" in query and "DedicatedUsage" in query


# --- the soak check ---------------------------------------------------------------------------------------------------
async def _soaked(memory: list[float | None], used: float | None = 11.0, fails: bool = False) -> SoakResult:
    readings = iter(memory)

    async def cycle(_speaker: str, _line: str) -> dict[str, Any]:
        return {
            "tts_ms": 5.0, "stt_ms": 4.0, "process_gb": next(readings), "used_gb": used, "total_gb": 12.0,
            "devices": {"stt": "cuda", "tts": "cuda"},
        }  # fmt: skip

    async def chat(_turn: int) -> float | None:
        return None if fails else 0.4

    return await soak(cycle, chat, len(memory), say=lambda _: None, minute_s=0.0, gap_s=0.0)


async def test_the_soak_check_fails_when_the_memory_creeps_and_passes_when_it_is_flat() -> None:
    creep = await _soaked([2.4, 2.45, 2.6, 2.8, 3.2])  # what the founder saw on 31 Dec
    assert creep.passed is False and creep.grew_mb == pytest.approx(819.2)
    flat = await _soaked([2.4, 2.41, 2.39, 2.42])
    assert flat.passed is True and flat.whose == "FounderOS"
    came_back = await _soaked([2.4, 2.9, 2.4])  # a peak counts: the card was full for that minute
    assert came_back.passed is False
    assert (await _soaked([2.4, 2.4], fails=True)).passed is False  # no chat answer is no pass
    assert (await _soaked([None, None], used=None)).passed is None  # nothing measured is no pass either
    whole_card = await _soaked([None, None])
    assert whole_card.whose == "the whole card" and whole_card.passed is True


# --- the app ----------------------------------------------------------------------------------------------------------
def _gpu(used: float, total: float) -> list[DependencyStatus]:
    info = {"device": "RTX", "vram_used_gb": used, "vram_total_gb": total}
    return [DependencyStatus(name="gpu", state=DependencyState.OK, detail="", required=False, info=info)]


def test_the_status_pill_says_when_the_card_is_nearly_full(make_client: Callable[..., TestClient]) -> None:
    client = make_client([])
    assert GPU_FULL == "Graphics memory nearly full; restart FounderOS"
    grown = gpu_memory.GpuWatch()  # B4-fix6 F49: only when FounderOS's own memory grew (test_b4_fix6.py)
    grown.lowest, grown.now = 0.96, 2.4
    assert gpu_warning(_gpu(11.9, 12.0), 0.6, grown) == GPU_FULL
    assert gpu_warning(_gpu(11.0, 12.0), 0.6, grown) == ""
    assert gpu_warning(_gpu(11.9, 12.0), 0.0, grown) == ""  # switched off
    assert gpu_warning([], 0.6, grown) == ""  # no NVIDIA card
    assert client.get("/api/health").json()["gpu_warning"] == ""


def test_a_speech_cycle_runs_on_the_loaded_models_and_reports_the_memory(
    make_client: Callable[..., TestClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    client = make_client([])
    monkeypatch.setattr("app.voice.service.process_gpu_gb", lambda: 2.4)
    service: VoiceService = client.app.state.voice  # type: ignore[attr-defined]
    if not service.settings.voice_enabled:
        monkeypatch.setattr(service.settings, "voice_enabled", True)
    monkeypatch.setattr(service.settings, "voice_stt", "fake")
    monkeypatch.setattr(service.settings, "voice_tts", "fake")
    monkeypatch.setattr(service.settings, "voice_vad", "energy")
    done = client.post("/api/voice/cycle", json={"text": "What is our runway?"})
    assert done.status_code == 200, done.text
    body = done.json()
    assert body["process_gb"] == 2.4 and body["words_heard"] == 4 and body["audio_ms"] > 0
    assert client.get("/api/voice/gpu").json()["process_gb"] == 2.4


def test_no_nvidia_card_is_no_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "pynvml", None)
    assert gpu_memory.process_gpu_gb() is None or os.name == "nt"
