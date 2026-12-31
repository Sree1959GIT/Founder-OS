"""The things under test, each behind a small interface that the tests replace with a fake."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

import models
import numpy as np
from common import MODELS

from app.voice.audio import IN_RATE


class SmartTurn:
    """Smart Turn v3.2: does the last 8 s of speech sound finished? Same steps as pipecat's LocalSmartTurnAnalyzerV3.
    The features are Whisper's log-mel. They are computed in float64 as pipecat does: faster-whisper's own float32
    version differs a little in silence, which moved this small model's answer by up to 0.2."""

    SAMPLES = 8 * IN_RATE

    def __init__(self, path: Path | None = None, threads: int = 1) -> None:
        import onnxruntime as ort
        from faster_whisper.feature_extractor import FeatureExtractor

        options = ort.SessionOptions()
        options.inter_op_num_threads = 1
        options.intra_op_num_threads = threads
        path = path or models.BY_KEY["smart_turn"].path
        self._session = ort.InferenceSession(str(path), sess_options=options, providers=["CPUExecutionProvider"])
        self._mel = FeatureExtractor.get_mel_filters(IN_RATE, 400, n_mels=80).astype(np.float64)
        self._window = np.hanning(401)[:-1]
        self.probability(np.zeros(IN_RATE, dtype=np.float32))  # warm

    def probability(self, turn: np.ndarray) -> float:
        audio = np.asarray(turn[-self.SAMPLES :], dtype=np.float32)
        audio = np.pad(audio, (self.SAMPLES - audio.size, 0))
        audio = (audio - audio.mean()) / np.sqrt(audio.var() + 1e-7)
        out = self._session.run(None, {"input_features": self.features(audio)[None]})[0]
        return float(np.asarray(out).reshape(-1)[0])

    def features(self, audio: np.ndarray) -> np.ndarray:
        padded = np.pad(audio.astype(np.float64), 200, mode="reflect")
        windows = np.lib.stride_tricks.sliding_window_view(padded, 400)[::160][:-1]
        power = np.abs(np.fft.rfft(windows * self._window, axis=-1)) ** 2
        log = np.log10(np.maximum(self._mel @ power.T, 1e-10))
        return ((np.maximum(log, log.max() - 8.0) + 4.0) / 4.0).astype(np.float32)


class SpeechToText(Protocol):
    name: str
    where: str

    def start(self) -> None: ...

    def feed(self, frame: np.ndarray) -> None:
        """One 32 ms frame while the founder is still speaking."""
        ...

    def finish(self) -> str:
        """The turn is over: the final text."""
        ...


class SherpaStreaming:
    """A sherpa-onnx streaming transducer: it transcribes while the founder speaks, so little is left at the end."""

    where = "CPU"
    TAIL_S = 0.66  # silence fed in at the end so the last word comes out (sherpa-onnx's own example uses this)

    def __init__(self, key: str, threads: int) -> None:
        import sherpa_onnx

        model = models.BY_KEY[key]
        self.name = model.name

        def file(part: str) -> str:
            found = sorted(model.path.glob(f"{part}*.onnx"))
            small = [f for f in found if ".int8." in f.name]
            return str((small or found)[0])

        self._recognizer = sherpa_onnx.OnlineRecognizer.from_transducer(
            tokens=str(model.path / "tokens.txt"),
            encoder=file("encoder"),
            decoder=file("decoder"),
            joiner=file("joiner"),
            num_threads=threads,
            sample_rate=IN_RATE,
            feature_dim=80,
            decoding_method="greedy_search",
            provider="cpu",
        )

    def start(self) -> None:
        self._stream = self._recognizer.create_stream()

    def _decode(self) -> None:
        while self._recognizer.is_ready(self._stream):
            self._recognizer.decode_stream(self._stream)

    def feed(self, frame: np.ndarray) -> None:
        self._stream.accept_waveform(IN_RATE, frame)
        self._decode()

    def finish(self) -> str:
        self._stream.accept_waveform(IN_RATE, np.zeros(round(self.TAIL_S * IN_RATE), dtype=np.float32))
        self._stream.input_finished()
        self._decode()
        return str(self._recognizer.get_result(self._stream)).strip()


class AppWhisper:
    """The app's own recogniser with the app's vocabulary: it starts when the turn is over."""

    def __init__(self, size: str, device: str) -> None:
        from app.voice.domain import HOTWORDS, PROMPT
        from app.voice.stt import FasterWhisperSTT

        self._stt = FasterWhisperSTT(
            size, device, cpu_model=size, download_root=MODELS / "whisper", prompt=PROMPT, hotwords=HOTWORDS
        )
        self.name = f"faster-whisper {size}"
        self.where = "GPU" if self._stt.device == "cuda" else "CPU"

    def start(self) -> None:
        self._heard: list[np.ndarray] = []

    def feed(self, frame: np.ndarray) -> None:
        self._heard.append(frame)

    def finish(self) -> str:
        return self._stt.transcribe(np.concatenate(self._heard)).text


STT_RUNS = {  # key: (label, model needed, uses the GPU environment)
    "zipformer": ("Streaming Zipformer (CPU)", "zipformer", False),
    "nemotron": ("Nemotron Streaming 0.6B (CPU)", "nemotron", False),
    "base.en-cpu": ("faster-whisper base.en (CPU)", "base.en", False),
    "small.en-gpu": ("faster-whisper small.en (GPU)", "small.en", True),
}


def build_stt(key: str, threads: int) -> SpeechToText:
    if key in ("zipformer", "nemotron"):
        return SherpaStreaming(key, threads)
    size, device = key.rsplit("-", 1)
    return AppWhisper(size, "cuda" if device == "gpu" else "cpu")
