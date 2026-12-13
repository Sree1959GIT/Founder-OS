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
