"""Start Strata at the right moment (design docs/design/B4_MEETING_ENGINE.md, 4.3). `run.bat` calls it last.

    python scripts/start_strata.py

Only with `LLM_PROVIDER=strata`; otherwise it does nothing. Strata takes the GPU memory that is free when it loads, and
FounderOS picks the better Whisper only when enough is free, so the voice models must load first. This script waits for
them, then runs `STRATA_START_COMMAND` from `.env`; with no command it says that you can start Strata now. A Strata that
was already running is left alone, with a warning: FounderOS never stops a program it did not start. The app is open
either way, and the exit code is always 0.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.config import Settings  # noqa: E402
from app.llm.local_openai import local_url  # noqa: E402

STATUS_URL = "http://127.0.0.1:8000/api/voice/status"
VOICE_WAIT_S = 300.0


def get_json(url: str) -> Any:
    """The JSON at an address on this computer, or None when nothing answers."""
    try:
        response = httpx.get(url, timeout=3, trust_env=False)
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError):
        return None


def running_models(settings: Settings, get: Callable[[str], Any] = get_json) -> list[str] | None:
    """The models Strata lists, or None when it does not answer."""
    data = get(f"{local_url(settings.local_llm_url)}/models")
    if not isinstance(data, dict):
        return None
    return [str(m.get("id", "")) for m in data.get("data") or [] if isinstance(m, dict)]


def wait_for_voice(
    get: Callable[[str], Any] = get_json,
    sleep: Callable[[float], Any] = time.sleep,
    limit_s: float = VOICE_WAIT_S,
) -> bool:
    """True once the voice models have loaded (or voice is off): only then may Strata take the GPU memory."""
    for _ in range(int(limit_s)):
        status = get(STATUS_URL)
        if isinstance(status, dict) and (not status.get("enabled") or status.get("load_ms") is not None):
            return True
        sleep(1)
    return False


def program_of(command: str) -> str:
    """The program in the command, without its options (they may hold something private, so they are never shown)."""
    try:
        parts = shlex.split(command, posix=False)
    except ValueError:
        parts = command.split()
    return parts[0].strip("\"'") if parts else ""


def start(command: str) -> None:
    """Run the start command in a window of its own; it goes on after this script ends."""
    folder = Path(program_of(command)).parent
    cwd = folder if folder.is_absolute() and folder.is_dir() else ROOT
    if os.name == "nt":
        subprocess.Popen(command, cwd=cwd, creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
    else:
        subprocess.Popen(shlex.split(command), cwd=cwd, start_new_session=True)


def run(
    settings: Settings,
    *,
    get: Callable[[str], Any] = get_json,
    sleep: Callable[[float], Any] = time.sleep,
    launch: Callable[[str], None] = start,
) -> list[str]:
    """What happened, in lines for the window."""
    if settings.llm_provider != "strata":
        return []
    open_already = running_models(settings, get)
    if open_already:
        return [
            "[WARN] Strata was already running, so it took its GPU memory before the voice models.",
            "       For the best voice: close Strata, run run.bat again, and start Strata last.",
        ]
    print("Waiting for the voice models before Strata starts ...", flush=True)
    loaded = wait_for_voice(get, sleep)
    lines = [] if loaded else ["[WARN] The voice models are not loaded yet; see the FounderOS backend window."]
    command = settings.strata_start_command.strip()
    if open_already is not None:  # B4-fix7 F50: open with no model loaded: the right order
        lines.append(f"Now load {settings.local_llm_model} in Strata.")
    elif loaded and command:
        try:
            launch(command)
        except (OSError, ValueError) as exc:
            lines.append(f"[WARN] STRATA_START_COMMAND did not start ({type(exc).__name__}). Start Strata now.")
        else:
            lines.append(f"[OK] Strata is starting ({Path(program_of(command)).name}).")
    else:
        lines.append(f"Now start Strata with {settings.local_llm_model} at {settings.local_llm_url} .")
    lines.append("The badge in FounderOS says 'Local · warming up' first, then the model's name as soon as it answers.")
    return lines


def main() -> int:
    try:
        settings = Settings()
    except ValidationError as exc:
        print("[ERROR] .env: " + "; ".join(str(e["msg"]) for e in exc.errors()))
        return 0
    for line in run(settings):
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
