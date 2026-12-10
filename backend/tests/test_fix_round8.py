"""Fix round 8 on PR #22 (founder test 9 Dec, meeting run_7e3e58c2b3, 07:12-07:15 UTC): one shared output gate
(`app.conversation.gate`) for F120, F146, F155, F158 and F159; and F156, F157, F154. Fake providers and fake keys only.

Each test failed on faf27fe (the head before this round) and passes now; see HANDOVER "Fix round 8".
"""

from __future__ import annotations

import asyncio
import functools
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app.agents.decision_frame import COSTS_ONLY
from app.agents.events import Artifact, Citation, EventBus
from app.agents.registry import REGISTRY
from app.agents.runtime import AgentInstance, AgentResult, AgentRunner
from app.llm.base import Completion, LLMProvider, Message
from app.llm.fake import FakeProvider
from app.voice import boardroom
from app.voice.cast import HOST
from tests.test_fix_round5 import GEMINI_KEY, ok_reply
from tests.test_m7a_ai_model import secured as secured_fixture
from tests.test_m7g2b import finance as finance_fixture
from tests.test_m7h_lite import api as api_fixture
from tests.test_meeting_golden import DEEPER, golden, no_loops, said_after, say, texts
from tests.test_voice_round2 import wait_for

finance = finance_fixture
secured = secured_fixture
api = api_fixture
ROOT = Path(__file__).resolve().parents[2]

# The founder's three texts (9 Dec, F120 for the third time).
F120_TEXTS = [
    "No new revenue is assumed from this decision.",
    "Costs only; no new revenue is assumed.",
    "The cost implications are significant, and no new revenue is assumed from this decision.",
]
CAVEAT = re.compile(r"no new revenue", re.I)


def _person(kind: str, name: str, text: str, **extra: Any) -> Any:
    return SimpleNamespace(
        type=kind, name=name, status="done", text=text, summary=text, figures=[], citations=[], facts=[], **extra
    )


def _gate() -> Any:
    from app.conversation import gate

    return gate


# --- the one gate ---------------------------------------------------------------------------------------------------
def test_one_gate_module_is_used_by_every_path() -> None:
    """Spoken lines (voice and typed), generated speech, the agents' statements, the cards and the findings record all
    go through `app.conversation.gate`."""
    gate = _gate()
    for module in ("app/voice/session.py", "app/conversation/manager.py", "app/conversation/speech.py",
                   "app/voice/boardroom.py", "app/conversation/record.py"):  # fmt: skip
        source = (ROOT / "backend" / module).read_text(encoding="utf-8")
        assert re.search(r"\bgate\.(?:line|card|clean|findings|generation_ok)\(", source), module
    assert gate.__name__ == "app.conversation.gate"


# --- F120: the app owns the caveat and says it once ---------------------------------------------------------------
@pytest.mark.parametrize("text", F120_TEXTS)
def test_f120_the_gate_drops_a_model_sentence_that_restates_the_caveat(text: str) -> None:
    gate = _gate()
    assert not CAVEAT.search(gate.line(text)), gate.line(text)
    assert not CAVEAT.search(gate.findings(text))
    if text.startswith("The cost implications"):
        assert gate.line(text) == "The cost implications are significant."  # the rest of the sentence stays


@pytest.mark.parametrize("text", F120_TEXTS)
def test_f120_the_apps_caveat_appears_once_with_a_model_restatement(text: str) -> None:
    gate = _gate()
    for joined in (f"{text} {COSTS_ONLY}", f"{COSTS_ONLY} {text}", f"{COSTS_ONLY} {text} {COSTS_ONLY}"):
        out = gate.findings(joined)
        assert len(CAVEAT.findall(out)) == 1 and COSTS_ONLY in out, out


