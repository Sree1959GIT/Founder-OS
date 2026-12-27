"""`FakeProvider`: scripted responses for tests (and `LLM_PROVIDER=fake` demos without Ollama).

Script entries are used in order. Each entry is a `Completion`, a plain string (the reply text), a `ToolCall` list
(the model asks for those tools), an exception instance (raised), or a callable `(messages, tools, json_schema) ->
any of the above`. When the script runs out, `default` answers: a callable, or by default an empty-but-valid reply
(a minimal object for `json_schema` calls).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from app.llm.base import Completion, LLMProvider, Message, ToolCall, ToolSpec, Usage

Reply = Completion | str | list[ToolCall] | BaseException
Responder = Callable[[list[Message], list[ToolSpec] | None, dict[str, Any] | None], "Reply"]


GIST = "The gist of what to say now: "  # `Speech` asks for a line in her words with it
REWORD_LEADS = ("Well then.", "Good, so.", "Now then.", "Very well.", "All right.")


def schema_example(schema: dict[str, Any]) -> Any:
    """A minimal value that satisfies a simple JSON Schema (first enum value, empty strings, zero numbers)."""
    if "enum" in schema:
        return schema["enum"][0]
    kind = schema.get("type")
    if kind == "object":
        props = schema.get("properties", {})
        return {k: schema_example(v) for k, v in props.items() if k in schema.get("required", props)}
    if kind == "array":
        return []
    if kind in ("number", "integer"):
        return schema.get("minimum", 0)
    if kind == "boolean":
        return False
    return ""


class FakeProvider(LLMProvider):
    name = "fake"

    def __init__(
        self,
        script: list[Reply | Responder] | None = None,
        *,
        default: Responder | None = None,
        name: str = "fake",
        model: str = "fake-model",
        is_cloud: bool = False,
        supports_tools: bool = True,
        text: str = "OK.",
        intent_json: str = "",
    ) -> None:
        self.text = text  # the reply to a free-text call when nothing else is scripted
        # The meeting simulator only (F141): what the understanding step's JSON call gets, to replay a local model's
        # answer ("confirm_intent" with no decision). Other JSON calls keep their schema example.
        self.intent_json = intent_json
        self.script: list[Reply | Responder] = list(script or [])
        self.default = default
        self.name = name
        self.model = model
        self.is_cloud = is_cloud
        self.supports_tools = supports_tools
        self.calls: list[dict[str, Any]] = []
        self.reworded = 0

    async def _complete(
        self, messages: list[Message], tools: list[ToolSpec] | None, json_schema: dict[str, Any] | None
    ) -> Completion:
        self.calls.append({"messages": messages, "tools": tools, "json_schema": json_schema})
        if self.script:
            entry: Any = self.script.pop(0)
        elif self.default is not None:
            entry = self.default
        else:
            entry = json.dumps(schema_example(json_schema)) if json_schema is not None else self._text_for(messages)
            if json_schema is not None and self.intent_json and "action" in (json_schema.get("properties") or {}):
                entry = self._intent_for(messages)
        if callable(entry) and not isinstance(entry, BaseException | Completion):
            entry = entry(messages, tools, json_schema)
        if isinstance(entry, BaseException):
            raise entry
        if isinstance(entry, Completion):
            return entry
        if isinstance(entry, list):
            return Completion(tool_calls=entry, provider=self.name, model=self.model, usage=Usage(output_tokens=5))
        text = str(entry)
        return Completion(
            text=text, provider=self.name, model=self.model, usage=Usage(input_tokens=10, output_tokens=len(text) // 4)
        )

    def _text_for(self, messages: list[Message]) -> str:
        """The reply to a free-text call: `text`, or (the meeting simulator, fix round 11) `{"by_turn": {owner phrase:
        answer}, "default": ...}`, the answer of the phrase found latest in the call's last message."""
        if not self.text.startswith("{"):
            return self.text
        try:
            table = json.loads(self.text)
        except json.JSONDecodeError:
            return self.text
        if not isinstance(table, dict) or not isinstance(table.get("by_turn"), dict):
            return self.text
        user = str(messages[-1].content) if messages else ""
        if table.get("reword") and GIST in user:
            return self._reworded(user.split(GIST, 1)[1].rsplit("\nSay it.", 1)[0])
        found = [k for k in table["by_turn"] if k and k in user]
        if not found:
            # B1f: an agent's last message can be a tool nudge ("Call weighted_scoring now…"): the owner's question is
            # then in its latest user message before it
            for earlier in reversed(messages[:-1]):
                if earlier.role == "user":
                    user = str(earlier.content)
                    found = [k for k in table["by_turn"] if k and k in user]
                    break
        if not found:
            return str(table.get("default", "OK."))
        return str(table["by_turn"][max(found, key=user.rfind)])  # the latest phrase: the turn being answered

    def _reworded(self, gist: str) -> str:
        """B4-fix1 F12: `"reword": true`: a model that puts every line in other words, as Qwen4 does on the founder's PC;
        every third time it says the line and then says it again."""
        self.reworded += 1
        lead = REWORD_LEADS[self.reworded % len(REWORD_LEADS)]
        again = f" In other words, {gist[:1].lower()}{gist[1:]}" if self.reworded % 3 == 0 else ""
        return f"{lead} {gist}{again}"

    def _intent_for(self, messages: list[Message]) -> str:
        """The simulator's understanding answer: one for every turn, or (fix round 7, F150) `{"by_turn": {owner
        phrase: answer}}`, where a turn not listed gets the schema's minimal answer (the rules take it)."""
        try:
            table = json.loads(self.intent_json)
        except json.JSONDecodeError:
            return self.intent_json
        if not isinstance(table, dict) or "by_turn" not in table:
            return self.intent_json
        user = str(messages[-1].content) if messages else ""
        said = user.split("## The owner just said\n", 1)[-1].split("\n\nReturn the JSON", 1)[0].strip()
        meant = table["by_turn"].get(said)
        return json.dumps(meant) if meant is not None else json.dumps({"action": "chat", "reply": "", "confidence": 0})

    async def embed(self, texts: list[str]) -> list[list[float]]:
        from app.engine.embeddings import FakeEmbedder

        return FakeEmbedder().embed_documents(texts)


