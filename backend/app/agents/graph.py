"""The agent graph (LangGraph) and the run manager.

    plan ──Send(instance)──▶ agent (N instances, in parallel, capped) ──▶ verify ──▶ advise ──▶ END
      │                        ▲                                           │           ▲
      │                        └───────────── next stage of the team ──────┘           │
      └──(no team: chitchat)───────────────────────────────────────────────────────────┘

- **plan**: the Planner picks the intent and the team; then the team-approval policy applies (`TEAM_APPROVAL`:
  `always` | `cloud_only` (default: only teams with a cloud agent wait for the founder) | `never`).
- **agent**: one node per instance via LangGraph `Send`. Concurrency is capped by two semaphores shared by all
  runs (`MAX_LOCAL_AGENTS`=2, `MAX_CLOUD_AGENTS`=6); extra instances wait as `queued`. Each instance's answer is
  checked by the Verifier and sent back once (inside `AgentRunner`).
- **verify**: joins the fan-out, then sends the next stage of the team, which sees the earlier stages' findings.
- **advise**: the Advisor streams the reply to the chat; its numbers are verified against all tool results.
"""

from __future__ import annotations

import asyncio
import contextlib
import operator
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send
from loguru import logger
from pydantic import BaseModel, Field

from app.agents.cash_risk import CashRisk, cash_risk, wants_warning
from app.agents.decision_frame import DecisionFrame, build_frame
from app.agents.events import Artifact, Citation, EventBus
from app.agents.horizon import beyond, beyond_issue
from app.agents.registry import REGISTRY
from app.agents.runtime import (
    AgentInstance,
    AgentResult,
    AgentRunner,
    Plan,
    _plan_decision,
    _team,
    advise,
    honest_status,
    metrics_named,
    plan,
    proposal_change_line,
    stand_in_note,
    team_impact,
    team_projection,
)
from app.agents.sources import vault_checker
from app.agents.specialists import MemoRef
from app.agents.tools import DecisionImpact, ToolContext
from app.agents.verification import Verification, not_run, verification
from app.agents.verifier import extract_figures, number_supported, verify_numbers
from app.decision.base import DecisionService
from app.engine.metrics import METRICS
from app.knowledge import brains
from app.llm.base import Usage
from app.llm.local_gate import ASKED
from app.llm.router import LLMRouter
from app.llm.spend import SpendReport, money, spend_of, usd_text
from app.vault.decisions import DecisionRecord


class RunCancelled(Exception):
    pass


class GraphState(TypedDict, total=False):
    run_id: str
    message: str
    plan: Plan
    approved: bool
    results: Annotated[list[AgentResult], operator.add]
    instance: AgentInstance
    answer: str
    advisor: dict[str, Any]


class MetricOut(BaseModel):
    metric: str
    label: str
    value: float | None
    unit: str
    as_of: str
    agent_id: str
    lineage: dict[str, Any]


def _removed_before_shown(results: list[AgentResult]) -> list[str]:
    """Audit lines about a figure the source check then took out: the founder never saw it, so it is counted as a
    removed claim (the chip by the badge), not as a failure of the figures that are shown."""
    resolved: list[str] = []
    for r in results:
        gone = list(r.removed_figures)
        for issue in r.issues:
            if not issue.startswith("number without lineage"):
                continue
            figures = extract_figures(issue.split(":", 1)[1])
            if figures and gone and all(number_supported(f, gone) for f in figures):
                resolved.append(f"{r.name}: {issue}")
    return resolved


class ChatResult(BaseModel):
    run_id: str
    message: str
    answer: str
    intent: str
    decision_type: str | None = None
    reversibility: str | None = None
    planner: str
    intent_decision_id: str | None = Field(
        default=None, description="Decision-log id of the intent choice (to record a correction for Laya)"
    )
    team: list[AgentInstance]
    approved: bool
    agents: list[AgentResult]
    metrics: list[MetricOut] = Field(description="Every metric the team computed, with its full lineage")
    artifacts: list[Artifact]
    citations: list[Citation] = Field(description="Only the sources the agents' answers name")
    past_decisions: list[DecisionRecord] = Field(
        default_factory=list, description="Decisions already on record for this topic"
    )
    decision_impact: DecisionImpact | None = Field(
        default=None, description="What this decision does to costs and runway, computed in code"
    )
    decision_frame: DecisionFrame | None = Field(
        default=None, description="Type, cost model, options and goal check, computed in code"
    )
    assumptions_to_confirm: int = Field(0, description="Placeholder inputs the answer rests on")
    memo: MemoRef | None = Field(default=None, description="The decision memo this run wrote")
    cash_risk: CashRisk | None = Field(default=None, description="Monte Carlo cash-out warning, when it was given")
    est_cost_usd: float | None = Field(default=0.0, description="None: a cloud model with no known price was used")
    spend: SpendReport = Field(default_factory=SpendReport, description="Founder F12: the cost, counted in code")
    cost_shown: str = Field("", description="Founder F12b: the run's cost in the member's currency ('about ₹26')")
    proposal_changed_from: str = Field("", description="Founder F13: the option proposed before this answer, if other")
    verified: bool
    verification: Verification = Field(
        default_factory=lambda: Verification(state="not_verified"),
        description="The badge: verified, figures verified with assumptions to confirm, or not verified (with reasons)",
    )
    issues: list[str]
    advisor_provider: str
    advisor_model: str
    usage: Usage
    timings_ms: dict[str, float]
    elapsed_ms: float
    status: str = "done"


