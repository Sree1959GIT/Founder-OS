"""Provider routing, privacy, cost and fallback (PRD §4, R2, R3).

Each agent type has a privacy class. `local` agents always use the local provider (Ollama). `cloud_allowed` and
`cloud` agents may use a cloud provider only when `CLOUD_ALLOWED=true`, its key exists, and the monthly cap allows it:
the type's own choice from `AGENT_MODELS`, else `DEEP_PROVIDER`. Every cloud payload goes through the privacy filter.
Any cloud failure falls back to the local provider, and the completion records `fallback_from`.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, Literal

from loguru import logger

from app.config import DeepProvider, Settings
from app.llm.base import (
    Completion,
    LLMError,
    LLMProvider,
    LLMUnavailable,
    LocalChosen,
    Message,
    StreamChunk,
    ToolSpec,
    WebAnswer,
)
from app.llm.budget import RETRY_WAIT_S, NearLimit, TokenBudget, estimate_tokens
from app.llm.cloud import AnthropicAPIProvider, GeminiProvider, OpenAICompatibleProvider
from app.llm.costs import CallRecord, CostLedger
from app.llm.fake import FakeProvider
from app.llm.local_gate import LocalGate
from app.llm.local_health import LocalModelHealth
from app.llm.local_openai import LocalOpenAIProvider
from app.llm.model_list import ModelPool
from app.llm.ollama import OllamaProvider
from app.llm.privacy import FilterReport, NameIndex, NamesUnavailable, StreamRestorer, filter_messages, filter_text

TEAM_LOCAL_S = 120.0  # B3-fix2 item 1: how long the header names an agent sent to local near the limit (F166's span)

Privacy = Literal["local", "cloud_allowed", "cloud"]


def fallback_reason(exc: LLMError) -> str:
    """Founder F19: why a cloud call fell back to Qwen, in one word the UI turns into a sentence."""
    if exc.status == 429:
        return "rate_limit"
    if exc.status in (502, 503, 504):
        return "busy"
    if exc.network or isinstance(exc, LLMUnavailable):
        return "unreachable"
    return "error"


class LLMRouter:
    def __init__(
        self,
        local: LLMProvider,
        cloud: LLMProvider | None = None,
        *,
        cloud_allowed: bool = False,
        routes: dict[str, LLMProvider | None] | None = None,
        ledger: CostLedger | None = None,
    ) -> None:
        self.local = local
        self.cloud = cloud
        self.cloud_allowed = cloud_allowed
        self.routes = routes or {}  # agent type -> its own provider; None means this type stays local
        self.ledger = ledger
        self.names: NameIndex | None = None  # set by the agent stack: what the privacy filter pseudonymises
        # MEETING_SPEC §11.12: the estimated cloud spend so far (USD, this process), and a gate every cloud call passes
        # first: the meeting's cost check-in holds cloud calls there until the owner says to continue. A gate that
        # raises `LLMUnavailable` sends the call to the local model instead.
        self.spent_usd = 0.0
        self.cloud_gate: Callable[[], Awaitable[None]] | None = None
        self.gate_local = False  # B1e (simulator and tests, fake models only): local calls wait at the gate too
        # MEETING_SPEC §11.39 (F114): the first usage or rate limit in a meeting switches the team to the local model,
        # announced once; while `stay_local` is set no call is tried against the limit again. `on_limit(provider)` is
        # told of each limit hit (the conversation manager announces the switch and sets `stay_local`).
        self.stay_local = False
        self.on_limit: Callable[..., None] | None = None
        # M7h-lite: the member's list of models, tried in order before the local model (None: the M7a single cloud
        # provider, as before). `gate` lets an owner turn go first on the local model (item 9).
        self.pool: ModelPool | None = None
        self.gate = LocalGate()
        self._warming: asyncio.Future[Any] | None = None  # B2 A5: the local model loading again in the background
        # F151: is a meeting on? (set by the conversation manager) A pending row is tried only then.
        self.in_meeting: Callable[[], bool] | None = None
        # F166 (fix round 9): agents whose calls fell to the local model while the Advisor stays on the cloud (agent
        # type -> until when, wall clock): the header says so ("… · Market Scout on local").
        self.local_agents: dict[str, float] = {}
        # B1f item 3: each cloud provider's tokens-per-minute budget (calls wait in order under its limit; a 429 whose
        # reset is soon is retried on the same model), the busy notice (the manager says it once per meeting) and the
        # switch notice for a fallback `on_limit` does not announce (the badge: never a switch mid-answer unseen)
        self.budget: TokenBudget | None = None
        self.on_busy: Callable[[str], None] | None = None
        self.on_switch: Callable[..., None] | None = None
        self.sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep

    def _limited(
        self, provider: LLMProvider, exc: LLMError, to: LLMProvider | None = None, agent_type: str = ""
    ) -> None:
        """A cloud call failed and the next model takes over. With the list (M7h-lite item 7) any switch is told to
        `on_limit` (said once per meeting); without it only a usage or rate limit is (§11.39)."""
        kind = self.pool.failed(provider, exc) if self.pool is not None and self.pool.row_of(provider) else ""
        if self.on_limit is None or (kind == "key" or (not kind and fallback_reason(exc) != "rate_limit")):
            self._switched(provider, to, agent_type)
            return
        try:
            if self.pool is not None and to is not None:
                self.on_limit(provider.name, to=to, agent=agent_type)  # F166: whose calls moved
            else:
                self.on_limit(provider.name)
        except Exception:  # the announcement must never break the call that is falling back
            logger.exception("The usage-limit notice failed")

    def _switched(self, provider: LLMProvider, to: LLMProvider | None, agent_type: str) -> None:
        """B1f item 3: a fallback `on_limit` does not announce (a refused key, a busy or failed call): the badge only,
        so a change of model mid-answer is always seen."""
        if self.on_switch is None or to is None or to is provider:
            return
        try:
            self.on_switch(provider.name, to=to, agent=agent_type)
        except Exception:  # the badge must never break the call that is falling back
            logger.exception("The switch badge failed")

    async def _admit(
        self,
        provider: LLMProvider,
        payload: list[Message],
        tools: list[ToolSpec] | None,
        *,
        priority: bool = False,
        local_ok: bool = False,
    ) -> int:
        """B1f item 3: a cloud call waits under its provider's tokens-per-minute limit. Returns the tokens counted.
        B2 A5: the Advisor's own calls (`priority`) go ahead of the team's. B3-fix2 item 1: a team call that has the
        local model to go to (`local_ok`) raises `NearLimit` rather than wait for room."""
        if not provider.is_cloud or self.budget is None:
            return 0
        tokens = estimate_tokens(payload, tools)
        await self.budget.admit(
            provider, tokens, on_busy=lambda name, _seconds: self._busy(name), priority=priority, local_ok=local_ok
        )
        return tokens

    @staticmethod
    def _team_local_ok(chain: list[LLMProvider], i: int, agent_type: str) -> bool:
        """B3-fix2 item 1: a team call (anything but the Advisor's own) whose next model is the local one (with the
        member's list, another cloud row next still takes it, M7h-lite)."""
        return agent_type != "advisor" and i + 1 < len(chain) and not chain[i + 1].is_cloud

    @staticmethod
    def _her_local_ok(chain: list[LLMProvider], i: int, agent_type: str, include_local: bool) -> bool:
        """B3-fix2 item 1: her own call has a local model to go to for this one turn (the next in the chain, or the
        caller's own: the understanding step asks the local model itself)."""
        if agent_type != "advisor":
            return False
        return not include_local or (i + 1 < len(chain) and not chain[i + 1].is_cloud)

    def _team_to_local(self, provider: LLMProvider, agent_type: str, why: str) -> None:
        """B3-fix2 item 1: near the per-minute limit an agent does its own work on the local model, quietly (the header
        names it, F166); the Advisor stays on the cloud and nothing is said."""
        logger.info("LLM {} is near its per-minute limit: {} works on the local model ({})", provider.name,
                    agent_type or "this call", why)  # fmt: skip
        if agent_type:
            self.local_agents[agent_type] = time.time() + TEAM_LOCAL_S

    def _per_minute(self, provider: LLMProvider, exc: LLMError) -> bool:
        """A 429 for the per-minute limit that resets within `RETRY_WAIT_S` (the kind B1f retried on the same model;
        not a used-up quota or a long limit, which keep §11.39's announced switch): the budget learns it."""
        if not provider.is_cloud or self.budget is None or exc.status != 429:
            return False
        from app.llm.model_list import classify

        if classify(exc)[0] != "rate_limit":
            return False
        wait = self.budget.refused(provider, exc.detail or str(exc), getattr(exc, "retry_after", None))
        return wait is not None and wait <= RETRY_WAIT_S

    @property
    def cloud_mode(self) -> bool:
        """The owner's model choice is the cloud (allowed, not switched to local)."""
        return bool(self.cloud_allowed and not self.stay_local)

    async def local_cold(self) -> bool:
        """B2 A5: in Cloud mode, is the local model out of memory (Ollama unloaded it)? A quick step then never waits
        for its reload (94 s on 13 Dec): it uses the cloud or skips, and the model is loaded again in the background
        for the calls that must stay local. False when unknown, or in Local mode (there every call waits for it)."""
        if not self.cloud_mode:
            return False
        probe = getattr(self.local, "loaded", None)
        if not callable(probe):
            return False
        try:
            warm = bool(await probe())
        except Exception:  # unknown: never skip on a failed check
            return False
        if not warm:
            self._warm_local()
        return not warm

    def _warm_local(self) -> None:
        load = getattr(self.local, "ensure_loaded", None)
        if not callable(load) or (self._warming is not None and not self._warming.done()):
            return
        try:
            self._warming = asyncio.ensure_future(load())
        except RuntimeError:  # no running loop
            self._warming = None

    def _busy(self, name: str) -> None:
        if self.on_busy is None:
            return
        try:
            self.on_busy(name)
        except Exception:  # the notice must never break the call
            logger.exception("The busy notice failed")

    def _spent(self, provider: LLMProvider, estimated: int, completion: Completion | None) -> None:
        if self.budget is None or not estimated or completion is None or completion.usage is None:
            return
        self.budget.spent(provider, estimated, completion.usage.input_tokens + completion.usage.output_tokens)

    def _retry_wait(self, provider: LLMProvider, exc: LLMError, tries: int) -> float | None:
        """B1f item 3: a cloud call refused for its per-minute limit is retried on the same model once its reset comes,
        when that is soon (twice at most): the meeting stays on one model. None: move on to the next model."""
        if not provider.is_cloud or self.budget is None or exc.status != 429 or tries >= 2:
            return None
        from app.llm.model_list import classify

        if classify(exc)[0] != "rate_limit":
            return None  # a used-up quota does not come back in seconds
        wait = self.budget.refused(provider, exc.detail or str(exc), getattr(exc, "retry_after", None))
        if wait is None or wait > RETRY_WAIT_S:
            return None
        self._busy(provider.name)
        return max(wait, 0.2)

    async def wait_warm(self, privacy: Privacy, *, needs_tools: bool = False, agent_type: str = "") -> None:
        """B4a: an agent's call that goes to a local model still warming up waits until it is ready (or found slow, or
        off). The owner's own turns never wait here."""
        health = getattr(self.primary(privacy, needs_tools=needs_tools, agent_type=agent_type), "health", None)
        if isinstance(health, LocalModelHealth):
            await health.wait_warm()

    def cloud_ready(self, agent_type: str = "") -> bool:
        """Is any cloud model ready for a `cloud` call now (allowed, not cooling, under the cap)?"""
        return any(p.is_cloud for p in self.chain("cloud", agent_type=agent_type))

    async def local_call(
        self, provider: LLMProvider, messages: list[Message], json_schema: dict[str, Any] | None = None
    ) -> Completion:
        """A call on a local model, through the gate (an owner turn goes first, item 9)."""
        return await self.gate.run(
            lambda: provider.complete(messages, json_schema=json_schema), cuttable=getattr(provider, "cuttable", False)
        )

    def _cloud_for(self, agent_type: str) -> LLMProvider | None:
        return self.routes.get(agent_type, self.cloud)

    def chain(self, privacy: Privacy, *, needs_tools: bool = False, agent_type: str = "") -> list[LLMProvider]:
        """Providers to try in order. Local agents never see a cloud provider (PRD R2)."""
        if privacy == "local" or not self.cloud_allowed or self.stay_local:
            return [self.local]
        if self.pool is not None and agent_type not in self.routes:
            # M7h-lite: the member's ready rows in order (privacy, "Local only" and the cap skip them), Local last
            rows = [p for p in self.pool.chain() if not (needs_tools and not p.supports_tools)]
            if self.ledger is not None:
                for provider in list(rows):
                    refusal = self.ledger.refusal(provider.model)
                    if refusal:
                        logger.warning("Skipping {} for {}: {}", provider.model, agent_type or "this call", refusal)
                        rows.remove(provider)
            # F151: a "not checked yet" row is tried once, quietly, when the rows above fail, before Local
            meeting = self.in_meeting is not None and self.in_meeting()
            trials = [p for p in self.pool.trials() if not (needs_tools and not p.supports_tools)] if meeting else []
            return [*rows, *trials, self.local]
        cloud = self._cloud_for(agent_type)
        if cloud is None or (needs_tools and not cloud.supports_tools):
            return [self.local]
        refusal = self.ledger.refusal(cloud.model) if self.ledger is not None else None
        if refusal:
            logger.warning("Using the local model for {}: {}", agent_type or "this call", refusal)
            return [self.local]
        return [cloud, self.local]

    def cloud_capped(self) -> str | None:
        """B3-fix2 item 22 (15 Dec: the top bar said "Cloud: Groq" and she said "I'm using your Groq key" while every
        cloud call was skipped at the monthly cap): why no cloud model may be called this month, or None."""
        if self.ledger is None or not self.cloud_allowed:
            return None
        models = [p.model for p in self.pool.chain()] if self.pool is not None else []
        if not models and self.cloud is not None and getattr(self.cloud, "is_cloud", False):
            models = [self.cloud.model]
        if not models:
            return None
        refusals = [self.ledger.refusal(m) for m in models]
        capped = [r for r in refusals if r and "cap" in r]
        return capped[0] if capped and len(capped) == len(refusals) else None

    def primary(self, privacy: Privacy, *, needs_tools: bool = False, agent_type: str = "") -> LLMProvider:
        return self.chain(privacy, needs_tools=needs_tools, agent_type=agent_type)[0]

    def _payload(self, provider: LLMProvider, messages: list[Message]) -> tuple[list[Message], FilterReport]:
        if not provider.is_cloud:
            return messages, FilterReport()
        try:
            filtered, report = filter_messages(messages, self.names)
        except NamesUnavailable as exc:  # fails closed: the chain moves on to the local model
            raise LLMUnavailable(f"the privacy filter could not read the names to hide: {exc}") from exc
        if report.total:
            logger.info("Privacy filter on the {} payload: {} items removed", provider.name, report.total)
        return filtered, report

    def _record(
        self,
        provider: LLMProvider,
        agent_type: str,
        started: float,
        report: FilterReport,
        completion: Completion | None = None,
        failed_from: str | None = None,
        error: str | None = None,
    ) -> None:
        usage = completion.usage if completion is not None else None
        cost = None
        if not provider.is_cloud:
            cost = 0.0
        elif usage is not None and self.ledger is not None:
            cost = self.ledger.estimate(provider.model, usage)
            self.spent_usd += cost or 0.0
        if completion is not None:
            completion.fallback_from = failed_from or completion.fallback_from
            completion.est_cost_usd = cost
        if self.ledger is None:
            return
        self.ledger.record(
            CallRecord(
                agent_type=agent_type,
                provider=provider.name,
                model=provider.model,
                is_cloud=provider.is_cloud,
                input_tokens=usage.input_tokens if usage else 0,
                output_tokens=usage.output_tokens if usage else 0,
                latency_ms=round((time.perf_counter() - started) * 1000, 1),
                est_cost_usd=cost,
                fallback_from=failed_from,
                filtered_items=report.total,
                error=error,
            )
        )

    def _with_real_names(self, provider: LLMProvider, completion: Completion) -> Completion:
        if not provider.is_cloud or self.names is None:
            return completion
        return completion.model_copy(
            update={
                "text": self.names.restore(completion.text),
                "tool_calls": [
                    c.model_copy(update={"arguments": self.names.restore_value(c.arguments)})
                    for c in completion.tool_calls
                ],
            }
        )

    async def complete(
        self,
        privacy: Privacy,
        messages: list[Message],
        tools: list[ToolSpec] | None = None,
        json_schema: dict[str, Any] | None = None,
        *,
        agent_type: str = "",
        include_local: bool = True,
        quick: bool = False,
    ) -> Completion:
        """`quick` (B2 A5): a step the owner waits on that has a fallback of its own (the planner's default team, the
        rules of a decision): in Cloud mode it never waits for the local model's reload."""
        chain = self.chain(privacy, needs_tools=bool(tools), agent_type=agent_type)
        if quick and chain == [self.local] and await self.local_cold():
            raise LLMUnavailable("the local model is not loaded; a quick step in Cloud mode does not wait for it")
        if not include_local:  # the caller asks the local model itself (the understanding step, F138)
            chain = [p for p in chain if p.is_cloud]
            if not chain:
                raise LLMUnavailable("no cloud model is ready")
        failed: str | None = None
        reason = "error"
        to_local = False
        for i, provider in enumerate(chain):
            if provider.is_cloud and (to_local or self._local_after(chain, i)):
                continue  # B2b-fix item 6: the owner chose local: no cloud provider is tried, even for a queued call
            tries = 0
            answered: Completion | None = None
            while True:
                report = FilterReport()
                started = time.perf_counter()
                estimated = 0
                try:
                    if (provider.is_cloud or self.gate_local) and self.cloud_gate is not None:
                        await self.cloud_gate()
                    payload, report = self._payload(provider, messages)
                    estimated = await self._admit(
                        provider,
                        payload,
                        tools,
                        priority=agent_type == "advisor",
                        local_ok=self._team_local_ok(chain, i, agent_type)
                        or self._her_local_ok(chain, i, agent_type, include_local),
                    )
                    if self.pool is not None and provider.is_cloud:
                        self.pool.trying(provider)
                    if provider.is_cloud:
                        completion = await provider.complete(payload, tools=tools, json_schema=json_schema)
                    else:
                        completion = await self.gate.run(
                            lambda: provider.complete(payload, tools=tools, json_schema=json_schema),  # noqa: B023
                            cuttable=getattr(provider, "cuttable", False),
                        )
                except NearLimit as near:
                    if agent_type == "advisor":
                        # B3-fix2 item 1: her own minute is full: this one turn is the local model's (said by nobody;
                        # her next turn tries the cloud again)
                        logger.info("LLM {}: no room for the Advisor's call this minute ({}); this turn is local",
                                    provider.name, near)  # fmt: skip
                        if i == len(chain) - 1:
                            raise LLMUnavailable(f"{provider.name} has no room this minute") from near
                    else:
                        self._team_to_local(provider, agent_type, str(near))
                    to_local = True  # B3-fix2 item 1: the team's call goes local; the Advisor keeps the cloud
                    break
                except (LLMError, TimeoutError) as caught:
                    exc = _as_llm_error(caught)
                    if isinstance(exc, LocalChosen) and i < len(chain) - 1:
                        to_local = True  # B2b-fix item 6: never "groq failed, falling back to groq"
                        break
                    if self._team_local_ok(chain, i, agent_type) and self._per_minute(provider, exc):
                        self._record(provider, agent_type, started, report, failed_from=failed, error="NearLimit")
                        self._team_to_local(provider, agent_type, "a 429 for the per-minute limit")
                        to_local = True  # B3-fix2 item 1: no retry wait for a team call, no switch for her
                        break
                    self._record(provider, agent_type, started, report, failed_from=failed, error=type(exc).__name__)
                    wait = self._retry_wait(provider, exc, tries)
                    if wait is not None:
                        tries += 1
                        logger.info("LLM {} is at its per-minute limit: the call waits {:.1f} s", provider.name, wait)
                        await self.sleep(wait)
                        continue
                    if self.pool is not None and i == len(chain) - 1 and provider.is_cloud:
                        self.pool.failed(provider, exc)
                    if i == len(chain) - 1:
                        raise exc from caught
                    logger.warning("LLM {} failed, falling back to {}: {}", provider.name, chain[i + 1].name, exc)
                    failed, reason = provider.name, fallback_reason(exc)
                    self._limited(provider, exc, chain[i + 1], agent_type)
                    break
                self._spent(provider, estimated, completion)
                answered = completion
                break
            if answered is None:
                continue  # this provider failed: the next one takes the call
            completion = answered
            self._record(provider, agent_type, started, report, completion, failed)
            if self.pool is not None and provider.is_cloud:
                self.pool.answered(provider)  # F151: a pending row that answered is Ready from now on
            if failed:
                completion.fallback_reason = reason
            return self._with_real_names(provider, completion)
        raise LLMError("no provider available")  # unreachable: the chain is never empty

    async def stream(
        self,
        privacy: Privacy,
        messages: list[Message],
        tools: list[ToolSpec] | None = None,
        json_schema: dict[str, Any] | None = None,
        *,
        agent_type: str = "",
    ) -> AsyncIterator[StreamChunk]:
        """Stream from the first provider that answers. Fallback only happens before the first chunk."""
        chain = self.chain(privacy, needs_tools=bool(tools), agent_type=agent_type)
        failed: str | None = None
        reason = "error"
        retries: dict[int, int] = {}
        i = 0
        to_local = False
        while i < len(chain):
            provider = chain[i]
            if provider.is_cloud and (to_local or self._local_after(chain, i)):
                i += 1  # B2b-fix item 6: the owner chose local: no cloud provider is tried
                continue
            report = FilterReport()
            started_at = time.perf_counter()
            started = False
            restorer = StreamRestorer(self.names if provider.is_cloud else None)
            chunks: AsyncIterator[StreamChunk] | None = None
            try:
                if (provider.is_cloud or self.gate_local) and self.cloud_gate is not None:
                    await self.cloud_gate()
                payload, report = self._payload(provider, messages)
                await self._admit(provider, payload, tools, local_ok=self._team_local_ok(chain, i, agent_type))
                if getattr(
                    provider, "cuttable", False
                ):  # B4-fix1: a streamed answer waits for the owner's turn too, or is cut for it
                    chunks = self.gate.stream(
                        lambda m: provider.complete(m, tools=tools, json_schema=json_schema, stream=True),  # noqa: B023
                        payload,
                    )
                else:
                    chunks = await provider.complete(payload, tools=tools, json_schema=json_schema, stream=True)
                async for chunk in chunks:
                    started = True
                    if chunk.done:
                        delta = restorer.feed(chunk.delta) + restorer.flush()
                        if chunk.completion is not None:
                            self._record(provider, agent_type, started_at, report, chunk.completion, failed)
                            if failed:
                                chunk.completion.fallback_reason = reason
                            chunk = chunk.model_copy(
                                update={"completion": self._with_real_names(provider, chunk.completion)}
                            )
                        yield chunk.model_copy(update={"delta": delta})
                    else:
                        delta = restorer.feed(chunk.delta)
                        if delta:
                            yield chunk.model_copy(update={"delta": delta})
                return
            except NearLimit as near:
                self._team_to_local(provider, agent_type, str(near))
                to_local, i = True, i + 1  # B3-fix2 item 1
                continue
            except (LLMError, TimeoutError) as caught:
                exc = _as_llm_error(caught)
                if isinstance(exc, LocalChosen) and not started and i < len(chain) - 1:
                    to_local, i = True, i + 1  # B2b-fix item 6
                    continue
                if not started and self._team_local_ok(chain, i, agent_type) and self._per_minute(provider, exc):
                    self._team_to_local(provider, agent_type, "a 429 for the per-minute limit")
                    to_local, i = True, i + 1  # B3-fix2 item 1
                    continue
                self._record(provider, agent_type, started_at, report, failed_from=failed, error=type(exc).__name__)
                wait = None if started else self._retry_wait(provider, exc, retries.get(i, 0))
                if wait is not None:
                    retries[i] = retries.get(i, 0) + 1
                    await self.sleep(wait)
                    continue  # B1f item 3: the same model, once its per-minute limit resets
                if started or i == len(chain) - 1:
                    if self.pool is not None and provider.is_cloud:
                        self.pool.failed(provider, exc)
                    raise exc from caught
                logger.warning("LLM {} failed, falling back to {}: {}", provider.name, chain[i + 1].name, exc)
                failed, reason = provider.name, fallback_reason(exc)
                self._limited(provider, exc, chain[i + 1], agent_type)
                i += 1
            finally:
                close = getattr(chunks, "aclose", None)
                if close is not None:  # B4a: a stream nobody reads any more is closed now, so the model stops working
                    with contextlib.suppress(Exception):
                        await close()

    def _local_after(self, chain: list[LLMProvider], i: int) -> bool:
        """B2b-fix item 6: the owner chose the local model (`stay_local`) and the local model is later in this chain (a
        call whose chain was made before the choice): the cloud entries are skipped."""
        return self.stay_local and any(not p.is_cloud for p in chain[i + 1 :])

    def can_search_web(self, privacy: Privacy, agent_type: str) -> bool:
        return any(p.is_cloud and p.supports_web_search for p in self.chain(privacy, agent_type=agent_type))

    async def web_search(self, privacy: Privacy, query: str, *, agent_type: str = "") -> WebAnswer:
        """A grounded search through the agent's cloud provider. The query goes through the privacy filter too."""
        provider = next((p for p in self.chain(privacy, agent_type=agent_type) if p.is_cloud), None)
        if provider is None or not provider.supports_web_search:
            raise LLMUnavailable("web search needs a cloud provider that supports it")
        report = FilterReport()
        try:
            if self.names is not None:
                self.names.refresh()
        except NamesUnavailable as exc:
            raise LLMUnavailable(f"the privacy filter could not read the names to hide: {exc}") from exc
        cleaned = filter_text(query, report, self.names)
        started = time.perf_counter()
        try:
            answer = await provider.web_search(cleaned)
        except LLMError as exc:
            self._record(provider, agent_type, started, report, error=type(exc).__name__)
            raise
        self._record(provider, agent_type, started, report, answer.completion)
        if self.names is not None:
            answer = answer.model_copy(update={"text": self.names.restore(answer.text)})
        return answer


def _as_llm_error(exc: BaseException) -> LLMError:
    """A provider that did not answer in time is a failure like any other: the next model takes over (item 4)."""
    if isinstance(exc, LLMError):
        return exc
    return LLMUnavailable("the model did not answer in time (timeout)", network=True)


def build_local_provider(settings: Settings) -> LLMProvider:
    if settings.llm_provider == "fake":
        return FakeProvider(
            name="fake", model="fake-model", text=settings.llm_fake_text or "OK.", intent_json=settings.llm_fake_intent
        )
    if settings.llm_provider == "strata":
        return build_strata_provider(settings)
    return OllamaProvider(
        settings.ollama_base_url,
        settings.ollama_chat_model,
        embed_model=settings.ollama_embed_model,
        think=settings.ollama_think,
        keep_alive=settings.ollama_keep_alive or None,
        num_ctx=settings.ollama_num_ctx,
        timeout_s=settings.llm_timeout_s,
    )


def build_strata_provider(settings: Settings) -> LocalOpenAIProvider:
    """B4a: Strata (or any server on this computer that speaks OpenAI's API)."""
    return LocalOpenAIProvider(
        settings.local_llm_url,
        settings.local_llm_model,
        label=settings.local_llm_label,
        max_tokens=settings.local_llm_max_tokens,
        tools_mode=settings.local_llm_tools,
        json_mode=settings.local_llm_json,
        timeout_s=settings.llm_timeout_s,
        health=LocalModelHealth(slow_turn_s=settings.local_slow_turn_s),
    )


def build_fast_provider(settings: Settings) -> LLMProvider | None:
    """The conversation lane's small model, or None (then the lane answers from templates)."""
    if settings.fast_lane_model and settings.llm_provider == "strata":
        # B4 decision 1: one model for everything spoken. A second one in Ollama would take the GPU memory it needs.
        logger.info("FAST_LANE_MODEL is not used while Strata is the chat model")
        return None
    if not settings.fast_lane_model or settings.llm_provider == "fake":
        return None
    return OllamaProvider(
        settings.ollama_base_url,
        settings.fast_lane_model,
        think=False,
        keep_alive=settings.ollama_keep_alive or None,
        num_ctx=settings.ollama_num_ctx,
        timeout_s=settings.fast_lane_timeout_s,
    )


def build_named_provider(settings: Settings, name: DeepProvider, model: str = "") -> LLMProvider | None:
    """A cloud provider by name, or None when it is not configured. Keys come from settings, never from code."""
    timeout = settings.llm_timeout_s
    match name:
        case DeepProvider.ANTHROPIC if settings.anthropic_api_key is not None:
            key = settings.anthropic_api_key.get_secret_value()
            return AnthropicAPIProvider(key, model or settings.claude_model, timeout_s=timeout)
        case DeepProvider.GEMINI if settings.provider_configured(DeepProvider.GEMINI):
            if settings.gemini_backend == "vertex":
                assert settings.vertex_api_key is not None
                key = settings.vertex_api_key.get_secret_value()
                return GeminiProvider(key, model or settings.gemini_model, timeout_s=timeout, backend="vertex")
            assert settings.gemini_api_key is not None
            key = settings.gemini_api_key.get_secret_value()
            return GeminiProvider(key, model or settings.gemini_model, timeout_s=timeout)
        case DeepProvider.OPENAI if settings.openai_api_key is not None:
            key = settings.openai_api_key.get_secret_value()
            return OpenAICompatibleProvider(
                key, model or settings.openai_model, name="openai", base_url=settings.openai_base_url, timeout_s=timeout
            )
        case DeepProvider.OPENAI_COMPATIBLE if settings.provider_configured(DeepProvider.OPENAI_COMPATIBLE):
            assert settings.openai_compatible_api_key is not None
            key = settings.openai_compatible_api_key.get_secret_value()
            return OpenAICompatibleProvider(
                key,
                model or settings.openai_compatible_model,
                name="openai_compatible",
                base_url=settings.openai_compatible_base_url,
                timeout_s=timeout,
            )
        case _:
            return None


def build_cloud_provider(settings: Settings) -> LLMProvider | None:
    """The default deep-work provider, or None when cloud is off or not configured (then everything runs locally)."""
    if settings.llm_provider == "fake" and settings.llm_fake_cloud_tpm > 0:
        from app.llm.fake import TpmFakeCloud

        # B3-fix2 item 1 (the simulator, fake models only): a fake Groq that enforces a tokens-per-minute limit
        return TpmFakeCloud(
            settings.llm_fake_cloud_tpm, text=settings.llm_fake_text or "OK.", intent_json=settings.llm_fake_intent
        )
    return build_named_provider(settings, settings.effective_deep_provider())


def build_routes(settings: Settings) -> dict[str, LLMProvider | None]:
    """`AGENT_MODELS`: per agent type, "provider" or "provider:model". A bad entry is reported and ignored."""
    routes: dict[str, LLMProvider | None] = {}
    if not settings.cloud_allowed:
        return routes
    for agent_type, choice in settings.agent_models.items():
        name, _, model = choice.partition(":")
        try:
            provider_name = DeepProvider(name.strip())
        except ValueError:
            logger.warning("AGENT_MODELS: unknown provider {!r} for {}; ignoring it", name, agent_type)
            continue
        if provider_name is DeepProvider.OLLAMA:
            routes[agent_type] = None
            continue
        provider = build_named_provider(settings, provider_name, model.strip())
        if provider is None:
            logger.warning("AGENT_MODELS: {} has no key for {}; ignoring it", name, agent_type)
            continue
        routes[agent_type] = provider
    return routes


def build_router(settings: Settings) -> LLMRouter:
    router = LLMRouter(
        build_local_provider(settings),
        build_cloud_provider(settings),
        cloud_allowed=settings.cloud_allowed,
        routes=build_routes(settings),
        ledger=CostLedger(
            settings.workspace_data_dir() / "llm_calls.jsonl",
            monthly_cap_usd=settings.cloud_monthly_cap_usd,
            prices={model: (float(p[0]), float(p[1])) for model, p in settings.llm_prices.items()},
        ),
    )
    router.budget = TokenBudget(settings.llm_tpm_limits)  # B1f item 3
    return router
