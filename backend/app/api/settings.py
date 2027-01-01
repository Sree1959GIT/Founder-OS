"""`/api/settings`: what the Settings panel can change while the app runs. Never a key: those stay in `.env`.

Choices are saved to `<data>/<workspace>/ui_settings.json` and win over `.env` until they are changed again. Keys, and
which providers have one, are only ever read: this API reports `configured: true/false` and nothing else about a key.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from loguru import logger
from pydantic import BaseModel, Field

from app.agents.registry import REGISTRY
from app.agents.setup import build_decisions
from app.config import DeepProvider, Settings
from app.llm.ai_model import CONSERVATIVE_PRICE, AIModelStore, SecretBox, build_provider, preset_for
from app.llm.base import LLMProvider
from app.llm.local_openai import local_badge
from app.llm.model_list import ModelListData, ModelListStore, ModelPool, build_pool
from app.llm.router import build_cloud_provider, build_routes

router = APIRouter(tags=["settings"])

FILE_NAME = "ui_settings.json"
PRIVACY_NOTE = (
    "Local by default: your numbers, notes and customers stay on this PC. A cloud agent runs only when cloud is on, "
    "its provider has a key and the monthly cap allows it, and every cloud payload goes through the privacy filter: "
    "no raw financial rows, and customer and person names replaced by stand-ins. Agents marked local never use the "
    "cloud. Keys are kept encrypted or in .env and are never shown here."
)


class SettingsUpdate(BaseModel):
    """Only what is sent changes."""

    cloud_allowed: bool | None = None
    deep_provider: DeepProvider | None = None
    agent_models: dict[str, str] | None = Field(None, description='Agent type -> "provider" or "provider:model"')
    cloud_monthly_cap_usd: float | None = Field(None, ge=0, le=100_000)
    team_approval: Literal["always", "cloud_only", "never"] | None = None
    max_local_agents: int | None = Field(None, ge=1, le=16)
    max_cloud_agents: int | None = Field(None, ge=1, le=32)
    # Founder F12: the member's currency for costs and the cap (the cap is still stored in USD).
    member_currency: str | None = Field(None, pattern=r"^[A-Z]{3}$")


def _file(settings: Settings) -> Path:
    return settings.workspace_data_dir() / FILE_NAME


def _load(settings: Settings) -> dict[str, Any]:
    path = _file(settings)
    if not path.exists():
        return {}
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        return SettingsUpdate(**saved).model_dump(mode="json", exclude_none=True)
    except (OSError, ValueError) as exc:  # a damaged file must not stop the app: the safe `.env` values stand
        logger.warning("Ignoring {}: {}", path, exc)
        return {}


def apply_saved(app: Any, settings: Settings) -> None:
    """At startup, after the agent stack is built."""
    _apply(app, settings, _load(settings))


def _apply(app: Any, settings: Settings, choices: dict[str, Any]) -> Settings:
    update = {**choices}
    if "deep_provider" in update:
        update["deep_provider"] = DeepProvider(update["deep_provider"])
    listed = ModelListStore(settings.workspace_data_dir()).load()
    if listed.rows:
        # F142 (8 Dec): with a list of models, its "Local only" switch is the one switch for cloud (the old "Allow
        # cloud agents" choice, or a key parked on Qwen on the M7a card, no longer says "Local only" on its own).
        update["cloud_allowed"] = not listed.local_only
    effective = settings.model_copy(update=update)
    orchestrator = app.state.orchestrator
    llm = orchestrator.router
    llm.cloud_allowed = effective.cloud_allowed
    llm.cloud = build_cloud_provider(effective)
    chosen, member_model = ai_model_provider(effective)
    if chosen:  # the AI model card decides the deep-work model; per-agent routes below still apply
        llm.cloud = member_model
    llm.routes = build_routes(effective)
    # M7h-lite: the member's list of models, in order, before the local model. Cooling and failed states survive a
    # settings change (they are kept on the router's old pool).
    secret = settings.founderos_secret_key
    llm.pool = build_pool(
        effective.workspace_data_dir(),
        secret.get_secret_value() if secret is not None else None,
        timeout_s=effective.llm_timeout_s,
        states=llm.pool.states if llm.pool is not None else None,
    )
    if llm.pool is not None:  # F143: a retired model is re-picked from the provider's live list, never "Key failed"
        from app.api.ai_models import save_row, start_repick

        llm.pool.on_model_gone = lambda row: start_repick(app, row)
        llm.pool.on_row_changed = lambda row: save_row(app, row)  # F151: a pending row that answered (or refused)
    if llm.pool is not None:  # the first ready row stands for "the cloud model" where one is named (notices)
        llm.cloud = next((llm.pool.providers.get(r.id) for r in llm.pool.ready()), None)
    if llm.ledger is not None:
        llm.ledger.monthly_cap_usd = effective.cloud_monthly_cap_usd
        if member_model is not None and member_model.model not in llm.ledger.prices:
            llm.ledger.prices[member_model.model] = CONSERVATIVE_PRICE  # the cap still counts it (PRD §12, M7a)
        for provider in llm.pool.providers.values() if llm.pool is not None else []:
            if provider is not None and provider.model not in llm.ledger.prices:
                # item 8: every cloud row has a price the cap counts (the conservative one when it is not known)
                llm.ledger.prices[provider.model] = CONSERVATIVE_PRICE
    orchestrator.approval_policy = effective.team_approval
    if effective.decision_provider == "jev":  # a cloud service: "cloud off" must mean nothing leaves the PC
        orchestrator.decisions = build_decisions(effective, llm)
    if orchestrator.max_local != effective.max_local_agents:
        orchestrator.max_local, orchestrator.local_slots = (
            effective.max_local_agents,
            asyncio.Semaphore(effective.max_local_agents),
        )
    if orchestrator.max_cloud != effective.max_cloud_agents:
        orchestrator.max_cloud, orchestrator.cloud_slots = (
            effective.max_cloud_agents,
            asyncio.Semaphore(effective.max_cloud_agents),
        )
    app.state.effective_settings = effective
    return effective


def ai_model_provider(settings: Settings) -> tuple[bool, LLMProvider | None]:
    """(chosen, provider) from the workspace's AI model card. Not chosen: `.env` decides, as before M7a.

    Chosen with Qwen, or a saved key that can no longer be read (the server secret changed): (True, None), so the
    deep-work agents use Qwen rather than an `.env` provider the member did not pick.
    """
    choice = AIModelStore(settings.workspace_data_dir()).load()
    if choice is None:
        return False, None
    if not choice.active or not choice.has_key:
        return True, None
    key = SecretBox.from_settings(settings).decrypt(choice.key_token)
    if key is None:
        logger.warning("The saved AI model key cannot be read (the server secret changed?); using Qwen")
        return True, None
    try:
        preset = preset_for(choice.preset)
        return True, build_provider(
            preset, choice.model, key, base_url=choice.base_url, timeout_s=settings.llm_timeout_s
        )
    except ValueError as exc:
        logger.warning("Ignoring the saved AI model: {}", exc)
        return True, None


def _listed_in_use(data: ModelListData, pool: ModelPool | None) -> dict[str, Any] | None:
    """F142: what the header and Home name, from the list. None means Local only: the switch is on, or no cloud row
    is usable (all off or with a failed key). While the usable rows are only cooling, Qwen answers for now and the
    first row's return time is named, never "Local only"."""
    if data.local_only:
        return None
    rows = [r for r in data.rows if r.enabled]
    if pool is not None:
        status = {r.id: pool.status(r) for r in rows}
        ready = [r for r in rows if status[r.id] == "ready"]
        waiting = [r for r in rows if status[r.id] in ("cooling", "pending")]
    else:
        ready, waiting = rows, []
    if ready:
        row = ready[0]
        label = _label_of(row.preset)
        return {"preset": row.preset, "label": label, "model": row.model, "text": f"{label} · {row.model}"}
    if waiting:
        row = waiting[0]
        state = pool.state(row.id) if pool is not None else None
        back = (
            datetime.fromtimestamp(state.cooling_until).strftime("%H:%M")
            if state is not None and state.cooling_until
            else ""
        )
        label = _label_of(row.preset)
        text = f"Qwen for now · {label} back at {back}" if back else f"Qwen for now · {label} not checked yet"
        return {"preset": "qwen_local", "label": "Qwen", "model": row.model, "text": text, "cooling": True}
    return None


