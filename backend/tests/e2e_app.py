"""The app for the Playwright smoke test: the real backend and sample data, with a scripted model and no Ollama.

The model invents a market figure and a citation on purpose: the smoke test asserts that neither reaches the screen.
Start it with `uvicorn tests.e2e_app:create_e2e_app --factory` from `backend/`.
"""

from __future__ import annotations

import json
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from app.config import Settings
from app.llm.fake import FakeProvider, schema_example
from app.main import create_app

INVENTED = "The Gulf market is worth $150 billion [notes/economic-overview.md]."


def _reply(_messages: list[Any], _tools: list[Any] | None, schema: dict[str, Any] | None) -> str:
    if schema is not None:
        return json.dumps(schema_example(schema))
    return f"{INVENTED} Confirm the budget before you commit."


def create_e2e_app() -> FastAPI:
    root = Path(tempfile.mkdtemp(prefix="founderos-e2e-"))
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        llm_provider="fake",
        data_dir=root / "data",
        vault_path=root / "vault",
        auto_load_sample_data=True,
        embed_provider="fake",
        vector_store="memory",
        tokenizer="approx",
        vault_watch=False,
        ollama_warmup=False,
        team_approval="always",
        voice_stt="fake",  # no Whisper or Kokoro load competing with the browser test
        voice_tts="fake",
        voice_vad="energy",
        fx_rates_url="",  # founder F12: no network in the smoke test (costs in US dollars)
        # The browser specs walk the quick journey (decision -> "Want a deeper look?"); the Advisor's exploring
        # conversation (§11.31) is covered by golden G33 against the real voice session.
        voice_converse=False,
        # Fix round 3 (F118): the browser specs also drive the real voice socket, opened from the test's own port.
        cors_origins=["http://127.0.0.1:3021", "http://localhost:3021"],
    )
    app = create_app(settings)
    inner = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(running: FastAPI) -> AsyncIterator[None]:
        async with inner(running):
            running.state.orchestrator.router.local = FakeProvider(default=_reply)
            yield

    app.router.lifespan_context = lifespan
    return app