@pytest.mark.parametrize("text", F120_TEXTS)
def test_f120_the_card_and_the_round_show_the_caveat_once(text: str) -> None:
    analyst = _person("financial_analyst", "Financial Analyst",
                      f"A full Dubai office costs more than the pilot. {COSTS_ONLY} {text}")  # fmt: skip
    said = boardroom.statements(analyst)
    assert sum(bool(CAVEAT.search(s)) for s in said) == 1 and COSTS_ONLY in said
    card = boardroom.presenter_card(analyst)
    assert card is not None
    shown = [card["headline"], *card["points"]]
    assert sum(bool(CAVEAT.search(p)) for p in shown) == 1, shown
    scout = _person("market_scout", "Market Scout", f"Rents in the free zones keep rising. {text}")
    frame = SimpleNamespace(subject="Dubai office", currency="USD", options=[])
    result = SimpleNamespace(agents=[analyst, scout], decision_frame=frame, status="done", verification=None)
    lines = boardroom.agenda_lines(result, open_line=False)
    spoken = " ".join(line.text for line in lines if line.speaker != HOST)
    assert len(CAVEAT.findall(spoken)) <= 1, spoken
    for line in lines:
        if line.card:
            assert sum(bool(CAVEAT.search(p)) for p in [line.card["headline"], *line.card["points"]]) <= 1


async def test_f120_generated_speech_never_restates_the_caveat() -> None:
    from app.conversation.speech import Speech

    provider = FakeProvider(default=lambda *_: "Sure. Costs only; no new revenue is assumed. The team is on it.")
    out = await Speech(lambda: provider).render("The team is looking at it now.")
    assert not CAVEAT.search(out), out


# --- F146: switch lines come only from app code ------------------------------------------------------------------
@pytest.mark.parametrize(
    "said",
    [
        "Got it, let's shift into local mode for now.",  # 07:15:01
        "I'll move us to the local model while Groq rests.",
        "Gemini hit its per-minute limit, so we're on Qwen now.",
        "Your API key is rate limited at the moment.",
        "Let me switch providers for a moment.",
    ],
)
def test_f146_the_gate_drops_model_talk_about_switching_models_keys_or_limits(said: str) -> None:
    gate = _gate()
    assert gate.line(said) == ""
    assert gate.line(f"{said} The runway is 14.3 months.") == "The runway is 14.3 months."


def test_f146_the_apps_own_switch_and_model_lines_pass() -> None:
    from app.conversation.manager import LIMIT_SWITCH
    from app.voice.session import MODEL_LOCAL

    gate = _gate()
    assert gate.line(LIMIT_SWITCH) == LIMIT_SWITCH
    assert gate.line(MODEL_LOCAL) == MODEL_LOCAL
    for ordinary in ("The key person risk is high.", "Your key customers are in Dubai.", "Local hires are cheaper."):
        assert gate.line(ordinary) == ordinary


async def test_f146_a_switch_line_is_never_handed_to_a_model() -> None:
    from app.conversation.manager import LIMIT_SWITCH
    from app.conversation.speech import Speech

    prompts: list[str] = []

    def answer(messages: list[Any], *_: Any) -> str:
        prompts.append(" ".join(str(m.content) for m in messages))
        return "Got it, let's shift into local mode for now."

    out = await Speech(lambda: FakeProvider(default=answer)).render(LIMIT_SWITCH)
    assert out == LIMIT_SWITCH  # said as the app wrote it
    assert not any(re.search(r"switch|local mode", p, re.I) for p in prompts)  # the model's prompt never mentions it


def test_f146_the_understanding_prompt_never_mentions_a_switch() -> None:
    from app.conversation.intent import ASKED, system_prompt

    assert not any(re.search(r"\bswitch", text, re.I) for text in ASKED.values())
    assert not re.search(r"\bswitch\w*\b[^.]{0,30}\b(?:local|cloud|model)", system_prompt(), re.I)


async def test_f146_the_voice_never_says_a_models_switch_line(finance: Any) -> None:
    session, wire, _manager, _voices = golden(finance)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await session._say("conversation", "Got it, let's shift into local mode for now. Shall we go on?", None, None)
        await said_after(wire, 0, lambda t: "go on" in t.lower(), 10)
        assert not any("local mode" in t for t in texts(wire)), texts(wire)
    finally:
        await session.close()