class DeltaQueue(asyncio.Queue["str | None"]):
    """The Advisor's text as it is let out. The canvas reads this queue; the voice reads a `tap()` of it (M5).

    A tap starts with everything said so far, then gets each new piece, so two readers never split one answer.
    """

    def __init__(self) -> None:
        super().__init__()
        self.said: list[str | None] = []
        self.taps: list[asyncio.Queue[str | None]] = []

    def put_nowait(self, item: str | None) -> None:
        self.said.append(item)
        for tap in self.taps:
            tap.put_nowait(item)
        super().put_nowait(item)

    def tap(self) -> asyncio.Queue[str | None]:
        copy: asyncio.Queue[str | None] = asyncio.Queue()
        for item in self.said:
            copy.put_nowait(item)
        self.taps.append(copy)
        return copy


PROGRESS_VERIFYING = "Verifying…"
PROGRESS_DONE = "Done"


def progress_line(step: int, steps: int, agents: list[str]) -> str:
    """ "Step 2 of 3: Market Scout working…" (founder RL2): the stage running now, for the conversation panel."""
    if len(agents) <= 1:
        who = agents[0] if agents else "The team"
        return f"Step {step} of {steps}: {who} working…"
    names = ", ".join(agents[:-1]) + f" and {agents[-1]}"
    return f"Step {step} of {steps}: {names} working…"


@dataclass
class RunContext:
    run_id: str
    message: str
    deltas: DeltaQueue = field(default_factory=lambda: DeltaQueue())
    approval: asyncio.Event = field(default_factory=asyncio.Event)
    approved: bool | None = None
    timings: dict[str, float] = field(default_factory=dict)
    task: asyncio.Task[ChatResult] | None = None
    result: ChatResult | None = None
    plan: Plan | None = None
    plan_override: Plan | None = None
    team_edit: TeamEdit | None = None
    agent_tasks: dict[str, asyncio.Task[AgentResult]] = field(default_factory=dict)
    stop_agents: set[str] = field(default_factory=set)
    new_briefs: dict[str, str] = field(default_factory=dict)
    context: Any = None  # the conversation lane's frozen run snapshot
    cash_risk: CashRisk | None = None
    streamed: bool = False  # someone is reading `deltas`: each piece of text goes to one reader
    # Founder re-test R8: re-running one agent keeps the others' findings. Agent id (in this run's team) -> the
    # result that agent gave in the run this one replaces. An agent listed here does not run again.
    reuse: dict[str, AgentResult] = field(default_factory=dict)
    # Founder re-test S1: the founder stopped this run. Whatever the graph still returns, it never becomes an answer.
    cancel_requested: bool = False
    progress: str = ""  # founder RL2: the stage line the panel shows ("Step 1 of 3: Librarian working…")
    # Founder F8: agent id -> set when the member says "Continue on Qwen" for a slow cloud agent.
    go_local: dict[str, asyncio.Event] = field(default_factory=dict)
    # M7g-2a (brief item 2): a decision's team is agreed with the founder before it starts, whatever the policy.
    agree: bool = False
    # M7g-2a (brief item 3): the founder asked for this one agent; it answers as itself, not through the Advisor.
    solo: str | None = None
    # B1f item 1: the agent the owner asked, kept when its run gives no answer of its own (`solo` is then cleared so
    # the screen shows the Advisor's text), so the voice still answers in that agent's voice and never drops it.
    asked_agent: str | None = None
    asked_at: float = field(default_factory=lambda: time.perf_counter())  # B1f: when he asked (moves after count)
    # Founder answers (3 Dec): agents a proposed team always has (the agent the founder was talking to; Market
    # Scout for a place). The founder can still take anyone off.
    include: list[str] = field(default_factory=list)
    # F53, MEETING_SPEC §9: an exploring lookup or a one-to-one question. Not a team, so never waits for approval.
    lookup: bool = False
    # B4b (7.7): the thread this run belongs to and its decision in clean words: what an agent's memory is kept under
    thread_id: str = ""
    decision: str = ""


class TeamEdit(BaseModel):
    """What the founder changed when approving a team (PRD F3: approve / edit briefs / add / remove)."""

    briefs: dict[str, str] = Field(default_factory=dict, description="Agent id -> new brief")
    remove: list[str] = Field(default_factory=list, description="Agent ids to leave out")
    add: list[dict[str, str]] = Field(default_factory=list, description='Each {"type": ..., "brief": ...}')
    local_only: bool = Field(False, description="Run everyone on the local model: nothing leaves this PC")


class RerunOutcome(BaseModel):
    restarted: bool = Field(description="True: restarted inside the running team; false: a new run was started")
    run_id: str
    agent_id: str | None = None


def _option_named(chosen: str, names: set[str]) -> str:
    """Founder F13b: the frame option a memo's `chosen` names, ignoring case and spacing ("" when none)."""
    wanted = " ".join(chosen.casefold().split())
    return next((n for n in names if " ".join(n.casefold().split()) == wanted), "") if wanted else ""