def with_local_agents(in_use: dict[str, Any] | None, router: Any) -> dict[str, Any] | None:
    """F166 (fix round 9): the header, the badge and the spoken line agree. While the Advisor is on the cloud model
    and some agents fell to the local model, the header says so: "Groq · openai/gpt-oss-120b · Market Scout on
    local"."""
    on_local = local_badge(getattr(router, "local", None))
    capped = router.cloud_capped() if in_use and router is not None and hasattr(router, "cloud_capped") else None
    if capped:
        # B3-fix2 item 22: the monthly cap stops the cloud: the header says Local, never the cloud row
        model = getattr(getattr(router, "local", None), "model", "") or "Qwen"
        return {"preset": "qwen_local", "label": "Local", "model": model, "cooling": True, "local": True,
                "text": f"{on_local} · cloud limit reached this month", "capped": True}  # fmt: skip
    if in_use and router is not None and getattr(router, "stay_local", False) is True:
        # F176 (fix round 11): the meeting runs on the local model (the owner asked, or a limit with no list): the
        # header says Local, never the cloud row.
        model = getattr(getattr(router, "local", None), "model", "") or "Qwen"
        return {"preset": "qwen_local", "label": "Local", "model": model, "text": on_local,
                "cooling": True, "local": True}  # fmt: skip
    if not in_use or in_use.get("cooling") or router is None:
        return in_use
    import time

    from app.conversation.agree import name_of

    now = time.time()
    local = {a: until for a, until in dict(getattr(router, "local_agents", {}) or {}).items() if until > now}
    if hasattr(router, "local_agents"):
        router.local_agents = local
    if not local:
        return in_use
    names = [name_of(a) for a in local]
    who = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
    return {**in_use, "text": f"{in_use['text']} · {who} on local", "local_agents": list(local)}