# --- F155: no acknowledgement when the owner has not spoken; the model named in the greeting ---------------------
def test_f155_the_gate_drops_an_acknowledgement_nobody_asked_for() -> None:
    gate = _gate()
    assert gate.line("Got it. Market Scout, what do we know?", replying=False) == "Market Scout, what do we know?"
    assert gate.line("Sure, let's carry on.", replying=False) == "Let's carry on."
    # F162 (fix round 9): no line opens with "Got it", replying or not
    assert gate.line("Got it. Market Scout, what do we know?") == "Market Scout, what do we know?"


async def test_f155_the_greeting_names_the_model_and_has_no_got_it(finance: Any) -> None:
    from app.voice.session import MODEL_LOCAL

    session, wire, _manager, voices = golden(finance)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await session.control({"type": "greet", "hour": 9, "place": "home"})
        await wait_for(lambda: len(texts(wire)) >= 2, 10)
        first = texts(wire)[0]
        assert first.startswith("Good morning") and first.endswith(MODEL_LOCAL), first  # one line, model named in it
        assert not re.match(r"^\W*(?:got it|sure|okay|right|fair enough)\b", first, re.I)
        assert sum(MODEL_LOCAL in t for t in texts(wire)) == 1
        no_loops(wire, voices)
    finally:
        await session.close()


async def test_f155_a_line_no_owner_turn_asked_for_starts_with_no_acknowledgement(finance: Any) -> None:
    session, wire, _manager, _voices = golden(finance)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await session.control({"type": "greet", "hour": 9, "place": "home"})
        await wait_for(lambda: len(texts(wire)) >= 1, 10)
        mark = len(texts(wire))
        await session._say("conversation", "Got it. The team is still finishing its research.", None, None)
        await said_after(wire, mark, lambda t: "research" in t, 10)
        line = next(t for t in texts(wire)[mark:] if "research" in t)
        assert line == "The team is still finishing its research.", line
    finally:
        await session.close()


# --- F158: whole sentences on every card --------------------------------------------------------------------------
SCOUT_TEXT = (
    "Market size for your industry in Dubai is not published by any source we can check. "
    "Two rivals opened offices in the free zone this year. "
    "Rents in the free zones keep rising, so a shared desk keeps the pilot cheap. "
    "Customers there expect support in their own time zone."
)

REG_TEXT = (
    "A trade licence takes about four weeks to issue. Free-zone companies pay no corporate tax on qualifying income. "
    "A local sponsor is not needed in the free zone."
)
DA_TEXT = (
    "The demand is unproven because only three clients asked. A pilot would show whether they pay for local support."
)


@pytest.mark.parametrize(
    "agent",
    [
        _person("market_scout", "Market Scout", SCOUT_TEXT),
        _person("regulatory_tax", "Regulatory & Tax", REG_TEXT),
        _person("devils_advocate", "Devil's Advocate", DA_TEXT),
    ],
    ids=lambda a: a.type,
)
def test_f158_card_points_are_whole_sentences_never_cut(agent: Any) -> None:
    said = boardroom.statements(agent)
    for spoken in ("", " ".join(said[:2])):
        card = boardroom.presenter_card(agent, spoken)
        if card is None:
            continue
        whole = [boardroom.card_point(x) for x in said]  # F165: a long sentence shows as its main clause, whole
        for point in [card["headline"], *card["points"]]:
            assert not point.endswith(("…", "...")), point
            assert point in said or point in whole or point == agent.name or ":" in point, point
        # F165 (fix round 9): the card stays; the agent explains it and never reads a line out word for word
        assert not boardroom.reads_card(" ".join(boardroom.in_other_words(said[:2], card, agent.text)), card)
    card = boardroom.presenter_card(agent)
    assert card is not None and "Market size your industry in Dubai not" not in str(card)


def test_f158_the_gate_never_shows_a_point_cut_with_an_ellipsis() -> None:
    gate = _gate()
    cut = ["Rivals opened offices…", "Rents keep rising.", "Two rivals opened offices..."]
    card = gate.card({"title": "Market Scout", "headline": "Market size your industry in Dubai not…", "points": cut})
    # F165 (fix round 9): a fragment as the headline gives way to the first whole point
    assert card["headline"] == "Rents keep rising." and card["points"] == []


