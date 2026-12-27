"""A fake Strata for tests: a small OpenAI-style server on 127.0.0.1 (`/v1/models`, streaming `/v1/chat/completions`).

It can be slow first and fast later (Strata calibrates after a load), remembers prompts it has seen (the cache), leaks
thinking, and counts requests that the client dropped. No model, no GPU, nothing outside this process.
"""

from __future__ import annotations

import asyncio
import json
import re
import socket
import threading
import time
from collections.abc import AsyncIterator, Callable
from typing import Any

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

MODEL = "qwen4-35b-a3b-ud-q4_k_xl"


class FakeStrata:
    def __init__(
        self,
        model: str = MODEL,
        *,
        reply: str | Callable[[dict[str, Any]], str] = "Hello there.",
        slow_calls: int = 0,
        slow_s: float = 0.0,
        cold_s: float = 0.0,
        cached_s: float = 0.0,
        token_s: float = 0.0,
        native_tools: bool = True,
        schema: bool = True,
        logprobs: bool = True,
        one_at_a_time: bool = False,
        remembers: int = 0,
        free_s: float = 0.0,
    ) -> None:
        self.models = [model]
        self.reply = reply
        self.slow_calls, self.slow_s = slow_calls, slow_s  # the calibration: this many calls take slow_s
        self.cold_s, self.cached_s, self.token_s = cold_s, cached_s, token_s
        self.native_tools, self.schema, self.logprobs = native_tools, schema, logprobs
        self.one_at_a_time = one_at_a_time  # one slot: the next request waits for the one before
        self.remembers = remembers  # how many prompts its cache holds (0: all of them; 1: as with one slot)
        self.free_s = free_s  # how long it still works after the client stopped an answer (0.5 s on the founder's PC)
        self.requests: list[dict[str, Any]] = []
        self.model_lists = 0  # how often `/v1/models` was asked
        self.headers: list[dict[str, str]] = []
        self.down = False  # as if nothing were running: every request is refused (B4b's basic mode)
        self.dropped = 0  # answers the client stopped
        self.finished = 0
        self.running = 0
        self.most_running = 0
        self._seen: list[str] = []
        self._busy = False
        self.app = self._build()
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self.url = ""

    def _free(self) -> None:
        self._busy = False

    # ------------------------------------------------------------------------------------------- the answers
    def _wait(self, body: dict[str, Any]) -> float:
        prompt = json.dumps(body["messages"])
        cached = prompt in self._seen
        self._seen = [*(p for p in self._seen if p != prompt), prompt][-self.remembers :]
        if len(self.requests) <= self.slow_calls:
            return self.slow_s
        return self.cached_s if cached else self.cold_s

    def _deltas(self, body: dict[str, Any]) -> list[dict[str, Any]]:
        if body.get("tools") and self.native_tools:
            name = body["tools"][0]["function"]["name"]
            first = {"index": 0, "id": "call_1", "function": {"name": name, "arguments": '{"city": '}}
            return [{"tool_calls": [first]}, {"tool_calls": [{"index": 0, "function": {"arguments": '"Paris"}'}}]}]
        text = self.reply(body) if callable(self.reply) else self.reply
        if body.get("response_format") and self.schema:
            fields = body["response_format"]["json_schema"]["schema"]["properties"]
            text = json.dumps({name: (spec.get("enum") or [""])[0] for name, spec in fields.items()})
        return [{"content": piece} for piece in re.findall(r"\s*\S+", text)][: int(body["max_tokens"])]

    def _build(self) -> FastAPI:
        app = FastAPI()

        @app.get("/v1/models")
        async def models() -> Any:
            self.model_lists += 1
            if self.down:
                return JSONResponse({"error": {"message": "not running"}}, status_code=503)
            return {"object": "list", "data": [{"id": m, "object": "model"} for m in self.models]}

        @app.post("/v1/chat/completions")
        async def chat(request: Request) -> Any:
            if self.down:
                return JSONResponse({"error": {"message": "not running"}}, status_code=503)
            body = await request.json()
            self.requests.append(body)
            self.headers.append(dict(request.headers))
            if body["model"] not in self.models:
                return JSONResponse({"error": {"message": f"model {body['model']} is not loaded"}}, status_code=404)
            wait = self._wait(body)

            async def events() -> AsyncIterator[str]:
                self.running += 1
                self.most_running = max(self.most_running, self.running)
                done = mine = False
                try:
                    while self.one_at_a_time and self._busy:
                        await asyncio.sleep(0.002)
                    self._busy = mine = True
                    await asyncio.sleep(wait)
                    deltas = self._deltas(body)
                    for delta in deltas:
                        choice: dict[str, Any] = {"index": 0, "delta": delta}
                        if body.get("logprobs") and self.logprobs:
                            choice["logprobs"] = {"content": [{"token": "yes", "logprob": -0.1}]}
                        yield f"data: {json.dumps({'choices': [choice]})}\n\n"
                        await asyncio.sleep(self.token_s)
                    usage = {"prompt_tokens": 7, "completion_tokens": len(deltas)}
                    yield f"data: {json.dumps({'choices': [], 'usage': usage})}\n\n"
                    yield "data: [DONE]\n\n"
                    done = True
                finally:
                    self.running -= 1
                    if mine and not done and self.free_s:
                        asyncio.get_running_loop().call_later(self.free_s, self._free)
                    else:
                        self._busy = self._busy and not mine
                    self.finished += done
                    self.dropped += not done

            return StreamingResponse(events(), media_type="text/event-stream")

        return app

    # ------------------------------------------------------------------------------------------- start and stop
    def __enter__(self) -> FakeStrata:
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{sock.getsockname()[1]}/v1"
        self._server = uvicorn.Server(uvicorn.Config(self.app, log_level="error", lifespan="off"))
        self._thread = threading.Thread(target=self._server.run, kwargs={"sockets": [sock]}, daemon=True)
        self._thread.start()
        while not self._server.started:
            time.sleep(0.01)
        return self

    def __exit__(self, *_: object) -> None:
        assert self._server is not None and self._thread is not None
        self._server.should_exit = True
        self._server.force_exit = True
        self._thread.join(10)
