"""B4a (docs/design/B4_MEETING_ENGINE.md, sections 4 and 11): Strata as a local provider, its warming-up state, the
start-up and the badge. A fake server on 127.0.0.1 stands in for Strata: no model, GPU, Ollama or Windows."""

from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import Settings
from app.conversation.manager import WARMING_UP
from app.engine.embeddings import OllamaEmbedder
from app.llm.base import LLMError, LLMUnavailable, Message, ToolCall, ToolSpec
from app.llm.costs import CostLedger
from app.llm.local_health import LocalModelHealth, LocalState
from app.llm.local_openai import LocalAddressError, LocalOpenAIProvider, ThinkFilter, local_url, model_label
from app.llm.model_list import OWNER_TURN
from app.llm.ollama import OllamaProvider
from app.llm.router import LLMRouter, build_fast_provider, build_router
from app.main import create_app
from app.probes import DependencyState, OllamaProbe, StrataProbe
from app.vault.service import build_embedder
from tests.fake_strata import MODEL, FakeStrata
from tests.test_fix_round11 import at_the_table
from tests.test_m7g2b import finance as finance_fixture
from tests.test_packaging_scripts import _run_batch, load

finance = finance_fixture

ASK = [Message.system("Be brief."), Message.user("Email priya@northwind.example about the 4,200 invoice.")]
WEATHER = ToolSpec(name="weather", description="The weather", parameters={"type": "object", "properties": {}})


def strata(settings: Settings, url: str, **changes: Any) -> Settings:
    return settings.model_copy(update={"llm_provider": "strata", "local_llm_url": url, **changes})


async def until(check: Any, seconds: float = 10.0) -> None:
    for _ in range(int(seconds / 0.02)):
        if check():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("it did not happen in time")