def test_f158_the_financial_analysts_card_keeps_its_figures_and_whole_sentences() -> None:
    data = {"metric": "runway", "label": "Runway", "value": 14.3, "unit": "months", "as_of": "2026-10-31",
            "lineage": {"source_files": ["ledger.csv"], "period": "2026-08..2026-10"}}  # fmt: skip
    analyst = AgentResult(
        agent_id="fa", type="financial_analyst", name="Financial Analyst", brief="",
        text="We can afford a small office if local rents stay flat. Our cash position is steady this quarter.",
        artifacts=[Artifact(id="a1", kind="metric_card", title="Runway", agent_id="fa", data=data)],
    )  # fmt: skip
    card = boardroom.presenter_card(analyst)
    assert card is not None and card["headline"] == "Runway: 14.3 months"
    assert card["points"] == [
        "We can afford a small office if local rents stay flat.",
        "Our cash position is steady this quarter.",
    ]


# --- F159: citation marks never reach speech or card text ---------------------------------------------------------
CITED = "Rents in the free zones keep rising 【decisions/2026-12-08-dubai-office.md】 this year [decisions/rents.md]."


def test_f159_the_gate_strips_citation_marks() -> None:
    gate = _gate()
    assert gate.line(CITED) == "Rents in the free zones keep rising this year."
    assert gate.line("Check the licence first [decisions/....md].") == "Check the licence first."
    assert gate.findings("See the memo (source: decisions/x.md).") == "See the memo."


def test_f159_cards_and_findings_keep_sources_in_the_chips_only(tmp_path: Path) -> None:
    from app.conversation.record import MeetingRecord

    scout = _person("market_scout", "Market Scout", f"{CITED} Two rivals opened offices in the free zone this year.")
    scout.citations = [Citation(path="vault/decisions/rents.md", heading="Dubai rents", chunk_id="1")]
    card = boardroom.presenter_card(scout)
    assert card is not None
    assert not any(re.search(r"【|\[decisions/", p) for p in [card["headline"], *card["points"]])
    assert card["source"] == "Dubai rents"  # the source chip keeps it
    record = MeetingRecord.__new__(MeetingRecord)
    record.findings = {}
    record.save = lambda: None  # type: ignore[method-assign]
    record.add_finding("market_scout", CITED)
    assert record.findings["market_scout"][0].text == "Rents in the free zones keep rising this year."


async def test_f159_the_voice_never_says_a_citation_mark(finance: Any) -> None:
    session, wire, _manager, _voices = golden(finance)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await session._say("conversation", f"{CITED} Shall we go on?", None, None)
        await said_after(wire, 0, lambda t: "go on" in t.lower(), 10)
        assert not any(re.search(r"【|\[decisions/|\.md\b", t) for t in texts(wire)), texts(wire)
    finally:
        await session.close()


# --- F156: with a list, a slow cloud call moves to the next row on its own ----------------------------------------
class _SlowCloud(LLMProvider):
    is_cloud = True

    def __init__(self, name: str, model: str, seconds: float, text: str) -> None:
        self.name, self.model, self.seconds, self.text = name, model, seconds, text

    async def _complete(self, messages: Any, tools: Any, json_schema: Any) -> Completion:
        await asyncio.sleep(self.seconds)
        return Completion(text=self.text, provider=self.name, model=self.model)