class TpmFakeCloud(FakeProvider):
    """B3-fix2 item 1 (tests and the meeting simulator, fake models only): a fake cloud model that enforces a
    tokens-per-minute limit the way Groq's free tier does (8,000 a minute): a call that would go over it is refused
    with Groq's own 429 text ("Limit 8000, Used …, Requested …. Please try again in 3.2s."). Each call takes
    `latency_s` plus a little per thousand tokens, as a real model does."""

    def __init__(
        self,
        tpm: int = 8000,
        *,
        latency_s: float = 0.3,
        clock: Callable[[], float] | None = None,
        **kwargs: Any,
    ) -> None:
        kwargs.setdefault("name", "groq")
        kwargs.setdefault("model", "openai/gpt-oss-120b")
        super().__init__(is_cloud=True, **kwargs)
        import time as _time

        self.tpm = tpm
        self.latency_s = latency_s
        self.clock = clock or _time.monotonic
        self.window: list[tuple[float, int]] = []
        self.refused = 0
        self.served: list[int] = []  # tokens of each call answered

    async def _complete(
        self, messages: list[Message], tools: list[ToolSpec] | None, json_schema: dict[str, Any] | None
    ) -> Completion:
        import asyncio

        from app.llm.base import LLMError
        from app.llm.budget import estimate_tokens

        now = self.clock()
        self.window = [(t, n) for t, n in self.window if now - t < 60.0]
        used = sum(n for _t, n in self.window)
        tokens = estimate_tokens(messages, tools)
        if used + tokens > self.tpm:
            self.refused += 1
            frees = self.window[0][0] + 60.0 - now if self.window else 1.0
            detail = (
                f"Rate limit reached for model `{self.model}` on tokens per minute (TPM): Limit {self.tpm}, "
                f"Used {used}, Requested {tokens}. Please try again in {max(frees, 0.1):.3f}s."
            )
            raise LLMError("HTTP 429", status=429, detail=detail)
        self.window.append((now, tokens))
        await asyncio.sleep(self.latency_s + tokens / 20_000)
        completion = await super()._complete(messages, tools, json_schema)
        self.served.append(tokens)
        return completion.model_copy(
            update={"usage": Usage(input_tokens=tokens - 400, output_tokens=400), "provider": self.name}
        )
