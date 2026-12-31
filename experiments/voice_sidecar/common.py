"""Paths, and the read-only import of the app's own voice code (the baseline is the app's code, not a copy of it)."""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
MODELS = HERE / "models"
RECORDINGS = HERE / "recordings"
RESULTS = HERE / "results"
PARTS = RESULTS / "parts"
AUDIO = RESULTS / "test_audio"

sys.dont_write_bytecode = True  # nothing is written outside this folder, not even __pycache__
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))
# app.config is imported (for its types) but Settings() is never created here, so .env is never read.
