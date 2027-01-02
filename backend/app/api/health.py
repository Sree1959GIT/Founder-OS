"""`GET /api/health`: backend liveness plus the status of every external dependency."""

from __future__ import annotations

import threading
import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app import __version__
from app.api.settings import ai_model_in_use, cloud_usable, with_local_agents
from app.config import Settings
from app.conversation import basic_mode
from app.deps import ProbesDep, SettingsDep, watched_model
from app.llm.local_health import ANSWERING, NOT_CHECKED, LocalState
from app.llm.local_openai import LocalOpenAIProvider
from app.llm.model_list import ModelListStore
from app.llm.router import LLMRouter
from app.probes import DependencyState, DependencyStatus, ProbeBoard
from app.voice.gpu_memory import GpuWatch
from app.voice.service import VoiceService

router = APIRouter(tags=["health"])


class OverallStatus(StrEnum):
    OK = "ok"
    DEGRADED = "degraded"


# M7g-2b (F43): new each time the backend starts, so an open tab can tell it restarted and reload its meeting.
BOOT_ID = uuid.uuid4().hex[:12]


class LocalModelView(BaseModel):
    provider: str
    model: str
    label: str
    state: str
    text: str
    detail: str


class ModelNotice(BaseModel):
    kind: Literal["wait_for_voice", "start_strata", "restart_strata"]
    text: str


class HealthResponse(BaseModel):
    status: OverallStatus
    version: str
    workspace_id: str
    currency: str
    checked_at: datetime
    dependencies: list[DependencyStatus]
    boot: str = BOOT_ID
    # B4a: Strata as the chat model: its badge ("Local · Qwen4", "Local · warming up"). None with Ollama.
    local_model: LocalModelView | None = None
    notice: ModelNotice | None = None  # B4-fix1 F2, F3: what to do about Strata now
    chat_on_this_pc: bool = False  # B4-fix2 F17: the chat model shares this PC's graphics card with the page
    gpu_warning: str = ""  # B4-fix3 F29: the card is nearly full, whose memory grew and what to do about it, else ""
    mode: str = ""  # B4b (7.6): "Basic mode · no chat model" while no chat model answers, else ""


def strata_notice(
    local: LocalOpenAIProvider | None, voice: VoiceService | None, settings: Settings
) -> ModelNotice | None:
    """B4-fix1 F2, F3: the launcher's last lines are easy to miss, so the app says when Strata can start, and that a
    Strata that came first (it takes the GPU memory that is free) makes the voice slow until it is started again."""
    if local is None:
        return None
    health = local.health
    if health.state is LocalState.OFF:
        if health.detail == NOT_CHECKED:
            return None
        if voice is not None and not voice.settled():
            return ModelNotice(kind="wait_for_voice", text="The voice models are loading. Start Strata after them.")
        ready = "The voice models are ready. " if voice is not None and settings.voice_enabled else ""
        if settings.strata_start_command.strip():
            text = f"{ready}Strata is starting. If its window does not open, start it yourself."
        else:
            text = f"{ready}Now start Strata with {local.model}."
        return ModelNotice(kind="start_strata", text=text)
    loaded_first = health.before_voice and health.state in ANSWERING  # B4-fix7 F50: it has answered, so it is loaded
    if loaded_first and voice is not None and voice.uses_gpu():
        return ModelNotice(
            kind="restart_strata",
            text=f"{local.model} was loaded in Strata before FounderOS and took the GPU memory first, so voice will be "
            "slow. "
            "Close Strata and start it again, with FounderOS open.",
        )
    return None


GPU_FULL = "Graphics memory nearly full; restart FounderOS"
GPU_OTHER = "Graphics memory nearly full; close other apps that use the graphics card"
OTHERS_GREW_GB = 1.0


def _card(dependencies: list[DependencyStatus]) -> tuple[float, float] | None:
    """The graphics memory in use and in all, by every program together. None: no NVIDIA card."""
    for dep in dependencies:
        used, total = dep.info.get("vram_used_gb"), dep.info.get("vram_total_gb")
        if dep.name == "gpu" and isinstance(used, int | float) and isinstance(total, int | float):
            return float(used), float(total)
    return None


def gpu_warning(
    dependencies: list[DependencyStatus], low_free_gb: float, watch: GpuWatch, others_at_start: float | None = None
) -> str:
    """B4-fix3 F29: with the card nearly full the chat model slows down two to three times, and nothing said why.
    B4-fix6 F49: a full card alone is no fault (the chat model fills it by design). FounderOS is to be restarted only
    when its own memory grew; when it is flat and the other programs take clearly more than `others_at_start` (what
    they held once the chat model was ready), the advice is about them."""
    card = _card(dependencies)
    if card is None or card[1] - card[0] >= low_free_gb:
        return ""
    if watch.grew:
        return GPU_FULL
    if (
        others_at_start is not None
        and watch.now is not None
        and card[0] - watch.now - others_at_start >= OTHERS_GREW_GB
    ):
        return GPU_OTHER
    return ""


