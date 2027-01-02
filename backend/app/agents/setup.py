"""Build the agent stack (router, decision service, event bus, orchestrator) from settings."""

from __future__ import annotations

from typing import Any

from loguru import logger

from app.agents.events import EventBus
from app.agents.graph import AgentOrchestrator
from app.agents.tools import ToolContext
from app.config import Settings
from app.conversation.classifier import TurnClassifier
from app.conversation.contexts import GlobalContext
from app.conversation.manager import ConversationManager
from app.conversation.threads import ThreadStore
from app.decision.base import DecisionLog, DecisionProvider, DecisionService, FakeDecisionProvider, LLMDecisionProvider
from app.decision.jev import JevProvider
from app.decision.laya import LayaProvider
from app.knowledge.layers import AdvisorBrain
from app.knowledge.memory import MeetingMemory
from app.knowledge.retrieval import VaultRetriever
from app.llm.names import name_sources
from app.llm.privacy import NameIndex
from app.llm.router import LLMRouter, build_fast_provider, build_router


def build_decisions(settings: Settings, router: LLMRouter) -> DecisionService:
    """`DECISION_PROVIDER` picks the model. Laya and Jev fall back to the LLM on low confidence or failure (PRD F7)."""
    log = DecisionLog(settings.workspace_data_dir() / "decision_log.jsonl")
    llm = LLMDecisionProvider(router)
    provider: DecisionProvider = llm
    fallback: DecisionProvider | None = None
    if settings.decision_provider == "fake":
        provider = FakeDecisionProvider()
    elif settings.decision_provider == "laya":
        provider, fallback = LayaProvider(settings.laya_checkpoint, settings.laya_device), llm
    elif settings.decision_provider == "jev":
        if not settings.cloud_allowed:  # Jev is a cloud service: "cloud off" means nothing leaves the PC
            logger.warning("DECISION_PROVIDER=jev but CLOUD_ALLOWED is false: using the LLM for decisions")
        elif settings.jev_api_key:
            provider, fallback = JevProvider(settings.jev_api_key, model=settings.jev_model, names=router.names), llm
        else:
            logger.warning("DECISION_PROVIDER=jev but JEV_API_KEY is empty: using the LLM for decisions")
    return DecisionService(provider, log, fallback=fallback, min_confidence=settings.decision_min_confidence)


def build_conversation(
    settings: Settings, orchestrator: AgentOrchestrator, finance: Any, vault: Any = None
) -> ConversationManager:
    def global_context() -> GlobalContext:
        months: list[str] = []
        try:
            months = finance.metrics.available_months()
        except Exception as exc:  # no data yet is a normal state, not an error
            logger.debug("No month range for the conversation lane: {}", exc)
        return GlobalContext(
            workspace_id=settings.workspace_id,
            currency=settings.currency,
            first_month=months[0] if months else None,
            latest_month=months[-1] if months else None,
            cloud_allowed=orchestrator.router.cloud_allowed,
        )

    manager = ConversationManager(
        orchestrator,
        classifier=TurnClassifier(orchestrator.decisions, settings.fast_lane_timeout_s),
        fast=build_fast_provider(settings),
        fast_timeout_s=settings.fast_lane_timeout_s,
        global_context=global_context,
        quiet=settings.conversation_quiet,
        agree_team=settings.conversation_agree_team,
        spec11=settings.voice_spec11,
        converse=settings.voice_converse,
        # §12: the fake provider (demo, browser tests) cannot understand anything, so it keeps the §1-11 rules
        intent=settings.voice_intent and (settings.llm_provider != "fake" or settings.voice_intent_on_fake),
        # (the simulator's "reword" fake words every line, as a real model does: B4-fix1 F12)
        natural_speech=settings.voice_natural_speech
        and (settings.llm_provider != "fake" or '"reword"' in settings.llm_fake_text),
        speech_timeout_s=settings.voice_speech_timeout_s,
        local_understanding_s=settings.understanding_local_timeout_s,
        hold_s=settings.holding_line_s,
        turn_limit_local_s=settings.turn_limit_local_s,
        turn_limit_cloud_s=settings.turn_limit_cloud_s,
        brain=AdvisorBrain(
            VaultRetriever(vault) if vault is not None else None,
            MeetingMemory(settings.workspace_data_dir() / "meetings"),
            settings.workspace_vault_dir(),
        ),
    )
    # MEETING_SPEC §11.24: each meeting's transcript and record go to data/<workspace>/meetings/
    manager.meetings_dir = settings.workspace_data_dir() / "meetings"
    if getattr(orchestrator.router.local, "name", "") == "fake":
        orchestrator.dev_plan_s = settings.founderos_plan_delay_s  # B3-fix5 C4: the simulator's slow planner
    # B3 (design part 4): one file per topic thread, data/<workspace>/threads/<id>.json
    manager.threads = ThreadStore(settings.workspace_data_dir() / "threads")
    manager.threads.repair_titles()  # B3-fix5 C1 (d): a title made from an echoed line gets its decision's back
    manager.threads.merge_twins()  # B4-fix7 F52: two with the same title, from earlier versions, become one
    # B1 (design part 1): data/<workspace>/situation.json, and one line per change in situation.log
    manager.turn_step.log.directory = settings.workspace_data_dir()
    return manager


def build_orchestrator(
    settings: Settings,
    finance: Any,
    vault: Any,
    *,
    bus: EventBus | None = None,
    router: LLMRouter | None = None,
    decisions: DecisionService | None = None,
) -> AgentOrchestrator:
    router = router or build_router(settings)
    router.names = NameIndex(name_sources(finance, vault))  # before the decision service: Jev is filtered too
    return AgentOrchestrator(
        router,
        decisions or build_decisions(settings, router),
        bus or EventBus(),
        lambda agent_id: ToolContext(finance=finance, vault=vault, agent_id=agent_id),
        approval_policy=settings.team_approval,
        approval_timeout_s=settings.team_approval_timeout_s,
        max_local=settings.max_local_agents,
        max_cloud=settings.max_cloud_agents,
        max_steps=settings.agent_max_steps,
        cash_risk_warn_at=settings.cash_risk_warn_at,
        stage_delay_s=settings.founderos_stage_delay_s,
        slow_after_s=settings.cloud_slow_after_s,
        slow_min_s=settings.cloud_slow_min_s,
    )