async def test_f156_a_slow_cloud_call_moves_to_the_next_row_with_the_badge_and_no_offer() -> None:
    from app.llm.model_list import ModelListData, ModelPool, ModelRow
    from app.llm.router import LLMRouter

    groq_row = ModelRow(preset="groq", model="openai/gpt-oss-120b", key_token="x")
    gemini_row = ModelRow(preset="gemini", model="gemini-3.8-flash", key_token="y")
    groq = _SlowCloud("groq", "openai/gpt-oss-120b", 30, "From Groq.")
    gemini = _SlowCloud("gemini", "gemini-3.8-flash", 0, "From Gemini.")
    groq.row_id, gemini.row_id = groq_row.id, gemini_row.id  # type: ignore[attr-defined]
    router = LLMRouter(FakeProvider(text="From Local.", name="ollama", model="qwen3:8b"), cloud_allowed=True)
    router.pool = ModelPool(ModelListData(rows=[groq_row, gemini_row]), {groq_row.id: groq, gemini_row.id: gemini})
    switched: list[tuple[str, str]] = []
    router.on_limit = lambda name, to=None, **_: switched.append((name, getattr(to, "name", "")))
    bus = EventBus()
    runner = AgentRunner(router, bus, "run_slow", lambda _aid: None)  # type: ignore[arg-type,return-value]
    runner.slow_after_s, runner.slow_min_s = 0.05, 0.0  # no go_local: nobody has to choose anything
    inst = AgentInstance(type="market_scout", name="Market Scout", brief="b", is_cloud=True, provider="groq")
    completion = await asyncio.wait_for(runner._complete(REGISTRY["market_scout"], inst, [Message.user("q")], None), 5)
    assert completion.text == "From Gemini."  # the next row, automatically
    assert switched == [("groq", "gemini")]  # the switch badge
    assert router.pool.status(groq_row) == "cooling"
    assert not [e for e in bus.history("run_slow") if e.type == "agent.slow"]  # no "taking longer… Your choice."


# --- F157: agreement phrases answer her latest question as yes ----------------------------------------------------
@pytest.mark.parametrize(
    "text", ["I'm okay with that.", "Fine.", "Sounds good.", "That works.", "Agreed.", "Go ahead."]
)
def test_f157_agreement_phrases_are_a_yes(text: str) -> None:
    from app.conversation.agree import agrees
    from app.conversation.manager import Asked, ConversationManager

    assert agrees(text)
    assert ConversationManager._yes_no(Asked(kind="open", text="Shall we look at rent next?"), text) is True
    assert not agrees("I'm not okay with that.") and not agrees("What about the rent?")


def test_f157_a_mended_yes_passes_the_floor_even_from_an_unsure_model() -> None:
    """The model was unsure (clarify, 0.2) of "That works." to the proposed team: the yes is the app's, so the floor
    carries it out and never asks "not quite with you" (the strict sim stalled on this before the fix)."""
    from app.conversation.intent import TurnState, Understood, check, mend

    state = TurnState(place="home", pending="open an office in Dubai", asked="team", team=["financial_analyst"])
    unsure = Understood(action="clarify", confidence=0.2)
    mended = mend(unsure, "That works.", state, lambda name: None)
    assert mended.action == "agree_team"
    assert check(mended, state, lambda name: None) is None


async def test_f157_im_okay_with_that_answers_do_you_agree_with_the_findings(finance: Any) -> None:
    session, wire, _manager, voices = golden(finance)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, "Should we open an office in Dubai?")
        await said_after(wire, 0, lambda t: t.endswith(DEEPER), 15)
        await say(session, "Yes")
        await said_after(wire, 0, lambda t: t.endswith("Anyone else, or fewer?"), 15)
        await say(session, "That's fine")
        await said_after(wire, 0, lambda t: t == boardroom.CONCUR_ASK, 30)
        mark = len(texts(wire))
        await say(session, "I'm okay with that.")  # 07:14:54
        await said_after(wire, mark, lambda t: t == boardroom.DECIDE_ASK, 30)
        assert not any("missed that" in t.lower() for t in texts(wire)[mark:]), texts(wire)[mark:]
        no_loops(wire, voices)
    finally:
        await session.close()


def test_f157_the_phrases_are_in_intent_eval() -> None:
    from app.conversation.intent_eval import load

    rows = [r for r in load() if r.get("f157")]
    said = {r["text"] for r in rows}
    for phrase in ("I'm okay with that.", "Fine.", "Sounds good.", "That works.", "Agreed.", "Go ahead."):
        assert phrase in said


