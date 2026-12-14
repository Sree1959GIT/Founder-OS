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


# B2b item 1 (e2e/b2b.spec.ts): the Financial Analyst's own findings hold two more points than the others'. The first
# is its "anything to add" in the findings round; the second is never said there, and it bears on any other agent's
# answer ("Confirm the budget before you commit."): George raises a hand ✋ for it in the discussion.
FA_MORE = "Hiring locally is the biggest cost."
FA_POINT = "Nobody owns the budget yet, so nobody can confirm the spending stays inside the plan."


# B2b-fix items 3 and 4 (e2e/b2b.spec.ts): the Devil's Advocate writes a risk card, as its prompt asks. Its risk on
# contractor costs bears on George's answer about contractors: Victor raises a hand, and his point is said as a
# sentence, never "Risk: …" or "Mitigation: …".
DA_CARD = (
    "- Risk: contractor costs in Dubai could rise well above the plan. Likelihood: medium. Impact: high. "
    "Mitigation: pre-negotiate contractor agreements with fixed rates."
)


def _reply(messages: list[Any], _tools: list[Any] | None, schema: dict[str, Any] | None) -> str:
    if schema is not None:
        return json.dumps(schema_example(schema))
    system = str(messages[0].content) if messages else ""
    more = f" {FA_MORE} {FA_POINT}" if "You are the Financial Analyst" in system else ""
    card = f"\n{DA_CARD}" if "You are the Devil's Advocate" in system else ""
    return f"{INVENTED} Confirm the budget before you commit.{more}{card}"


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
