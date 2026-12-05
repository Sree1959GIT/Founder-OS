"""`scripts/voice_scenarios.py` (the scripted RZ re-test) runs only on a PC with Ollama and the voice models.

Anywhere else, CI included, it must say why and exit 0 without starting a backend.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "voice_scenarios.py"


def load() -> Any:
    spec = importlib.util.spec_from_file_location("voice_scenarios", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["voice_scenarios"] = module  # its dataclasses look their module up
    spec.loader.exec_module(module)
    return module


def test_without_ollama_it_skips_cleanly(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    module = load()
    monkeypatch.setattr(module, "ollama_up", lambda *a: False)
    monkeypatch.setattr(module.Backend, "start", lambda self: pytest.fail("no backend may start"))
    monkeypatch.setattr(sys, "argv", ["voice_scenarios.py"])
    assert module.main() == 0
    assert capsys.readouterr().out.startswith("SKIP: Ollama is not running")


def test_every_founder_scenario_is_scripted() -> None:
    assert list(load().SCENARIOS) == [
        "D2",
        "D3",
        "S1+S2",
        "S3",
        "S4",
        "S5",
        "S6",
        "S7",
        "RL2a",
        "RL2b",
        "RL2c",
        "RL2d",
        "W1",
        "W2",
        "W3",
        "W4",
        "W5",
        "X1",
        "X2",
        "X3",
        "X4",
        "X5",
        "Y1+Y2",
        "G1",
        "J1",
        "J2",
        "K1",
        "H1",
        "A6",
        "A2",
        "A3",
        "A5",
        "B1",
        "B2",
        "B3",
        "B4",
        "B5",
    ]


def test_f54_the_log_subfolder_is_created(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """F54 (founder, M7g-2a gate): the backend's log sits in a subfolder ("agree", "meeting") that did not exist."""
    module = load()
    started: list[Any] = []

    class Proc:
        def poll(self) -> int:
            return 1  # "exited": start() stops right after opening the log

    monkeypatch.setattr(module.subprocess, "Popen", lambda *a, **k: started.append(k) or Proc())
    backend = module.Backend(tmp_path / "meeting" / "data", tmp_path / "meeting" / "backend.log", approval="always")
    with pytest.raises(RuntimeError, match="backend exited"):
        backend.start()
    assert (tmp_path / "meeting").is_dir() and (tmp_path / "meeting" / "data").is_dir()
    assert started and started[0]["env"]["TEAM_APPROVAL"] == "always"  # M7g-2b: approval on, as on the PC
    started[0]["stdout"].close()
