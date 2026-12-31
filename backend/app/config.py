"""Application settings, loaded from environment variables and the project-root `.env` file."""

from __future__ import annotations

import re
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# backend/app/config.py -> parents[2] is the repository root.
PROJECT_ROOT: Path = Path(__file__).resolve().parents[2]

WORKSPACE_ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"


class DeepProvider(StrEnum):
    """Which provider "deep work" agents use. Falls back to Ollama when not usable."""

    ANTHROPIC = "anthropic"
    GEMINI = "gemini"
    OPENAI = "openai"
    OPENAI_COMPATIBLE = "openai_compatible"
    OLLAMA = "ollama"


class Settings(BaseSettings):
    """All runtime configuration. Secrets are `SecretStr` so they never appear in logs or reprs."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Workspace and storage
    workspace_id: str = Field(default="default", pattern=WORKSPACE_ID_PATTERN)
    data_dir: Path = Path("data")
    vault_path: Path = Path("vault")

    # Financial data
    sample_data_dir: Path = Path("sample_data")
    # Load the Northwind demo data into an empty workspace at startup (turn off once you use your own files).
    auto_load_sample_data: bool = True
    max_upload_mb: int = Field(default=20, ge=1, le=500)

    # Local LLM (Ollama: an external service, native app or Docker container)
    ollama_base_url: str = "http://localhost:11434"
    ollama_chat_model: str = "qwen3:8b"
    ollama_embed_model: str = "nomic-embed-text"
    # Qwen3 "thinking": off for fast replies and clean JSON / tool calls.
    ollama_think: bool = False
    # How long Ollama keeps the chat model in VRAM after a call ("" = Ollama's default, 5 minutes).
    # B3-fix2 item 4: "-1" keeps the model loaded until the app closes (the app also touches it every
    # `ollama_keep_warm_s` and releases it on exit, so an older .env value of "30m" no longer lets it go cold)
    ollama_keep_alive: str = "-1"
    ollama_keep_warm_s: float = 240.0
    ollama_num_ctx: int | None = Field(default=8192, ge=2048, le=131072)
    # Load the chat model into VRAM in the background at startup (a cold load can take minutes on a slow disk).
    ollama_warmup: bool = True
    # ollama: the local provider is OLLAMA_CHAT_MODEL. strata: a chat model on this computer that speaks OpenAI's API
    # (LOCAL_LLM_URL, LOCAL_LLM_MODEL; B4a). fake: scripted offline replies (tests, demos without Ollama).
    llm_provider: Literal["ollama", "strata", "fake"] = "ollama"
    # B4a: Strata. Only an address on this computer is accepted; anything else is refused at start-up.
    local_llm_url: str = "http://127.0.0.1:47831/v1"
    local_llm_model: str = "qwen4-35b-a3b-ud-q4_k_xl"
    local_llm_label: str = ""  # the name on the badge ("Qwen4"); empty: from the model id
    local_llm_max_tokens: int = Field(default=2048, ge=16, le=32768)
    # native / schema only once scripts/measure_strata.py has shown that the server honours them; until then the tools
    # and the schema are written into the prompt
    local_llm_tools: Literal["prompt", "native"] = "prompt"
    local_llm_json: Literal["prompt", "schema"] = "prompt"
    # Two owner turns in a row with a first word slower than this, and nothing else on the GPU: the badge says slow.
    # 2.5 s is the live-turn target (B4-fix1 F6). The app sends no speed tests of its own to the model.
    local_slow_turn_s: float = Field(default=2.5, gt=0, le=60)
    # The command that starts Strata, run by run.bat once the voice models have loaded. Empty: run.bat asks for it.
    strata_start_command: str = ""
    # The meeting simulator only: what the fake model answers to a free-text call (default "OK.").
    llm_fake_text: str = ""
    # The meeting simulator only (F141): the JSON the fake model gives the understanding step (default: none).
    llm_fake_intent: str = ""
    # B3-fix2 item 1, the meeting simulator only (fake models): a fake cloud model ("groq") that refuses calls over
    # this many tokens a minute, as Groq's free tier does (0: no fake cloud)
    llm_fake_cloud_tpm: int = 0
    llm_timeout_s: float = Field(default=180.0, gt=0, le=1800)

    # Agents (M3a)
    # Who approves the Planner's team before it runs: always | cloud_only (any cloud agent) | never.
    team_approval: Literal["always", "cloud_only", "never"] = "cloud_only"
    team_approval_timeout_s: float = Field(default=300.0, gt=0, le=3600)
    max_local_agents: int = Field(default=2, ge=1, le=16)
    max_cloud_agents: int = Field(default=6, ge=1, le=32)
    agent_max_steps: int = Field(default=4, ge=1, le=12)
    # The Advisor warns when this share of Monte Carlo runs (or more) runs out of cash within 12 months. Above 1: off.
    cash_risk_warn_at: float = Field(default=0.5, ge=0, le=2)
    # Decision model (F7): llm (OLLAMA_CHAT_MODEL with JSON output) | fake. Below the confidence: escalate.
    decision_provider: Literal["llm", "fake", "laya", "jev"] = "llm"
    decision_min_confidence: float = Field(default=0.75, ge=0, le=1)
    laya_checkpoint: str = ""  # a fine-tuned folder; empty means stock Laya, which needs fine-tuning (PRD F7)
    laya_device: str = ""  # cuda or cpu; empty lets Laya choose
    jev_api_key: str = ""  # optional and paid; only non-sensitive routing state is sent
    jev_model: str = "jev-latest"

    # Conversation lane (M3b): stays responsive while agents run. No model set: it answers from templates.
    fast_lane_model: str = ""
    fast_lane_timeout_s: float = Field(default=4.0, gt=0, le=60)
    conversation_quiet: bool = False

    # Vector store (Qdrant, Docker)
    qdrant_host: str = "localhost"
    qdrant_port: int = Field(default=6333, ge=1, le=65535)

    # Vault and search (M2)
    # Copy the Northwind sample notes (sample_data/vault/) into an empty vault at startup.
    auto_load_sample_vault: bool = True
    # auto: Qdrant when reachable at startup, else in memory. qdrant: Qdrant only. memory: never use Qdrant.
    vector_store: Literal["auto", "qdrant", "memory"] = "auto"
    # ollama: OLLAMA_EMBED_MODEL. fake: deterministic offline hashing embedder (tests and demos without Ollama).
    embed_provider: Literal["ollama", "fake"] = "ollama"
    # tiktoken (cl100k_base, falls back to approx when it cannot load) or approx.
    tokenizer: Literal["tiktoken", "approx"] = "tiktoken"
    # Re-index when vault files change on disk. Polling helps on network drives.
    vault_watch: bool = True
    vault_watch_polling: bool = False

    # Cloud providers for deep-work agents
    deep_provider: DeepProvider = DeepProvider.OLLAMA
    cloud_allowed: bool = False
    # Per agent type, "provider" or "provider:model", as JSON: {"memo_writer": "anthropic:claude-opus-5-5"}.
    agent_models: dict[str, str] = Field(default_factory=dict)
    # At or over this month's estimated spend, cloud agents use Ollama. 0 means no cloud calls at all.
    cloud_monthly_cap_usd: float = Field(default=25.0, ge=0)
    # USD per million tokens, added to the built-in table, as JSON: {"my-model": [0.5, 1.5]}.
    llm_prices: dict[str, list[float]] = Field(default_factory=dict)
    # B1f item 3: each cloud provider's tokens-per-minute limit ("provider" or "provider:model" -> tokens), kept under
    # by queueing its calls. A 429 that states a limit teaches it too. Groq's free tier: 8000 (the founder's account).
    llm_tpm_limits: dict[str, int] = Field(default_factory=lambda: {"groq": 8000})
    anthropic_api_key: SecretStr | None = None
    claude_model: str = "claude-sonnet-5-5"
    gemini_backend: Literal["ai_studio", "vertex"] = "ai_studio"
    gemini_api_key: SecretStr | None = None
    vertex_api_key: SecretStr | None = None
    gemini_model: str = "gemini-3.8-flash"
    openai_api_key: SecretStr | None = None
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = "gpt-6.1-terra"
    # Any endpoint that speaks OpenAI's API: OpenRouter, DeepSeek and others.
    openai_compatible_api_key: SecretStr | None = None
    openai_compatible_base_url: str = ""
    openai_compatible_model: str = ""

    # AI model card (M7a): a member's own key, tested, then stored encrypted per workspace in <data>/<ws>/ai_model.json.
    # The Fernet key that encrypts those keys. setup.bat / scripts/ensure_secret.py writes it to .env. Never share it.
    founderos_secret_key: SecretStr | None = None
    # Default model per preset, editable on the card. The Claude, Gemini and OpenAI presets use CLAUDE_MODEL,
    # GEMINI_MODEL and OPENAI_MODEL above.
    openrouter_model: str = "openrouter/auto"
    groq_model: str = "llama-3.3-70b-versatile"
    ollama_cloud_model: str = "gemma4:31b"
    # Founder F3: Test key asks the provider which models the key can use and picks the first family here that the key
    # has (fnmatch patterns on the model id, newest version first within a family, stable before preview). The *_MODEL
    # values above are only used when a provider cannot list its models. JSON in .env.
    ai_model_preferences: dict[str, list[str]] = Field(
        default_factory=lambda: {
            "claude": ["claude-sonnet-*", "claude-haiku-*", "claude-opus-*"],
            "gemini": ["gemini-*-flash", "gemini-*-pro", "gemini-*-flash-lite*"],
            "openai": ["gpt-*-mini", "gpt-*"],
            "openrouter": ["google/gemini-*-flash", "anthropic/claude-sonnet-*", "openai/gpt-*-mini"],
            "groq": ["openai/gpt-oss-120b", "llama-*-versatile", "qwen/*", "meta-llama/*"],
            "ollama_cloud": ["gpt-oss:120b*", "qwen3*", "gemma*", "deepseek*"],
        }
    )
    # "Test key" sends one tiny request and gives up after this many seconds.
    ai_model_test_timeout_s: float = Field(default=15.0, gt=0, le=60)
    # Custom base URLs must be https on a public address (a hosted server must not call its own network). True allows
    # http and private addresses, e.g. a model server on your own LAN. Leave false on a hosted server.
    ai_model_allow_private_urls: bool = False
    # Founder F5: which provider a key belongs to, from how it starts. Empty: <DATA_DIR>/key_shapes.json when it exists,
    # else the copy shipped in app/llm/key_shapes.json. Read on every test, so the list changes without a code change.
    ai_model_key_shapes_file: Path | None = None
    # Founder F7: a provider that is busy (HTTP 503) or rate limited (429) during Test key is asked again this many
    # times, with a short back-off, inside the test's time limit.
    ai_model_busy_retries: int = Field(default=2, ge=0, le=5)
    # F140: how often a model saved while its provider was busy is tested again (seconds).
    ai_model_recheck_s: float = Field(default=60.0, gt=0, le=3600)
    # Founder F8: a cloud agent still waiting after this many seconds (or twice its usual time, whichever is first, but
    # never under CLOUD_SLOW_MIN_S) is named by the Advisor, who offers to continue on Qwen. 0 turns the offer off.
    cloud_slow_after_s: float = Field(default=45.0, ge=0, le=3600)
    cloud_slow_min_s: float = Field(default=15.0, ge=0, le=3600)
    # Founder F12: the spend report in the member's currency. A free exchange rate with no key, fetched once a day and
    # cached in <DATA_DIR>/fx_rates.json; any failure shows US dollars. Empty URL: always US dollars.
    fx_rates_url: str = "https://open.er-api.com/v6/latest/USD"

    # Display
    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$")
    # Founder F12: the member's own currency for what the cloud costs (Settings → Currency; the browser's region until
    # chosen). Empty: US dollars. Business-country detection comes in M7f.
    member_currency: str = Field(default="", pattern=r"^([A-Z]{3})?$")

    # Logging
    log_level: str = Field(default="INFO", pattern=r"^(?i:TRACE|DEBUG|INFO|SUCCESS|WARNING|ERROR|CRITICAL)$")

    # HTTP
    cors_origins: list[str] = ["http://localhost:3000", "http://127.0.0.1:3000"]
    health_probe_timeout_s: float = Field(default=2.0, gt=0, le=30)
    # Voice (M5, PRD F5). Models live in <data>/models; scripts/download_voice_models.py fetches them.
    voice_enabled: bool = True
    voice_mode: Literal["ptt", "duplex"] = "ptt"
    # faster_whisper: small.en on CUDA (int8_float16), base.en int8 on CPU as the fallback. fake: tests.
    voice_stt: Literal["faster_whisper", "fake"] = "faster_whisper"
    voice_stt_model: str = "small.en"
    voice_stt_cpu_model: str = "base.en"
    # MEETING_SPEC §11.33 (F108): the next larger Whisper model, tried first on the GPU when it fits (enough free video
    # memory beside Ollama); small.en stays the fallback. Empty: never try it.
    voice_stt_larger_model: str = "medium.en"
    voice_stt_larger_min_free_gb: float = Field(default=2.5, ge=0)
    voice_stt_device: Literal["auto", "cuda", "cpu"] = "auto"
    voice_stt_compute_type: str = "auto"
    # kokoro: Kokoro-82M ONNX on CPU (leaves the shared GPU to qwen3:8b and Whisper). fake: tests.
    voice_tts: Literal["kokoro", "fake"] = "kokoro"
    voice_tts_model: str = "kokoro-v1.0.onnx"
    voice_tts_voice: str = "af_heart"
    # auto: Kokoro on the GPU when onnxruntime-gpu is installed (scripts/enable_tts_gpu.py) and a test line works, else
    # the CPU. cpu: always the CPU (the M5 behaviour).
    voice_tts_device: Literal["auto", "cuda", "cpu"] = "auto"
    # B4-fix3 F29: the most graphics memory Kokoro may use to make a line (its weights, about 0.3 GB, come on top)
    voice_tts_gpu_limit_mb: int = Field(default=1536, ge=256, le=8192)
    # B4-fix3 F29: with less free graphics memory than this, the status pill says so. 0: never.
    gpu_low_free_gb: float = Field(default=0.6, ge=0, le=8)
    voice_models_dir: Path | None = None  # empty: <data_dir>/models
    # silero: Silero VAD v6 (ONNX, bundled with faster-whisper). energy: an RMS threshold (fallback, tests).
    voice_vad: Literal["silero", "energy"] = "silero"
    voice_vad_threshold: float = Field(default=0.5, gt=0, lt=1)
    voice_end_silence_ms: int = Field(default=1200, ge=100, le=3000)
    voice_barge_in_ms: int = Field(default=1000, ge=100, le=5000)
    voice_partial_interval_ms: int = Field(default=0, ge=0, le=5000)
    # While FounderOS speaks, sound below this share of the founder's own speech level is its own echo (0: off).
    # B3-fix item 3: a new name, so an old .env's VOICE_ECHO_GATE=0.3 (too high: the founder was not heard over its
    # speech until he raised his hand) no longer applies
    voice_echo_gate_level: float = Field(default=0.15, ge=0, le=1)
    # Founder re-test R6: tell Whisper the words it is likely to hear (agent and metric names, "Dubai", "hires").
    voice_stt_vocabulary: bool = True
    # A spoken turn Whisper is less sure of than this (0 to 1) is read back before it is acted on. 0: never ask.
    voice_confirm_below: float = Field(default=0.45, ge=0, le=1)
    # MEETING_SPEC §12.8: a spoken turn Whisper is less sure of than this brings ONE offer of cloud transcription
    # (Whisper large-v3 on the member's Groq key, or OpenAI's), only when privacy allows cloud. 0: never offer.
    voice_stt_cloud_below: float = Field(default=0.4, ge=0, le=1)
    # M7g-2a (brief item 4, F37): no routine read-back ("Did you say …?"). True: turns below the line are read back.
    voice_read_back: bool = False
    # M7g-1: the team joins one by one with one-line introductions, each agent in its own voice (voices.json).
    voice_intros: bool = True
    # M7g-2b (brief items 1, 3): agents report their own findings at the table, one challenge round, the Advisor sums
    # up. False: the Advisor's single spoken summary, as before.
    voice_meeting: bool = True
    # MEETING_SPEC §11 (founder re-test 5 Dec): instant acknowledgement, model notice, raised hands, concurrence before
    # the options, the new closing order and total silence, cost check-in, continue a kept-open meeting.
    voice_spec11: bool = True
    # §11.31 (F106): on Home the Advisor converses (explores, confirms the real decision) before "Want a deeper look?".
    voice_converse: bool = True
    # MEETING_SPEC §12.1-12.3: every owner turn is understood by one model call (JSON intent), validated by the floor.
    # False: the keyword rules of §1-11 read every turn (they stay as the fallback and for safety commands).
    voice_intent: bool = True
    # The meeting simulator (fake models): run the understanding step anyway, so the brain and memory are exercised.
    voice_intent_on_fake: bool = False
    # M7h-lite (F138): when no cloud model answers an owner turn, the local model gets it (same context, ahead of the
    # agents) for up to this many seconds; the keyword rules read the turn only when no model answers at all.
    understanding_local_timeout_s: float = Field(default=20.0, gt=0, le=120)
    # B1c item 1 (design part 7): an owner turn with no answer out after this long gets one holding line ("One
    # moment."); one with no answer within the hard limit (local / cloud) gets a short fallback line. Never silence.
    # B4-fix3 F27 (founder rule, 31 Dec): after ~1.5 s (was ~6 s under another name, `TURN_HOLD_S`, which an existing
    # .env may still hold and which is no longer read); at most once per turn, never while a line is heard or about to.
    holding_line_s: float = Field(default=1.5, gt=0, le=30)
    turn_limit_local_s: float = Field(default=25.0, gt=0, le=300)
    turn_limit_cloud_s: float = Field(default=10.0, gt=0, le=300)
    # §12.12: the Advisor's lines are said in the moment from a style guide (fixed: safety, closing, cost check-in).
    voice_natural_speech: bool = True
    # F119: seconds a line may wait for generated speech; slower and it is said as written, and generation rests for
    # two minutes (so a slow local model never adds a silence before every line).
    voice_speech_timeout_s: float = Field(default=4.0, gt=0, le=30)
    # §12.11: each agent keeps its own brain in vault/<ws>/agents/<agent>/ (found before, still missing, notes).
    agent_brains: bool = True
    # §11.8: after an answer, this many seconds of silence bring one "Anything else you'd like to discuss on this?".
    voice_silence_ask_s: float = Field(default=20.0, ge=0, le=600)
    # B4-fix4 F38: in a live meeting, this many seconds of quiet on an empty floor and Meera takes it back (0: never).
    voice_floor_back_s: float = Field(default=1.8, ge=0, le=30)
    # §11.10: a one-to-one this long, while others have findings ready, brings one moderation question.
    voice_one_to_one_s: float = Field(default=120.0, ge=10, le=3600)
    # §2 time box in seconds (0: by depth, 5 min quick, 15 min thorough). Dev only: the simulator's F168 script sets a
    # short box so "We're near our time…" comes up in a few seconds. Env: VOICE_TIME_BOX_S.
    voice_time_box_s: float = Field(default=0.0, ge=0, le=7200)
    # M7g-2a (brief item 2): a decision's team is proposed and agreed with the founder before it starts.
    conversation_agree_team: bool = True
    # During a team run the voice is silent after its opening turn, but for one "Still working on it." after this
    # many seconds (0: never).
    voice_still_working_s: float = Field(default=30.0, ge=0, le=600)
    # Dev only (founder RL2, 2026-11-16): a pause in seconds before each stage of a team, so a live test can say
    # something while a chosen stage runs. 0 (the default) in normal use. Env: FOUNDEROS_STAGE_DELAY_S.
    founderos_stage_delay_s: float = Field(default=0.0, ge=0, le=120)
    # Dev only (B3-fix5 C4, the simulator): planning a decision waits this long first, as qwen3:8b's planner does.
    # 0 (the default) in normal use; honoured only with fake models. Env: FOUNDEROS_PLAN_DELAY_S.
    founderos_plan_delay_s: float = Field(default=0.0, ge=0, le=120)

    @field_validator("deep_provider", mode="before")
    @classmethod
    def _removed_provider_is_local(cls, value: Any) -> Any:
        """`claude_sdk` was removed: a `.env` that still names it starts up local rather than failing."""
        return DeepProvider.OLLAMA if value == "claude_sdk" else value

    @field_validator(
        "anthropic_api_key",
        "gemini_api_key",
        "vertex_api_key",
        "openai_api_key",
        "openai_compatible_api_key",
        "founderos_secret_key",
        mode="before",
    )
    @classmethod
    def _blank_secret_is_none(cls, value: object) -> object:
        """Treat an empty value in `.env` (e.g. `GEMINI_API_KEY=`) as not configured."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def _strata_is_on_this_computer(self) -> Settings:
        """B4a: with Strata as the chat model, an address that is not this computer stops the start-up."""
        if self.llm_provider == "strata":
            from app.llm.local_openai import local_url

            local_url(self.local_llm_url)
        return self

    @property
    def local_chat_model(self) -> str:
        """The local chat model's id, whichever server runs it."""
        return self.local_llm_model if self.llm_provider == "strata" else self.ollama_chat_model

    @field_validator("ollama_base_url")
    @classmethod
    def _strip_trailing_slash(cls, value: str) -> str:
        return value.rstrip("/")

    def _workspace(self, workspace_id: str | None) -> str:
        if workspace_id is None:
            return self.workspace_id
        if not re.fullmatch(WORKSPACE_ID_PATTERN, workspace_id):
            raise ValueError(f"invalid workspace id: {workspace_id!r}")
        return workspace_id

    def _resolve(self, path: Path) -> Path:
        return path if path.is_absolute() else (PROJECT_ROOT / path).resolve()

    def voice_models_path(self) -> Path:
        return self._resolve(self.voice_models_dir or (self.data_dir / "models"))

    def workspace_data_dir(self, workspace_id: str | None = None) -> Path:
        """`<DATA_DIR>/<workspace_id>`: DuckDB file, mappings and logs for one workspace."""
        return self._resolve(self.data_dir) / self._workspace(workspace_id)

    def sample_data_path(self) -> Path:
        return self._resolve(self.sample_data_dir)

    def workspace_vault_dir(self, workspace_id: str | None = None) -> Path:
        """`<VAULT_PATH>/<workspace_id>`: the Markdown vault for one workspace."""
        return self._resolve(self.vault_path) / self._workspace(workspace_id)

    def provider_configured(self, provider: DeepProvider) -> bool:
        """Whether the credentials needed by `provider` are present (no network call)."""
        match provider:
            case DeepProvider.ANTHROPIC:
                return self.anthropic_api_key is not None
            case DeepProvider.GEMINI:
                key = self.vertex_api_key if self.gemini_backend == "vertex" else self.gemini_api_key
                return key is not None
            case DeepProvider.OPENAI:
                return self.openai_api_key is not None
            case DeepProvider.OPENAI_COMPATIBLE:
                return (
                    self.openai_compatible_api_key is not None
                    and bool(self.openai_compatible_base_url)
                    and bool(self.openai_compatible_model)
                )
            case DeepProvider.OLLAMA:
                return True

    def effective_deep_provider(self) -> DeepProvider:
        """The provider deep-work agents will actually use, after privacy and credential fallback (PRD R2/R3)."""
        if self.deep_provider is DeepProvider.OLLAMA or not self.cloud_allowed:
            return DeepProvider.OLLAMA
        if self.provider_configured(self.deep_provider):
            return self.deep_provider
        return DeepProvider.OLLAMA


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings singleton. Tests override it through FastAPI dependency overrides."""
    return Settings()
