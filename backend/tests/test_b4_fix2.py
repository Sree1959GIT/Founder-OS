"""B4-fix2: the founder's second Windows re-test, 29-30 Dec 2026 (HANDOVER, F6 and F16-F26).

Every test here failed on the code he tested (c91e17e). Fakes only: no model, GPU, network, sound card or Windows."""

from __future__ import annotations

from typing import Any

import pytest

from app.config import Settings
from app.llm.fake import FakeProvider
from app.llm.local_openai import LocalOpenAIProvider
from app.llm.ollama import OllamaProvider


# --- F17: Lite mode by itself while the chat model shares the graphics card -----------------------------------------
@pytest.mark.parametrize(
    ("local", "cloud", "expected"),
    [
        (LocalOpenAIProvider("http://127.0.0.1:47831/v1", "qwen4"), False, True),
        (OllamaProvider("http://localhost:11434", "qwen3:8b"), False, True),
        (OllamaProvider("http://ollama.example.org:11434", "qwen3:8b"), False, False),  # not on this PC
        (LocalOpenAIProvider("http://127.0.0.1:47831/v1", "qwen4"), True, False),  # she speaks through the cloud
    ],
)
def test_f17_health_says_when_the_chat_model_runs_on_this_pc(
    make_client: Any, local: Any, cloud: bool, expected: bool
) -> None:
    client = make_client([])
    router = client.app.state.orchestrator.router
    router.local = local
    if cloud:
        far = FakeProvider(name="groq", model="far")
        far.is_cloud = True
        router.cloud, router.cloud_allowed = far, True
    assert client.get("/api/health").json()["chat_on_this_pc"] is expected
