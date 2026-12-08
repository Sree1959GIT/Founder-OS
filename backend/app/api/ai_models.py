"""`/api/settings/ai-models`: M7h-lite, the member's list of AI models (Settings → AI model).

- `GET` the list: each row's provider, model, the key's last 3 characters only, its status (Ready, Cooling until
  hh:mm, Key failed: reason, Off), and Local (Qwen on our server) always last.
- `POST /add` tests the key (the same test as the M7a card: the key's model list, then one tiny request) and adds the
  row only when it passed; otherwise nothing is stored and the answer is one plain line. One row at a time; the same
  provider may be added several times.
- `PATCH /rows/{id}` switches a row on or off (on again clears a failed key or a cooling), `DELETE /rows/{id}` removes
  it, `POST /order` sets the order (Local stays last: it is never in the list), `POST /options` sets the mode
  ("fallback" or "share") and "Local only".

A key never comes back in a response and never reaches a log.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from loguru import logger
from pydantic import BaseModel, Field, SecretStr

from app.api.ai_model import _KEY_PROBLEMS, _internet_ok, _try_models
from app.api.settings import reapply, save_choices
from app.config import Settings
from app.llm.ai_model import (
    CONSERVATIVE_PRICE,
    SecretBox,
    check_base_url,
    explain_failure,
    list_models,
    pick_models,
    preset_for,
    retry_when_busy,
)
from app.llm.base import LLMError
from app.llm.costs import DEFAULT_PRICES
from app.llm.model_list import ModelListStore, ModelPool, ModelRow, RowState, last3
from app.llm.presets import PRESETS, default_model

router = APIRouter(prefix="/settings/ai-models", tags=["settings"])

# Item 1: the providers in the "Add a model" row, in this order.
PROVIDERS: list[tuple[str, str]] = [
    ("groq", "Groq"),
    ("gemini", "Gemini"),
    ("openrouter", "OpenRouter"),
    ("openai", "OpenAI"),
    ("claude", "Anthropic"),
    ("custom", "Other OpenAI-compatible"),
]
STATUS_TEXT = {"ready": "Ready", "off": "Off"}


class AddRequest(BaseModel):
    preset: str = Field(..., max_length=50)
    model: str = Field("", max_length=200)  # empty: the best model the key can use
    base_url: str = Field("", max_length=500)
    api_key: SecretStr = Field(default_factory=lambda: SecretStr(""))


class RowUpdate(BaseModel):
    enabled: bool


class OrderRequest(BaseModel):
    ids: list[str]


class OptionsRequest(BaseModel):
    mode: Literal["fallback", "share"] | None = None
    local_only: bool | None = None


def _settings(request: Request) -> Settings:
    return request.app.state.base_settings  # type: ignore[no-any-return]


def _store(request: Request) -> ModelListStore:
    return ModelListStore(_settings(request).workspace_data_dir())


def _label(preset: str) -> str:
    return dict(PROVIDERS).get(preset) or (PRESETS[preset].label if preset in PRESETS else preset)


def _prices(request: Request) -> dict[str, tuple[float, float]]:
    ledger = request.app.state.orchestrator.router.ledger
    return ledger.prices if ledger is not None else dict(DEFAULT_PRICES)


def view(request: Request) -> dict[str, Any]:
    settings = _settings(request)
    data = _store(request).load()
    pool: ModelPool | None = request.app.state.orchestrator.router.pool
    states = pool.states if pool is not None else {}
    live = ModelPool(data, pool.providers if pool is not None else {}, states=states)
    prices = _prices(request)
    rows = []
    for row in data.rows:
        state = states.get(row.id, RowState())
        status = live.status(row) if pool is not None else ("off" if not row.enabled or data.local_only else "ready")
        text = STATUS_TEXT.get(status, "")
        if status == "failed":
            text = state.failed or "Key failed: it can no longer be read (enter it again)"
        elif status == "cooling":
            text = "Cooling until " + datetime.fromtimestamp(state.cooling_until).strftime("%H:%M")
        price = prices.get(row.model)
        rows.append(
            {
                "id": row.id,
                "preset": row.preset,
                "provider": _label(row.preset),
                "model": row.model,
                "key": row.key_last3,
                "enabled": row.enabled,
                "status": status,
                "status_text": text,
                "cooling_until": state.cooling_until if status == "cooling" else None,
                "price_known": price is not None and price != CONSERVATIVE_PRICE,
            }
        )
    box = SecretBox.from_settings(settings)
    models_of = {p: [r.model for r in data.rows if r.preset == p] for p, _ in PROVIDERS}
    return {
        "rows": rows,
        "local": {
            "provider": "Local",
            "model": settings.ollama_chat_model,
            "title": "Qwen on our server",
            "status": "ready",
            "status_text": "Ready",
        },
        "mode": data.mode,
        "local_only": data.local_only or not data.rows,
        "secret_ready": box.ready,
        "secret_problem": box.problem,
        "providers": [
            {
                "id": preset_id,
                "label": label,
                "custom_base_url": PRESETS[preset_id].custom_base_url,
                "key_hint": PRESETS[preset_id].key_hint,
                "models": list(
                    dict.fromkeys(m for m in [default_model(PRESETS[preset_id], settings), *models_of[preset_id]] if m)
                ),
            }
            for preset_id, label in PROVIDERS
        ],
    }


def _changed(request: Request) -> dict[str, Any]:
    reapply(request.app)
    return view(request)


@router.get("")
async def get_models(request: Request) -> dict[str, Any]:
    return view(request)


def _fail(request: Request, code: str, message: str | None) -> dict[str, Any]:
    return {"ok": False, "code": code, "message": message, "view": view(request)}


@router.post("/add")
async def add_model(body: AddRequest, request: Request) -> dict[str, Any]:
    """Item 1: the key is tested first; only a key that answered is added (else one plain reason, nothing kept)."""
    settings = _settings(request)
    if body.preset not in dict(PROVIDERS):
        raise HTTPException(422, f"Unknown provider {body.preset!r}.")
    preset = preset_for(body.preset)
    key = body.api_key.get_secret_value().strip()
    if not key:
        return _fail(request, "missing", "Paste the API key first.")
    if len(key) > 500 or any(ch.isspace() for ch in key):
        return _fail(request, "wrong_key", "That does not look like an API key: copy it again.")
    box = SecretBox.from_settings(settings)
    if not box.ready:
        return _fail(request, "no_secret", box.problem)
    base_url = ""
    if preset.custom_base_url:
        try:
            base_url = await check_base_url(body.base_url, allow_private=settings.ai_model_allow_private_urls)
        except ValueError as exc:
            return _fail(request, "bad_url", str(exc))
    timeout = settings.ai_model_test_timeout_s
    deadline = asyncio.get_running_loop().time() + timeout
    retries = settings.ai_model_busy_retries
    key_ok = False
    try:

        async def listing(left: float) -> Any:
            return await asyncio.wait_for(list_models(preset, key, base_url=base_url, timeout_s=left), timeout=left)

        listed, created = await retry_when_busy(listing, deadline, retries)
        key_ok = True
    except (LLMError, TimeoutError) as exc:
        code, message = explain_failure(
            exc, _label(preset.id), body.model.strip(), timeout, internet_ok=await _internet_ok(exc, preset)
        )
        if isinstance(exc, TimeoutError) or getattr(exc, "network", False) or code in _KEY_PROBLEMS:
            logger.info("AI models: adding {} failed: {}", preset.id, code)  # the reason only, never the key
            return _fail(request, code, message)
        listed, created = [], {}
    ranked = pick_models(listed, settings.ai_model_preferences.get(preset.id, []), created)
    explicit = body.model.strip()
    candidates = [explicit] if explicit else [m.id for m in ranked[:3]] or [default_model(preset, settings)]
    candidates = [c for c in candidates if c]
    if not candidates:
        return _fail(request, "missing", "This server did not list its models: choose or type the model name.")
    model, failure = await _try_models(preset, key, base_url, candidates, deadline, timeout, retries, key_ok=key_ok)
    if failure is not None:
        logger.info("AI models: adding {} failed: {}", preset.id, failure[0])
        return _fail(request, failure[0], failure[1])
    store = _store(request)
    data = store.load()
    data.rows.append(
        ModelRow(
            preset=preset.id,
            model=model,
            base_url=base_url,
            key_token=box.encrypt(key),
            key_last3=last3(key),
            verified_at=datetime.now(UTC),
        )
    )
    if len(data.rows) == 1:
        data.local_only = False  # the first key is the member's choice to use it
    store.save(data)
    save_choices(request.app, {"cloud_allowed": True})
    logger.info("AI models: added {} {} as row {}", preset.id, model, len(data.rows))
    return {"ok": True, "code": "ok", "message": f"{_label(preset.id)} · {model} · key verified", "view": view(request)}


def _row(data: Any, row_id: str) -> ModelRow:
    row = next((r for r in data.rows if r.id == row_id), None)
    if row is None:
        raise HTTPException(404, "No such model in the list (Local cannot be changed).")
    return row  # type: ignore[no-any-return]


@router.patch("/rows/{row_id}")
async def update_row(row_id: str, body: RowUpdate, request: Request) -> dict[str, Any]:
    store = _store(request)
    data = store.load()
    _row(data, row_id).enabled = body.enabled
    store.save(data)
    pool = request.app.state.orchestrator.router.pool
    if body.enabled and pool is not None:
        pool.states.pop(row_id, None)  # switched on again: a failed key or a cooling is tried afresh
    return _changed(request)


@router.delete("/rows/{row_id}")
async def delete_row(row_id: str, request: Request) -> dict[str, Any]:
    store = _store(request)
    data = store.load()
    data.rows.remove(_row(data, row_id))
    store.save(data)
    logger.info("AI models: a row was removed ({} left)", len(data.rows))
    if not data.rows:
        # As the M7a card's Remove key (founder F4b): no key left, so cloud is off (saved) and Local answers.
        save_choices(request.app, {"cloud_allowed": False})
        return view(request)
    return _changed(request)


@router.post("/order")
async def set_order(body: OrderRequest, request: Request) -> dict[str, Any]:
    store = _store(request)
    data = store.load()
    if sorted(body.ids) != sorted(r.id for r in data.rows):
        raise HTTPException(422, "The order must list every model once (Local always stays last).")
    by_id = {r.id: r for r in data.rows}
    data.rows = [by_id[i] for i in body.ids]
    store.save(data)
    return _changed(request)


@router.post("/options")
async def set_options(body: OptionsRequest, request: Request) -> dict[str, Any]:
    store = _store(request)
    data = store.load()
    if body.mode is not None:
        data.mode = body.mode
    if body.local_only is not None:
        data.local_only = body.local_only
    store.save(data)
    return _changed(request)