def _gpu_warning(state: Any, dependencies: list[DependencyStatus], low_free_gb: float, ready: bool) -> str:
    """Reads FounderOS's own share in the background (never in the way of the answer) and judges by the last reading."""
    card = _card(dependencies)
    if card is None:
        return ""
    if not hasattr(state, "gpu_watch"):
        state.gpu_watch, state.gpu_others = GpuWatch(), None
    watch: GpuWatch = state.gpu_watch
    threading.Thread(target=watch.refresh, name="gpu-watch", daemon=True).start()
    if state.gpu_others is None and ready and watch.lowest is not None and watch.now is not None:
        state.gpu_others = card[0] - watch.now
    return gpu_warning(dependencies, low_free_gb, watch, state.gpu_others)


def overall_status(dependencies: list[DependencyStatus]) -> OverallStatus:
    """Degraded when any required dependency is not OK, or any optional one is degraded or down.

    `not_configured` on an optional dependency (e.g. cloud switched off) is a normal state, not a problem.
    """
    for dep in dependencies:
        if dep.required and dep.state is not DependencyState.OK:
            return OverallStatus.DEGRADED
        if not dep.required and dep.state in (DependencyState.DEGRADED, DependencyState.UNAVAILABLE):
            return OverallStatus.DEGRADED
    return OverallStatus.OK


def _chat_on_this_pc(router_: LLMRouter | None) -> bool:
    """B4-fix2 F17: does the Advisor answer on this PC's graphics card? With the cloud's cap reached: the local model
    (asked before the chain, which would log the skipped cloud model at every poll)."""
    if router_ is None:
        return False
    local = router_.cloud_capped() is not None
    return (router_.local if local else router_.primary("cloud_allowed", agent_type="advisor")).on_this_pc


@router.get("/live")
async def live() -> dict[str, bool]:
    """B4-fix1 F1: the backend listens. The launcher waits for this and for no other service."""
    return {"ok": True}


@router.get("/health", response_model=HealthResponse)
async def health(request: Request, settings: SettingsDep, probes: ProbesDep) -> HealthResponse:
    """Always answers 200 while the backend is up; problems are reported per dependency (PRD R3)."""
    state = request.app.state
    if not hasattr(state, "probe_board"):
        state.probe_board = ProbeBoard()
    dependencies = await state.probe_board.read(probes, timeout_s=settings.health_probe_timeout_s + 1.0)
    orchestrator = getattr(request.app.state, "orchestrator", None)
    for dependency in dependencies:  # Settings can change this while the app runs: the badge must show what is true
        if dependency.name == "cloud" and orchestrator is not None:
            allowed = bool(orchestrator.router.cloud_allowed)
            dependency.info["cloud_allowed"] = allowed
            keys = any(bool(v) for v in dict(dependency.info.get("configured") or {}).values())
            # Founder F6: a verified AI model card key is a key, and it is what the deep-work agents use.
            current = getattr(request.app.state, "effective_settings", settings)
            pool = orchestrator.router.pool
            in_use = with_local_agents(ai_model_in_use(current, pool), orchestrator.router)
            dependency.info["ai_model"] = in_use
            if ModelListStore(current.workspace_data_dir()).load().rows:
                # F142: with a list of models, the list says whether a cloud row can be used (not `.env` keys)
                keys = cloud_usable(current, pool) and in_use is not None
            else:
                keys = keys or in_use is not None
            dependency.info["cloud_usable"] = allowed and keys
            if allowed and in_use is not None:
                dependency.state = DependencyState.OK
                dependency.detail = f"Deep-work agents use {in_use['text']}"
            # The strip and the privacy badge read the same facts (founder review 35).
            if not allowed:
                dependency.state = DependencyState.NOT_CONFIGURED
                dependency.detail = "Cloud is off; all agents run locally"
            elif not keys:
                dependency.state = DependencyState.DEGRADED
                dependency.detail = "Cloud is allowed, but no provider has a key: every agent runs locally"

    local = watched_model(request)
    local_model = (
        LocalModelView(
            provider=local.name,
            model=local.model,
            label=local.label,
            state=local.health.state.value,
            text=local.badge,
            detail=local.health.detail,
        )
        if local is not None
        else None
    )
    conversation = getattr(request.app.state, "conversation", None)
    router = getattr(orchestrator, "router", None)
    return HealthResponse(
        chat_on_this_pc=_chat_on_this_pc(router),
        local_model=local_model,
        notice=strata_notice(local, getattr(request.app.state, "voice", None), settings),
        gpu_warning=_gpu_warning(
            state, dependencies, settings.gpu_low_free_gb, local is None or local.health.state.value == "ready"
        ),
        mode=basic_mode.BADGE if getattr(conversation, "basic_badge", False) is True else "",
        status=overall_status(dependencies),
        version=__version__,
        workspace_id=settings.workspace_id,
        currency=settings.currency,
        checked_at=datetime.now(UTC),
        dependencies=dependencies,
    )