class AgentOrchestrator:
    """Builds the LangGraph graph once and runs it per chat message."""

    def __init__(
        self,
        router: LLMRouter,
        decisions: DecisionService,
        bus: EventBus,
        ctx_factory: Callable[[str], ToolContext],
        *,
        approval_policy: str = "cloud_only",
        approval_timeout_s: float = 300.0,
        max_local: int = 2,
        max_cloud: int = 6,
        max_steps: int = 4,
        cash_risk_warn_at: float = 2.0,
        stage_delay_s: float = 0.0,
        slow_after_s: float = 0.0,
        slow_min_s: float = 15.0,
    ) -> None:
        self.router = router
        self.decisions = decisions
        self.bus = bus
        self.ctx_factory = ctx_factory
        self.approval_policy = approval_policy
        self.approval_timeout_s = approval_timeout_s
        self.max_local, self.max_cloud = max_local, max_cloud
        self.local_slots = asyncio.Semaphore(max_local)
        self.cloud_slots = asyncio.Semaphore(max_cloud)
        self.max_steps = max_steps
        self.cash_risk_warn_at = cash_risk_warn_at  # above 1: never warn
        # Founder RL2 (2026-11-16), dev only: a pause before each stage, so a live test can hit a chosen stage.
        self.stage_delay_s = stage_delay_s
        self.slow_after_s, self.slow_min_s = slow_after_s, slow_min_s  # founder F8 (0: never offer Qwen)
        # Founder F12: (the member's currency, USD -> it), set by the app at startup from Settings and today's rate.
        self.currency_rate: Callable[[], tuple[str, float]] = lambda: ("USD", 1.0)
        self.runs: dict[str, RunContext] = {}
        # B1f, dev only (fake models: the simulator and the browser tests): an agent asked alone that is slow
        # ("delay_s", throttled Groq then Gemini on 13 Dec) or whose own call fails ("fail", Groq's 429)
        self.dev_agents: dict[str, dict[str, Any]] = {}
        self.dev_team_s = (
            0.0  # B2b item 3 (simulator and tests, fake models only): an agreed team's research takes this
        )
        self.dev_plan_s = 0.0  # B3-fix5 C4 (simulator and tests, fake models only): planning a decision takes this
        self.graph = self._build()

    # ---------------------------------------------------------------- graph
    def _build(self) -> Any:
        g: StateGraph[GraphState] = StateGraph(GraphState)
        g.add_node("plan", self._plan_node)
        g.add_node("agent", self._agent_node)
        g.add_node("verify", self._verify_node)
        g.add_node("advise", self._advise_node)
        g.add_edge(START, "plan")
        g.add_conditional_edges("plan", self._fan_out, ["agent", "advise"])
        g.add_edge("agent", "verify")
        g.add_conditional_edges("verify", self._next_stage, ["agent", "advise"])
        g.add_edge("advise", END)
        return g.compile()

    def needs_approval(self, team: list[AgentInstance]) -> bool:
        if not team or self.approval_policy == "never":
            return False
        # Founder note 63: a one-metric lookup is a local routine whose answer code writes; there is no team to approve.
        if all(i.fast_metric is not None and not i.is_cloud for i in team):
            return False
        return self.approval_policy == "always" or any(i.is_cloud for i in team)

    async def _plan_node(self, state: GraphState) -> dict[str, Any]:
        run = self.runs[state["run_id"]]
        started = time.perf_counter()
        if run.agree and run.plan_override is None and self.dev_plan_s > 0:
            await asyncio.sleep(self.dev_plan_s)  # B3-fix5 C4 (dev only, fake models): qwen3:8b's slow planner
        he_waits = ASKED.set(True)  # for the plan, before the team's own work
        try:
            the_plan = run.plan_override or await plan(state["message"], self.router, self.decisions)
        finally:
            ASKED.reset(he_waits)
        if run.agree and run.plan_override is None and the_plan.intent != "decision":
            # F55 (founder re-test, 4 Dec): the lane heard a decision ("Can we open dubai office?") and the team
            # must be agreed first. The intent model may still call it "finance", which skipped the agreement and,
            # with a local team and `cloud_only`, ran it at once. A decision to agree is planned as a decision.
            the_plan = await _plan_decision(state["message"], self.router, "lane: a decision to agree", None)
        if the_plan.intent == "decision" and the_plan.frame is None:
            ctx = self.ctx_factory("")
            frame = await asyncio.to_thread(build_frame, state["message"], ctx, the_plan.decision_type)
            the_plan = the_plan.model_copy(update={"frame": frame, "decision_type": frame.type})
        run.plan = the_plan
        run.timings["plan"] = _ms(started)
        team = [i.model_dump() for i in the_plan.team]
        agree = run.agree and the_plan.intent == "decision" and bool(the_plan.team)
        if agree and run.include:
            have = {i.type for i in the_plan.team}
            missing = [t for t in dict.fromkeys(run.include) if t not in have and t in REGISTRY]
            missing = [t for t in missing if REGISTRY[t].spawnable][: max(0, 8 - len(the_plan.team))]
            if missing:
                extra = _team([(t, f"Your part of this decision: {run.message}") for t in missing], self.router)
                # The agent the founder was talking to sits first: "The Financial Analyst stays; …".
                first = [i for i in extra if run.include and i.type == run.include[0]]
                rest = [i for i in extra if i not in first]
                the_plan = the_plan.model_copy(update={"team": [*first, *the_plan.team, *rest]})
                run.plan = the_plan
        # MEETING_SPEC §9: a lookup (explore, or the owner's own one-to-one question) follows the privacy setting and
        # never waits: the owner asked for it. The meeting's one approval is the agreement of its team.
        needs = (self.needs_approval(the_plan.team) and not run.lookup) or agree
        self.bus.emit(
            "team.proposed",
            run.run_id,
            intent=the_plan.intent,
            decision_type=the_plan.decision_type,
            reversibility=the_plan.reversibility,
            planner=the_plan.planner,
            team=team,
            needs_approval=needs,
            agree=agree,
            questions=the_plan.frame.questions if the_plan.frame is not None else [],
            decision_frame=the_plan.frame.model_dump(mode="json") if the_plan.frame is not None else None,
        )
        approved = True
        if needs:
            try:
                await asyncio.wait_for(run.approval.wait(), timeout=self.approval_timeout_s)
                approved = bool(run.approved)
            except TimeoutError:
                approved = False
                run.approved = False
                run.approval.set()  # closed: /api/runs no longer shows it as waiting, and /approve returns 409
            run.timings["approval_wait"] = _ms(started) - run.timings["plan"]
            if approved and run.team_edit is not None:
                the_plan = self._edited(the_plan, run.team_edit)
                run.plan = the_plan
        if not approved:
            self.bus.emit("team.rejected", run.run_id, reason="not approved")
            for inst in the_plan.team:
                self.bus.emit("agent.status", run.run_id, inst.id, status="cancelled")
            return {"plan": the_plan, "approved": False}
        if the_plan.team:
            self.bus.emit("team.approved", run.run_id, auto=not needs)
            for inst in the_plan.team:
                self.bus.emit("agent.spawned", run.run_id, inst.id, **inst.model_dump())
                self.bus.emit("agent.status", run.run_id, inst.id, status="queued")
        if agree and the_plan.team and self.dev_team_s > 0:
            await asyncio.sleep(self.dev_team_s)  # B2b item 3 (dev only, fake models): the team's research is slow
        run.timings["agents_start"] = time.perf_counter()
        return {"plan": the_plan, "approved": True}

    def _edited(self, the_plan: Plan, edit: TeamEdit) -> Plan:
        team = [
            i.model_copy(update={"brief": edit.briefs.get(i.id, i.brief)})
            for i in the_plan.team
            if i.id not in edit.remove
        ]
        added = [(a["type"], a.get("brief", "")) for a in edit.add if a.get("type") in REGISTRY]
        added = [(t, brief) for t, brief in added if REGISTRY[t].spawnable]
        everyone = [*team, *_team(added, self.router)]
        if edit.local_only:
            local = self.router.local
            changes = {"local_only": True, "is_cloud": False, "provider": local.name, "model": local.model}
            everyone = [i.model_copy(update=changes) for i in everyone]
        return the_plan.model_copy(update={"team": everyone})

    def _stage_of(self, state: GraphState, done: set[str]) -> list[Send]:
        team = state["plan"].team
        waiting = [i for i in team if i.id not in done]
        if not waiting:
            if team:
                self._progress(state["run_id"], "verifying", PROGRESS_VERIFYING)
            return []
        stage = min(REGISTRY[i.type].stage for i in waiting)
        now = [i for i in waiting if REGISTRY[i.type].stage == stage]
        stages = sorted({REGISTRY[i.type].stage for i in team})
        names = [i.name for i in now]
        self._progress(
            state["run_id"],
            "stage",
            progress_line(stages.index(stage) + 1, len(stages), names),
            step=stages.index(stage) + 1,
            steps=len(stages),
            agents=names,
        )
        return [Send("agent", {**state, "instance": i}) for i in now]

    def _progress(self, run_id: str, phase: str, text: str, **extra: Any) -> None:
        """Founder RL2 (2026-11-16): one visible line on where the run is ("Step 2 of 3: Market Scout working…",
        "Verifying…", "Done"). Text only: the voice never says it."""
        run = self.runs.get(run_id)
        if run is not None:
            run.progress = text
        self.bus.emit("run.progress", run_id, phase=phase, text=text, **extra)

    def _fan_out(self, state: GraphState) -> list[Send] | str:
        if not state.get("approved") or not state["plan"].team:
            return "advise"
        return self._stage_of(state, set()) or "advise"

    def _next_stage(self, state: GraphState) -> list[Send] | str:
        return self._stage_of(state, {r.agent_id for r in state.get("results", [])}) or "advise"

    async def _in_a_slot(self, inst: AgentInstance, state: GraphState) -> AgentResult:
        slots = self.cloud_slots if inst.is_cloud else self.local_slots
        runner = AgentRunner(self.router, self.bus, state["run_id"], self.ctx_factory, self.max_steps)
        run = self.runs.get(state["run_id"])
        if run is not None:
            runner.go_local = run.go_local.setdefault(inst.id, asyncio.Event())
            runner.slow_after_s, runner.slow_min_s = self.slow_after_s, self.slow_min_s
            # MEETING_SPEC §11.20: an agent turn inside a meeting reads the meeting record.
            started_from = getattr(run, "context", None)
            runner.meeting = str(getattr(started_from, "meeting", "") or "")
            # B4-fix5 F41: asked alone in a meeting, its costs are that meeting's, never those of another one
            runner.charter = str(getattr(started_from, "charter", "") or "")
            runner.table = getattr(started_from, "table", None)
            runner.by_code = (
                str(getattr(started_from, "by_code", "") or "") if getattr(run, "solo", None) == inst.type else ""
            )
            runner.memory = lambda: brains.Remembered(run.thread_id, run.run_id, run.decision or run.message)
        # B4-fix1 F5, F13: an agent he asked never waits for a seat behind the working team (Arjun stayed on "still
        # thinking…" for three questions): the local model's gate lets it go first
        asked = bool(getattr(run, "solo", None)) and not inst.is_cloud
        async with contextlib.nullcontext() if asked else slots:
            return await runner.run(inst, state["message"], state.get("results", []), state["plan"].frame)

    async def _agent_node(self, state: GraphState) -> dict[str, Any]:
        """One instance, as its own task, so the founder can cancel or re-run it without touching the rest."""
        run = self.runs[state["run_id"]]
        inst = state["instance"]
        kept = run.reuse.get(inst.id)
        if kept is not None:
            return {"results": [self._kept(run, inst, kept)]}
        if self.stage_delay_s > 0:
            # Dev only (FOUNDEROS_STAGE_DELAY_S): every instance of a stage waits together, so one pause a stage.
            await asyncio.sleep(self.stage_delay_s)
        if run.solo == inst.type and self.dev_agents.get(inst.type, {}).get("fail"):
            # dev only (fake models): the agent's own call fails, as Groq's 429 did on 13 Dec
            error = "HTTP 429: Limit 8000 tokens per minute (simulated)"
            self.bus.emit("agent.done", state["run_id"], inst.id, status="failed", error=error)
            failed = AgentResult(
                agent_id=inst.id, type=inst.type, name=inst.name, brief=inst.brief, status="failed", error=error
            )
            return {"results": [failed]}
        asked_as, retried = inst.brief, False
        while True:
            task = asyncio.create_task(self._in_a_slot(inst, state))
            run.agent_tasks[inst.id] = task
            try:
                result = await task
            except asyncio.CancelledError:
                current = asyncio.current_task()
                if current is not None and current.cancelling():  # the whole run was cancelled
                    task.cancel()
                    self.bus.emit("agent.status", state["run_id"], inst.id, status="cancelled")
                    raise
                brief = run.new_briefs.pop(inst.id, None)
                if brief is not None:
                    inst, asked_as = inst.model_copy(update={"brief": brief}), brief
                    self.bus.emit("agent.rerun", state["run_id"], inst.id, brief=brief)
                    continue
                run.stop_agents.discard(inst.id)
                self.bus.emit("agent.status", state["run_id"], inst.id, status="cancelled")
                result = AgentResult(
                    agent_id=inst.id,
                    type=inst.type,
                    name=inst.name,
                    brief=inst.brief,
                    status="cancelled",
                    error="cancelled by the founder",
                )
            except Exception as exc:  # one broken agent must not sink the team
                if not retried and not run.solo:
                    retried = True
                    logger.warning("Agent {} failed ({}): tried once more", inst.name, exc)
                    self.bus.emit("agent.step", state["run_id"], inst.id, step="it failed: trying once more")
                    continue
                logger.exception("Agent {} failed", inst.name)
                result = AgentResult(
                    agent_id=inst.id, type=inst.type, name=inst.name, brief=inst.brief, status="failed", error=str(exc)
                )
                self.bus.emit("agent.done", state["run_id"], inst.id, status="failed", error=str(exc))
            finally:
                run.agent_tasks.pop(inst.id, None)
            if not retried and not run.solo and result.status == "done" and _said_nothing(result):
                # B4-fix2 F22 (29 Dec: "Emma couldn't finish; I'll come back to her", and nobody did): once more, now
                retried = True
                logger.info("Agent {} gave no finding: tried once more", inst.name)
                self.bus.emit("agent.step", state["run_id"], inst.id, step="no finding yet: trying once more")
                inst = inst.model_copy(update={"brief": f"{asked_as}\n{_SAY_SOMETHING}"})
                continue
            return {"results": [result.model_copy(update={"brief": asked_as})]}

    def _kept(self, run: RunContext, inst: AgentInstance, earlier: AgentResult) -> AgentResult:
        """An agent whose findings stand from the run before: shown as done, with its cards, at no new cost."""
        artifacts = [a.model_copy(update={"agent_id": inst.id}) for a in earlier.artifacts]
        result = earlier.model_copy(
            update={"agent_id": inst.id, "artifacts": artifacts, "usage": Usage(), "est_cost_usd": 0.0}
        )
        self.bus.emit("agent.step", run.run_id, inst.id, step="kept from the last run")
        for artifact in artifacts:
            self.bus.emit("agent.artifact", run.run_id, inst.id, artifact=artifact.model_dump(mode="json"))
        self.bus.emit(
            "agent.done",
            run.run_id,
            inst.id,
            status=result.status,
            verified=result.verified,
            issues=result.issues,
            elapsed_ms=0.0,
            provider=result.provider,
            model=result.model,
            tokens=Usage().model_dump(),
            est_cost_usd=0.0,
            kept=True,
        )
        return result

    async def _verify_node(self, state: GraphState) -> dict[str, Any]:
        run = self.runs[state["run_id"]]
        started = run.timings.get("agents_start", time.perf_counter())
        run.timings["agents"] = _ms(started)
        return {}

    async def _advise_node(self, state: GraphState) -> dict[str, Any]:
        run = self.runs[state["run_id"]]
        started = time.perf_counter()
        results = state.get("results", [])
        if not state.get("approved", True):
            text = "I held the team back because it was not approved. Approve it, or change the briefs, to continue."
            await run.deltas.put(text)
            run.timings["advise"] = _ms(started)
            return {"answer": text, "advisor": {"provider": "rules", "model": ""}}
        parts: list[str] = []
        meta: dict[str, Any] = {"provider": "", "model": "", "usage": Usage()}
        claim_issues: list[str] = []
        if run.solo and len(results) == 1 and results[0].status == "done" and results[0].text.strip():
            # M7g-2a: the agent the founder asked for answers in its own words (its own prompt and tools, checked by
            # the Verifier like any agent's answer); the Advisor does not rewrite it.
            text = results[0].text.strip()
            if str(getattr(run.context, "meeting", "") or ""):
                # §11.37 (F112): inside an open meeting the answer is a turn, said in 1-3 natural sentences: never
                # memo-style text ("Owner: You… Trade-off… First steps: 2️⃣…"), on screen or aloud.
                from app.voice.spoken import meeting_turn  # the voice package imports the agents: kept local

                text = meeting_turn(text) or text
            await run.deltas.put(text)
            run.timings["advise"] = _ms(started)
            return {"answer": text, "advisor": {"provider": results[0].provider, "model": results[0].model}}
        run.solo = None  # the agent gave no answer of its own: the Advisor's answer is said in her own voice
        exists = vault_checker(self.ctx_factory(""))
        earlier = _earlier_turns(run.context)
        meeting = str(getattr(run.context, "meeting", "") or "")
        if meeting:  # §11.20: the Advisor's turns inside a meeting read the meeting record too
            earlier = f"{meeting}\n{earlier}".strip()
        async for chunk in advise(
            self.router, state["message"], state["plan"], results, claim_issues, exists, earlier=earlier
        ):
            if chunk.delta:
                parts.append(chunk.delta)
                await run.deltas.put(chunk.delta)
            if chunk.done and chunk.completion is not None:
                meta = {
                    "provider": chunk.completion.provider,
                    "model": chunk.completion.model,
                    "usage": chunk.completion.usage,
                }
        # Founder note 7: the Advisor speaks up when cash may run out within a year. Code writes it, last.
        asked_for = [m for _, m in metrics_named(state["message"])]
        if results and wants_warning(state["plan"].intent, asked_for):
            finance = getattr(self.ctx_factory(""), "finance", None)
            run.cash_risk = await asyncio.to_thread(cash_risk, finance, self.cash_risk_warn_at)
            if run.cash_risk is not None:
                # One full stop, whatever came before (founder review of M5: "comes first..").
                warning = f" {run.cash_risk.sentence.rstrip('. ')}."
                parts.append(warning)
                await run.deltas.put(warning)
        run.timings["advise"] = _ms(started)
        meta["claim_issues"] = claim_issues
        return {"answer": "".join(parts).strip(), "advisor": meta}

    # ---------------------------------------------------------------- runs
    def start(
        self,
        message: str,
        *,
        plan_override: Plan | None = None,
        context: Any = None,
        reuse: dict[str, AgentResult] | None = None,
        agree: bool = False,
        solo: str | None = None,
        include: list[str] | None = None,
        lookup: bool = False,
    ) -> RunContext:
        run = RunContext(
            run_id=f"run_{uuid.uuid4().hex[:10]}",
            message=message,
            plan_override=plan_override,
            context=context,
            reuse=dict(reuse or {}),
            agree=agree,
            solo=solo,
            asked_agent=solo,
            include=list(include or []),
            lookup=lookup,
        )
        self.runs[run.run_id] = run
        self._trim()
        run.task = asyncio.create_task(self._execute(run))
        return run

    async def _execute(self, run: RunContext) -> ChatResult:
        started = time.perf_counter()
        ASKED.set(bool(run.solo or run.lookup))  # a one-to-one answer or a look-up goes before the team's work
        self.bus.emit("run.started", run.run_id, message=run.message)
        try:
            slow = float(self.dev_agents.get(run.solo or "", {}).get("delay_s") or 0) if run.solo else 0.0
            if slow > 0:
                await asyncio.sleep(slow)  # dev only (fake models): a slow agent
            state = await self.graph.ainvoke({"run_id": run.run_id, "message": run.message, "results": []})
        except asyncio.CancelledError:
            self.bus.emit("run.finished", run.run_id, status="cancelled")
            await run.deltas.put(None)
            raise
        except Exception as exc:
            logger.exception("Run {} failed", run.run_id)
            self.bus.emit("run.finished", run.run_id, status="failed", error=str(exc))
            await run.deltas.put(None)
            raise
        if run.cancel_requested:
            # Founder re-test S1: a run the founder stopped is cancelled even if the stop landed too late to interrupt
            # the last step. It has no result, so nothing shows or speaks it as an answer.
            self.bus.emit("run.finished", run.run_id, status="cancelled")
            await run.deltas.put(None)
            raise asyncio.CancelledError
        result = self._result(run, state, _ms(started))
        currency, rate = self.currency_rate()
        # Founder F12b: the Activity header shows the run's cost in the member's currency too (US$ in small print).
        usd = result.est_cost_usd
        result.cost_shown = "" if usd is None else ("free" if usd <= 0 else money(usd, currency, rate))
        run.result = result
        if result.memo is not None and result.spend.cloud_used:
            await asyncio.to_thread(self._note_cost_in_memo, result)
        if run.progress and result.status == "done":
            self._progress(run.run_id, "done", PROGRESS_DONE)
        self.bus.emit(
            "run.finished",
            run.run_id,
            status=result.status,
            verified=result.verified,
            assumptions=result.assumptions_to_confirm,
            elapsed_ms=result.elapsed_ms,
            team_ran=result.verification.state != "not_run",  # founder re-test T4: no check to report otherwise
        )
        await run.deltas.put(None)
        return result

    def _result(self, run: RunContext, state: dict[str, Any], elapsed_ms: float) -> ChatResult:
        the_plan: Plan = state["plan"]
        results: list[AgentResult] = state.get("results", [])
        artifacts = [a for r in results for a in r.artifacts]
        metrics = [
            MetricOut(
                metric=a.data["metric"],
                label=a.data["label"],
                value=a.data["value"],
                unit=a.data["unit"],
                as_of=a.data["as_of"],
                agent_id=a.agent_id,
                lineage=a.data["lineage"],
            )
            for a in artifacts
            if a.kind == "metric_card"
        ]
        # Founder re-test U5: one chip per metric, the first agent's, however many agents looked it up.
        metrics = list({m.metric: m for m in reversed(metrics)}.values())[::-1]
        past_decisions = list({d.path: d for r in results for d in r.past_decisions}.values())
        citations: list[Citation] = []
        for r in results:
            citations.extend(c for c in r.citations if c not in citations)
        answer = honest_status(_DOUBLE_STOP.sub(".", state.get("answer", "")), past_decisions)  # founder F15
        frame = the_plan.frame
        frame, changed_from = self._follow_proposal(run, frame, results)
        known = [
            *(n for r in results for n in r.numbers),
            *(f.value for f in (frame.facts if frame else [])),
            *(f.value for r in results for f in r.record_facts),  # cited to the memo by the source check
            *(run.cash_risk.figures if run.cash_risk is not None else []),
        ]
        cost = [r.est_cost_usd for r in results]
        context = run.message + "\n" + "\n".join(r.text for r in results if r.verified)
        advisor_issues = [f"advisor number without lineage: {n}" for n in verify_numbers(answer, known, context)]
        if changed_from and frame is not None:
            # Founder F13: one sentence, by code and without figures, says why the proposal changed.
            why = proposal_change_line(frame, changed_from, frame.default_option)
            answer = f"{why} {answer}".strip() if why and why not in answer else answer
        advisor = state.get("advisor", {})
        issues = (
            [f"{r.name}: {i}" for r in results for i in r.issues] + advisor_issues + advisor.get("claim_issues", [])
        )
        # Placeholder inputs are never "verified", however well the prose checks out.
        assumptions = frame.assumption_count if frame is not None and results else 0
        # Beyond the projection: code gave the last projected month instead, an assumption the founder confirms.
        asked = beyond(run.message, team_projection(results)) if results else None
        assumptions += 1 if asked else 0
        # A metric answered by its closest routine (net revenue churn as net revenue retention): code says so.
        stand_in = stand_in_note(run.message) if the_plan.intent == "finance" and results else None
        assumptions += 1 if stand_in else 0
        # A metric question whose answer does not give that metric is never verified (founder re-test 58: gross
        # revenue churn was answered with gross burn, under a green badge).
        if the_plan.intent == "finance" and results:
            asked_for = list(dict.fromkeys(m for _, m in metrics_named(run.message)))
            missing = [m for m in asked_for if m not in {x.metric for x in metrics}]
            if missing:
                names = ", ".join(METRICS[m].label if m in METRICS else m for m in missing)
                issues.append(f"the answer does not give {names}, which was asked")
        if assumptions:
            issues.append(f"this rests on {assumptions} assumptions to confirm")
        usage = sum((r.usage for r in results), Usage()) + advisor.get("usage", Usage())
        all_done = all(r.status == "done" for r in results)
        model = frame.cost_model if frame is not None and results else None
        to_confirm = [model.item_line(i) for i in model.items if i.basis == "assumption"] if model else []
        if asked:
            to_confirm.append(beyond_issue(asked, team_projection(results)))
        if stand_in:
            to_confirm.append(stand_in.replace(" (assumption, confirm)", ""))
        sources = list(
            dict.fromkeys(
                [*(c.path for c in citations), *(f for r in results for lin in r.lineage for f in lin.source_files)]
            )
        )
        approved = bool(state.get("approved", True))
        return ChatResult(
            run_id=run.run_id,
            message=run.message,
            answer=answer,
            intent=the_plan.intent,
            decision_type=the_plan.decision_type,
            reversibility=the_plan.reversibility,
            planner=the_plan.planner,
            intent_decision_id=the_plan.intent_decision_id,
            team=the_plan.team,
            approved=approved,
            agents=results,
            metrics=metrics,
            artifacts=artifacts,
            citations=citations,
            past_decisions=past_decisions,
            decision_impact=team_impact(results),
            decision_frame=frame,
            assumptions_to_confirm=assumptions,
            memo=next((r.memo for r in results if r.memo is not None), None),
            cash_risk=run.cash_risk,
            est_cost_usd=None if None in cost else round(sum(c for c in cost if c is not None), 6),
            spend=spend_of(results, advisor_local=advisor.get("provider") == self.router.local.name),
            proposal_changed_from=changed_from,
            verified=not issues and all_done,
            # Nothing ran (held back, or a greeting): no check to report, so the badge is a neutral "not run".
            verification=not_run()
            if not approved or not results
            else verification(issues, all_done, to_confirm, sources, resolved=_removed_before_shown(results)),
            issues=issues,
            advisor_provider=str(advisor.get("provider", "")),
            advisor_model=str(advisor.get("model", "")),
            usage=usage,
            timings_ms={k: v for k, v in run.timings.items() if k != "agents_start"},
            elapsed_ms=elapsed_ms,
            status="done" if approved else "rejected",
        )

    def _follow_proposal(
        self, run: RunContext, frame: DecisionFrame | None, results: list[AgentResult]
    ) -> tuple[DecisionFrame | None, str]:
        """Founder F13: (the frame marking the option this run proposes, the option proposed before when it changed).

        The memo writer may choose another option than code's first pick, and a later run may propose another option
        than the open decision did. The frame card then marks what the answer and the memo propose, never two."""
        memo_chosen = next((r.memo.chosen for r in results if r.memo is not None and r.memo.chosen), "")
        if frame is None and memo_chosen:
            # Founder F13b: a follow-up run with no frame of its own ("write the memo") whose memo proposes one of the
            # open decision's options carries that decision's frame, marked as the memo proposes, so the card, the
            # answer and the memo show one proposal (and the answer says why it changed).
            frame = self._open_frame_with(run, memo_chosen)
        if frame is None or not frame.options:
            return frame, ""
        if frame.settled:
            return frame, ""  # F133: the meeting settled the leading option; a later memo never moves it
        names = {o.name for o in frame.options}
        chosen = _option_named(memo_chosen, names)
        before = self._earlier_proposal(run, frame) or frame.default_option
        wanted = chosen or frame.default_option
        if wanted == frame.default_option and before == wanted:
            return frame, ""
        updated = frame.model_copy(update={"default_option": wanted})
        return updated, before if before != wanted and before in names else ""

    def _open_frame_with(self, run: RunContext, chosen: str) -> DecisionFrame | None:
        """The latest earlier run's frame that has `chosen` among its options (None when there is none)."""
        for other in reversed(list(self.runs.values())):
            frame = other.result.decision_frame if other is not run and other.result is not None else None
            if frame is not None and _option_named(chosen, {o.name for o in frame.options}):
                return frame
        return None

    def _earlier_proposal(self, run: RunContext, frame: DecisionFrame) -> str:
        """The option the latest earlier run on the same decision proposed ("" when there is none)."""
        earlier = [
            r.result
            for r in self.runs.values()
            if r is not run
            and r.result is not None
            and r.result.decision_frame is not None
            and r.result.decision_frame.subject == frame.subject
        ]
        return earlier[-1].decision_frame.default_option if earlier and earlier[-1].decision_frame else ""

    def spend_line(self, result: ChatResult) -> str:
        currency, rate = self.currency_rate()
        return result.spend.sentence(currency, rate)

    def _note_cost_in_memo(self, result: ChatResult) -> None:
        """Founder F12: the decision memo says what the decision cost, in the member's currency (and in USD)."""
        memo = result.memo
        vault = getattr(self.ctx_factory("").vault, "vault", None)
        if memo is None or vault is None:
            return
        usd = "unknown" if result.spend.usd is None else usd_text(result.spend.usd)  # founder F12b: 2 decimals
        line = f"\n\n## What this decision cost\n\n{self.spend_line(result)} (Estimated: {usd}.)\n"
        try:
            note = vault.read_note(memo.path)
            body = str(note.get("body") or "")
            if "## What this decision cost" not in body:
                vault.write_note(memo.path, body=body.rstrip() + line)
        except (OSError, ValueError) as exc:
            logger.warning("The memo's cost line could not be added: {}", exc)

    def approve(self, run_id: str, approved: bool = True, edit: TeamEdit | None = None) -> bool:
        run = self.runs.get(run_id)
        if run is None or run.approval.is_set():
            return False
        run.approved = approved
        run.team_edit = edit
        run.approval.set()
        return True

    def cancel(self, run_id: str) -> bool:
        run = self.runs.get(run_id)
        if run is None or run.task is None or run.task.done():
            return False
        run.cancel_requested = True
        run.task.cancel()
        try:  # B4b (7.7): the turn is dropped: what its agents already kept goes with it
            brains.withdraw(self.ctx_factory("cancel").vault, run_id)
        except Exception as exc:  # a memory never stops a stop
            logger.warning("Agent memory of {} not withdrawn: {}", run_id, exc)
        return True

    def cancel_agent(self, run_id: str, agent_id: str) -> bool:
        run = self.runs.get(run_id)
        task = run.agent_tasks.get(agent_id) if run else None
        if run is None or task is None or task.done():
            return False
        run.stop_agents.add(agent_id)
        task.cancel()
        return True

    def continue_on_local(self, run_id: str, agent_id: str) -> bool:
        """Founder F8: the member's OK to move a slow cloud agent onto Qwen. False when it is not running."""
        run = self.runs.get(run_id)
        task = run.agent_tasks.get(agent_id) if run else None
        if run is None or task is None or task.done():
            return False
        run.go_local.setdefault(agent_id, asyncio.Event()).set()
        return True

    def keep_waiting(self, run_id: str, agent_id: str) -> bool:
        """Founder F8: the member chose to wait for the cloud model. It is said on the card; nothing else changes."""
        run = self.runs.get(run_id)
        task = run.agent_tasks.get(agent_id) if run else None
        if run is None or task is None or task.done():
            return False
        self.bus.emit("agent.step", run_id, agent_id, step="Still waiting for the cloud model: you chose to wait")
        return True

    def rerun_agent(self, run_id: str, agent_id: str, brief: str | None = None) -> RerunOutcome | None:
        """Running instance: restart it with the new brief. Finished run: a new run with this brief edited.

        None when the run or the agent is unknown, or when the agent is done but its team is still working (its
        findings have already gone to the next stage, so re-running it alone would leave the rest out of date).
        """
        run = self.runs.get(run_id)
        if run is None or run.plan is None:
            return None
        inst = next((i for i in run.plan.team if i.id == agent_id), None)
        if inst is None:
            return None
        new_brief = (brief or inst.brief).strip()
        task = run.agent_tasks.get(agent_id)
        if task is not None and not task.done():
            run.new_briefs[agent_id] = new_brief
            task.cancel()
            return RerunOutcome(restarted=True, run_id=run_id, agent_id=agent_id)
        if run.task is not None and not run.task.done():
            return None
        team = [
            i.model_copy(update={"id": _new_agent_id(), "brief": new_brief if i.id == agent_id else i.brief})
            for i in run.plan.team
        ]
        return RerunOutcome(
            restarted=False,
            run_id=self.start(run.message, plan_override=run.plan.model_copy(update={"team": team})).run_id,
        )

    def _trim(self, keep: int = 100) -> None:
        finished = [rid for rid, r in self.runs.items() if r.task is not None and r.task.done()]
        for rid in finished[: max(0, len(self.runs) - keep)]:
            self.runs.pop(rid, None)


_SAY_SOMETHING = (
    "Answer in two or three plain sentences: what you found, with its figure or source, or exactly what is missing."
)


def _said_nothing(result: AgentResult) -> bool:
    """F22: "", "OK.": the agent is done and has said nothing the table can hear."""
    return result.memo is None and len(re.findall(r"[A-Za-z]{2,}", result.text)) < 3


# A sentence that ends twice: ".." but never an ellipsis.
_DOUBLE_STOP = re.compile(r"(?<![.])\.\.(?![.])")


def _earlier_turns(context: Any) -> str:
    """What was asked and answered before in this conversation (founder decision D), or nothing."""
    turns = getattr(context, "recent_turns", None)
    if not turns:
        return ""
    from app.conversation.contexts import conversation_block  # the lane imports this module

    return conversation_block(turns)


def _new_agent_id() -> str:
    return f"agt_{uuid.uuid4().hex[:8]}"


def _ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 1)
