"""What FounderOS can use on this PC, in plain words. `run.bat` and `setup.bat` call it; it never stops them.

    python scripts/preflight.py

Checks Ollama at `OLLAMA_BASE_URL` (and that the configured models are pulled), Qdrant at `QDRANT_HOST:QDRANT_PORT`,
and the voice models in `<DATA_DIR>/models`. Each line is OK, or MISSING with what to do. FounderOS starts either way:
without Ollama agents answer from rules, without Qdrant search is keyword-only, without the voice models voice is off.
With `LLM_PROVIDER=strata` (B4a) the chat model is Strata: Ollama is then optional and only makes the search embeddings.
Exit code 0 always, unless `--strict` (then 1 when something is missing).
"""

from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path
from typing import Any

import httpx
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.config import Settings  # noqa: E402


def _script(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def check_strata(settings: Settings) -> list[str]:
    """Strata as the chat model. Not running yet is the right order: FounderOS first, then Strata."""
    if settings.llm_provider != "strata":
        return []
    where = f"{settings.local_llm_model} at {settings.local_llm_url}"
    models = _script("start_strata").running_models(settings)
    if models is None:
        how = "run.bat starts it" if settings.strata_start_command.strip() else "start it when run.bat says so"
        return [f"[OK]      Chat: Strata, {where}. Not running yet: {how}, after the voice models."]
    if not models:  # B4-fix7 F50: its window alone takes no GPU memory
        return [f"[OK]      Chat: Strata, {where}. It is open with no model loaded: load it after the voice models."]
    lines = [f"[OK]      Chat: Strata, {where}"]
    if settings.local_llm_model not in models:
        have = ", ".join(models) or "nothing yet"
        lines = [
            f"[MISSING] Strata does not list {settings.local_llm_model}. It lists: {have}.",
            "          Load that model in Strata, or set LOCAL_LLM_MODEL in .env to one it lists.",
        ]
    lines.append("[WARN]    Strata is running before FounderOS: its model takes the GPU memory the voice models need.")
    lines.append("          Close Strata first; start it after FounderOS.")
    return lines


def _embeddings_only(settings: Settings, dm: Any, base: str) -> list[str]:
    """B4a: Ollama beside Strata: optional, for the search embeddings, on the CPU."""
    pulled = dm.pulled_models(base)
    if pulled is None:
        return [f"[OK]      Ollama (optional) is not running at {base}: chat works, search uses keywords only."]
    if not dm._has(pulled, settings.ollama_embed_model):
        return [
            f"[OK]      Ollama (optional) has no {settings.ollama_embed_model}: search uses keywords only.",
            "          To add it: .venv\\Scripts\\python.exe scripts\\download_models.py --no-voice",
        ]
    lines = [f"[OK]      Embeddings: Ollama at {base} (optional, on the CPU)"]
    try:
        loaded = httpx.get(f"{base}/api/ps", timeout=5).json().get("models") or []
        held = [(str(m.get("name", "")), float(m.get("size_vram") or 0) / 2**30) for m in loaded]
    except (httpx.HTTPError, ValueError, AttributeError, TypeError):
        held = []
    for name, gb in held:
        if gb >= 0.1:
            lines.append(f"[WARN]    Ollama holds {gb:.1f} GB of GPU memory ({name}); Strata needs it.")
            lines.append(f"          Free it with: ollama stop {name} (Docker: docker exec ollama ollama stop {name})")
    return lines


def check_ollama(settings: Settings, dm: Any) -> list[str]:
    base = settings.ollama_base_url.rstrip("/")
    if settings.llm_provider == "strata":
        return _embeddings_only(settings, dm, base)
    try:
        version = httpx.get(f"{base}/api/version", timeout=5).json().get("version", "?")
    except (httpx.HTTPError, ValueError):
        return [
            f"[MISSING] Ollama is not answering at {base}.",
            "          Start the Ollama app or its Docker container (docker start ollama), or set OLLAMA_BASE_URL in",
            "          .env. Without it, agents answer from rules only.",
        ]
    pulled = dm.pulled_models(base) or set()
    lines = [f"[OK]      Ollama {version} at {base}"]
    missing = [n for n in dm.ollama_models(settings) if not dm._has(pulled, n)]
    if missing:
        lines.append(f"[MISSING] Ollama models not pulled: {', '.join(missing)}.")
        lines.append("          Run: .venv\\Scripts\\python.exe scripts\\download_models.py --no-voice")
    return lines


def check_qdrant(settings: Settings) -> list[str]:
    if settings.vector_store == "memory":
        return ["[OK]      Vector search in memory (VECTOR_STORE=memory)"]
    url = f"http://{settings.qdrant_host}:{settings.qdrant_port}"
    try:
        ok = httpx.get(f"{url}/readyz", timeout=3).status_code == 200
    except httpx.HTTPError:
        ok = False
    if ok:
        return [f"[OK]      Qdrant at {url}"]
    return [
        f"[MISSING] Qdrant is not answering at {url}.",
        "          Start Docker Desktop, then: docker compose up -d qdrant. Until then search runs in memory.",
    ]


def check_voice(settings: Settings) -> list[str]:
    models = settings.voice_models_path()
    wanted = [models / "kokoro" / settings.voice_tts_model, models / "kokoro" / "voices-v1.0.bin"]
    missing = [p.name for p in wanted if not (p.is_file() and p.stat().st_size > 0)]
    whisper = models / "whisper"
    for size in dict.fromkeys([settings.voice_stt_model, settings.voice_stt_cpu_model]):
        if not any(whisper.glob(f"models--*--faster-whisper-{size}/snapshots/*/model.bin")):
            missing.append(f"Whisper {size}")
    if not missing:
        return [f"[OK]      Voice models in {models}"]
    return [
        f"[MISSING] Voice models: {', '.join(missing)}. Voice stays off until they are there.",
        "          Run: .venv\\Scripts\\python.exe scripts\\download_models.py --no-ollama",
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--strict", action="store_true", help="exit 1 when anything is missing")
    args = parser.parse_args()
    try:
        settings = Settings()
    except ValidationError as exc:  # e.g. an address for Strata that is not this computer: said in one plain line
        print("[ERROR]   .env: " + "; ".join(str(e["msg"]) for e in exc.errors()))
        return 1 if args.strict else 0
    lines = [
        *check_strata(settings),
        *check_ollama(settings, _script("download_models")),
        *check_qdrant(settings),
        *check_voice(settings),
    ]
    print("\n".join(lines))
    missing = any(line.startswith("[MISSING]") for line in lines)
    return 1 if (missing and args.strict) else 0


if __name__ == "__main__":
    raise SystemExit(main())
