"""MEETING_SPEC §11.33 (F108): speech-to-text for the owner's Indian-English accent, without Whisper in the test."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.config import Settings
from app.voice.domain import HOTWORDS, PROMPT, meeting_terms
from app.voice.stt import fits_larger, with_terms
from tests.test_m7g2b import finance as finance_fixture
from tests.test_meeting_golden import golden, meeting

finance = finance_fixture


def test_the_prompt_is_english_in_the_founders_register_with_his_sentences() -> None:
    assert "Indian English" in PROMPT
    for sentence in ("I want to speak to the Prioritiser", "Can I get response from Financial Analyst?", "Dubai"):
        assert sentence in PROMPT
    for word in ("Prioritiser", "Devil's Advocate", "Financial Analyst", "lakh", "crore"):
        assert word in HOTWORDS


def test_the_larger_model_is_tried_only_when_it_fits() -> None:
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.voice_stt_larger_model == "medium.en" and settings.voice_stt_model == "small.en"
    assert fits_larger("medium.en", "small.en", 4.6, 2.5)  # the founder's PC: 12 GB, about 7.4 GB in use
    assert not fits_larger("medium.en", "small.en", 1.0, 2.5)  # no room beside Ollama: small.en, as before
    assert not fits_larger("medium.en", "small.en", None, 2.5)  # no GPU, or unknown memory
    assert not fits_larger("", "small.en", 8.0, 2.5)  # turned off
    assert not fits_larger("small.en", "small.en", 8.0, 2.5)


def test_meeting_terms_bias_the_recogniser() -> None:
    terms = meeting_terms("I'm thinking of hiring three people for my support team in Dubai", ["prioritiser"])
    assert terms[0] == "Prioritiser" and "Dubai" in terms and "support" in terms
    assert with_terms("Dubai, runway", ["Dubai", "support"]) == "Dubai, runway, support"


@pytest.mark.parametrize("policy", ["always", "cloud_only"])
async def test_in_a_meeting_the_recogniser_expects_its_names_and_terms(finance: Any, policy: str) -> None:
    session, wire, _manager, _voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        session._bias_stt()
        assert session.stt.terms == []  # outside a meeting: the standing vocabulary only
        await meeting(session, wire)
        session._bias_stt()
        assert "Dubai" in session.stt.terms and "Financial Analyst" in session.stt.terms
    finally:
        await session.close()
