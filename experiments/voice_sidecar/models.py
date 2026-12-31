"""Download the models into models/, once. Safe to run again. A refused or failed download is recorded, not hidden.

    python models.py          the CPU models and the CPU baselines
    python models.py --gpu    also Whisper small.en, for the GPU baseline
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tarfile
import time
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path

from common import MODELS

STATUS = MODELS / "status.json"
SHERPA = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
KOKORO = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
SMART_TURN = "https://raw.githubusercontent.com/pipecat-ai/pipecat/v1.19.0/src/pipecat/audio/turn/smart_turn/data/"
ALLOWED = {"Apache-2.0", "MIT", "CC-BY-4.0"}


@dataclass(frozen=True)
class Model:
    key: str
    name: str
    licence: str
    licence_source: str
    url: str = ""  # empty: a faster-whisper size, fetched from Hugging Face by faster-whisper itself
    sha256: str = ""
    folder: str = ""
    size: str = ""

    @property
    def candidate(self) -> bool:
        return self.licence in ALLOWED

    @property
    def path(self) -> Path:
        name = self.url.rsplit("/", 1)[-1]
        return MODELS / (name.removesuffix(".tar.bz2") if name.endswith(".tar.bz2") else f"{self.folder}/{name}")


CATALOGUE = [
    Model("smart_turn", "Smart Turn v3.2 (int8, CPU)", "BSD-2-Clause",
          "LICENSE and README of pipecat-ai/smart-turn and pipecat-ai/pipecat on GitHub",
          SMART_TURN + "smart-turn-v3.2-cpu.onnx",
          "2bb026316b14a660486a75b1733cd3fbab8c2fd0314dc9af7be49f8cca967e4f", "smart_turn", "9 MB"),
    Model("zipformer", "Streaming Zipformer English (2023-06-26, int8 encoder)", "Apache-2.0",
          "README.md inside the sherpa-onnx release archive",
          SHERPA + "sherpa-onnx-streaming-zipformer-en-2023-06-26.tar.bz2",
          "639e25b578e9e997131402199419c13a941f8e4e198e2da1ce57dbf5cf401282", size="310 MB"),
    Model("nemotron", "Nemotron Speech Streaming en 0.6B (int8, 560 ms chunks)", "NVIDIA Open Model License",
          "NVIDIA's model card, read through a web search only (huggingface.co is refused in the cloud session)",
          SHERPA + "sherpa-onnx-nemotron-speech-streaming-en-0.6b-560ms-int8-2026-04-25.tar.bz2",
          "78e2b79fcf7271553a74402a76b771b09ea40117a39566a79f52235b23db6358", size="464 MB"),
    Model("kokoro", "Kokoro-82M v1.0 (ONNX, fp32)", "Apache-2.0",
          "the app's own record (scripts/download_voice_models.py); its phonemizer and espeak-ng are GPL-3.0",
          KOKORO + "kokoro-v1.0.onnx",
          "7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5", "kokoro", "325 MB"),
    Model("kokoro_voices", "Kokoro voices v1.0", "Apache-2.0", "as above", KOKORO + "voices-v1.0.bin",
          "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d", "kokoro", "28 MB"),
    Model("base.en", "faster-whisper base.en", "MIT", "the app's own record (scripts/download_voice_models.py)",
          size="145 MB"),
    Model("small.en", "faster-whisper small.en", "MIT", "as above", size="484 MB"),
]  # fmt: skip
BY_KEY = {m.key: m for m in CATALOGUE}


def status() -> dict[str, dict]:
    return json.loads(STATUS.read_text(encoding="utf-8")) if STATUS.is_file() else {}


def missing(key: str) -> str:
    """Why a model cannot be used, or "" when it is there."""
    entry = status().get(key)
    if entry is None:
        return f"{BY_KEY[key].name}: not downloaded (run models.py)"
    return "" if entry["ok"] else f"{BY_KEY[key].name}: download failed: {entry['reason']}"


def _download(url: str, target: Path, sha256: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    digest = hashlib.sha256()
    with urllib.request.urlopen(url, timeout=60) as response, partial.open("wb") as handle:
        while chunk := response.read(1 << 20):
            digest.update(chunk)
            handle.write(chunk)
    if digest.hexdigest() != sha256:
        partial.unlink()
        raise OSError(f"the file from {url} is not the one that was tested (SHA-256 differs)")
    partial.replace(target)


def fetch(model: Model) -> None:
    if not model.url:
        from faster_whisper import download_model

        download_model(model.key, cache_dir=str(MODELS / "whisper"))
        return
    if model.path.exists():
        return
    if model.url.endswith(".tar.bz2"):
        archive = MODELS / "archive.tmp"
        _download(model.url, archive, model.sha256)
        unpacking = MODELS / "unpacking"
        with tarfile.open(archive, "r:bz2") as tar:
            tar.extractall(unpacking, filter="data")
        (unpacking / model.path.name).replace(model.path)  # appears only when it is complete
        unpacking.rmdir()
        archive.unlink()
    else:
        _download(model.url, model.path, model.sha256)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--gpu", action="store_true", help="also the model the GPU baseline needs")
    args = parser.parse_args()
    MODELS.mkdir(exist_ok=True)
    state = status()
    for model in CATALOGUE:
        if model.key == "small.en" and not args.gpu:
            continue
        print(f"  {model.name} ({model.size}) ...", end=" ", flush=True)
        reason = ""
        for attempt in (1, 2):
            try:
                fetch(model)
                reason = ""
                break
            except Exception as exc:  # any failure means "not run", with the reason in the results
                reason = f"{type(exc).__name__}: {' '.join(str(exc).split())}"[:300]
                if "403" in reason or attempt == 2:
                    break
                time.sleep(5)
        state[model.key] = {"ok": not reason, "reason": reason, **asdict(model)}
        print(f"FAILED ({reason})" if reason else "ready")
        STATUS.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    return 0  # never stops run.bat: what is missing is listed in RESULTS.md


if __name__ == "__main__":
    sys.exit(main())
