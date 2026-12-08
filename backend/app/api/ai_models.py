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
from app.llm.presets import PRESETS, default_model, detect_preset, load_key_shapes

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
STATUS_TEXT = {"ready": "Ready", "off": "Off", "pending": "Not checked yet: provider busy, will retry"}
# F140: only a definite key problem refuses a key; these save the row, checked again in the background.
PENDING_CODES = ("busy", "free_limit", "server_error", "slow", "unreachable")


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
        status = (
            live.status(row)
            if pool is not None
            else "off"
            if not row.enabled or data.local_only
            else "pending"
            if row.pending
            else "ready"
        )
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
        # F139: the provider from the key's prefix (gsk_ Groq, AIza/AQ. Gemini, sk-or- OpenRouter, sk-ant- Anthropic,
        # sk- OpenAI), most specific first, as the M7a card had it
        "key_shapes": [
            {"prefix": s.prefix, "preset": s.preset} for s in load_key_shapes(settings) if s.preset in dict(PROVIDERS)
        ],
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


def _fail(request: Request, code: str, message: str | None, note: str = "") -> dict[str, Any]:
    text = f"{note}. {message}" if note and message else message
    return {"ok": False, "code": code, "message": text, "switched": note or None, "view": view(request)}


def switched_to(key: str, chosen: str, settings: Settings) -> str | None:
    """F139: the provider a key's prefix says it belongs to, when it is not the chosen one (Other OpenAI-compatible
    is never switched: such servers often take "sk-" keys)."""
    if chosen == "custom":
        return None
    found = detect_preset(key, load_key_shapes(settings))
    return found if found in dict(PROVIDERS) and found != chosen else None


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
    explicit, note = body.model.strip(), ""
    other = switched_to(key, preset.id, settings)
    if other is not None:  # F139: the key's prefix says which provider issued it; never "wrong key" for that
        note = f"This looks like a {_label(other)} key, so I've switched to {_label(other)}"
        preset, explicit = preset_for(other), ""  # the model chosen for the other provider does not apply
    base_url = ""
    if preset.custom_base_url:
        try:
            base_url = await check_base_url(body.base_url, allow_private=settings.ai_model_allow_private_urls)
        except ValueError as exc:
            return _fail(request, "bad_url", str(exc))
    model, failure = await _check(settings, preset, key, base_url, explicit)
    pending = False
    if failure is not None:
        code, message = failure
        if code not in PENDING_CODES or not model:
            logger.info("AI models: adding {} failed: {}", preset.id, code)  # the reason only, never the key
            return _fail(request, code, message, note)
        pending = True  # F140: busy, limited, slow or 5xx is not a wrong key: saved, and checked again later
        logger.info("AI models: {} was {} while adding a key: saved as not checked yet", preset.id, code)
    store = _store(request)
    data = store.load()
    data.rows.append(
        ModelRow(
            preset=preset.id,
            model=model,
            base_url=base_url,
            key_token=box.encrypt(key),
            key_last3=last3(key),
            verified_at=None if pending else datetime.now(UTC),
            pending=pending,
        )
    )
    if len(data.rows) == 1:
        data.local_only = False  # the first key is the member's choice to use it
    store.save(data)
    save_choices(request.app, {"cloud_allowed": True})
    logger.info("AI models: added {} {} as row {}", preset.id, model, len(data.rows))
    label = _label(preset.id)
    message = (
        f"{label} · {model} · saved. {label} is busy right now, so the key is not checked yet: I'll try again in the "
        "background and use it once it answers."
        if pending
        else f"{label} · {model} · key verified"
    )
    if pending:
        start_rechecks(request.app)
    return {
        "ok": True,
        "code": "pending" if pending else "ok",
        "message": f"{note}. {message}" if note else message,
        "switched": note or None,
        "view": view(request),
    }


async def _check(
    settings: Settings, preset: Any, key: str, base_url: str, explicit: str
) -> tuple[str, tuple[str, str] | None]:
    """The key test (as the M7a card): the key's model list, then one tiny request. (model, None) when it answered,
    else (the model it would use, (code, plain line))."""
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
            exc, _label(preset.id), explicit, timeout, internet_ok=await _internet_ok(exc, preset)
        )
        if isinstance(exc, TimeoutError) or getattr(exc, "network", False) or code in _KEY_PROBLEMS:
            return explicit or default_model(preset, settings), (code, message)
        listed, created = [], {}
    ranked = pick_models(listed, settings.ai_model_preferences.get(preset.id, []), created)
    candidates = [explicit] if explicit else [m.id for m in ranked[:3]] or [default_model(preset, settings)]
    candidates = [c for c in candidates if c]
    if not candidates:
        return "", ("missing", "This server did not list its models: choose or type the model name.")
    model, failure = await _try_models(preset, key, base_url, candidates, deadline, timeout, retries, key_ok=key_ok)
    return model or candidates[0], (failure[0], failure[1]) if failure is not None else None


async def recheck_pending(app: Any) -> int:
    """F140: test each "not checked yet" row again. One that answers is used from now on; one whose key is refused
    shows "Key failed"; one still busy waits for the next round. Returns how many rows are now in use."""
    settings: Settings = app.state.base_settings
    store = ModelListStore(settings.workspace_data_dir())
    data = store.load()
    box = SecretBox.from_settings(settings)
    promoted, refused = 0, {}
    for row in [r for r in data.rows if r.pending]:
        key = box.decrypt(row.key_token)
        if key is None:
            continue
        model, failure = await _check(settings, preset_for(row.preset), key, row.base_url, row.model)
        if failure is None:
            row.pending, row.verified_at, row.model = False, datetime.now(UTC), model
            promoted += 1
            logger.info("AI models: {} {} answered on a re-check: in use now", row.preset, row.model)
        elif failure[0] not in PENDING_CODES:
            row.pending = False
            refused[row.id] = failure[1]
            logger.info("AI models: {} {} refused on a re-check: {}", row.preset, row.model, failure[0])
    if promoted or refused:
        store.save(data)
        reapply(app)
        pool = app.state.orchestrator.router.pool
        for row_id, reason in refused.items():
            if pool is not None:
                pool.state(row_id).failed = f"Key failed: {reason}"
    return promoted


async def _recheck_loop(app: Any) -> None:
    settings: Settings = app.state.base_settings
    while any(r.pending for r in ModelListStore(settings.workspace_data_dir()).load().rows):
        await asyncio.sleep(settings.ai_model_recheck_s)
        try:
            await recheck_pending(app)
        except Exception as exc:  # a re-check never stops the app
            logger.opt(exception=exc).warning("AI models: the re-check failed: {}", exc)


def start_rechecks(app: Any) -> None:
    """F140: one background re-check loop per app while any row is not checked yet."""
    task = getattr(app.state, "model_recheck", None)
    if task is None or task.done():
        app.state.model_recheck = asyncio.create_task(_recheck_loop(app))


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