# --- F154: a Test button per row, and a status that tells the truth -----------------------------------------------
def _limited(request: Any) -> Any:
    if request.method == "GET":
        return ok_reply(request)
    return httpx.Response(
        429,
        headers={"retry-after": "42"},
        json={"error": {"code": 429, "message": "Rate limit reached for requests per minute."}},
    )


def _through_the_fake_server(monkeypatch: pytest.MonkeyPatch, srv: Any) -> None:
    """The list's providers talk to the test's fake server (never a real provider)."""
    from app.llm import ai_model

    build = functools.partial(ai_model.build_provider, transport=httpx.MockTransport(srv.handle))
    monkeypatch.setattr(ai_model, "build_provider", build)


def test_f154_test_shows_rate_limited_back_at_never_busy(api: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    client, srv, _settings = api
    _through_the_fake_server(monkeypatch, srv)
    srv.reply = ok_reply
    row = client.post("/api/settings/ai-models/add", json={"preset": "gemini", "api_key": GEMINI_KEY}).json()
    row_id = row["view"]["rows"][0]["id"]
    srv.reply = _limited
    view = client.post(f"/api/settings/ai-models/rows/{row_id}/test").json()
    shown = view["rows"][0]
    assert shown["test"]["ok"] is False and shown["test"]["text"].startswith("Rate limited · back at ")
    assert shown["status_text"].startswith("Rate limited · back at ") and shown["limited"] is True
    assert "busy" not in shown["status_text"].lower() and shown["back_at"]
    srv.reply = ok_reply
    view = client.post(f"/api/settings/ai-models/rows/{row_id}/test").json()
    shown = view["rows"][0]
    assert shown["test"]["ok"] is True and shown["test"]["text"].startswith("Works · tested ")
    assert shown["status"] == "ready" and shown["status_text"] == "Ready"


async def test_f154_a_pending_row_hit_by_a_429_says_rate_limited_not_busy(api: Any) -> None:
    from app.api.ai_models import recheck_pending

    client, srv, _settings = api
    srv.reply = lambda request: (
        ok_reply(request) if request.method == "GET" else httpx.Response(429, json={"error": {"message": "slow down"}})
    )
    client.post("/api/settings/ai-models/add", json={"preset": "gemini", "api_key": GEMINI_KEY})
    await recheck_pending(client.app)
    row = client.get("/api/settings/ai-models").json()["rows"][0]
    assert row["status"] == "pending"
    assert row["status_text"].startswith("Rate limited · back at "), row["status_text"]
    assert "busy" not in row["status_text"].lower()


def test_f154_a_refused_key_says_key_failed_on_test(api: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    client, srv, _settings = api
    _through_the_fake_server(monkeypatch, srv)
    srv.reply = ok_reply
    row_id = client.post("/api/settings/ai-models/add", json={"preset": "gemini", "api_key": GEMINI_KEY}).json()[
        "view"
    ]["rows"][0]["id"]
    srv.reply = lambda request: httpx.Response(401, json={"error": {"message": "API key not valid"}})
    shown = client.post(f"/api/settings/ai-models/rows/{row_id}/test").json()["rows"][0]
    assert shown["test"]["text"].startswith("Key failed: ") and shown["status"] == "failed"


# --- real-model check: --local in the simulator --------------------------------------------------------------------
def test_meeting_sim_has_a_local_only_mode() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location("meeting_sim", ROOT / "scripts" / "meeting_sim.py")
    assert spec is not None and spec.loader is not None
    sim = importlib.util.module_from_spec(spec)
    sys.modules["meeting_sim"] = sim  # its dataclasses look their module up
    spec.loader.exec_module(sim)
    env = sim.LOCAL_ONLY_ENV
    assert env["LLM_PROVIDER"] == "ollama" and env["OLLAMA_CHAT_MODEL"] == "qwen3:8b"
    assert env["CLOUD_ALLOWED"] == "false"
    assert all(env[k] == "" for k in env if k.endswith("_API_KEY"))
    with pytest.raises(SystemExit):
        sim.main(["--local", "--fake"])  # one or the other
