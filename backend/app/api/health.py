"""`GET /api/health`: backend liveness plus the status of every external dependency."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from enum import StrEnum

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app import __version__
from app.api.settings import ai_model_in_use, cloud_usable, with_local_agents
from app.conversation import basic_mode
from app.deps import ProbesDep, SettingsDep
from app.llm.local_health import LocalState
from app.llm.local_openai import LocalOpenAIProvider
from app.llm.model_list import ModelListStore
from app.probes import DependencyState, DependencyStatus, run_probes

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
    mode: str = ""  # B4b (7.6): "Basic mode · no chat model" while no chat model answers, else ""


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


@router.get("/health", response_model=HealthResponse)
async def health(request: Request, settings: SettingsDep, probes: ProbesDep) -> HealthResponse:
    """Always answers 200 while the backend is up; problems are reported per dependency (PRD R3)."""
    dependencies = await run_probes(probes, timeout_s=settings.health_probe_timeout_s + 1.0)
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

    local = getattr(getattr(orchestrator, "router", None), "local", None)
    if isinstance(local, LocalOpenAIProvider):
        for dependency in dependencies:  # "it answers" is not "it is ready": warming up and slow are said (B4a)
            if dependency.name == "strata" and dependency.state is DependencyState.OK:
                if local.health.state is not LocalState.READY:
                    dependency.state = DependencyState.DEGRADED
                dependency.detail += f" ({local.health.state.value.replace('_', ' ')}: {local.health.detail})"
    local_model = (
        LocalModelView(
            provider=local.name,
            model=local.model,
            label=local.label,
            state=local.health.state.value,
            text=local.badge,
            detail=local.health.detail,
        )
        if isinstance(local, LocalOpenAIProvider)
        else None
    )
    conversation = getattr(request.app.state, "conversation", None)
    return HealthResponse(
        local_model=local_model,
        mode=basic_mode.BADGE if getattr(conversation, "basic_badge", False) is True else "",
        status=overall_status(dependencies),
        version=__version__,
        workspace_id=settings.workspace_id,
        currency=settings.currency,
        checked_at=datetime.now(UTC),
        dependencies=dependencies,
    )