# --- local, never cloud ---------------------------------------------------------------------------------------------
async def test_strata_is_local_no_filter_no_cost_no_key(settings: Settings, tmp_path: Path) -> None:
    with FakeStrata() as fake:
        router = build_router(strata(settings, fake.url, cloud_monthly_cap_usd=0.0))
        router.ledger = CostLedger(tmp_path / "calls.jsonl", monthly_cap_usd=0.0)
        completion = await router.complete("local", ASK, agent_type="financial_analyst")
    assert completion.text == "Hello there." and completion.provider == "strata"
    assert completion.est_cost_usd == 0.0 and router.spent_usd == 0.0
    assert router.local.is_cloud is False
    assert fake.requests[0]["messages"][-1]["content"] == ASK[-1].content  # nothing filtered: it stays on this PC
    assert "authorization" not in fake.headers[0]
    row = json.loads((tmp_path / "calls.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert row["is_cloud"] is False and row["est_cost_usd"] == 0.0 and row["filtered_items"] == 0


@pytest.mark.parametrize(
    "url",
    [
        "http://192.168.1.20:47831/v1",
        "https://api.openai.com/v1",
        "http://127.0.0.1@evil.example/v1",
        "http://127.0.0.1.evil.example/v1",
        "http://0.0.0.0:47831/v1",
        "http://[::ffff:8.8.8.8]/v1",
        "ftp://127.0.0.1/v1",
        "127.0.0.1:47831/v1",
        "",
    ],
)
def test_an_address_that_is_not_this_computer_is_refused_at_start_up(url: str) -> None:
    with pytest.raises(LocalAddressError, match="on this computer"):
        local_url(url)
    with pytest.raises(ValidationError, match="on this computer"):
        Settings(_env_file=None, llm_provider="strata", local_llm_url=url)


def test_addresses_on_this_computer_are_accepted() -> None:
    assert local_url("http://localhost:47831/v1/") == "http://127.0.0.1:47831/v1"
    assert local_url("http://127.0.0.1:47831/v1") == "http://127.0.0.1:47831/v1"
    assert local_url("http://[::1]:47831/v1") == "http://[::1]:47831/v1"
    # the check is for Strata only: an Ollama user's start-up never depends on it
    assert Settings(_env_file=None, llm_provider="ollama", local_llm_url="http://10.0.0.5/v1")


async def test_no_proxy_and_no_redirect_carries_a_call_off_this_computer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:9")
    monkeypatch.delenv("NO_PROXY", raising=False)
    with FakeStrata() as fake:
        assert (await LocalOpenAIProvider(fake.url, MODEL).complete(ASK)).text == "Hello there."
    seen: list[str] = []

    def away(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(307, headers={"location": "https://elsewhere.example/v1/chat/completions"})

    provider = LocalOpenAIProvider("http://127.0.0.1:1/v1", MODEL, transport=httpx.MockTransport(away))
    with pytest.raises(LLMError):
        await provider.complete(ASK)
    assert seen == ["http://127.0.0.1:1/v1/chat/completions"]


# --- the calls ------------------------------------------------------------------------------------------------------
async def test_it_streams_piece_by_piece_with_thinking_off_and_a_token_limit() -> None:
    with FakeStrata(reply="One two three.") as fake:
        provider = LocalOpenAIProvider(fake.url, MODEL, max_tokens=300)
        chunks = [c async for c in await provider.complete(ASK, stream=True)]
    assert [c.delta for c in chunks if c.delta] == ["One", " two", " three."]
    assert chunks[-1].done and chunks[-1].completion is not None
    assert chunks[-1].completion.text == "One two three." and chunks[-1].completion.usage.output_tokens == 3
    body = fake.requests[0]
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert body["max_tokens"] == 300 and body["stream"] is True and body["model"] == MODEL


async def test_leaked_thinking_is_removed_and_counted() -> None:
    with FakeStrata(reply="<think> let me see </think> The runway is fine.") as fake:
        provider = LocalOpenAIProvider(fake.url, MODEL)
        chunks = [c async for c in await provider.complete(ASK, stream=True)]
    assert "".join(c.delta for c in chunks).strip() == "The runway is fine."
    assert chunks[-1].completion is not None and "think" not in chunks[-1].completion.text
    assert provider.thinking_removed > 0


@pytest.mark.parametrize("size", [1, 2, 3, 7, 100])
def test_a_think_tag_split_over_pieces_is_still_removed(size: int) -> None:
    text = "<think>secret < plan</think>Yes, a < b.</think> Done."
    think = ThinkFilter()
    out = "".join(think.feed(text[i : i + size]) for i in range(0, len(text), size)) + think.feed("", last=True)
    assert out == "Yes, a < b. Done." and think.removed == len("secret < plan")


async def test_closing_the_stream_and_cancelling_a_call_stop_the_server() -> None:
    with FakeStrata(reply="word " * 400, token_s=0.02) as fake:
        router = LLMRouter(LocalOpenAIProvider(fake.url, MODEL))
        async with contextlib.aclosing(router.stream("local", ASK)) as stream:  # type: ignore[type-var]
            async for _ in stream:
                break
        await until(lambda: fake.dropped == 1)
        task = asyncio.create_task(router.complete("local", ASK))  # a whole answer is stopped too
        await until(lambda: fake.running == 1)
        task.cancel()
        await until(lambda: fake.dropped == 2 and fake.running == 0)
        assert fake.finished == 0


async def test_tools_and_schema_go_in_the_prompt_until_they_are_proven() -> None:
    call = '<tool_call>{"name": "weather", "arguments": {"city": "Paris"}}</tool_call>'
    with FakeStrata(reply=call) as fake:
        provider = LocalOpenAIProvider(fake.url, MODEL)
        completion = await provider.complete(ASK, tools=[WEATHER], json_schema={"type": "object"})
        chunks = [c async for c in await provider.complete(ASK, tools=[WEATHER], stream=True)]
    assert [(c.name, c.arguments) for c in completion.tool_calls] == [("weather", {"city": "Paris"})]
    assert completion.text == "" and not any(c.delta for c in chunks)  # a tool call is never spoken
    body = fake.requests[0]
    assert "tools" not in body and "response_format" not in body
    assert "weather" in body["messages"][-1]["content"] and "JSON Schema" in body["messages"][-1]["content"]
    # what comes before the instructions is untouched, so its cache holds
    assert body["messages"][0] == {"role": "system", "content": "Be brief."}
    assert body["messages"][-1]["content"].startswith(ASK[-1].content)


async def test_native_tools_and_schema_when_the_settings_say_so() -> None:
    with FakeStrata() as fake:
        provider = LocalOpenAIProvider(fake.url, MODEL, tools_mode="native", json_mode="schema")
        completion = await provider.complete(ASK, tools=[WEATHER], json_schema={"type": "object"})
    assert [(c.id, c.name, c.arguments) for c in completion.tool_calls] == [("call_1", "weather", {"city": "Paris"})]
    assert fake.requests[0]["tools"][0]["function"]["name"] == "weather"
    assert fake.requests[0]["response_format"]["json_schema"]["schema"] == {"type": "object"}


async def test_a_later_system_message_and_tool_results_fit_qwens_template() -> None:
    call = ToolCall(name="weather", arguments={"city": "Paris"})
    history = [
        Message.system("One."),
        Message.system("Two."),
        Message.user("Hi"),
        Message.assistant("", [call]),
        Message.tool(call, "Sunny"),
        Message.system("Now answer."),
    ]
    with FakeStrata() as fake:
        await LocalOpenAIProvider(fake.url, MODEL).complete(history)
    sent = fake.requests[0]["messages"]
    assert [m["role"] for m in sent] == ["system", "user", "assistant", "user", "user"]
    assert sent[0]["content"] == "One.\n\nTwo." and "Sunny" in sent[3]["content"]


async def test_off_or_the_wrong_model_is_unavailable_so_the_rules_answer() -> None:
    with FakeStrata() as fake:
        with pytest.raises(LLMUnavailable, match="not loaded"):
            await LocalOpenAIProvider(fake.url, "another-model").complete(ASK)
        url = fake.url
    with pytest.raises(LLMUnavailable, match="not reachable"):
        await LocalOpenAIProvider(url, MODEL).complete(ASK)


# --- warming up, ready, slow ----------------------------------------------------------------------------------------
class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def warm(clock: Clock | None = None) -> LocalModelHealth:
    health = LocalModelHealth(clock=clock or Clock())
    health.listed(MODEL, [MODEL])
    return health


def test_slow_probes_are_warming_up_and_two_good_ones_are_ready() -> None:
    health = LocalModelHealth(clock=Clock())
    assert health.state is LocalState.OFF
    health.listed(MODEL, [])
    assert health.state is LocalState.LOADING
    health.listed(MODEL, [MODEL])
    assert health.state is LocalState.WARMING_UP
    for seconds in (2.6, 2.4, 2.2, 0.15, 2.3, 0.16):  # calibrating: no use of the cache; one good one is not enough
        health.probed(seconds)
        assert health.state is LocalState.WARMING_UP
    health.probed(0.15)
    assert health.state is LocalState.READY and "0.15" in health.detail


def test_ready_needs_both_the_time_and_the_share_of_the_cold_probe() -> None:
    health = warm()
    for seconds in (0.57, 0.38, 0.38, 0.38):  # under 400 ms, but not half of the cold one: the cache does not work
        health.probed(seconds)
    assert health.state is LocalState.WARMING_UP
    fast = warm()
    for seconds in (0.2, 0.15, 0.15):  # a PC whose cold probe is already quick has nothing to wait for
        fast.probed(seconds)
    assert fast.state is LocalState.READY


def test_still_slow_after_three_minutes_is_slow_and_can_still_become_ready() -> None:
    clock = Clock()
    health = warm(clock)
    health.probed(2.5)
    clock.now = 181.0
    health.probed(2.4)
    assert health.state is LocalState.SLOW and health.usable
    health.probed(0.1)
    health.probed(0.1)
    assert health.state is LocalState.READY


def test_two_slow_owner_turns_in_a_row_are_warming_up_again() -> None:
    health = warm()
    for seconds in (0.6, 0.1, 0.1):
        health.probed(seconds)
    for seconds in (2.5, 0.4, 2.5):
        health.live_turn(seconds)
        assert health.state is LocalState.READY
    health.live_turn(2.1)
    assert health.state is LocalState.WARMING_UP and health.cold_s is None
    health.no_answer()
    assert health.state is LocalState.OFF


async def test_the_watch_sees_the_slow_then_fast_server_become_ready() -> None:
    # the watch's own sleeps are short here; the server's first three answers are slow, then cached ones are quick
    async def brief(_seconds: float) -> None:
        await asyncio.sleep(0.01)

    with FakeStrata(slow_calls=3, slow_s=1.0, cold_s=1.0, cached_s=0.0) as fake:
        fake.models = []
        health = LocalModelHealth(sleep=brief)
        provider = LocalOpenAIProvider(fake.url, MODEL, label="Qwen4", health=health)
        assert provider.badge == "Local · model off"
        watch = asyncio.create_task(provider.watch())
        try:
            await until(lambda: health.state is LocalState.LOADING)
            fake.models = ["some-other-model"]
            await until(lambda: "some-other-model" in health.detail)  # the message lists what is loaded
            fake.models = [MODEL]
            await until(lambda: health.state is LocalState.WARMING_UP)
            assert provider.badge == "Local · warming up"
            await until(lambda: health.state is LocalState.READY, 30)
            assert provider.badge == "Local · Qwen4"
        finally:
            watch.cancel()
    assert all(r["max_tokens"] == 1 for r in fake.requests)
    assert len(json.dumps(fake.requests[0]["messages"]).split()) > 1400


async def test_a_real_call_takes_the_place_of_a_running_probe() -> None:
    with FakeStrata(slow_calls=1, slow_s=5.0) as fake:
        provider = LocalOpenAIProvider(fake.url, MODEL)
        probe = asyncio.create_task(provider.probe("warm"))
        await until(lambda: fake.running == 1)
        assert (await provider.complete(ASK)).text == "Hello there."
        assert await probe is None
        await until(lambda: fake.dropped == 1)


async def test_no_probe_runs_while_an_owner_turn_waits() -> None:
    with FakeStrata() as fake:
        provider = LocalOpenAIProvider(fake.url, MODEL)
        provider.health.owner_waiting = lambda: True
        await provider.health.step(provider)
        assert provider.health.state is LocalState.WARMING_UP and not fake.requests


async def test_agents_wait_while_it_warms_up_and_the_owner_does_not() -> None:
    with FakeStrata() as fake:
        provider = LocalOpenAIProvider(fake.url, MODEL, health=warm())
        router = LLMRouter(provider)
        agent = asyncio.create_task(router.wait_warm("local", agent_type="financial_analyst"))
        await asyncio.sleep(0.05)
        assert not agent.done()
        assert (await router.local_call(provider, ASK)).text == "Hello there."
        for seconds in (2.0, 0.1, 0.1):
            provider.health.probed(seconds)
        await asyncio.wait_for(agent, 2)


async def test_only_an_owner_turn_alone_on_the_gpu_counts_as_a_slow_turn() -> None:
    with FakeStrata(cold_s=0.05, cached_s=0.05) as fake:
        health = LocalModelHealth(slow_turn_s=0.01, clock=Clock())
        health.listed(MODEL, [MODEL])
        for seconds in (0.6, 0.1, 0.1):
            health.probed(seconds)
        provider = LocalOpenAIProvider(fake.url, MODEL, health=health)
        for _ in range(3):
            await provider.complete(ASK)  # an agent's calls
        assert health.state is LocalState.READY
        token = OWNER_TURN.set(True)
        try:
            await provider.complete(ASK)
            await provider.complete(ASK)
        finally:
            OWNER_TURN.reset(token)
        assert health.state is LocalState.WARMING_UP


# --- the app ---------------------------------------------------------------------------------------------------------
def test_with_strata_nothing_is_loaded_in_ollama(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[str] = []

    async def load(self: OllamaProvider, *_: Any) -> float:
        called.append(self.model)
        return 0.0

    monkeypatch.setattr(OllamaProvider, "warm_up", load)
    monkeypatch.setattr(OllamaProvider, "keep_warm", load)
    with FakeStrata() as fake:
        chosen = strata(settings, fake.url, fast_lane_model="qwen3:4b", ollama_warmup=True)
        assert build_fast_provider(chosen) is None
        with TestClient(create_app(chosen)) as client:
            body = client.get("/api/health").json()
    assert called == []
    assert body["local_model"]["model"] == MODEL and body["local_model"]["text"].startswith("Local · ")
    assert [d["name"] for d in body["dependencies"]][:2] == ["strata", "ollama"]
    assert [d["required"] for d in body["dependencies"]][:2] == [True, False]


def test_with_ollama_the_health_has_no_strata(settings: Settings) -> None:
    with TestClient(create_app(settings)) as client:
        body = client.get("/api/health").json()
    assert body["local_model"] is None and "strata" not in [d["name"] for d in body["dependencies"]]


def test_the_model_cards_name_the_strata_model(settings: Settings) -> None:
    with FakeStrata() as fake, TestClient(create_app(strata(settings, fake.url))) as client:
        assert client.get("/api/settings/ai-model").json()["in_use"]["model"] == MODEL
        assert client.get("/api/settings/ai-models").json()["local"]["model"] == MODEL
    assert model_label(MODEL) == "Qwen4" and settings.local_chat_model == settings.ollama_chat_model


async def test_she_says_once_that_it_is_warming_up(finance: Any) -> None:
    session, _wire, manager, _ = await at_the_table(finance)
    try:
        health = LocalModelHealth(clock=Clock())
        local = manager.orchestrator.router.local
        local.health = health
        manager._local_warming(local)  # off: nothing is said about warming up
        health.listed(MODEL, [MODEL])
        for _ in range(3):
            manager._local_warming(local)
        state = manager.session(session.session_id)
        assert state.narration.count(WARMING_UP) == 1  # said through the voice as the other model notices are
        for seconds in (2.0, 0.1, 0.1):
            health.probed(seconds)
        manager._local_warming(local)  # ready again; a later reload is said once more
        health.live_turn(3.0)
        health.live_turn(3.0)
        manager._local_warming(local)
        assert state.narration.count(WARMING_UP) == 2
    finally:
        await session.close()


async def test_embeddings_stay_on_the_cpu_and_ollama_is_optional(settings: Settings) -> None:
    chosen = strata(
        settings, "http://127.0.0.1:47831/v1", embed_provider="ollama", ollama_base_url="http://127.0.0.1:9"
    )
    embedder = build_embedder(chosen)
    assert isinstance(embedder, OllamaEmbedder) and embedder._options == {"options": {"num_gpu": 0}}
    normal = build_embedder(chosen.model_copy(update={"llm_provider": "ollama"}))
    assert isinstance(normal, OllamaEmbedder) and embedder.name == normal.name and normal._options == {}

    def ollama(request: httpx.Request) -> httpx.Response:
        models = [{"name": "nomic-embed-text:latest"}] if request.url.path == "/api/tags" else []
        return httpx.Response(200, json={"models": models})

    async with httpx.AsyncClient(transport=httpx.MockTransport(ollama)) as client:
        status = await OllamaProbe(chosen, client).check()  # qwen3:8b is not pulled, and is not needed
        assert status.state is DependencyState.OK and status.required is False
    async with httpx.AsyncClient(trust_env=False) as client:
        status = await OllamaProbe(chosen, client).check()
    assert status.state is DependencyState.UNAVAILABLE and "keywords only" in status.detail
    assert (await StrataProbe(strata(settings, "http://127.0.0.1:9/v1")).check()).state is DependencyState.UNAVAILABLE


# --- start-up: preflight, downloads, run.bat --------------------------------------------------------------------------
def on_strata(**changes: Any) -> Settings:
    return Settings(_env_file=None, llm_provider="strata", **changes)


def test_preflight_passes_without_ollama(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    preflight = load("preflight")
    for name, value in {
        "LLM_PROVIDER": "strata",
        "LOCAL_LLM_URL": "http://127.0.0.1:9/v1",
        "OLLAMA_BASE_URL": "http://127.0.0.1:9",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(preflight, "check_voice", lambda _s: ["[OK]      Voice models"])
    monkeypatch.setattr("sys.argv", ["preflight.py", "--strict"])
    assert preflight.main() == 0
    out = capsys.readouterr().out
    assert "[MISSING]" not in out and "Chat: Strata" in out and "Ollama (optional)" in out
    monkeypatch.setenv("LOCAL_LLM_URL", "http://10.0.0.5:47831/v1")  # one plain line, not a traceback
    assert preflight.main() == 1 and "on this computer" in capsys.readouterr().out


def test_preflight_warns_when_strata_or_ollama_already_holds_the_gpu(monkeypatch: pytest.MonkeyPatch) -> None:
    preflight = load("preflight")
    with FakeStrata() as fake:
        lines = "\n".join(preflight.check_strata(on_strata(local_llm_url=fake.url)))
        other = "\n".join(preflight.check_strata(on_strata(local_llm_url=fake.url, local_llm_model="qwen4-8b")))
    assert "[OK]" in lines and "running before FounderOS" in lines
    assert "[MISSING] Strata does not list qwen4-8b" in other and MODEL in other
    assert preflight.check_strata(Settings(_env_file=None, llm_provider="ollama")) == []

    def ollama(url: str, **_: Any) -> httpx.Response:
        name = "nomic-embed-text:latest" if url.endswith("/api/tags") else "qwen3:8b"
        body = {"models": [{"name": name, "size_vram": 6 * 2**30}]}
        return httpx.Response(200, json=body, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", ollama)
    lines = "\n".join(preflight.check_ollama(on_strata(), load("download_models")))
    assert "6.0 GB" in lines and "ollama stop qwen3:8b" in lines


def test_only_the_embeddings_are_pulled_with_strata() -> None:
    models = load("download_models")
    assert models.ollama_models(on_strata(fast_lane_model="qwen3:4b")) == ["nomic-embed-text"]
    assert models.do_ollama(on_strata(ollama_base_url="http://127.0.0.1:9"), check=False) is True


class Pc:
    """The two addresses start_strata.py looks at: the voice models load on the third look."""

    def __init__(self, strata_up: bool = False, voice: bool = True) -> None:
        self.strata_up, self.voice, self.looks = strata_up, voice, 0
        self.started: list[tuple[str, int]] = []

    def get(self, url: str) -> Any:
        if url.endswith("/models"):
            return {"data": [{"id": MODEL}]} if self.strata_up else None
        self.looks += 1
        if self.looks == 1:
            return None
        return {"enabled": self.voice, "load_ms": 900.0 if self.looks >= 3 else None}

    def run(self, settings: Settings) -> str:
        def launch(command: str) -> None:
            self.started.append((command, self.looks))

        script = load("start_strata")
        return "\n".join(script.run(settings, get=self.get, sleep=lambda _s: None, launch=launch))


def test_strata_starts_only_after_the_voice_models_have_loaded() -> None:
    command = r'"C:\Strata\start.bat" --quiet'
    pc = Pc()
    out = pc.run(on_strata(strata_start_command=command))
    assert pc.started == [(command, 3)] and "Strata is starting" in out and "--quiet" not in out
    by_hand = Pc()
    assert "Now start Strata" in by_hand.run(on_strata()) and by_hand.started == []
    first = Pc(strata_up=True)
    assert "already running" in first.run(on_strata(strata_start_command=command)) and first.started == []
    assert Pc().run(Settings(_env_file=None, llm_provider="ollama", strata_start_command=command)) == ""


def test_the_start_command_example_is_read_as_written(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    example = (load("start_strata").ROOT / ".env.example").read_text(encoding="utf-8")
    line = next(x for x in example.splitlines() if x.startswith("# STRATA_START_COMMAND="))
    env.write_text(line[2:], encoding="utf-8")
    command = Settings(_env_file=env).strata_start_command
    assert command == r'"C:\Path\To\Strata\start-strata.bat"'
    assert load("start_strata").program_of(command + " --port 1") == r"C:\Path\To\Strata\start-strata.bat"


@pytest.mark.parametrize("failing", [set(), {"readyz", "where docker"}, {"api/health"}])
def test_run_bat_starts_strata_last_and_opens_the_app_either_way(failing: set[str]) -> None:
    text = (load("start_strata").ROOT / "run.bat").read_bytes().decode("ascii")
    ran = _run_batch(text, failing)
    at = [i for i, line in enumerate(ran) if "start_strata.py" in line]
    browser = next(i for i, line in enumerate(ran) if line.startswith('start "" "http'))
    backend = next(i for i, line in enumerate(ran) if "uvicorn" in line)
    assert len(at) == 1 and backend < browser < at[0]
