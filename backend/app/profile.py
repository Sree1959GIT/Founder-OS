"""The member's own details for the meeting (M7g-1, founder brief item 1): first name and how to say it.

Stored per workspace in `<data>/<workspace>/profile.json`. Not a secret. Speech uses "say it as"; text uses the
spelling. `asked` records that the Advisor asked for the name once; `introduced` lists the agents whose full
introduction this workspace has heard (after that, an agent says only its name).
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path

from loguru import logger
from pydantic import BaseModel, Field, field_validator

FILE_NAME = "profile.json"
NAME_PATTERN = re.compile(r"^[^\W\d_]+(?:[ '\-.][^\W\d_]+)*$")
MAX_NAME = 40


def clean_name(value: str) -> str:
    value = re.sub(r"\s+", " ", value).strip()
    if not value:
        return ""
    if len(value) > MAX_NAME or not NAME_PATTERN.match(value):
        raise ValueError("Use letters only, up to 40 characters (spaces, hyphens and apostrophes are fine).")
    return value


class Profile(BaseModel):
    first_name: str = ""
    say_as: str = ""
    asked: bool = False
    introduced: list[str] = Field(default_factory=list)
    music: bool = True  # B4-fix1 F16: quiet piano while the team works ("No music", or the switch in Settings)

    @field_validator("first_name", "say_as")
    @classmethod
    def _name(cls, value: str) -> str:
        return clean_name(value)

    @property
    def spoken(self) -> str:
        """The name as the voice says it."""
        return self.say_as or self.first_name


class ProfileStore:
    """One file per workspace. Without a folder (tests), it lives in memory."""

    def __init__(self, folder: Path | None = None) -> None:
        self.path = folder / FILE_NAME if folder is not None else None
        self._memory = Profile()
        self._lock = threading.Lock()

    def load(self) -> Profile:
        if self.path is None:
            return self._memory.model_copy(deep=True)
        if not self.path.is_file():
            return Profile()
        try:
            return Profile(**json.loads(self.path.read_text(encoding="utf-8")))
        except (OSError, ValueError) as exc:  # a damaged file must not stop the meeting
            logger.warning("Ignoring {}: {}", self.path, exc)
            return Profile()

    def save(self, profile: Profile) -> Profile:
        with self._lock:
            if self.path is None:
                self._memory = profile.model_copy(deep=True)
                return profile
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(profile.model_dump_json(indent=2), encoding="utf-8")
            temporary.replace(self.path)
            return profile

    def update(self, **changes: object) -> Profile:
        current = self.load()
        return self.save(Profile(**{**current.model_dump(), **changes}))