def _label_of(preset_id: str) -> str:
    try:
        return preset_for(preset_id).label
    except ValueError:
        return preset_id


def ai_model_in_use(settings: Settings, pool: ModelPool | None = None) -> dict[str, Any] | None:
    """Founder F6: the verified AI model card choice in use for the deep-work agents, or None (Qwen / `.env`).

    The top bar, the Cloud section and "Default" in Provider per agent show this, e.g. "Gemini · gemini-3.8-flash
    (from AI model)", instead of the `.env` providers' "no key". M7h-lite (F142): with a list of models, the list."""
    listed = ModelListStore(settings.workspace_data_dir()).load()
    if listed.rows:
        return _listed_in_use(listed, pool)
    choice = AIModelStore(settings.workspace_data_dir()).load()
    if choice is None or not choice.active or not choice.has_key or choice.verified_at is None:
        return None
    if SecretBox.from_settings(settings).decrypt(choice.key_token) is None:
        return None
    try:
        preset = preset_for(choice.preset)
    except ValueError:
        return None
    return {
        "preset": preset.id,
        "label": preset.label,
        "model": choice.model,
        "text": f"{preset.label} · {choice.model} (from AI model)",
    }


def cloud_usable(settings: Settings, pool: ModelPool | None = None) -> bool:
    """A key that can be used: a verified AI model card key, or a `.env` provider key while the card was never used.

    Founder F4b: once the card has a choice (Qwen, or a removed key) the router no longer uses `.env` keys, so they
    cannot make cloud work either."""
    listed = ModelListStore(settings.workspace_data_dir()).load()
    if listed.rows:  # M7h-lite (F142): a row that is on, not refused, whatever the Local only switch says
        states = pool.states if pool is not None else {}
        return any(r.enabled and not (states.get(r.id) and states[r.id].failed) for r in listed.rows)
    if ai_model_in_use(settings) is not None:
        return True
    if AIModelStore(settings.workspace_data_dir()).load() is not None:
        return False
    return any(settings.provider_configured(p) for p in DeepProvider if p is not DeepProvider.OLLAMA)


def save_choices(app: Any, update: dict[str, Any]) -> Settings:
    """Merge `update` into `ui_settings.json`, write it atomically and apply it to the running app."""
    base: Settings = app.state.base_settings
    choices = {**_load(base), **update}
    effective = _apply(app, base, choices)
    path = _file(base)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(choices, indent=2), encoding="utf-8")
    temporary.replace(path)
    return effective


def reapply(app: Any) -> Settings:
    """Apply the saved choices again (after the AI model card changed what the deep-work agents use)."""
    base: Settings = app.state.base_settings
    return _apply(app, base, _load(base))


def _current(request: Request) -> Settings:
    return getattr(request.app.state, "effective_settings", request.app.state.base_settings)


