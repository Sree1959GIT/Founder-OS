"""`/api/profile` (M7g-1, founder brief item 1): the member's first name and how to say it, per workspace.

Not a secret. The voice says "say it as"; text uses the spelling. `/api/profile/opening` is the Advisor's greeting for
the Boardroom (by name, with the time of day from the browser's local hour), shown on screen even with voice off.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from app.profile import ProfileStore, clean_name
from app.voice.cast import load_cast
from app.voice.meeting import ASK_NAME, opening

router = APIRouter(tags=["profile"])


class ProfileUpdate(BaseModel):
    first_name: str | None = None
    say_as: str | None = None
    music: bool | None = None  # B4-fix1 F16


def store_of(request: Request) -> ProfileStore:
    voice = getattr(request.app.state, "voice", None)
    meeting = getattr(voice, "meeting", None)
    if meeting is not None:
        return meeting.profiles
    return ProfileStore(request.app.state.base_settings.workspace_data_dir())


def _view(store: ProfileStore) -> dict[str, Any]:
    profile = store.load()
    return {
        "first_name": profile.first_name,
        "say_as": profile.say_as,
        "spoken": profile.spoken,
        "asked": profile.asked,
        "introduced": profile.introduced,
        "music": profile.music,
    }


@router.get("/profile")
async def get_profile(request: Request) -> dict[str, Any]:
    return _view(store_of(request))


@router.put("/profile")
async def put_profile(body: ProfileUpdate, request: Request) -> dict[str, Any]:
    store = store_of(request)
    changes: dict[str, Any] = {}
    try:
        if body.first_name is not None:
            changes["first_name"] = clean_name(body.first_name)
            if not changes["first_name"]:
                changes["say_as"] = ""  # no name, nothing to say it as
        if body.say_as is not None:
            changes["say_as"] = clean_name(body.say_as)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if body.music is not None:
        changes["music"] = body.music
    store.update(**changes)
    return _view(store)


@router.get("/profile/opening")
async def get_opening(
    request: Request,
    hour: int = Query(12, ge=0, le=23),
    place: str = Query("home", pattern="^(home|boardroom)$"),
) -> dict[str, Any]:
    profile = store_of(request).load()
    if not profile.first_name and not profile.asked:
        return {"text": ASK_NAME, "ask_name": True}
    return {"text": opening(profile, hour, place).text, "ask_name": False}


@router.get("/voices")
async def get_voices() -> dict[str, Any]:
    """Settings → Look & voice: each agent with its voice (brief item 4)."""
    return {
        "voices": [
            {"speaker": v.speaker, "name": v.name, "voice": v.voice, "accent": v.accent, "sample": v.hello}
            for v in load_cast().everyone()
        ]
    }
