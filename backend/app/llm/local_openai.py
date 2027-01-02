"""B4a (design docs/design/B4_MEETING_ENGINE.md, section 4): a chat model on this computer that speaks OpenAI's API
(Strata). It is a LOCAL provider: no key, no privacy filter, no cost, no monthly cap, no cloud badge.

- The address must be this computer. Anything else is refused when the provider is built: a wrong setting would send
  company data out under a "Local" badge. Proxies from the environment are never used, for the same reason.
- Every call is read as a stream, also when the caller wants the whole answer: closing the connection is then what
  tells the server to stop (a cancelled turn frees the GPU), and the time to the first word is known for every call.
- `chat_template_kwargs.enable_thinking=false` and `max_tokens` go with every call. Thinking that leaks is removed.
- Tools and JSON schema go into the prompt until `scripts/measure_strata.py` has shown that the server honours them
  (`LOCAL_LLM_TOOLS=native`, `LOCAL_LLM_JSON=schema`).
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import re
import time
from collections.abc import AsyncIterator
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit

import httpx
from loguru import logger

from app.llm.base import (
    Completion,
    LLMError,
    LLMProvider,
    LLMUnavailable,
    Message,
    StreamChunk,
    Timer,
    ToolCall,
    ToolSpec,
    Usage,
)
from app.llm.local_gate import OWNER_TURN
from app.llm.local_health import LocalModelHealth

_OPEN, _CLOSE = "<think>", "</think>"
ALONE_S = 5.0  # an owner turn this soon after a call of the team did not have the GPU to itself (F4)
_TOOL_CALL = re.compile(r"<tool_call>\s*(.*?)\s*(?:</tool_call>|\Z)", re.S)


class LocalAddressError(ValueError):
    """`LOCAL_LLM_URL` is not an address on this computer."""


def local_url(url: str) -> str:
    """The address, checked to be this computer (127.0.0.0/8, ::1 or `localhost`), without a trailing slash.
    `localhost` becomes 127.0.0.1, so no name look-up can lead anywhere else."""
    parts = urlsplit(url.strip())
    refused = LocalAddressError(
        f"LOCAL_LLM_URL must be an address on this computer, like http://127.0.0.1:47831/v1 (it is {url!r}). "
        "A model on another machine would receive your company data under a Local badge, so it is refused."
    )
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not host or "@" in parts.netloc:
        raise refused
    try:
        port = parts.port
    except ValueError as exc:
        raise refused from exc
    if host == "localhost":
        host = "127.0.0.1"
    try:
        address = ipaddress.ip_address(host)
    except ValueError as exc:
        raise refused from exc
    if not address.is_loopback:
        raise refused
    shown = f"[{address}]" if address.version == 6 else str(address)
    netloc = f"{shown}:{port}" if port is not None else shown
    return urlunsplit((parts.scheme, netloc, parts.path.rstrip("/"), "", ""))


def model_label(model: str) -> str:
    """The short name for the badge: "qwen4-35b-a3b-ud-q4_k_xl" is "Qwen4"."""
    name = re.split(r"[-:_\s]", model.strip().rsplit("/", 1)[-1], maxsplit=1)[0]
    return f"{name[:1].upper()}{name[1:]}" if name else "Local model"


def local_badge(provider: object) -> str:
    """The local model on the badge: "Local · qwen3:8b"; with Strata its state too ("Local · warming up")."""
    badge = getattr(provider, "badge", None)
    return badge if isinstance(badge, str) else f"Local · {getattr(provider, 'model', '') or 'Qwen'}"


class ThinkFilter:
    """Takes `<think>…</think>` out of streamed text, also when a tag is split over two pieces, and counts it."""

    def __init__(self) -> None:
        self.removed = 0  # characters of thinking taken out
        self._inside = False
        self._held = ""
        self._started = False

    @staticmethod
    def _partial(text: str, tags: tuple[str, ...]) -> int:
        """How many characters at the end of `text` could be the start of one of `tags`."""
        return max((n for tag in tags for n in range(1, len(tag)) if text.endswith(tag[:n])), default=0)

    def feed(self, piece: str, *, last: bool = False) -> str:
        text, self._held = self._held + piece, ""
        out: list[str] = []
        while text:
            if self._inside:
                end = text.find(_CLOSE)
                if end >= 0:
                    self.removed += end
                    text, self._inside = text[end + len(_CLOSE) :], False
                    continue
                keep = 0 if last else self._partial(text, (_CLOSE,))
                self.removed += len(text) - keep
                self._held = text[len(text) - keep :] if keep else ""
                break
            found = [(at, tag) for tag in (_OPEN, _CLOSE) if (at := text.find(tag)) >= 0]
            if found:
                at, tag = min(found)
                out.append(text[:at])
                text, self._inside = text[at + len(tag) :], tag == _OPEN
                continue
            keep = 0 if last else self._partial(text, (_OPEN, _CLOSE))
            out.append(text[: len(text) - keep])
            self._held = text[len(text) - keep :] if keep else ""
            break
        clean = "".join(out)
        if not self._started:  # the blank lines a removed block leaves in front
            clean = clean.lstrip()
            self._started = bool(clean)
        return clean


def _tool_prompt(tools: list[ToolSpec]) -> str:
    specs = "\n".join(json.dumps(t.openai_style()["function"], ensure_ascii=False) for t in tools)
    return (
        f"You can call these functions:\n{specs}\n"
        "To call one, reply with only this, one block per call:\n"
        '<tool_call>{"name": "<function name>", "arguments": {<its arguments>}}</tool_call>\n'
        "When you need no function, answer normally."
    )


def _calls_in_text(text: str) -> tuple[str, list[ToolCall]]:
    """The `<tool_call>` blocks in a reply (how Qwen writes them), and the text without them."""
    calls: list[ToolCall] = []
    for block in _TOOL_CALL.findall(text):
        with contextlib.suppress(ValueError, AttributeError):
            data = json.loads(block)
            arguments = data.get("arguments") or {}
            if data.get("name") and isinstance(arguments, dict):
                calls.append(ToolCall(name=str(data["name"]), arguments=arguments))
    return (_TOOL_CALL.sub("", text).strip() if "<tool_call>" in text else text), calls


class LocalOpenAIProvider(LLMProvider):
    name = "strata"
    is_cloud = False
    on_this_pc = True  # only an address on this computer is accepted
    cuttable = True  # a closed connection stops the work (about 0.5 s, measured)

    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        label: str = "",
        max_tokens: int = 2048,
        temperature: float | None = 0.2,
        tools_mode: Literal["prompt", "native"] = "prompt",
        json_mode: Literal["prompt", "schema"] = "prompt",
        timeout_s: float = 180.0,
        health: LocalModelHealth | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = local_url(base_url)
        self.model = model
        self.label = label or model_label(model)
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.tools_mode = tools_mode
        self.json_mode = json_mode
        self.thinking_removed = 0  # characters of thinking that leaked and were removed, since the start
        self.last_first_word_s: float | None = None
        self.active = 0  # calls running now (the probe waits while there is one)
        self._calls = 0  # calls begun, ever
        self.quiet_since = -1e9  # when the last call of the team ended (B4-fix1 F4)
        self._timeout = httpx.Timeout(timeout_s, connect=5.0)
        self._transport = transport
        self._probe: asyncio.Task[float] | None = None
        self.health = health or LocalModelHealth()

    # ------------------------------------------------------------------------------------------------- the badge
    @property
    def badge(self) -> str:
        """ "Local · Qwen4", or what it is waiting for."""
        return f"Local · {self.health.badge_word(self.label)}"

    # ------------------------------------------------------------------------------------------------- the request
    def _client(self, timeout: httpx.Timeout | None = None) -> httpx.AsyncClient:
        # trust_env=False: HTTP_PROXY in the environment must never carry a "local" call off this computer
        return httpx.AsyncClient(
            base_url=f"{self.base_url}/", timeout=timeout or self._timeout, transport=self._transport, trust_env=False
        )

    def _messages(self, messages: list[Message], extra: list[str]) -> list[dict[str, Any]]:
        """One system message, first (Qwen's chat template refuses one later); a later one becomes the user's. The
        `extra` instructions go at the very end, so they never cost the cache of what comes before."""
        out: list[dict[str, Any]] = []
        for m in messages:
            if m.role == "system" and (not out or (len(out) == 1 and out[0]["role"] == "system")):
                if out:
                    out[0]["content"] += f"\n\n{m.content}"
                else:
                    out.append({"role": "system", "content": m.content})
            elif m.role == "tool" and self.tools_mode == "native":
                out.append({"role": "tool", "tool_call_id": m.tool_call_id or "", "content": m.content})
            elif m.role == "tool":
                block = f'<tool_response name="{m.name or "tool"}">\n{m.content}\n</tool_response>'
                out.append({"role": "user", "content": block})
            elif m.role == "assistant" and m.tool_calls and self.tools_mode == "native":
                calls = [
                    {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": json.dumps(c.arguments)}}
                    for c in m.tool_calls
                ]
                out.append({"role": "assistant", "content": m.content, "tool_calls": calls})
            elif m.role == "assistant" and m.tool_calls:
                asked = [{"name": c.name, "arguments": c.arguments} for c in m.tool_calls]
                blocks = [f"<tool_call>{json.dumps(a, ensure_ascii=False)}</tool_call>" for a in asked]
                out.append({"role": "assistant", "content": "\n".join([m.content, *blocks]).strip()})
            else:
                out.append({"role": "user" if m.role == "system" else m.role, "content": m.content})
        for text in extra:
            if out and out[-1]["role"] == "user":
                out[-1]["content"] += f"\n\n{text}"
            else:
                out.append({"role": "user", "content": text})
        return out

    def body(
        self, messages: list[Message], tools: list[ToolSpec] | None, json_schema: dict[str, Any] | None
    ) -> dict[str, Any]:
        extra: list[str] = []
        if tools and self.tools_mode == "prompt":
            extra.append(_tool_prompt(tools))
        if json_schema is not None and self.json_mode == "prompt":
            extra.append(
                "Reply with only one JSON object that matches this JSON Schema, and nothing else:\n"
                + json.dumps(json_schema)
            )
        body: dict[str, Any] = {
            "model": self.model,
            "messages": self._messages(messages, extra),
            "stream": True,
            "stream_options": {"include_usage": True},
            "max_tokens": self.max_tokens,
            "chat_template_kwargs": {"enable_thinking": False},
        }
        if self.temperature is not None:
            body["temperature"] = 0.0 if json_schema is not None else self.temperature
        if tools and self.tools_mode == "native":
            body["tools"] = [t.openai_style() for t in tools]
        if json_schema is not None and self.json_mode == "schema":
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "respond", "schema": json_schema}}
        return body

    def _error(self, exc: Exception) -> LLMError:
        where = f"Strata at {self.base_url}"
        if isinstance(exc, httpx.HTTPStatusError):
            status, detail = exc.response.status_code, exc.response.text[:300]
            if status == 404 or status >= 500 or status in (408, 429):
                return LLMUnavailable(f"{where} cannot answer now (HTTP {status}): {detail}", status=status)
            return LLMError(f"{where} refused the request (HTTP {status}): {detail}", status=status, detail=detail)
        if isinstance(exc, httpx.TimeoutException):
            return LLMUnavailable(f"{where} did not answer in time ({type(exc).__name__})", network=True)
        if isinstance(exc, httpx.HTTPError):
            return LLMUnavailable(f"{where} is not reachable ({type(exc).__name__}: {exc})", network=True)
        return LLMError(f"{where} returned an unreadable response ({type(exc).__name__}: {exc})")

    # ------------------------------------------------------------------------------------------------- the calls
    async def _events(self, client: httpx.AsyncClient, body: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        async with client.stream("POST", "chat/completions", json=body) as response:
            if response.status_code >= 400:
                await response.aread()
            response.raise_for_status()  # a redirect is an error too: it is never followed
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    return
                event = json.loads(payload)
                if event.get("error"):
                    raise LLMError(f"Strata error: {str(event['error'])[:300]}")
                yield event

    async def _stream(
        self, messages: list[Message], tools: list[ToolSpec] | None, json_schema: dict[str, Any] | None
    ) -> AsyncIterator[StreamChunk]:
        live = OWNER_TURN.get()
        self.stop_probe()  # a real call never waits behind a probe
        timer, started, first = Timer(), time.perf_counter(), None
        # F4 (26 Dec): two turns slow because the team was working were read as "loaded again". Only a turn that had the
        # GPU to itself says how fast the model is: no call beside it, and none of the team's just before it.
        alone = self.active == 0 and started - self.quiet_since > ALONE_S
        self.active += 1
        self._calls += 1
        mine = self._calls
        think, parts, usage = ThinkFilter(), [], Usage()
        calls: dict[int, dict[str, str]] = {}
        # a reply that may be a tool call is not spoken piece by piece: its text is known at the end
        hold = bool(tools) and self.tools_mode == "prompt"
        try:
            async with (
                self._client() as client,
                contextlib.aclosing(  # type: ignore[type-var]
                    self._events(client, self.body(messages, tools, json_schema))
                ) as events,
            ):
                async for event in events:
                    if event.get("usage"):
                        usage = Usage(
                            input_tokens=int(event["usage"].get("prompt_tokens") or 0),
                            output_tokens=int(event["usage"].get("completion_tokens") or 0),
                        )
                    for choice in (event.get("choices") or [])[:1]:
                        delta = choice.get("delta") or {}
                        thought = str(delta.get("reasoning_content") or delta.get("reasoning") or "")
                        think.removed += len(thought)
                        content = str(delta.get("content") or "")
                        if first is None and (content or thought or delta.get("tool_calls")):
                            first = time.perf_counter() - started
                            alone = alone and mine == self._calls
                        for raw in delta.get("tool_calls") or []:
                            call = calls.setdefault(int(raw.get("index") or 0), {"id": "", "name": "", "arguments": ""})
                            function = raw.get("function") or {}
                            call["id"] = call["id"] or str(raw.get("id") or "")
                            call["name"] = call["name"] or str(function.get("name") or "")
                            call["arguments"] += str(function.get("arguments") or "")
                        text = think.feed(content)
                        if text:
                            parts.append(text)
                            if not hold:
                                yield StreamChunk(delta=text)
            tail = think.feed("", last=True)
            if tail:
                parts.append(tail)
                if not hold:
                    yield StreamChunk(delta=tail)
            text, found = _calls_in_text("".join(parts)) if tools else ("".join(parts), [])
            for call in calls.values():
                if call["name"]:
                    given = json.loads(call["arguments"] or "{}")
                    arguments = given if isinstance(given, dict) else {}
                    kwargs = {"id": call["id"]} if call["id"] else {}
                    found.append(ToolCall(name=call["name"], arguments=arguments, **kwargs))
        except LLMError:
            raise
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
            error = self._error(exc)
            if isinstance(exc, httpx.ConnectError) or error.status in (404, 502, 503):
                self.health.no_answer(str(error))  # gone, or loading: the watch asks what is there (it never did, F6)
            raise error from exc
        finally:
            self.active -= 1
            if not live:
                self.quiet_since = time.perf_counter()
            if think.removed:
                self.thinking_removed += think.removed
                logger.debug("{}: {} characters of thinking removed", self.name, think.removed)
        self.last_first_word_s = first
        if live and alone and first is not None:
            self.health.live_turn(first)
        else:
            self.health.answered(first)
        if hold and text:
            yield StreamChunk(delta=text)
        yield StreamChunk(
            done=True,
            completion=Completion(
                text=text, tool_calls=found, provider=self.name, model=self.model, usage=usage, latency_ms=timer.ms
            ),
        )

    async def _complete(
        self, messages: list[Message], tools: list[ToolSpec] | None, json_schema: dict[str, Any] | None
    ) -> Completion:
        completion: Completion | None = None
        async with contextlib.aclosing(self._stream(messages, tools, json_schema)) as chunks:  # type: ignore[type-var]
            async for chunk in chunks:
                completion = chunk.completion or completion
        if completion is None:
            raise LLMError("Strata ended the answer without finishing it")
        return completion

    # ------------------------------------------------------------------------------------------------- health
    async def models(self, timeout_s: float = 3.0) -> list[str]:
        """The model ids `/v1/models` lists now."""
        try:
            async with self._client(httpx.Timeout(timeout_s)) as client:
                response = await client.get("models")
                response.raise_for_status()
                return [str(m["id"]) for m in response.json().get("data") or []]
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
            raise self._error(exc) from exc

    async def listening(self, timeout_s: float = 1.0) -> bool:
        """B4-fix1 F6: is its port open? A bare connection, closed again: no request reaches the server."""
        where = urlsplit(self.base_url)
        port = where.port or (443 if where.scheme == "https" else 80)
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(where.hostname, port), timeout_s)
        except (OSError, TimeoutError):
            return False
        writer.close()
        with contextlib.suppress(OSError):
            await writer.wait_closed()
        return True

    async def _probe_call(self, prompt: str) -> float:
        body = {**self.body([Message.user(prompt)], None, None), "max_tokens": 1}
        started = time.perf_counter()
        first: float | None = None
        try:
            async with self._client() as client:
                async for event in self._events(client, body):
                    if first is None and event.get("choices"):
                        first = time.perf_counter() - started
        except (httpx.HTTPError, ValueError, TypeError, AttributeError) as exc:
            raise self._error(exc) from exc
        return first if first is not None else time.perf_counter() - started

    async def probe(self, prompt: str) -> float | None:
        """Seconds to the first word of a one-token answer, or None when a real call came and took its place."""
        if self.active:
            return None
        self._probe = asyncio.create_task(self._probe_call(prompt))
        try:
            await asyncio.wait({self._probe})
            return None if self._probe.cancelled() else self._probe.result()
        finally:
            self.stop_probe()

    def stop_probe(self) -> None:
        if self._probe is not None and not self._probe.done():
            self._probe.cancel()

    async def watch(self) -> None:
        """Keeps `health` right while the app is open. Runs until cancelled; never raises (PRD R3)."""
        await self.health.run(self)