def _usd_info(asked: str) -> dict[str, Any]:
    return {"asked": asked or "USD", "currency": "USD", "symbol": "$", "rate": 1.0, "as_of": None, "source": ""}


def _view(request: Request) -> dict[str, Any]:
    settings = _current(request)
    fx = getattr(request.app.state, "fx", None)
    llm = request.app.state.orchestrator.router
    ledger = llm.ledger.summary() if llm.ledger is not None else {}
    return {
        "cloud_allowed": settings.cloud_allowed,
        "deep_provider": settings.deep_provider.value,
        "agent_models": settings.agent_models,
        "cloud_monthly_cap_usd": settings.cloud_monthly_cap_usd,
        "team_approval": settings.team_approval,
        "max_local_agents": settings.max_local_agents,
        "max_cloud_agents": settings.max_cloud_agents,
        "providers": [
            {"name": provider.value, "configured": settings.provider_configured(provider)} for provider in DeepProvider
        ],
        "agents": [
            {"type": spec.name, "title": spec.title, "privacy": spec.privacy, "job": spec.job}
            for spec in REGISTRY.values()
        ],
        "spend": ledger,
        "ai_model": with_local_agents(ai_model_in_use(settings, llm.pool), llm),
        "cloud_usable": cloud_usable(settings, llm.pool),
        "member_currency": settings.member_currency,
        # Founder F12: the member's currency and today's rate (US dollars when there is none). The cap stays in USD.
        "fx": fx.info(settings.member_currency) if fx is not None else _usd_info(settings.member_currency),
        "privacy_note": PRIVACY_NOTE,
        "overrides": overrides(request),
        **_model_mode(request),
    }


def overrides(request: Request) -> dict[str, Any]:
    """B3-fix2 item 23 (15 Dec: CLOUD_MONTHLY_CAP_USD=30 in .env changed nothing, the cap saved in Settings won
    silently): each value saved in Settings that differs from `.env`, with the `.env` value it overrides."""
    base: Settings = request.app.state.base_settings
    out: dict[str, Any] = {}
    for key, value in _load(base).items():
        env = getattr(base, key, None)
        env = env.value if hasattr(env, "value") else env
        if key == "cloud_allowed" and ModelListStore(base.workspace_data_dir()).load().rows:
            continue  # the list of models' own "Local only" switch, not a saved choice against `.env`
        if env != value:
            out[key] = env
    return out


def _model_mode(request: Request) -> dict[str, Any]:
    """B1e item 5: the owner's model choice as it is now (Local only / Cloud only), and whether Cloud can be chosen."""
    manager = getattr(request.app.state, "conversation", None)
    if manager is None:
        return {"model_mode": "local", "cloud_possible": False}
    return {"model_mode": manager.model_mode, "cloud_possible": manager.cloud_possible()}


class ModelModeUpdate(BaseModel):
    mode: Literal["local", "cloud"]


@router.put("/settings/model-mode")
async def update_model_mode(body: ModelModeUpdate, request: Request) -> dict[str, Any]:
    """B1e item 5: Settings, "Local only / Cloud only": applied at once (no restart); the header follows on its next
    read of the health. The voice's "switch to the cloud model" makes the same switch."""
    manager = request.app.state.conversation
    applied, line = manager.set_model_mode(body.mode)
    if not applied:
        raise HTTPException(409, line)
    return {**_view(request), "line": line}


@router.get("/settings")
async def get_settings_view(request: Request) -> dict[str, Any]:
    return _view(request)


@router.put("/settings")
async def update_settings(body: SettingsUpdate, request: Request) -> dict[str, Any]:
    # Founder F4: only a passing, saved key may turn cloud on. With none, nothing could leave this PC anyway.
    if body.cloud_allowed and not _current(request).cloud_allowed and not cloud_usable(_current(request)):
        raise HTTPException(
            422, "Test and save a key in the AI model card first: only a key that passed its test can turn cloud on."
        )
    if body.cloud_allowed is not None:
        store = ModelListStore(_current(request).workspace_data_dir())
        listed = store.load()
        if listed.rows and listed.local_only == body.cloud_allowed:
            listed.local_only = not body.cloud_allowed  # F142: "Allow cloud agents" and "Local only" are one switch
            store.save(listed)
    save_choices(request.app, body.model_dump(mode="json", exclude_none=True))
    return _view(request)
