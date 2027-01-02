"""FastAPI application factory.

Run from `backend/` with `uvicorn --factory app.main:create_app --port 8000`. There is deliberately no module-level
app, so importing this module never reads `.env` or the environment.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from loguru import logger

from app import __version__
from app.agents.setup import build_conversation, build_orchestrator
from app.api import ai_model, ai_models, chat, conversation, data, health, metrics, priorities, scenario, vault
from app.api import profile as profile_api
from app.api import settings as settings_api
from app.api import voice as voice_api
from app.api.settings import apply_saved
from app.config import Settings, get_settings
from app.deps import FinanceServices
from app.engine.calibration import CalibrationError
from app.engine.duckdb_engine import NoDataError
from app.engine.ingest import IngestError, ingest_directory
from app.engine.metrics import MetricError
from app.engine.sql_guard import SqlGuardError
from app.llm.base import LLMError
from app.llm.local_openai import LocalOpenAIProvider
from app.llm.model_list import ModelListStore
from app.llm.ollama import OllamaProvider
from app.llm.spend import FxRates
from app.logging_setup import configure_logging
from app.responses import Utf8JSONResponse
from app.vault.manager import NoteExistsError, NoteNotFoundError, VaultError, VaultPathError
from app.vault.service import VaultService
from app.voice.service import VoiceService


def load_sample_data_if_empty(settings: Settings, services: FinanceServices) -> None:
    """Startup convenience for the demo: an empty workspace gets the Northwind data. Never raises (PRD R3)."""
    if not settings.auto_load_sample_data:
        return
    try:
        if services.db.tables():
            return
        source = settings.sample_data_path()
        reports = ingest_directory(services.db, source)
        logger.info("Loaded sample data from {} ({} tables)", source, len(reports))
    except Exception as exc:  # a broken sample folder must not stop the backend
        logger.error("Could not load sample data: {}", exc)


async def warm_up_chat_model(provider: OllamaProvider) -> None:
    """Background task: load the chat model so the first question does not wait minutes. Never raises (PRD R3)."""
    logger.info("Loading {} into Ollama in the background (first load can take minutes)", provider.model)
    try:
        seconds = await provider.warm_up()
        logger.info("Ollama model {} is loaded ({} s)", provider.model, seconds)
    except LLMError as exc:
        logger.warning("Could not preload {}: {} (agents use rules until Ollama answers)", provider.model, exc)


def slow_offer_line(after_s: float, min_s: float) -> str:
    """Founder F8c: one plain line at startup with the slow-agent limit the backend really uses, and where it came
    from (a PowerShell `$env:` variable set before run.bat, or `.env` / the default)."""
    if after_s <= 0:
        return "Slow-agent offer off (CLOUD_SLOW_AFTER_S is 0)"
    named = [name for name in ("CLOUD_SLOW_AFTER_S", "CLOUD_SLOW_MIN_S") if name in os.environ]
    source = f"from the environment: {', '.join(named)}" if named else "from .env or the default"
    return f"Slow-agent offer after {after_s:g} s (min {min_s:g} s; {source})"


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the app. Passing `settings` pins them for every request (used by tests)."""
    pinned = settings is not None
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging(settings.log_level, settings._resolve(settings.data_dir) / "logs" / "backend.log")  # F122
        for directory in (settings.workspace_data_dir(), settings.workspace_vault_dir()):
            try:
                directory.mkdir(parents=True, exist_ok=True)
            except OSError as exc:  # PRD R3: keep serving; /api/health reports the storage problem.
                logger.error("Cannot create {}: {}", directory, exc)
        app.state.http_client = httpx.AsyncClient()
        app.state.finance = {}
        services = app.state.finance.setdefault(str(settings.workspace_data_dir()), FinanceServices(settings))
        load_sample_data_if_empty(settings, services)
        app.state.vaults = {}
        vault_service = app.state.vaults.setdefault(str(settings.workspace_vault_dir()), VaultService(settings))
        # Index in a worker thread so startup never waits for parsing or embeddings (PRD R3).
        indexing = asyncio.get_running_loop().run_in_executor(None, vault_service.ensure_started)
        if settings.vault_watch:
            await vault_service.start_watcher()
        orchestrator = build_orchestrator(settings, services, vault_service)
        app.state.event_bus = orchestrator.bus
        app.state.orchestrator = orchestrator
        vault_service.brains_enabled = settings.agent_brains  # MEETING_SPEC §12.11: agents keep their own brains
        app.state.conversation = build_conversation(settings, orchestrator, services, vault_service)
        app.state.base_settings = settings
        app.state.voice = VoiceService(settings)
        app.state.conversation.profiles = app.state.voice.meeting.profiles  # B4-fix1 F16: "No music", typed too
        # Voice models load in a worker thread: the canvas never waits for them (R4).
        voice_loading = (
            asyncio.get_running_loop().run_in_executor(None, app.state.voice.load) if settings.voice_enabled else None
        )
        apply_saved(app, settings)
        # Founder F12: costs in the member's currency, at a daily rate (cached; US dollars when there is none).
        app.state.fx = FxRates(settings._resolve(settings.data_dir), settings.fx_rates_url)

        def currency_rate() -> tuple[str, float]:
            current = getattr(app.state, "effective_settings", settings)
            return app.state.fx.rate(current.member_currency or "USD")

        orchestrator.currency_rate = currency_rate
        app.state.fx.refresh_soon()
        logger.info(
            "Agents ready: local LLM {}:{} (thinking {}), deep provider {}, team approval {}",
            orchestrator.router.local.name,
            orchestrator.router.local.model,
            "on" if settings.ollama_think and settings.llm_provider == "ollama" else "off",
            orchestrator.router.cloud.name if orchestrator.router.cloud else "none (local only)",
            settings.team_approval,
        )
        logger.info(slow_offer_line(orchestrator.slow_after_s, orchestrator.slow_min_s))
        if any(r.pending for r in ModelListStore(settings.workspace_data_dir()).load().rows):
            ai_models.start_rechecks(app)  # F140: a model saved while its provider was busy is tested again
        warmup = (
            asyncio.create_task(warm_up_chat_model(orchestrator.router.local))
            if settings.ollama_warmup and isinstance(orchestrator.router.local, OllamaProvider)
            else None
        )
        # B4a: Strata's state (off, loading, warming up, ready, slow); nothing is loaded in Ollama
        strata = orchestrator.router.local
        watching = None
        if isinstance(strata, LocalOpenAIProvider):
            strata.health.owner_waiting = lambda: orchestrator.router.gate.owner > 0
            strata.health.on_answering = app.state.conversation.model_back  # B4b: said once, after basic mode
            strata.health.voice_loaded = app.state.voice.settled  # B4-fix1 F3: which took its GPU memory first?
            watching = asyncio.create_task(strata.watch())
        looking = asyncio.create_task(app.state.conversation.watch_model())  # B4-fix1 F10
        # B3-fix2 item 4: the local model(s) stay loaded while the app is open, and are released when it closes
        local_models = [
            p
            for p in (orchestrator.router.local, getattr(app.state.conversation, "fast", None))
            if isinstance(p, OllamaProvider)
        ]
        keep_warm = [
            asyncio.create_task(p.keep_warm(settings.ollama_keep_warm_s))
            for p in local_models
            if settings.ollama_warmup and settings.ollama_keep_warm_s > 0
        ]
        logger.info(
            "FounderOS backend {} started (workspace={}, data={})",
            __version__,
            settings.workspace_id,
            settings.workspace_data_dir(),
        )
        try:
            yield
        finally:
            if warmup is not None:
                warmup.cancel()
            looking.cancel()
            if watching is not None:
                watching.cancel()
            for task in keep_warm:
                task.cancel()
            if keep_warm:
                await asyncio.gather(*(p.release() for p in local_models), return_exceptions=True)
            recheck = getattr(app.state, "model_recheck", None)
            if recheck is not None:
                recheck.cancel()
            await vault_service.stop_watcher()
            if voice_loading is not None and not voice_loading.done():
                logger.info("Shutting down while the voice models are still loading")
            if not indexing.done():
                logger.info("Shutting down while the vault is still indexing")
            await app.state.http_client.aclose()

    app = FastAPI(title="FounderOS", version=__version__, lifespan=lifespan, default_response_class=Utf8JSONResponse)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["*"],
    )
    if pinned:
        app.dependency_overrides[get_settings] = lambda: settings
    app.include_router(health.router, prefix="/api")
    app.include_router(data.router, prefix="/api")
    app.include_router(metrics.router, prefix="/api")
    app.include_router(scenario.router, prefix="/api")
    app.include_router(vault.router, prefix="/api")
    app.include_router(chat.router, prefix="/api")
    app.include_router(conversation.router, prefix="/api")
    app.include_router(settings_api.router, prefix="/api")
    app.include_router(ai_model.router, prefix="/api")
    app.include_router(ai_models.router, prefix="/api")
    app.include_router(priorities.router, prefix="/api")
    app.include_router(profile_api.router, prefix="/api")
    app.include_router(voice_api.router)
    _add_error_handlers(app)
    return app


def _add_error_handlers(app: FastAPI) -> None:
    """Engine errors become clear JSON errors instead of 500s."""

    def handler(status: int):  # type: ignore[no-untyped-def]
        async def handle(_: Request, exc: Exception) -> JSONResponse:
            body: dict[str, object] = {"detail": str(exc)}
            if isinstance(exc, IngestError) and exc.errors:
                body["errors"] = exc.errors
            return JSONResponse(status_code=status, content=body)

        return handle

    app.add_exception_handler(NoDataError, handler(409))
    app.add_exception_handler(IngestError, handler(422))
    app.add_exception_handler(MetricError, handler(422))
    app.add_exception_handler(SqlGuardError, handler(400))
    app.add_exception_handler(CalibrationError, handler(422))
    app.add_exception_handler(VaultPathError, handler(400))
    app.add_exception_handler(NoteNotFoundError, handler(404))
    app.add_exception_handler(NoteExistsError, handler(409))
    app.add_exception_handler(VaultError, handler(422))
