"""One voice connection (PRD F5): microphone frames in, a short spoken turn back, barge-in handled.

The voice drives the existing conversation lane, never the agents directly:
- a finished utterance goes through `ConversationManager.turn`, so a mid-run turn is classified as before (queue,
  amendment, stop, backchannel, answer now);
- how the Advisor speaks (founder decisions 2026-11-13, PRD §12, `app/voice/spoken.py`): one opening turn on who is
  on the team, silence while they work, then a summary of the outcome with an offer of more. The on-screen answer
  is never read aloud, and every spoken number is rounded by code from the verified figure;
- round 3 (2026-11-14): a run the founder stopped is never summarised or spoken; each offer is said once; after an
  offer the voice waits (its own echo and a sound the recogniser was unsure of are never a yes); a typed "stop" stops
  at once, a spoken one is asked about first;
- a lane line with a figure in it is never spoken (the screen shows it);
- the founder has the floor: nothing new is played while they are speaking or while their words are being
  understood, and a pause made for older speech is never resumed over newer speech (founder review V7);
- quiet mode silences all speech; transcripts and the canvas carry on;
- M7g-1 (founder brief `docs/design/M7G_BRIEF.md`): every line has a speaker and is said in that speaker's voice
  (`voices.json`); the Advisor greets the member by name, asks the name once, and introduces the team one by one;
  Join in pauses the speaker politely and resumes it after the member has been answered; skip drops the current
  line only; a bare "stop" or "quiet" stops the speech only, and only "stop the team" or "cancel" stops the work.

Transport-agnostic: the WebSocket endpoint feeds `audio()` and `control()`, and `send` carries JSON dicts and
24 kHz int16 PCM bytes back. Tests drive it with WAV fixtures and fake STT/TTS.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import difflib
import re
import time
from collections import deque
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from loguru import logger

from app.agents.runtime import single_metric
from app.agents.specialists import REGULATORY_NOTE
from app.agents.verifier import extract_figures
from app.conversation import basic_mode, gate, room, spoken_figures
from app.conversation.agree import TO_BOARDROOM, talk_opening
from app.conversation.agree import name_of as cast_name
from app.conversation.agree import the as meet_the
from app.conversation.classifier import by_rules as lane_rules
from app.conversation.classifier import intent_of, is_filler, is_noise, plain
from app.conversation.floor import finish_answer, finish_or_stop
from app.conversation.floor_back import (
    LONG_HOLDS,
    STILL_HERE,
    STILL_PLANNING,
    WAIT_MUSIC_S,
    floor_line,
    hands_over,
    is_floor_line,
    is_long_hold,
    is_waiting_line,
    once_more,
)
from app.conversation.manager import (
    DEEPER,
    DEEPER_AGAIN,
    ONCE_A_MEETING,
    TEAM_COMING,
    ConversationManager,
    change_reminder,
    hold_lines,
    is_hold,
)
from app.conversation.manager import RESUME as GO_ON
from app.conversation.names import mend_names
from app.conversation.turn_step import CARRY_ON, COME_BACK, HOLD_FOLLOW_S, VOICE_RULES, turn_log
from app.profile import Profile
from app.voice import boardroom
from app.voice.audio import FRAME_MS, IN_RATE, OUT_RATE, FrameBuffer, float_to_pcm16, pcm16_to_float, rms
from app.voice.cast import HOST, first_name
from app.voice.domain import corrected, meeting_terms
from app.voice.meeting import (
    ASK_NAME,
    ASK_SAY_AS,
    FINISH,
    GOT_IT,
    HAND_UP,
    HUSH,
    HUSHED_NOTE,
    JOIN_IN,
    JOIN_WAIT_S,
    MOVE_ON,
    RESUME,
    STOP_WORK,
    Line,
    Meeting,
    check_name,
    hand_ack,
    join_ack,
    named,
    opening,
    parse_name,
)
from app.voice.meeting import no as said_no
from app.voice.meeting import yes as said_yes
from app.voice.metrics import BargeIn, TurnMetric, VoiceMetrics
from app.voice.music import LONG_S, MUSIC_LINES_S, QUIET_S, WAIT_S, TeamWait, WaitLog, long_wait_line, music_log
from app.voice.spoken import Segment, metric_lead, speakable, spoken_text, summarise, team_line
from app.voice.stt import STT
from app.voice.tts import TTS, for_speech, speech_chunks
from app.voice.tts import warm as warm_line
from app.voice.turn_taking import TurnVerdict, decide
from app.voice.vad import VAD, Endpointer

Sender = Callable[[dict[str, Any] | bytes], Awaitable[None]]

CHUNK_SAMPLES = OUT_RATE // 10  # 100 ms of audio per binary message
PREROLL_MS = 200  # audio kept from before speech was detected, so the first syllable reaches the STT
MAX_UTTERANCE_S = 30
CLOSE_WAIT_S = 5
FLOOR_WAIT_S = 12  # a room that never goes quiet (a television) must not silence FounderOS for good
ON_SCREEN = "I've put that on screen."  # before §11.8 only
FIGURES_ON_CARD = "The exact figures are on my card."  # B3-fix2 item 15: no figure the engine did not compute
SCRIPTED = ("open", "call", "note", "phase", "decide", "options", "follow_up", "give", "concur")
SILENCE_ASK = "Anything else you'd like to discuss on this?"  # §11.8
AGENT_STILL = "I'm still working that out. I'll give you my answer as soon as it's ready."  # B1d item 5
MODEL_LOCAL = gate.app_line("Everything runs locally on our server.")  # §11.1
CAP_LOCAL = gate.app_line("You've reached this month's cloud limit, so I'm on the local model.")  # B3-fix2 item 22
GREETING_START = re.compile(r"^(?:good (?:morning|afternoon|evening|day)|welcome|hello|hi)\b", re.I)  # §11.14


def _first_sentence(text: str) -> tuple[str, str]:
    """ "Good afternoon, Sreedhar. Would you like …?" -> ("Good afternoon, Sreedhar.", "Would you like …?")."""
    parts = re.split(r"(?<=[.!?])\s+", text.strip(), maxsplit=1)
    return parts[0], parts[1] if len(parts) > 1 else ""


KEPT_FOR_LATER = "Okay, it stays open for later."
PROVIDER_LABELS = {
    "anthropic": "Claude",
    "gemini": "Gemini",
    "openai": "OpenAI",
    "openrouter": "OpenRouter",
    "groq": "Groq",
    "ollama_cloud": "Ollama Cloud",
}
ACK_METRIC = "Checking that now."
ACK_TEAM = "On it."
CLOSE_WORDS = "Close the meeting."  # §5: what the close choice sends on, as the button does
MISSED = "Sorry, I missed that. Could you say it again?"  # M7g-2a (brief item 4)
QUEUE_OFFER = "Your next question is ready. Say ask it, or drop it."
CHANGE_REMINDER_END = "Say yes to restart with it."  # how `change_reminder` ends (founder RL2)
QUEUED = "I'll keep that for when this run finishes."  # the lane's reply to a question asked mid-run
STILL_WORKING = "Still working on it."
JOIN_READY_S = 2.5  # B2 A1: an agent joining is "ready" when its answer begins, or after this long
HOLD_GRACE_S = 0.3  # B4-fix5 F45: a line being made as the holding line is due gets this long to come first
SEAT_SLOW_S = 8.0  # B2 A2: past this, an agent's seat shows "still thinking…" (never a spoken holding line)
# B4-fix6 D2: the raised hands are served as soon as the one who has the floor has finished (this much quiet after it)
HAND_PAUSE_S = 0.3
# The lines of that round: she gives the floor, the agent says its point (or what it found), and its answer
HAND_KINDS = frozenset(("hand_give", "hand_point", "hand_report", "hand_reply"))
SAY_AGAIN = "Okay. Say it again."
# MEETING_SPEC §12.8: the one offer of cloud transcription, and its answers (said in the moment, §12.12)
STT_SWITCHED = gate.app_line("Done. I'm using cloud transcription now, so say that again and I should catch it.")
STT_STAY = "Okay, I'll stay on the local one. Speak a little slower and I'll do my best."


def stt_offer(provider: str) -> str:
    return gate.app_line(
        "Sorry, I'm not catching you well. Shall I switch to cloud transcription? It's more accurate, but your voice "
        f"goes to {provider}."
    )


UNSURE = "I'm not sure I heard that right. If the words on screen are what you said, say yes. If not, say it again."
APPROVAL_ASK = "This needs your approval. Say approve, or hold it."
SHORT_ANSWER_WORDS = 4  # F128: fewer words than this is not an answer ("OK.")
QUESTION_WAIT_S = 8.0  # §11.42: after "Do you agree with the findings…?" the room waits this long for the owner
HELD_WAIT_S = 8.0  # F131: a held agenda resumes after the reply, or this long after an owner turn that produced none
STRAIGHT_IN = re.compile(
    r"\b(?:jump|go|get|dive|skip)\s+(?:right\s+|straight\s+)?(?:in(?:to)?|to)\s+(?:the\s+)?(?:analysis|numbers|work|it)\b"
    r"|\bstraight\s+(?:in(?:to)?|to)\s+(?:the\s+)?(?:analysis|numbers|work|it)\b|\bskip\s+(?:the\s+)?intro",
    re.I,
)  # B3-fix2 item 11
BRING_IN = "Let me bring in the team"  # the opening line of the introductions (M7g-1)
# §11.42: the agenda's own lines (kinds of boardroom.Line): an owner turn is answered before the next one of these
AGENDA_KINDS = frozenset(
    ("open", "call", "report", "follow_up", "follow_answer", "give", "challenge", "reply", "note", "phase", "add",
     "nothing", "concur", "options", "recommendation", "decide", "pre_mortem")
)  # fmt: skip
WE_ARE_THERE = "We're in the boardroom now."
# F168 (fix round 10): never "Let's head to the boardroom." (or any wording of it) once the meeting is open there.
BOARDROOM_GO = re.compile(
    r"\b(?:go|head|move|come(?:\s+on)?\s+through|step|walk|get)\s+(?:on\s+|over\s+|in\s+|back\s+)?(?:to|into)\s+"
    r"the\s+board\s?room\b",
    re.I,
)
OWNER_QUESTIONS = (
    boardroom.CONCUR_ASK,
    boardroom.DECIDE_ASK,
    boardroom.CLOSE_ASK,
)  # §11.42: never "Let's go to the boardroom." when already there
HAND_WAIT_MAX_S = 8.0  # §11.35: a raised hand waits at most this long for the line being heard to end
CUT_KEEP_S = 3.0  # lines cut by a barge-in stay available this long, for a Join in that is recognised afterwards
NAME_ROUNDS = 3  # "Did I say it right?" is asked at most this many times
# The first advisors met when the member asks to meet the team with no decision open (as on the Welcome screen).
ROSTER = ["financial_analyst", "market_scout", "librarian", "people_ops", "devils_advocate", "memo_writer"]
COST_CHECK_IN = re.compile(r"We've used about .+ Shall I continue\?$")
_TO_THE_ROOM = re.compile(
    r"(?i)\bto the boardroom\b|^(?:okay\W+)?(?:back to|welcome back)\b"
)  # B4-fix7 F28: the way in
_NO_MUSIC_OVER = ("say", "turn", "pause", "interrupt")  # B4-fix1 F16: the piano stops before any of these is sent
SURE_MS = 500.0  # B4-fix2 F6: this much speech is the owner, not a cough: the team's call to the model is cut
MUSIC_AFTER_S = 1.5  # B4-fix1 F16: the quiet after a line before the piano plays (F28: not in a breath between two)
MAX_ONSET_AGE_S = 2.0  # speech is noticed about 0.1 s after it starts: an older "start" is a clock that went stale
# Founder re-test S3: after an offer the voice waits, and its own voice is never the answer. Sound that begins while
# it plays, or this soon after (the loudspeaker's tail, and the client playing a little behind this clock), and whose
# words are words it has just said, is its own echo.
ECHO_TAIL_S = 1.0
ADVISOR_WAIT_S = 30.0  # B3-fix item 7: her line waits at most this long for the answer of the agent with the floor
OWN_WORDS_S = 12.0  # how long a line it said stays "just said", from the end of its audio (B3-fix item 1: ~10 s)
ECHO_SHARE = 0.8  # B3-fix item 1: this share of the words heard, in runs of 2+ words of one line it said, is its echo
ECHO_MIN_WORDS = 4  # shorter turns are an echo only word for word
GATE_TAIL_S = 0.3  # the echo gate stays on this long after the last audio
# One word that is an answer in its own right is never taken for an echo ("yes" over the end of "Say yes to stop.").
# F164 (fix round 9): what Whisper writes for silence or a breath. Only this, from short or quiet audio, is no turn.
STOCK_PHRASE = re.compile(
    r"^\W*(?:thank\s+you(?:\s+(?:so\s+much|very\s+much|for\s+watching|for\s+listening))?|thanks(?:\s+for\s+watching)?|"
    r"thanks\s+for\s+watching(?:\s+and\s+see\s+you\s+next\s+time)?|please\s+subscribe|bye(?:[\s-]+bye)?|you)\W*$",
    re.I,
)
PLAYING_KEEP = 32  # heard chunks kept for echo checks
STOCK_MAX_MS = 1500.0  # audio shorter than this that reads as a stock phrase is Whisper's habit, not the owner
STOCK_QUIET_RMS = 0.02  # or audio this quiet (or under half the owner's learnt level)


def stock_phrase(
    text: str, speech_ms: float, level: float, voice_level: float | None = None, *, one_to_one: bool = False
) -> bool:
    """F164: a transcript that is only a stock phrase ("Thank you.", "Thanks for watching.") from short or quiet
    audio: Whisper's habit on silence. It is dropped: no row, no turn. B1 (part 8 a, founder decision 3): in a
    one-to-one "Thank you." ends it, so a short one at the owner's level is a turn; only quiet audio is dropped."""
    if not STOCK_PHRASE.match(text or ""):
        return False
    if one_to_one:
        # B3 0.7 (14 Dec evening): a soft closing "Thank you." is under half the owner's learnt level; in a one-to-one
        # only near silence is Whisper's habit
        return level < STOCK_QUIET_RMS
    quiet = level < STOCK_QUIET_RMS or (voice_level is not None and level < 0.5 * voice_level)
    return speech_ms < STOCK_MAX_MS or quiet


_PLAIN_ANSWER = re.compile(r"^(yes|yeah|yep|yup|no|nope|nah|stop|cancel|okay|ok|sure|restart)$", re.I)
ACKS = (
    ACK_METRIC,
    ACK_TEAM,
    ON_SCREEN,
    MISSED,
    QUEUE_OFFER,
    QUEUED,
    "Running it now.",
    "Dropped.",
    "Holding the team back.",
    STILL_WORKING,
    SAY_AGAIN,
    UNSURE,
)
_APPROVE = re.compile(
    r"^(yes|yeah|approve|approved|go|go ahead|run it|approve and run|do it)\b[\s.!,]*(please)?[.!]*$", re.I
)
_HOLD = re.compile(r"^(no|hold|hold it|hold (the team )?back|don't run it|reject)\b[\s.!,]*$", re.I)
_ASK_IT = re.compile(r"^(ask it( now)?|yes,? ask it|go ahead and ask)\b[\s.!,]*$", re.I)
_DROP_IT = re.compile(r"^(drop it|skip it|no,? drop it)\b[\s.!,]*$", re.I)
_RESTART = re.compile(r"^(restart|yes,? restart|restart (it|with my change))\b[\s.!,]*$", re.I)
_KEEP = re.compile(r"^(keep (it )?going|no,? keep going|carry on)\b[\s.!,]*$", re.I)
# Answers to "Want me to go through the risks?": yes takes the next part on offer, or the part that is named.
_MORE = re.compile(
    r"^(yes|yeah|yep|sure|ok|okay|please|please do|go on|go ahead|continue|carry on|more|tell me( more)?|"
    r"(yes,?\s+)?(go through|what are|tell me|give me|and)?\s*(the|them|those)?\s*"
    r"(risks?|other options|options|detail|details))"
    r"\b[\s.!,?]*(please)?[\s.!?]*$",
    re.I,
)
_NO_MORE = re.compile(
    r"^(no|nope|no thanks|no thank you|not now|that's (all|enough)|skip( it| that)?)\b[\s.!,]*$", re.I
)
_ANSWERED = {
    ("queue", True): "queue_asked",
    ("queue", False): "queue_dropped",
    ("amendment", True): "restarted",
    ("amendment", False): "kept",
}
# Answers to "Did you say: ...?"
_HEARD_RIGHT = re.compile(
    r"^(yes|yeah|yep|yup|correct|right|that's right|i did|exactly)\b[\s.!,]*(i did)?[\s.!]*$", re.I
)
_HEARD_WRONG = re.compile(r"^(no|nope|nah|wrong|that's wrong|i didn't|i did not)\b[\s.!,]*$", re.I)


@dataclass
class VoiceConfig:
    mode: str = "ptt"  # ptt | duplex
    vad_threshold: float = 0.5
    end_silence_ms: float = 400  # the app sets VOICE_END_SILENCE_MS (1200 since §11.28, F101); tests keep 400
    # Speech over FounderOS that lasts this long stops it without waiting for the words. Founder re-test R1: a
    # listening noise of up to about a second ("uh-huh", "right") is a backchannel, so it must be able to resume.
    barge_in_ms: float = 1000
    partial_interval_ms: float = 0  # 0: no partial transcripts
    decision_timeout_s: float = 0.4
    # While FounderOS is playing audio, a frame counts as speech only if it is at least this share of the founder's
    # own usual level (learnt from what they say while it is silent). What is left of its own voice after the
    # browser's echo cancelling is far quieter than the founder, so it no longer pauses itself or hears words in its
    # own echo. 0 turns the gate off. B3-fix item 3: 0.15 (was 0.3): the echo measured at 8 % of the playback level is
    # still gated, and the founder, whose voice the browser's echo cancelling also lowers while it plays, is heard.
    echo_gate: float = 0.15
    # Founder decision R4: after the opening turn the voice is silent while the team works, except for one short
    # line if the run is still going after this long. 0: never.
    still_working_s: float = 30.0
    # Founder re-test R6: a turn the recogniser is less sure of than this is read back before it is acted on
    # ("Did you say ...?"). 0: never ask.
    confirm_below: float = 0.0
    # M7g-1 (brief item 3): the team joins one by one, each agent introduced and saying one line in its own voice.
    # Off: the one opening turn of founder decision R4 ("I've put together a team of five: …").
    intros: bool = True
    # M7g-2a (brief item 4, F37): read an unsure turn back ("Did you say …?"). The app turns it off (VOICE_READ_BACK).
    read_back: bool = True
    # M7g-2b (brief items 1, 3): a decision is reported at the table, each agent in its own voice, with one challenge
    # round and the Advisor's sum-up. Off: the Advisor's single summary (the M5 to M7g-2a voice tests keep it off).
    meeting: bool = False
    close_remind_s: float = 20.0  # F58: one reminder when "memo or keep open?" goes unanswered this long
    # MEETING_SPEC §11 (founder re-test 5 Dec). Off: the §1-7 behaviour the older voice suites test.
    spec11: bool = False
    ack_after_s: float = 0.8  # §11.1: no word for the owner's turn by then: the floor holder acknowledges it
    silence_ask_s: float = 20.0  # §11.8: "Anything else you'd like to discuss on this?" once after this silence
    # B4-fix4 F38: in a live meeting, the quiet before she takes an empty floor back (0: never; the app sets it on)
    floor_back_s: float = 0.0
    wait_music_s: float = WAIT_MUSIC_S  # ... and the quiet in a wait before the piano plays
    one_to_one_s: float = 120.0  # §11.10: a one-to-one this long while others have findings ready
    time_box_s: float = 0.0  # §2: the meeting's time box (0: by depth); dev only (VOICE_TIME_BOX_S)
    # MEETING_SPEC §12.8: a spoken turn the local Whisper is less sure of than this brings one offer of cloud
    # transcription, when the member's cloud provider can transcribe and privacy allows (0: never offer).
    cloud_stt_below: float = 0.0


def _worded(outcome: Any) -> bool:
    """B4-fix1 F12: the manager has put this reply in her words (`_spoken_naturally`): it is not worded again."""
    return bool(outcome.reply) and not outcome.spoken and outcome.talking_to in (None, HOST)


@dataclass
class _Say:
    lane: str  # conversation | answer
    text: str
    run_id: str | None
    turn: TurnMetric | None
    epoch: int
    keep: bool = False  # a reply or an offer: not dropped as out-of-date narration when the answer begins
    offer: Segment | None = None  # this line is that part's offer ("Want me to go through the risks?"): said once
    change: str | None = None  # this line offers that change ("Restart with your change?"): one change, one offer
    speaker: str = HOST  # M7g-1: who says it, and so in which voice
    spoken: str = ""  # what the voice says when it differs from the screen (the name "said as")
    intro: bool = False  # part of the team's introduction: "Skip intro" drops it
    about: str | None = None  # the agent this line introduces (its face lights up)
    script: bool = False  # a fixed line of the agenda ("Market Scout?"): never taken for a repeated answer
    hand: str | None = None  # §11.5: this agent raises a hand while the line is heard
    gives: str | None = None  # §11.5: the Advisor gives this raised hand the floor with this line
    card: dict[str, Any] | None = None  # §11.18: what the speaker presents (engine figures, source, key points)
    kind: str = ""  # the agenda line's kind (report, challenge, reply…), for the meeting record (§11.20)
    words: str = ""  # MEETING_SPEC §12.12: the line as said in the moment (`text` stays the gist the logic reads)
    seats: list[str] | None = None  # B1 (part 8 d): the record's seats, shown on the screen as this line is heard
    hold: bool = False  # B1c item 1: the turn step's holding line ("One moment."): said while the turn is worked out
    # B4-fix1 F12: every line is worded once, and is one line on the screen
    final: bool = False  # the manager has worded it ("in the moment"): the voice says it as it is
    shown: str = ""  # the line as the screen may have it already: the words said take its place there
    hands_round: int = 0  # B4-fix6 D2: which round of raised hands this line is of (an older one is not said)


@dataclass
class _Offers:
    queue_id: str | None = None
    amendment_id: str | None = None
    approval_run: str | None = None
    voiced_runs: set[str] = field(default_factory=set)
    more: list[Segment] = field(default_factory=list)  # what the last summary left on offer, in order


class _RecordField:
    """A voice attribute kept in the session's situation record (B1d item 10)."""

    def __init__(self, name: str) -> None:
        self.name = name

    def __get__(self, obj: Any, owner: Any = None) -> Any:
        if obj is None:
            return self
        return getattr(obj.manager.session(obj.session_id).situation.thread, self.name)

    def __set__(self, obj: Any, value: Any) -> None:
        setattr(obj.manager.session(obj.session_id).situation.thread, self.name, value)


class VoiceSession:
    # B1d item 10: the state of the four presentation rules lives in the situation record (`Situation.thread`); the
    # voice reads and writes it there, and the turn step names the rule from it (`TurnStep.voice_rule`).
    _closing_choice = _RecordField("closing_choice")
    _close_held = _RecordField("close_held")
    _finish_or_move = _RecordField("finish_or_move")
    _concur_unheard = _RecordField("concur_unheard")
    _agenda_held = _RecordField("agenda_held")
    _moderating = _RecordField("moderating")

    def __init__(
        self,
        manager: ConversationManager,
        stt: STT,
        tts: TTS,
        vad: VAD,
        send: Sender,
        *,
        session_id: str | None = None,
        config: VoiceConfig | None = None,
        metrics: VoiceMetrics | None = None,
        clock: Callable[[], float] = time.perf_counter,
        meeting: Meeting | None = None,
    ) -> None:
        self.manager = manager
        self.stt, self.tts, self.vad = stt, tts, vad
        self.send = send
        self.config = config or VoiceConfig()
        self.metrics = metrics or VoiceMetrics()
        self.clock = clock
        self.session_id = manager.session(session_id).id
        self.endpointer = Endpointer(self.config.vad_threshold, silence_ms=self.config.end_silence_ms)
        self.muted = False  # B1e item 3: the owner's mic is off; the voice speaks on
        self.frames = FrameBuffer()
        self.preroll: deque[np.ndarray] = deque(maxlen=max(1, round(PREROLL_MS / FRAME_MS)))
        self.arrivals: deque[float] = deque(maxlen=4096)  # arrival time per frame index (index - offset)
        self.arrival_offset = 0
        self.utterance: list[np.ndarray] = []
        self.ptt_active = False
        self.state = "idle"
        self.epoch = 0  # bumped on every interrupt: audio of an older epoch is dropped
        self.speaking_until = 0.0
        self.paused_at: float | None = None
        self.barge: BargeIn | None = None
        self._onset = 0.0  # when the speech that paused playback began
        self.interrupted_for_current = False
        self.offers = _Offers()
        self.current_turn: TurnMetric | None = None
        self._sending = asyncio.Lock()  # B4-fix5 F45: one line's audio at a time
        self._kept_for: str | None = None  # the owner's name in the holding lines kept ready
        self._waited: set[str] = set()  # the turns whose one waiting line has been said
        self._ends: dict[str, float] = {}  # turn id -> end of the founder's speech
        self._says: asyncio.Queue[_Say] = asyncio.Queue()
        self._tasks: set[asyncio.Task[Any]] = set()
        self.warming: asyncio.Task[Any] | None = None  # the acknowledgements made ready at start (B2 part 0)
        self._seats_shown: set[str] = set()  # B2 A2: seats showing "thinking…"
        self._partial_busy = False
        self._last_partial = 0.0
        self._closed = False
        # The founder's floor (founder review V7). `_speech_seq` numbers each stretch of their speech, so a verdict on
        # an older stretch never resumes playback over a newer one; `_floor` is clear while they speak and while
        # their words are being transcribed and answered, and the speaker waits for it.
        self._speech_seq = 0
        self._hearing = 0
        self._floor = asyncio.Event()
        self._floor.set()
        self._missed_last = False
        self._voice_level: float | None = None  # the founder's usual speech level, for the echo gate
        self._levels: list[float] = []  # voiced frames of the utterance being heard, while nothing is playing
        self._answering = 0
        self._answer_runs: list[str] = []  # the runs whose answers are waited for (`_answers_due`)
        self._answers_idle = asyncio.Event()
        self._answers_idle.set()
        self._rule_turns: dict[str, None] = {}  # B1b: the turns a rule took (their lines are never reworded)
        self._owner_spoke = False  # F155: an acknowledgement only once the owner has spoken or tapped
        self._unsure: str | None = None  # words read back to the founder ("Did you say ...?"), awaiting yes or no
        # §12.8: where cloud transcription would come from (None: never offered), and the one offer's state
        self.cloud_stt: Callable[[], STT | None] | None = None
        self._stt_offer: str | None = None  # None | "asked" | "answered"
        self._barge_seq = -1  # the stretch of speech the current barge-in record is about
        self._music_said: set[str] = set()  # B4-fix3 F28: meetings whose long wait has been explained (once)
        self.music_on = False  # B4-fix1 F16: the screen is playing the quiet piano
        self._check_in_again = float("-inf")  # F12: when a turn was last answered with the spend question
        self._still_said: set[str] = set()  # runs that have had their one "still working" line
        self._still_started: set[str] = set()  # runs whose "Still working on it." is waiting (one each)
        # Founder re-test S2: each offer is said once. An offer is "said" when its first audio goes out; one that a
        # barge-in dropped before that may still be said, once.
        self._offers_said: deque[Segment] = deque(maxlen=64)  # the parts themselves, compared by identity
        self._current: _Say | None = None  # the line being made or played
        # Founder re-test S1: runs the founder stopped. Nothing of their answer is ever spoken.
        self._warned: set[str] = set()  # the cash warnings said after a figure on Home: each once
        self._stopped: set[str] = set()
        # Founder re-test S3: what was said lately and when the audio last ended, to know its own echo.
        self._own_words: deque[tuple[float, str]] = deque(maxlen=12)
        self._answers_heard: set[str] = set()  # B3-fix item 7: runs whose answer has begun to be said
        self._advisor_held: dict[int, float] = {}  # B3-fix item 7: her lines waiting for an agent's answer, since
        self._audio_end = 0.0
        self._overlapped = False  # the utterance being heard began while FounderOS was speaking, or just after
        # Founder re-test T3: the changes whose offer has been said aloud. One change, one offer.
        self._changes_said: set[str] = set()
        # M7g-1: the meeting. Its profile store, its cast of voices, and the state of this connection's meeting.
        self.meeting = meeting or Meeting()
        self._taken: _Say | None = None  # B4-fix4 F38: the line taken from the queue, being worded or said
        self._asked_quiet = False  # ... and he pressed Stop: nobody takes the floor until he speaks again
        self._last_played: _Say | None = None  # the line whose audio went out last
        self._playing: deque[tuple[float, _Say]] = deque()  # (when its audio ends, line) as it went out; see _played
        self._cut: tuple[float, list[_Say]] = (0.0, [])  # what the last interrupt dropped, and when
        self._joined: list[_Say] | None = None  # Join in: the lines to resume once the member has been answered
        self._join_timer: asyncio.Task[Any] | None = None
        self._hand_timer: asyncio.Task[Any] | None = None  # §11.35: the owner's raised hand, until the line ends
        self._shown_opening: str | None = None  # B4b (A9): her opening, shown while the browser blocks sound
        self._opening_said = False  # …said (or being said) in this conversation
        self._naming: str | None = None  # asking the member's name: "name", "check" or "say_as"
        self._name_rounds = 0
        self._hour = 12
        self._acks_given: set[str] = set()  # the Advisor's own "go ahead" lines: never resumed
        # M7g-2b
        self._challenged: set[str] = set()  # decisions (their topic) that have had their one challenge round
        self._intro_left: list[str] = []  # F47: the agents a skipped introduction did not reach
        self._opening_heard_at: dict[str, float] = {}  # B4b (messy_6dec): when each run's opening starts to be heard
        self._leads_begun: set[tuple[str | None, str]] = set()  # B1e: "Let me bring in the team on …" lines begun
        self._intro_run: str | None = None
        self._opened: set[str] = set()  # B2b item 3: meetings whose opening the Advisor said while the team worked
        self._close_remind: asyncio.Task[Any] | None = None  # F58: the one reminder of the closing question
        # §11.25 (F98, F100): where the owner's screen is. No agent ever speaks on Home: before an introduction or any
        # agent's line the app is told to go to the boardroom.
        self._place = ""
        self.place = "home"  # (the manager is told: F174)
        self._go_ok = ""  # F174: the one reply that may still say "Let's go to the boardroom" (G36)
        self._last_outcome: Any = None  # the lane's outcome of the turn being taken
        # MEETING_SPEC §11
        self._named = ""  # B1d item 10: the rule the turn step named for the turn being taken
        self._model_noticed = False  # §11.1: the Advisor says which model is in use, once per session
        self._cap_noticed = False  # B3-fix2 item 22: "You've reached this month's cloud limit…", once
        self._notices_said: set[tuple[str, str]] = set()  # B3-fix2 item 5: (meeting, notice) said
        self._turn_said: set[str] = set()  # turns that have had a line queued for them (§11.1 acknowledgement)
        self._concur_heard_at: dict[str, float] = {}  # run -> when "Do you agree with the findings…?" is heard
        self._released: TurnMetric | None = None  # §11.42: the turn whose reply has let the agenda go on
        self._release: asyncio.Task[Any] | None = None
        self._release_turn: TurnMetric | None = None
        self._turns_running = 0  # owner turns still being worked out (their reply may not be queued yet)
        self._silence: asyncio.Task[Any] | None = None  # §11.8: the one "Anything else …?" after an answer
        self._heard_at: list[asyncio.TimerHandle] = []  # §11.4: floor changes due when a line's audio is heard
        # F147 (9 Dec): hands raised by a line that was actually said (not dropped), and the agent whose "add" is not
        # said because its "…, you had a point?" was not (its hand never went up)
        self._hands_said: set[str] = set()
        self._skip_add: str | None = None
        # B4-fix6 D2: the round of raised hands, the hand given the floor (agent, its point, until it has been heard),
        # and the report behind a hand (its card, its spoken words, its run)
        self._hands_task: asyncio.Task[Any] | None = None
        self._hands_no = 0
        self._arriving_in_room = ""  # F28: "Let's go to the boardroom.", until somebody has spoken in the room
        self._hand_now: tuple[str, str] | None = None
        self._hand_reports: dict[str, tuple[str, dict[str, Any] | None, str | None]] = {}
        self._hand_quiet: set[str] = set()  # of these, the ones that found nothing (F129: still heard)
        self._replied: set[str] = set()  # his turns that have had a word of a real answer (never a waiting line)
        # §11.42: after a question to the owner nothing else is said until the owner replies or QUESTION_WAIT_S pass:
        # (when the question's audio ends, how many owner turns there had been)
        self._owner_asked: tuple[float, int] | None = None
        self._agenda_heard: str | None = None  # §11.42: the meeting run whose agenda has begun to be heard
        self._played_at_turn = 0  # his turns so far when the last line was said
        self._turns_taken = 0  # owner turns so far (numbers them for `_owner_asked`)
        self._turn_no: dict[str, int] = {}  # turn id -> its number

    # ------------------------------------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        self.manager.session(self.session_id).voiced = True  # §11.20: lines are noted in the record as they are said
        if self.config.spec11:
            self.manager.owner_name = self._owner_name
            self.manager.profiles = self.meeting.profiles
            self.manager.session(self.session_id).floor.one_to_one_s = self.config.one_to_one_s
            self.manager.session(self.session_id).floor.time_box_s = self.config.time_box_s
            kept = self.manager.kept_meeting
            if kept is not None:
                await self._emit({"type": "kept", "run_id": kept[0], "objective": kept[1]})
        self._spawn(self._speaker())
        self._spawn(self._listen_to_lane())
        if self.config.spec11:
            self._spawn(self._team_waits())
            self._spawn(self._floor_watch())
            self._spawn(self._still_with_him())
        self.warming = self._spawn(asyncio.to_thread(self._warm_acks))
        self._spawn(self._keep_holding_lines())
        await self._set_state("listening" if self.config.mode == "duplex" else "idle")

    async def close(self) -> None:
        self._closed = True
        self._model_waits(False)
        with contextlib.suppress(Exception):
            self.manager.session(self.session_id).shown_seats = None  # B1: no voice, the lane carries the record's
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            # Bounded: a task that fails to stop must not keep the socket's handler (or a test) waiting for ever.
            _, stuck = await asyncio.wait(tasks, timeout=CLOSE_WAIT_S)
            if stuck:
                logger.warning("voice session closed with {} task(s) still running", len(stuck))

    def _spawn(self, coro: Awaitable[Any]) -> asyncio.Task[Any]:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        task.add_done_callback(_log_failure)
        return task

    async def _keep_holding_lines(self) -> None:
        """B4-fix5 F45 (1 Jan: 4.8 s and 6.0 s of silence while Strata and the voice were busy): every holding line is
        made once per start of the app, hers first and then in each agent's voice, and is played from memory. One at a
        time, and never in front of a line that is waited for."""
        keep = getattr(self.tts, "keep", None)
        if keep is None:
            return
        self._kept_for = self.meeting.profiles.load().first_name or ""
        first = True  # B4-fix7 D1: her long line for a first question, which can come at once: made before all else
        for speaker in [HOST, *(v.speaker for v in self.meeting.cast.everyone() if v.speaker != HOST)]:
            for line in hold_lines(self._kept_for, hers=speaker == HOST):
                for _ in range(0 if first else 20):  # at most 2 s
                    if self._current is None and not self._turns_running:
                        break
                    await asyncio.sleep(0.1)
                with contextlib.suppress(Exception):
                    await asyncio.to_thread(keep, line, self.meeting.cast.voice(speaker))
                if first:
                    logger.info("The waiting line for a first question is ready: {!r}", line)
                first = False

    def _warm_acks(self) -> None:
        for line in ACKS:
            with contextlib.suppress(Exception):
                warm_line(self.tts, line)  # B2 part 0: made ready, never counted as said

    async def _emit(self, message: dict[str, Any] | bytes) -> None:
        if self._closed:
            return
        if self.music_on and (isinstance(message, bytes) or message.get("type") in _NO_MUSIC_OVER):
            await self._music(False, "someone speaks")  # B4-fix1 F16: before the first word of anyone
        turn = isinstance(message, dict) and message.get("type") == "turn"
        if turn and (message.get("outcome") or {}).get("go_to") == "boardroom":  # type: ignore[union-attr]
            outcome = message.get("outcome") or {}  # type: ignore[union-attr]
            if outcome.get("talking_to") in (None, "advisor") and self.config.spec11 and not self._in_the_room():
                # F174 / G36: an agreed (or restarted) meeting's own "Let's go to the boardroom." is said once
                self._go_ok = str(outcome.get("reply") or "")
            # B4-fix6 F28 (1 Jan evening: the piano at "Let's head to the boardroom"): on the way there is no music
            # (B4-fix7: nor when he is looking at the boardroom already: the way in is the line, not the screen)
            reply = str(outcome.get("reply") or "")
            self._arriving_in_room = reply if self.place != "boardroom" or _TO_THE_ROOM.search(reply) else ""
            self.place = "boardroom"  # §11.25: the app moves there with this outcome
        if turn:
            message = self._with_seats(message)  # type: ignore[arg-type]
        if isinstance(message, dict):
            shown = (message.get("outcome") or {}).get("seats") if turn else message.get("seats")
            if isinstance(shown, list):
                # B1 (part 8 d): what the screen shows now; the lane's own events carry the same seats
                self.manager.session(self.session_id).shown_seats = list(shown)
        try:
            await self.send(message)
        except Exception:  # the socket closed under us: the session ends with it
            self._closed = True

    def _model_waits(self, speaks: bool) -> None:
        """B4-fix2 F6: the local model is freed while the owner still speaks, so that his answer does not wait."""
        gate = getattr(getattr(self.manager.orchestrator, "router", None), "gate", None)
        if gate is not None:
            gate.owner_speaks(speaks)

    async def _music(self, on: bool, reason: str) -> None:
        """B4-fix1 F16: the quiet piano starts, or stops at once. Each start and stop is a line in the log with its
        reason (B4-fix2 F16), so that a wait without music can be looked up."""
        if on and self.place == "home" and self.config.floor_back_s > 0:
            return  # F28 (B4b hardening): he has gone Home while an answer is made; never there
        if on and self._arriving_in_room and self.config.floor_back_s > 0:
            return  # B4-fix6 F28: "Let's go to the boardroom." has not been followed by a line in the room yet
        if on and self._intro_playing():
            return  # B4-fix7 F28: nor between two introductions
        if on != self.music_on:
            self.music_on = on
            music_log("on" if on else "off", reason)
            await self._emit({"type": "music", "on": on, "reason": reason})

    async def _set_state(self, state: str) -> None:
        if state != self.state:
            self.state = state
            await self._emit({"type": "state", "state": state})

    def speaking(self) -> bool:
        return self.paused_at is not None or self.clock() < self.speaking_until

    def _owner_speaking(self) -> bool:
        """The owner is speaking right now (not just being understood)."""
        return bool(self.endpointer.in_speech or self.ptt_active)

    def _update_floor(self) -> None:
        if self.endpointer.in_speech or self.ptt_active or self._hearing > 0:
            self._floor.clear()
        else:
            self._floor.set()

    @property
    def quiet(self) -> bool:
        session = self.manager.sessions.get(self.session_id)
        return bool(session and session.quiet)

    # ------------------------------------------------------------------------------------------------ input
    async def control(self, message: dict[str, Any]) -> None:
        kind = message.get("type")
        if kind in ("ptt_start", "text", "talk_to", "raise_hand", "join_in", "hush", "quiet", "left_boardroom"):
            await self._music(False, f"you acted ({kind})")  # B4-fix1 F16
        if kind == "music_state":  # B4-fix2 F16: what the screen really plays
            music_log("playing on the screen" if message.get("playing") else "silent on the screen",
                      str(message.get("reason") or "")[:80])  # fmt: skip
            return
        if kind in ("talk_to", "raise_hand", "join_in", "meet_team", "continue_intros", "skip_intro", "ptt_start"):
            self._owner_asked = None  # §11.42: the owner answered the question by acting (a tap is a reply too)
            self._owner_spoke = True
        if kind == "text":
            self._owner_spoke = True  # F155: a typed turn is the owner speaking too
        if kind == "ptt_start":
            if self.speaking():
                await self._barge_in_now("push-to-talk")
            self.ptt_active = True
            self._speech_seq += 1
            self.utterance = []
            self._update_floor()
            self._model_waits(True)  # he pressed to speak: that is certain at once
            await self._set_state("listening")
        elif kind == "ptt_end":
            self._model_waits(False)
            if self.ptt_active:
                self.ptt_active = False
                samples = np.concatenate(self.utterance) if self.utterance else np.zeros(0, dtype=np.float32)
                self.utterance = []
                self._hear(samples, self.clock(), samples.size * 1000 / IN_RATE, paused=False)
        elif kind == "mode" and message.get("mode") in ("ptt", "duplex"):
            self.config.mode = str(message["mode"])
            self._reset_endpointer()
            self.ptt_active = False
            self.utterance = []
            if self.paused_at is not None:  # B1e item 3: the utterance that paused her is gone; never left paused
                await self._resume()
            self._update_floor()
            await self._set_state("listening" if self.config.mode == "duplex" else "idle")
        elif kind == "mute":
            await self._mute(bool(message.get("muted")))
        elif kind == "dev_cost_check":
            # Fix round 11 (simulator only, fake models): the meeting's cost check-in comes now ("We've used about …
            # so far. Shall I continue?"), so F176's "Change over to the local model" can be answered.
            self.manager.dev_cost_check(self.session_id)
        elif kind == "dev_agent":
            # B1f (simulator and browser tests only, fake models): an agent that is slow and/or whose own call fails
            delay = message.get("delay_s")
            self.manager.dev_agent(
                str(message.get("agent") or ""),
                float(delay) if isinstance(delay, int | float) else 0.0,
                bool(message.get("fail")),
                str(message["disagree"]) if isinstance(message.get("disagree"), str) else None,  # B2 Part B: ✋
            )
        elif kind == "dev_restart":
            # B3 (browser tests only, fake models): what an app restart forgets (the meeting kept in memory); the
            # threads and the agents' memory are on disk and stay
            self.manager.dev_restart()
        elif kind == "dev_new_app":
            # B3-fix4 B5 (browser tests only, fake models): the greeting as at an app start (said once, on Home)
            if getattr(self.manager.orchestrator.router.local, "name", "") == "fake":
                self.meeting.greeted.clear()
                self.meeting.opened = False
                self._shown_opening, self._opening_said = None, False
        elif kind == "dev_no_open_items":
            self.manager.dev_no_open_items()  # B3-fix4 B2 (browser tests only, fake models): a close with none open
        elif kind == "dev_thread_title" and isinstance(message.get("title"), str):
            self.manager.dev_thread_title(message["title"])  # B3-fix5 C2 (browser tests only, fake models)
        elif kind == "dev_drop_threads":
            self.manager.dev_drop_threads()  # B3 (browser tests only, fake models): a spec's threads, dropped
        elif kind == "dev_team":
            delay = message.get("delay_s")  # B2b item 3 (simulator and tests only, fake models): a slow team
            self.manager.dev_team(float(delay) if isinstance(delay, int | float) else 0.0)
        elif kind == "dev_hand_pause":
            # B2b-fix item 3 (browser tests only, fake models): no pause long enough to give a raised hand, so only the
            # owner's words ("Yes, let's continue.") can give it the floor
            seconds = message.get("seconds")
            fake = getattr(self.manager.orchestrator.router.local, "name", "") == "fake"
            if fake and isinstance(seconds, int | float):
                self.hand_pause_s = max(0.0, min(float(seconds), 600.0))
        elif kind == "dev_fail_turn":
            self.manager.dev_fail_turn()  # fix round 3 (simulator only, fake models): the next owner turn fails inside
        elif kind == "dev_usage_limit":
            # Fix round 3 (simulator only): the cloud model hits its usage limit now. Fake models only: never with a
            # real model, so it cannot be sent to the founder's app.
            clear_s = message.get("clear_s")
            self.manager.dev_usage_limit(
                self.session_id, str(message.get("provider") or "groq"), float(clear_s) if clear_s is not None else None
            )
        elif kind == "quiet":
            self.manager.set_quiet(self.session_id, bool(message.get("quiet")))
            if self.quiet:
                await self._interrupt("quiet")
        elif kind == "hush":
            # Founder F27: the Stop button under the speaking face (or Esc). Only the speech stops: queued lines and
            # the audio being made go; the team, its research and its numbers carry on (no stop of the run).
            was_speaking = self.speaking()
            self._joined = None
            self._asked_quiet = True
            await self._interrupt("hush")
            # Only a voice that was speaking goes back to listening; "thinking" or a held push-to-talk is left as is.
            if was_speaking and not self.ptt_active:
                await self._set_state("listening" if self.config.mode == "duplex" else "idle")
        elif kind == "skip":
            # M7g-1: the small stop under a face, or Esc: this line only. The rest is still said; the team works on.
            await self._skip()
        elif kind == "join_in":
            await self._join_in("button")
        elif kind == "raise_hand":
            await self._raise_hand("button")
        elif kind == "depth" and message.get("depth") in ("quick", "thorough"):
            self.manager.set_depth(self.session_id, str(message["depth"]))  # §2: Quick or Thorough
        elif kind == "skip_intro":
            await self._skip_intro()
        elif kind == "meet_team":
            await self._meet_team(None)
        elif kind == "continue_intros":
            await self._continue_intros(None)  # M7g-2b (F47)
        elif kind == "talk_to" and isinstance(message.get("agent"), str):
            self.manager.session(self.session_id).asked_once = None  # F43: a seat tapped is a seat selected
            # M7g-2a (brief item 3): a face tapped. Only that agent comes; the Advisor's face brings her back.
            agent = str(message["agent"])
            held = self.config.spec11 and self.manager.session(self.session_id).floor.talking_to == agent
            if self.config.spec11 and not held:
                await self._hold_agenda(agent)
                await self._drop_others(agent)  # §11.16: never the previous agent
            outcome = self.manager.talk_to(self.session_id, agent)
            await self._emit({"type": "turn", "text": "", "outcome": outcome.model_dump(mode="json")})
            if self.config.spec11 and outcome.talking_to == "advisor":
                self._resume_agenda()
            if held:
                return  # F173, F178: its face tapped again: it already has the floor (no hand-over, no hello again)
            await self._say("conversation", outcome.reply, None, None, keep=True, first=True)
            await self._talk_opening(outcome.talking_to, None, outcome.opening)
        elif kind == "left_boardroom":
            self.place = "home"
        if kind == "left_boardroom" and self.config.spec11:
            # §11.19: the owner left the boardroom. During "memo or keep open?" the meeting is kept open quietly.
            outcome = self.manager.left_meeting(self.session_id)
            if outcome is not None:
                if self._close_remind is not None:
                    self._close_remind.cancel()
                    self._close_remind = None
                await self._interrupt("left")  # the closing completes quietly
                await self._emit({"type": "turn", "text": "", "outcome": outcome.model_dump(mode="json")})
        elif kind == "greet":
            hour = message.get("hour")
            place = "boardroom" if message.get("place") == "boardroom" else "home"
            self.place = place
            hour = int(hour) if isinstance(hour, int | float) and 0 <= hour < 24 else 12
            await self._greet(hour, place, sound=message.get("sound") is not False)
        elif kind == "opening_played":  # B4b (A9): the browser really started to play it: she has greeted
            self.meeting.greeted.add(self.session_id)
            self.meeting.opened = True
        elif kind == "playback_stopped" and self.barge is not None:
            flushed = message.get("flush_ms")
            if isinstance(flushed, int | float):
                self.barge.client_flush_ms = float(flushed)
        elif kind == "open_thread" and isinstance(message.get("id"), str):
            # B3-fix5 C2: Home's thread card opens the thread by its id (never its title through intent routing)
            opening = self.manager.thread_opening(self.session_id, message["id"])
            if opening is not None:
                self._owner_spoke = True
                self._spawn(self._turn(opening[1], self.clock(), None))
        elif kind == "text" and str(message.get("text", "")).strip():
            typed = str(message["text"]).strip()
            if self.config.spec11 and HAND_UP.match(plain(typed)) and self._in_meeting():
                await self._raise_hand("typed")  # §11.35: typed in the boardroom, the same as the button
                return
            self._spawn(self._turn(typed, self.clock(), None))

    async def _mute(self, muted: bool) -> None:
        """B1e item 3: Mute only turns off the owner's mic. The utterance being heard is dropped (no frames will come
        to end it) and a voice paused for it plays on: the team's lines go on while the owner is muted."""
        self.muted = muted
        if not muted:
            if self.state == "interrupted" and not self.speaking():  # B4-fix2 F21: the screen says it listens again
                await self._set_state("listening" if self.config.mode == "duplex" else "idle")
            return
        self._reset_endpointer()
        self.utterance = []
        self.preroll.clear()
        self.ptt_active = False
        self.interrupted_for_current = False
        if self.paused_at is not None:
            await self._resume()
        self._update_floor()

    async def audio(self, data: bytes) -> None:
        if self.muted:  # B1e item 3: a muted mic is heard by nothing, whatever the client still sends
            return
        now = self.clock()
        if self.config.mode == "ptt":
            if self.ptt_active:
                self.utterance.append(pcm16_to_float(data))
                if sum(u.size for u in self.utterance) > MAX_UTTERANCE_S * IN_RATE:
                    await self.control({"type": "ptt_end"})
            return
        for frame in self.frames.push(data):
            await self._frame(frame, now)

    async def _frame(self, frame: np.ndarray, now: float) -> None:
        if len(self.arrivals) == self.arrivals.maxlen:
            self.arrival_offset += 1
        self.arrivals.append(now)
        probability = self._gated(self.vad.probability(frame), frame, now)
        event = self.endpointer.push(probability)
        if not self.endpointer.in_speech and event is None:
            self.preroll.append(frame)
            return
        if event is not None and event.kind == "start":
            await self._music(False, "you started to speak")  # B4-fix1 F16
            self.utterance = [*self.preroll, frame]
            self.preroll.clear()
            self.interrupted_for_current = False
            self._speech_seq += 1
            self._update_floor()
            onset = self._arrival(event.frame_index)
            self._overlapped = self.speaking() or onset < self._audio_end + ECHO_TAIL_S
            if self.speaking():
                await self._pause(onset)
            await self._emit({"type": "vad", "speech": True})
            return
        if event is not None and event.kind == "end":
            self._learn_level()
            samples = np.concatenate(self.utterance) if self.utterance else np.zeros(0, dtype=np.float32)
            self.utterance = []
            end_t = self._arrival(event.frame_index)
            speech_ms = samples.size * 1000 / IN_RATE
            paused = self.paused_at is not None and not self.interrupted_for_current
            await self._emit({"type": "vad", "speech": False})
            self._model_waits(False)
            self._hear(samples, end_t, speech_ms, paused=paused, overlapped=self._overlapped)
            return
        self.utterance.append(frame)
        if sum(u.size for u in self.utterance) > MAX_UTTERANCE_S * IN_RATE:
            self._reset_endpointer()
            self.utterance = []
            if self.paused_at is not None:  # nothing will come to resume it: never leave the audio paused
                await self._resume()
            self._update_floor()
            return
        if self.endpointer.speech_ms() >= SURE_MS:
            self._model_waits(True)
        long_enough = self.endpointer.speech_ms() >= self.config.barge_in_ms
        if self.paused_at is not None and not self.interrupted_for_current and long_enough:
            self.interrupted_for_current = True
            if self.barge is not None:
                self.barge.verdict, self.barge.by = "barge_in", "duration"
            await self._interrupt("barge-in")
        self._maybe_partial(now)

    def _gated(self, probability: float, frame: np.ndarray, now: float) -> float:
        """The echo gate. While audio is playing, sound much quieter than the founder's own voice is FounderOS
        hearing itself: not speech. While nothing is playing (and for a moment after, for the loudspeaker's tail),
        the founder's level is learnt from their own speech."""
        level = rms(frame)
        playing = self.paused_at is None and (now < self.speaking_until + GATE_TAIL_S or self.music_on)
        if playing:
            quiet = self._voice_level is not None and level < self.config.echo_gate * self._voice_level
            return 0.0 if quiet and not self.endpointer.in_speech else probability
        if probability >= self.config.vad_threshold and self.paused_at is None and now > self.speaking_until + 0.3:
            self._levels.append(level)
        return probability

    def _learn_level(self) -> None:
        """After an utterance: the median level of its voiced frames, smoothed over utterances."""
        levels, self._levels = self._levels, []
        if len(levels) * FRAME_MS < 300:
            return
        heard = float(np.median(levels))
        self._voice_level = heard if self._voice_level is None else 0.7 * self._voice_level + 0.3 * heard

    def _reset_endpointer(self) -> None:
        """The endpointer numbers its frames from zero again, so the arrival times must start again with it.
        Founder re-test R2: they did not, and after a switch of mode or a 30 s stretch of sound every later
        barge-in read its onset from a frame minutes old ("paused_ms" of 35,000 to 168,000)."""
        self.endpointer.reset()
        self.arrivals.clear()
        self.arrival_offset = 0
        self._model_waits(False)  # what he was saying is gone (muted, another mode)

    def _arrival(self, index: int) -> float:
        now = self.clock()
        position = index - self.arrival_offset
        if 0 <= position < len(self.arrivals):
            at = self.arrivals[position]
            # Belt and braces for the same fault: an onset cannot be older than the speech that was just noticed.
            return at if now - at <= MAX_ONSET_AGE_S else now
        return now

    def _maybe_partial(self, now: float) -> None:
        interval = self.config.partial_interval_ms
        if not interval or self._partial_busy or (now - self._last_partial) * 1000 < interval or not self.utterance:
            return
        self._partial_busy, self._last_partial = True, now
        samples = np.concatenate(self.utterance)

        async def run() -> None:
            try:
                self._bias_stt()
                heard = await asyncio.to_thread(self.stt.transcribe, samples)
                if heard.text and self.endpointer.in_speech:
                    await self._emit({"type": "partial", "text": heard.text})
            finally:
                self._partial_busy = False

        self._spawn(run())

    # ------------------------------------------------------------------------------------------------ barge-in
    async def _pause(self, onset: float) -> None:
        self.paused_at = self.clock()
        self._barge_seq = self._speech_seq
        self.barge = BargeIn(session_id=self.session_id)
        self.barge.paused_ms = (self.paused_at - onset) * 1000
        self._onset = onset
        await self._emit({"type": "pause"})

    async def _barge_in_now(self, by: str) -> None:
        self.barge = BargeIn(session_id=self.session_id, verdict="barge_in", by=by)
        self._onset = self.clock()
        self.barge.paused_ms = 0.0
        await self._interrupt("barge-in")

    async def _interrupt(self, reason: str) -> list[_Say]:
        """Stop speaking now: drop queued lines, drop audio being made, tell the client to flush its buffer."""
        was_speaking = self.speaking()
        for handle in self._heard_at:  # lines never heard change nothing on the floor
            handle.cancel()
        self._heard_at = []
        # Lines whose audio the member has not finished hearing (the client plays behind this clock), the one being
        # made, then the ones waiting: in that order, the lines a Join in says again.
        heard_until = self.paused_at if self.paused_at is not None else self.clock()
        cut: list[_Say] = []
        for end, s in self._playing:
            if end > heard_until and s.epoch == self.epoch and not any(s is c for c in cut):
                cut.append(s)
        if self._current is not None and self._current.epoch == self.epoch and not any(self._current is c for c in cut):
            cut.append(self._current)
        cut += [s for s in _drain(self._says) if s.epoch == self.epoch]
        cut = [self._rest_of_opening(s, heard_until) for s in self._hands_withdrawn(cut)]
        for s in cut:
            self.manager.recap_unheard(self.session_id, getattr(s, "speaker", HOST), s.text)
        if any(_asks_owner(s) for s in cut):
            self._owner_asked = None  # §11.42: a question cut before it was heard was never asked
        self._playing.clear()
        if cut:
            self._cut = (self.clock(), cut)  # a Join in recognised from the words can still resume them
        self.epoch += 1
        self._audio_end = min(self._audio_end, self.clock()) if was_speaking else self._audio_end
        self.speaking_until = 0.0
        self.paused_at = None
        if self.barge is not None and self.barge.stopped_ms is None and reason == "barge-in":
            self.barge.stopped_ms = (self.clock() - self._onset) * 1000
            self.metrics.barge_ins.append(self.barge)
            await self._emit({"type": "metrics", "barge_in": self.barge.as_dict()})
        await self._emit({"type": "interrupt", "reason": reason})
        if was_speaking or reason == "barge-in":
            await self._set_state("interrupted")
        return cut

    def _rest_of_opening(self, item: _Say, heard_until: float) -> _Say:
        """B4b (messy_6dec, Windows CI, 23 Dec): the owner spoke while "Our objective: Should we …? It's a one-way door
        …" was being heard. A line cut there is said again from its start, so the objective was asked twice. Once its
        start has been heard, only the rest of the opening is said again."""
        begun = self._opening_heard_at.get(item.run_id or "")
        if begun is None or getattr(item, "kind", "") != "open":
            return item
        if begun > heard_until:
            self._opening_heard_at.pop(item.run_id or "", None)  # cut before it was heard: said whole, later
            return item
        rest = boardroom.after_objective(item.text)
        return dataclasses.replace(item, text=rest, words="", spoken="") if rest != item.text else item

    async def _resume(self, seq: int | None = None) -> None:
        # Newer speech began after the stretch this verdict is about: that speech owns the pause now. Resuming here
        # played the narration over the founder's question (founder review V7).
        if seq is not None and (seq != self._speech_seq or self.endpointer.in_speech):
            return
        if self.paused_at is not None:
            self.speaking_until += self.clock() - self.paused_at
            self._audio_end = max(self._audio_end, self.speaking_until)
            self.paused_at = None
        await self._emit({"type": "resume"})
        await self._set_state("speaking")

    # ------------------------------------------------------------------------------------------------ turns
    def _hear(
        self, samples: np.ndarray, end_t: float, speech_ms: float, *, paused: bool, overlapped: bool = False
    ) -> None:
        """The founder stopped speaking: their words keep the floor until they are understood and answered."""
        self._hearing += 1
        self._update_floor()
        self._spawn(self._heard(samples, end_t, speech_ms, paused, self._speech_seq, overlapped))

    async def _heard(
        self, samples: np.ndarray, end_t: float, speech_ms: float, paused: bool, seq: int, overlapped: bool
    ) -> None:
        try:
            await self._utterance(samples, end_t, speech_ms, paused=paused, seq=seq, overlapped=overlapped)
        finally:
            self._hearing -= 1
            self._update_floor()

    def _whole_echo(self, text: str) -> bool:
        """B3-fix5 C1: heard after its audio ended, an echo is a whole sentence it said in the last few seconds (3+
        words, nearly all of that sentence): "Sorry, I didn't follow that." came back as his line on 17 Dec. A part of
        its question chosen as an answer ("The other options.") is his."""
        words = _words(text)
        if len(words) < 3 or (self._unsure is not None and words == _words(self._unsure)):
            return False
        now = self.clock()
        for at, line in self._own_words:
            if now - at > OWN_WORDS_S:
                continue
            for sentence in re.split(r"(?<=[.!?])\s+", line):
                said = _words(sentence)
                if said and len(words) >= ECHO_SHARE * len(said) and echo_of(words, said):
                    return True
        return False

    def _own_echo(self, text: str) -> bool:
        """Are these words FounderOS's own, just said (founder re-test S3)? "…go through the risks?" picked up from
        the loudspeaker reads as a yes to its own offer. A plain one-word answer is never an echo."""
        words = _words(text)
        if not words or (len(words) == 1 and _PLAIN_ANSWER.match(words[0])):
            return False
        if self._unsure is not None and words == _words(self._unsure):
            # Founder re-test U1: "Assume three hires." said again over its own read-back ("Did you say: Assume
            # three hires? …") is the founder confirming it, not the read-back heard back.
            return False
        now = self.clock()
        return any(now - at <= OWN_WORDS_S and echo_of(words, _words(line)) for at, line in self._own_words)

    async def _utterance(
        self,
        samples: np.ndarray,
        end_t: float,
        speech_ms: float,
        *,
        paused: bool,
        seq: int | None = None,
        overlapped: bool = False,
    ) -> None:
        if samples.size < IN_RATE // 10:  # under 100 ms: a click
            if paused:
                await self._resume(seq)
            else:
                await self._set_state("listening" if self.config.mode == "duplex" else "idle")
            return
        await self._set_state("thinking")
        self._bias_stt()
        heard = await asyncio.to_thread(self.stt.transcribe, samples)
        # a command's opening, repaired by code (founder re-test R6); B4-fix3 F33: a member's name as he said it
        heard.text = mend_names(corrected(heard.text))
        await self._emit(
            {
                "type": "transcript",
                "text": heard.text,
                "final": True,
                "stt_ms": round(heard.ms, 1),
                "confidence": heard.confidence,
            }
        )
        state = self.manager.session(self.session_id)
        one_to_one = state.floor.talking_to is not None or state.situation.place == "one_to_one"
        if stock_phrase(heard.text, speech_ms, rms(samples), self._voice_level, one_to_one=one_to_one):
            # F164 (fix round 9): "Thank you." made out of silence or a breath is never a turn. F160: what she was
            # saying goes on, and listening starts again.
            logger.info("Voice: dropped a stock-phrase transcript {!r} ({:.0f} ms)", heard.text, speech_ms)
            await self._emit({"type": "echo", "text": heard.text})
            if paused:
                await self._resume(seq)
            else:
                await self._set_state("listening" if self.config.mode == "duplex" else "idle")
            return
        if not paused and self.barge is not None and seq == self._barge_seq and not self.barge.text:
            self.barge.text = heard.text  # a barge-in decided by its length: its words, once they are known
        if self._own_echo(heard.text) if overlapped else self._whole_echo(heard.text):
            # Founder re-test S3: its own words, heard back. Never a turn, never an answer to its own offer.
            # B3-fix5 C1 (17 Dec): also when the echo began after its audio had ended (her "Sorry, I didn't follow
            # that." came back a moment later and became his line): any line it said in the last few seconds
            turn_log("voice", heard.text, True, "dropped (" + ("while we spoke" if overlapped else "just after") + ")",
                     self.manager.session(self.session_id).thread_id)  # fmt: skip
            await self._emit({"type": "echo", "text": heard.text})
            if paused:
                if self.barge is not None:
                    self.barge.verdict, self.barge.by, self.barge.text = "backchannel", "echo", heard.text
                    self.metrics.barge_ins.append(self.barge)
                await self._resume(seq)
            else:
                await self._set_state("listening" if self.config.mode == "duplex" else "idle")
            return
        if heard.text.strip():
            # F149 (fix round 7): every owner turn is a transcript row as heard, a one-word "Yes" included, also one
            # taken below as a listening noise, a hush, a raised hand or a read-back answer
            self.manager.note_owner(self.session_id, heard.text, via="voice")
        words = plain(heard.text)
        if words and HUSH.match(words) and not self.manager.has_question(self.session_id, heard.text):
            # M7g-1 (brief item 5): a bare "stop" or "quiet" stops the speech only, never the work.
            if self.barge is not None and paused:
                self.barge.verdict, self.barge.by, self.barge.text = "barge_in", "hush", heard.text
            self._joined = None
            await self._interrupt("hush")
            await self._emit({"type": "hushed", "text": HUSHED_NOTE})
            await self._set_state("listening" if self.config.mode == "duplex" else "idle")
            return
        if words and self.config.spec11 and HAND_UP.match(words) and self._naming is None and self._in_meeting():
            # §11.35 (F110): "I have a question" during someone's line raises the owner's hand: the line is finished.
            if self.barge is not None and paused:
                self.barge.verdict, self.barge.by, self.barge.text = "backchannel", "raise_hand", heard.text
                self.metrics.barge_ins.append(self.barge)
            await self._raise_hand("phrase", paused=paused, seq=seq)
            if not paused:
                await self._set_state("listening" if self.config.mode == "duplex" else "idle")
            return
        if words and JOIN_IN.match(words) and self._naming is None:
            # "Excuse me", "I have a point": the same as the Join in button.
            if self.barge is not None and paused:
                self.barge.verdict, self.barge.by, self.barge.text = "barge_in", "join_in", heard.text
            await self._join_in("phrase")
            await self._set_state("listening" if self.config.mode == "duplex" else "idle")
            return
        if paused:
            # M7g-2a (F44): while she waits for the name, what the member says is the answer, never a listening noise.
            naming = self._naming is not None
            if naming or self._answers_a_question(heard.text) or lane_rules(heard.text) not in (None, "backchannel"):
                # "Yes" said over the last words of "Stop the team? Say yes to stop." is an answer, not a listening
                # noise: it must reach the lane, not just resume the speech. So must a change, a question or a
                # stop that the lane's own rules recognise (founder re-test S4): no model is asked about those.
                verdict = TurnVerdict("barge_in", "rules")
            else:
                verdict = await decide(
                    heard.text,
                    speech_ms,
                    self.config.barge_in_ms,
                    self.manager.orchestrator.decisions,
                    self.config.decision_timeout_s,
                )
            if self.barge is not None:
                self.barge.verdict, self.barge.by, self.barge.text = verdict.verdict, verdict.by, heard.text
            if verdict.verdict == "backchannel":
                if self.barge is not None:
                    self.metrics.barge_ins.append(self.barge)
                await self._resume(seq)
                return
            await self._interrupt("barge-in")
        if not heard.text.strip():
            # Real speech with no words made out: say so, once, instead of losing the turn in silence (V7).
            if speech_ms >= self.config.barge_in_ms and not self._missed_last:
                self._missed_last = True
                await self._emit({"type": "missed"})
                await self._say("conversation", MISSED, None, None, keep=True, first=True)
            await self._set_state("listening" if self.config.mode == "duplex" else "idle")
            return
        self._missed_last = False
        words = heard.text.strip()
        unclear = heard.confidence < self.config.confirm_below and bool(self.offers.more and _MORE.match(plain(words)))
        if unclear and self._unsure is None and not self.manager.has_question(self.session_id, words):
            # Founder re-test S3: after an offer the voice waits for the founder. A sound the recogniser was unsure
            # of ("Okay." made out of a breath) is not a yes: nothing is said, and the note under the mic says so.
            await self._emit({"type": "missed"})
            await self._set_state("listening" if self.config.mode == "duplex" else "idle")
            return
        text = await self._sure_of(words, heard.confidence)
        if text:
            await self._turn(text, end_t, heard.ms, speech_ms, noted=True)
        else:
            await self._set_state("listening" if self.config.mode == "duplex" else "idle")

    def _answers_a_question(self, text: str) -> bool:
        """The founder is answering something FounderOS asked: its own read-back, the lane's yes/no question, an
        approval, or the offer at the end of a summary."""
        words = plain(text)  # founder re-test T2: "Yes?" is "yes"
        if not words:
            return False
        if self._unsure is not None and (_HEARD_RIGHT.match(words) or _HEARD_WRONG.match(words)):
            return True
        if self.manager.has_question(self.session_id, words):
            return True
        if self.offers.approval_run and (_APPROVE.match(words) or _HOLD.match(words)):
            return True
        return bool(self.offers.more) and bool(_MORE.match(words) or _NO_MORE.match(words))

    async def _sure_of(self, text: str, confidence: float) -> str:
        """The words to act on, or nothing yet (founder re-test R6). A turn the recogniser was unsure of is read back
        first: yes takes it as heard, no drops it, and anything else is simply the founder saying it again."""
        self._owner_spoke = True
        offered = await self._cloud_stt_turn(text, confidence)
        if offered is not None:
            return offered
        pending, self._unsure = self._unsure, None
        if pending is not None and is_noise(text):
            self._unsure = pending  # founder re-test U1, U2: a listening noise neither confirms nor drops it
            return ""
        if pending is not None:
            if _HEARD_RIGHT.match(plain(text)):
                return pending
            if _HEARD_WRONG.match(plain(text)):
                await self._say("conversation", SAY_AGAIN, None, None, keep=True, first=True)
                return ""
            return text
        if not self.config.read_back or confidence >= self.config.confirm_below or not self._worth_asking(text):
            return text
        self._unsure = text
        await self._emit({"type": "unsure", "text": text, "confidence": confidence})
        line = UNSURE if extract_figures(text) else f"Did you say: {text.rstrip('.!? ')}? Say yes, or say it again."
        await self._say("conversation", line, None, None, keep=True, first=True)
        return ""

    async def _cloud_stt_turn(self, text: str, confidence: float) -> str | None:
        """§12.8: the answer to the one offer of cloud transcription, or the offer itself when the local recogniser was
        unsure and the member's cloud provider can transcribe. None: carry on with the turn as heard."""
        if self._stt_offer == "asked":
            self._stt_offer = "answered"
            words = plain(text)
            if _HEARD_RIGHT.match(words) or _APPROVE.match(words):
                candidate = self.cloud_stt() if self.cloud_stt is not None else None
                if candidate is not None:
                    self.stt = candidate
                    await self._say("conversation", STT_SWITCHED, None, None, keep=True, first=True)
                    return ""
            if _HEARD_WRONG.match(words) or _HOLD.match(words):
                await self._say("conversation", STT_STAY, None, None, keep=True, first=True)
                return ""
            return None
        if self._stt_offer is not None or not self.config.cloud_stt_below or confidence >= self.config.cloud_stt_below:
            return None
        if self.cloud_stt is None or is_noise(text):
            return None
        candidate = self.cloud_stt()
        if candidate is None or candidate is self.stt:
            return None
        self._stt_offer = "asked"
        provider = getattr(candidate, "provider", "the cloud")
        await self._say("conversation", stt_offer(provider), None, None, keep=True, first=True)
        return ""  # the misheard turn is not acted on: he says it again once the offer is answered

    def _worth_asking(self, text: str) -> bool:
        """Not a listening noise, and not a plain answer to something on offer: those cost nothing if misheard."""
        if is_filler(text) or len(text.split()) < 2 or self.manager.has_question(self.session_id, text):
            return False
        if lane_rules(text) == "amendment" and self.manager.state(self.session_id)["running"]:
            # Founder re-test U1: a change is never read back first. Its offer ("Restart with your change?") is the
            # question, and it comes at once, in any stage of the run.
            return False
        simple = (_APPROVE, _HOLD, _ASK_IT, _DROP_IT, _RESTART, _KEEP, _MORE, _NO_MORE)
        return not any(pattern.match(plain(text)) for pattern in simple)

    async def _turn(
        self, text: str, end_t: float, stt_ms: float | None, speech_ms: float = 0.0, *, noted: bool = False
    ) -> None:
        self._last_outcome = None
        text = mend_names(text)  # B4-fix3 F33 (typed too)
        if self._silence is not None:
            self._silence.cancel()  # §11.8: the owner spoke; the one silence question is for the next answer
            self._silence = None
        if self._close_remind is not None and boardroom.meeting_command(text) != "close":
            # F58: the founder said something: no reminder after it (it is at most one, and only into silence).
            # Close pressed again is ignored by the lane, so it leaves the reminder as it is.
            self._close_remind.cancel()
            self._close_remind = None
        self._turns_running += 1
        if self._kept_for not in (None, self.meeting.profiles.load().first_name or ""):
            self._spawn(self._keep_holding_lines())  # he has given another name since
        self._asked_quiet = False
        waits = self._spawn(self._turn_waits())
        try:
            await self._take_turn(text, end_t, stt_ms, speech_ms, noted=noted)
        except Exception as exc:
            # F117/F118: a bug in a turn never leaves the room silent. The Advisor says one short line, and anything
            # paused for the owner (the agenda, a cut line) carries on below as after any answered turn.
            logger.opt(exception=exc).error("Voice turn failed ({}): the Advisor says the recovery line", exc)
            await self._say("conversation", self.manager.RECOVERY, None, self.current_turn, keep=True, first=True)
        finally:
            self._turns_running -= 1
            waits.cancel()
            with contextlib.suppress(Exception):
                await self._seat(HOST, None)
                if self.config.floor_back_s <= 0 or not self._worked_out():
                    await self._music(False, "the turn has its answer")
            # B1: the record as this turn left it (the screen and the simulator read who is seated and has the floor)
            with contextlib.suppress(Exception):
                await self._emit({"type": "situation", "situation": self.manager.end_turn(self.session_id)})
            paused = self.manager.session(self.session_id).paused  # B1d item 7: "talk to you later": no agenda
            if self.config.spec11 and self._agenda_held and self.current_turn is not None and not paused:
                self._spawn(self._resume_after(self.current_turn))
            if self._joined is not None and self._last_outcome is not None and self._last_outcome.meeting:
                # The meeting just closed: the cut summary is over too (no resume, no "finish or move on?").
                self._joined = None
                if self._join_timer is not None:
                    self._join_timer.cancel()
                    self._join_timer = None
            elif self._joined is not None:
                if self._moved_on(text):
                    # M7g-2b (F49): the member changed the subject. The cut summary waits for their choice, asked once
                    # the new answer has been said.
                    self._finish_or_move, self._joined = self._joined, None
                    if self._join_timer is not None:
                        self._join_timer.cancel()
                        self._join_timer = None
                    self._spawn(self._ask_finish_or_move())
                else:
                    # Join in: the member has been answered; the speaker carries on if it was cut off.
                    await self._resume_joined()

    async def _close_choice_turn(
        self, text: str, end_t: float, stt_ms: float | None, speech_ms: float, turn: TurnMetric
    ) -> bool:
        """§5 close: "Close the meeting" while someone speaks asks "Shall I let <speaker> finish the point, or stop
        now?". "Finish": that one line ends, then CLOSING. "Stop now": all speech and queued turns end at once, then
        CLOSING. Repeated presses while she waits for the answer are ignored. True: the turn was handled here."""
        command = boardroom.meeting_command(text)
        floor = self.manager.session(self.session_id).floor
        if self._closing_choice is not None:
            if command == "close":
                turn.kind = "ignored"
                return True  # pressed again while she waits: nothing new is said
            choice, speaker = finish_answer(plain(text)), self._closing_choice
            held, self._close_held = self._close_held, []
            self._closing_choice = None
            if choice is None:
                for item in held:  # not an answer: the meeting carries on where it was
                    self._says.put_nowait(dataclasses.replace(item, epoch=self.epoch))
                return False
            turn.kind = f"close_{choice}"
            if choice == "finish":
                # That one line ends (said again from its start), then CLOSING; the queued turns are over.
                point = held[0] if held else None
                if point is not None:
                    self._says.put_nowait(dataclasses.replace(point, epoch=self.epoch))
                    await asyncio.sleep(0.05)
                    await self._line_done(speaker)
            await self._take_turn(CLOSE_WORDS, end_t, stt_ms, speech_ms, noted=True)
            return True
        if command != "close" or floor.state.value in ("closing", "closed"):
            return False
        if not (self.speaking() or self._current is not None):
            if self.config.spec11 and _queued(self._says):
                # 6 Dec simulator: "Close the meeting" is acknowledged within a second, never behind lines waiting
                # to be said (they are over: the meeting is closing).
                await self._interrupt("close")
            return False  # nobody is mid-point: the meeting closes at once
        # She speaks up at once: the speech pauses (kept, to finish or to carry on) and she asks about the line the
        # owner is hearing now (the first one cut: the audio plays behind the lines being made).
        self._close_held = await self._interrupt("close")
        speaker = self._close_held[0].speaker if self._close_held else HOST
        if speaker == HOST:
            self._close_held = []  # she was speaking herself: she stops, and the meeting closes at once
            return False
        self._closing_choice = speaker
        turn.kind = "close_ask"
        name = self.meeting.cast.get(speaker).name
        who = name if "advocate" in speaker else f"the {name}"
        await self._say("conversation", finish_or_stop(who), None, turn, keep=True, first=True, script=True)
        return True

    async def _line_done(self, speaker: str, limit_s: float = 30.0) -> None:
        """Waits for `speaker`'s line (queued or being said) to have been said."""
        waited = 0.0

        def pending() -> bool:
            current = self._current is not None and self._current.speaker == speaker
            return current or any(s.speaker == speaker for s in list(self._says._queue))  # type: ignore[attr-defined]

        while pending() and waited < limit_s:
            await asyncio.sleep(0.02)
            waited += 0.02
        while self.speaking() and waited < limit_s:  # its audio plays to the end
            await asyncio.sleep(0.02)
            waited += 0.02

    def _moved_on(self, text: str) -> bool:
        """Did the member's Join in turn change the subject (a new decision, an exploring question, another agent)?
        A plain question ("What is our runway?") does not: the speaker resumes "As I was saying, …"."""
        if not self._joined:
            return False
        outcome = self._last_outcome
        handed = self.manager.session(self.session_id).floor.handed  # G8: the Advisor handed it on; the agenda resumes
        if outcome is not None and (
            outcome.go_to or (outcome.talking_to and outcome.talking_to != "advisor" and not handed)
        ):
            return True
        return intent_of(text) in ("decision", "explore", "talk_to")

    async def _remind_close(self, ref: str) -> None:
        """F58: "Memo, or keep it open for later?" once, after a silence; then she waits without a word."""
        await asyncio.sleep(0)
        await self._answers_idle.wait()  # the summary and its question are said first
        # B1c item 5: the silence is counted from the question HEARD (its audio played out), not from its audio made
        while self.speaking() or not self._says.empty() or self._current is not None:
            await asyncio.sleep(0.05)
        spoke = self._turns_taken
        await asyncio.sleep(self.config.close_remind_s)
        await self._answers_idle.wait()
        asked = self.manager.session(self.session_id).asked
        quiet = spoke == self._turns_taken and not self._turns_running and not self._hearing
        if quiet and asked is not None and asked.kind == "close_next" and asked.ref == ref:
            await self._say("conversation", boardroom.CLOSE_REMIND, None, None, keep=True, script=True)
        self._close_remind = None

    async def _ask_finish_or_move(self) -> None:
        await asyncio.sleep(0)
        await self._answers_idle.wait()  # after the answer to what they asked, never over it
        if self._finish_or_move is not None:
            await self._say("conversation", boardroom.FINISH_OR_MOVE_ON, None, None, keep=True)

    async def _take_turn(
        self, text: str, end_t: float, stt_ms: float | None, speech_ms: float = 0.0, *, noted: bool = False
    ) -> None:
        turn = TurnMetric(session_id=self.session_id, mode=self.config.mode, text=text, speech_ms=speech_ms)
        turn.stt_ms = stt_ms
        self._turns_taken += 1
        if "to the boardroom" not in self._arriving_in_room:
            self._arriving_in_room = ""  # B4-fix7 F28: "Back to …": nobody is introduced, he is in the room already
        self._turn_no[turn.id] = self._turns_taken
        self.metrics.turns.append(turn)
        self.current_turn = turn
        self._ends[turn.id] = end_t
        # B4-fix5: whose sentence the lines after this one answer (the replay and the measurement tell them apart)
        await self._emit({"type": "heard", "id": turn.id, "text": text})
        if len(self._ends) > 200:
            self._ends.pop(next(iter(self._ends)))
        # F149: every owner turn goes into the meeting transcript as heard, however it is then handled below (a heard
        # turn was noted the moment it was heard; "Close" chosen at "finish or stop?" is not a turn of its own)
        if not noted:
            self.manager.note_owner(self.session_id, text, via="typed" if stt_ms is None else "voice")
        rule = self.manager.begin_turn(self.session_id, text)  # B1: every spoken turn is the turn step's
        state = self.manager.session(self.session_id)
        if stt_ms is not None and not state.turn_source:
            state.turn_source = "voice"  # B3-fix5 C5: heard (a spoken "stop" is not passed on as spoken)
        named = rule.name if rule is not None else ""  # B1d item 10: the presentation rules are named here too
        self._named = named
        if rule is not None and (rule.name not in VOICE_RULES or rule.then is not None):
            # B1b item 7 (design part 2): a turn a rule takes makes no model call, its lines included: they are said
            # as written (on the local model a reworded "I'm back" was a 240 s wait and a second Advisor call)
            self._rule_turns[turn.id] = None
            if len(self._rule_turns) > 200:
                self._rule_turns.pop(next(iter(self._rule_turns)))
        if self._naming is not None and await self._name_turn(text):
            turn.kind = "name"
            return
        if named in ("close_choice", "close") and await self._close_choice_turn(text, end_t, stt_ms, speech_ms, turn):
            return
        if self.config.spec11:
            await self._hold_for_owner()  # §11.42: the owner's turn comes first
        concur_after: str | None = None
        if self.config.spec11:
            floor = self.manager.session(self.session_id).floor
            command = boardroom.meeting_command(text)
            repeat_close = command == "close" and floor.state.value in ("closing", "closed")
            if not repeat_close and not is_noise(text) and lane_rules(text) != "backchannel":
                floor.wake()  # §11.11: the owner starts something new: the silence after the meeting ends
            commanding = named in ("stop", "close")  # B1d item 6: her command goes to its rule, never an answer here
            if self._moderating is not None and named != "moderation":
                self._moderating = None  # not an answer to "Shall we come back to <agent> after?": it lapses
            if named == "moderation" and await self._moderation_answer(text, turn):
                return
            # B1b: the step names the rule; the voice says its options (F168)
            moved = self.manager.next_steps_run(self.session_id, text) if named == "next_steps" else None
            if moved is not None:
                # F168 (fix round 10): "next steps", "move on", "let's look at the options", or a yes to "Shall we
                # move to options, or keep deliberating?": the options and the recommendation now, from whoever had
                # the floor. What the agenda still held before them is over.
                turn.kind = "concur"
                self._agenda_held = [s for s in self._agenda_held if s.kind not in AGENDA_KINDS]
                self._moderating = None
                again = self.manager.next_steps_again(self.session_id, moved)
                if again is not None:  # asked again: a short line and her question, never the options word for word
                    await self._say("conversation", again, None, turn, keep=True, first=True)
                    return
                await self._conclude(moved, turn)
                return
            waiting = floor.waiting
            newer = self.manager.session(self.session_id).asked
            if newer is not None and newer.kind in ("offer", "open"):
                waiting = None  # F150 (c): her newer question takes this turn; the agenda's question still waits
            unheard = waiting is not None and waiting[1] == "concur" and self._concur_unheard == waiting[0]
            if unheard and GO_ON.match(plain(text).replace("\u2019", "'")):
                waiting = None  # F135: "Go on" before the question was heard is not its answer: the agenda goes on
                floor.waiting = None
            if waiting is not None and named == "agenda" and not commanding:
                answered = self.manager.owner_answers_agenda(self.session_id, text)
                if answered is not None:
                    # §11.6 / §11.13: the owner agrees (or picks up): now the options and the recommendation.
                    turn.kind = "concur" if answered[1] == "concur" else "pick_up"
                    await self._conclude(answered[0], turn)
                    return
                if floor.waiting is None:  # "no" to picking it up again
                    turn.kind = "not_now"
                    await self._say("conversation", KEPT_FOR_LATER, None, turn, keep=True, first=True)
                    return
                if waiting[1] == "concur" and self._concur_unheard == waiting[0]:
                    floor.waiting = None  # held before it was heard: asked again when the agenda goes on
                elif waiting[1] == "concur" and self.manager.keeps_the_agenda(self.session_id):
                    pass  # B4-fix3 F22: her question still waits; the options never talk over his talk with an agent
                elif waiting[1] == "concur" and command is None and not self.manager.aside_of_floor(text):
                    # "Should we look into something?": the owner's point is answered first, then the options.
                    concur_after = waiting[0]
                    floor.owner_answered()
        await self._take_turn_rest(text, end_t, stt_ms, speech_ms, turn)
        asked = self.manager.session(self.session_id).asked
        if concur_after is not None and asked is not None and asked.kind in ("new_question", "add_which"):
            # B4-fix3 F28: she has just asked him something: the options wait for his answer, never read over it
            floor = self.manager.session(self.session_id).floor
            if floor.waiting is None and floor.meeting == concur_after:
                floor.wait_for_owner(concur_after, "concur")
            concur_after = None
        if concur_after is not None:
            self._spawn(self._conclude_after(concur_after, turn))

    async def _take_turn_rest(
        self, text: str, end_t: float, stt_ms: float | None, speech_ms: float, turn: TurnMetric
    ) -> None:
        if self._finish_or_move is not None:
            # M7g-2b (F49): the answer to "Shall I finish the summary, or move on?". Anything else moves on.
            items, self._finish_or_move = self._finish_or_move, None
            words = plain(text)
            if self._named == "finish_or_move" and FINISH.match(words):
                turn.kind = "finish_summary"
                self._joined = items
                await self._resume_joined()
                return
            if MOVE_ON.match(words):
                turn.kind = "move_on"
                await self._say("conversation", "Okay, moving on.", None, turn, keep=True, first=True)
                return
        begun = self.manager.session(self.session_id).begun
        rule = begun[1] if begun is not None else None
        if rule is not None and rule.then is not None:
            rule = rule.then  # a presentation rule that said nothing: the step's own rule (B1d item 10)
        if rule is not None and rule.name == "meet_team":
            # B1b: the turn step names it ("introduce the rest", "meet the team"); the voice introduces them
            turn.kind = "meet_team"
            await (self._continue_intros(turn) if rule.agent == "rest" else self._meet_team(turn))
            return
        if await self._voice_command(text, turn):
            return
        # Typed words (the panel's box, sent over this socket) have no recogniser time: a typed "stop" stops at once.
        # M7g-1: so does a spoken "stop the team" or "cancel": the member named the work, not the speech.
        spoken = stt_ms is not None and not STOP_WORK.match(plain(text))
        self.manager.session(self.session_id).waited_s = max(0.0, self.clock() - end_t)
        outcome = await self.manager.turn(self.session_id, text, spoken=spoken)
        check_in = None
        if self._named == "cost_wait":
            check_in = self._check_in_out()
            if check_in is not None:
                outcome = outcome.model_copy(update={"reply": check_in.text})
            else:
                self._check_in_again = self.clock()
        self._last_outcome = outcome
        if self.config.spec11:
            await self._spec11_outcome(outcome, turn)
            await self._hands_after_turn(outcome)
        turn.turn_ms = (self.clock() - end_t) * 1000
        turn.kind = outcome.kind or "run"
        if outcome.answered:  # "yes" to an offer: recorded as what it did, like the offer's own words
            turn.kind = _ANSWERED[str(outcome.answered["what"]), bool(outcome.answered["accept"])]
        dumped = outcome.model_dump(mode="json")
        arriving = self._arriving(outcome)
        if arriving is not None:
            dumped["seats"] = arriving  # B1 (part 8 d): the new seat shows with its announcement, not before it
        await self._emit({"type": "turn", "text": text, "outcome": dumped})
        if outcome.kind == "stop":
            # Founder re-test S1: a stopped run is never summarised or spoken. Its queued lines go now, nothing of
            # its answer is said later, and no offer of an earlier summary is left to say yes to.
            if outcome.run_id:
                self._stopped.add(outcome.run_id)
            self.offers.more = []
            await self._interrupt("stop")  # first, so that "Stopping the team." is said and not dropped with the rest
        if outcome.run_id and (outcome.started_run or outcome.kind is None):
            self.offers.approval_run = None
            self.offers.more = []
            self.offers.amendment_id = None  # a new run: a change offered for the old one is over
            run = self.manager.orchestrator.runs.get(outcome.run_id)
            lookup = single_metric(run.message if run is not None else text)
            quiet_start = run is not None and (bool(run.solo) or run.agree)
            # B3-fix3 item 3: a lookup asked in an open meeting starts with no "On it." (a Home line)
            quiet_start = quiet_start or self.manager.session(self.session_id).floor.in_meeting
            # §5 (F59): never filler ("On it"): in a one-to-one the agent simply answers, and a decision is restated
            # with its offer at once.
            ack = outcome.reply or ("" if quiet_start else (ACK_METRIC if lookup else ACK_TEAM))
            held = outcome.seats if arriving is not None and outcome.reply else None  # B1 (part 8 d)
            if outcome.joined and arriving is not None:
                held = arriving  # B2 A1: the seat lights with "… has joined.", never with "… is joining us."
            await self._say("conversation", ack, None, turn, keep=True, first=True, seats=held, final=_worded(outcome))
            if outcome.joined and run is not None:
                # B2 A1: "<Name>, the <role>, has joined." when the agent is ready (its answer begun, or a moment),
                # its seat lighting with that line; then its answer to the owner's pending question
                self._answering += 1  # the answer is on its way: never idle in between
                self._answers_idle.clear()
                self._spawn(self._joined_then_answer(run, outcome.joined, outcome.seats, turn))
            else:
                if outcome.opening and outcome.talking_to:
                    # §11.36: the member who has just sat down says its one line, in its own voice, before it answers.
                    await self._say("conversation", outcome.opening, None, turn, keep=True, speaker=outcome.talking_to)
                self._answer(outcome.run_id, turn)
        elif outcome.reply and outcome.amendment_id:
            # Founder re-test T1, T3: a change is offered at once, in whatever stage the run is, and before any
            # line of the answer still waiting to be said. From here "yes" means the restart, so no other offer
            # stays open beside it; a change whose offer is already out is not offered a second time.
            self.offers.more = []
            # Founder RL2 (2026-11-16): a change is said aloud at once, whatever is playing. Speech still going (the
            # summary, a line between sentences, or one the founder spoke into a gap and so never paused) stops,
            # by the barge-in path, and the offer comes next. The reminder after a finished run ("Your change … isn't
            # in this answer yet.") is the same line the summary would end on, so it carries the same key: once.
            if self.speaking() or self._current is not None or not self._says.empty():
                await self._interrupt("change")
            key = outcome.amendment_id
            if outcome.reply.endswith(CHANGE_REMINDER_END):
                key = f"{outcome.amendment_id}:reminder"
            # (The founder saying the same change again, after its offer, is answered with the offer again.)
            if not self._change_out(key, or_said=False):
                await self._say(
                    "conversation",
                    outcome.reply,
                    outcome.run_id,
                    turn,
                    keep=True,
                    first=True,
                    change=key,
                    final=_worded(outcome),
                )
        elif outcome.reply and outcome.point_by:
            # B2 Part B: "Go ahead, Victor.": the raised hand's point, in that agent's own voice
            if outcome.give_line:  # B2b-fix item 3: "Yes, let's continue." with a hand up: she gives it the floor first
                await self._say("conversation", outcome.give_line, None, turn, keep=True, first=True)
            first = not outcome.give_line  # after her line, never in front of it
            await self._say("conversation", outcome.reply, None, turn, keep=True, first=first, speaker=outcome.point_by)
        elif outcome.reply and outcome.spoken:
            # M7g-2b (F50): the closing summary. Its figures are code's, from the decision frame, said the spoken way.
            await self._say("answer", outcome.reply, None, turn, keep=True, first=True, spoken=outcome.spoken)
            asked = self.manager.session(self.session_id).asked
            if asked is not None and asked.kind == "close_next":
                self._close_remind = self._spawn(self._remind_close(asked.ref))
        elif check_in is not None:
            pass  # B4-fix1 F12: she is asking it right now, or is about to: never twice in two wordings
        elif outcome.reply:
            reply = outcome.reply
            if self.config.spec11 and outcome.go_to == "boardroom" and reply == TO_BOARDROOM and self._in_the_room():
                # §11.42 (F124): already there: the screen is sent there again, and she never says "Let's go".
                await self.go_to_boardroom()
                reply = WE_ARE_THERE
            seats = outcome.seats if arriving is not None else None
            if outcome.joined and arriving is not None:
                seats = arriving  # B2 A1: the seat lights with "… has joined.", never with "… is joining us."
            final = _worded(outcome)
            await self._say(
                "conversation", reply, outcome.run_id, turn, keep=True, first=True, seats=seats, final=final
            )
            for agent, line in outcome.voices:  # B4-fix2 F23: "the whole team": each seat's line in its own voice
                await self._say("conversation", line, None, turn, keep=True, after_reply=True, speaker=agent)
            if outcome.joined:
                # B2 A1: nothing pending: the agent is ready at once; its seat lights with "… has joined."
                await self._say(
                    "conversation", outcome.joined, None, turn, keep=True, seats=outcome.seats, spoken=outcome.joined
                )
                await self._talk_opening(outcome.talking_to, turn, outcome.opening)
            elif not outcome.started_run and not (outcome.seated_already and not outcome.opening):
                await self._talk_opening(outcome.talking_to, turn, outcome.opening)
        elif outcome.opening and outcome.talking_to and not outcome.started_run and not outcome.joined:
            # B3 0.3: a seated agent asked for in the boardroom: no hand-over line; the agent opens, in its own voice
            await self._talk_opening(outcome.talking_to, turn, outcome.opening)
        elif (
            outcome.kind == "backchannel"
            and self.offers.more
            and not self._offer_out(self.offers.more[0])
            and self.manager.session(self.session_id).asked in (None, *self._more_asked())
            and self.manager.state(self.session_id)["running"] is False
        ):
            # Founder re-test R5: "uh-huh" over the summary cut it off before its offer, so the turn ended without
            # one. Only an offer that was never said is said here (founder re-test S2: each offer is said once).
            await self._say("answer", self.offers.more[0].offer, None, turn, offer=self.offers.more[0])
        if outcome.amendment_id:
            self.offers.amendment_id = outcome.amendment_id
        if outcome.answered:
            self.offers.amendment_id = self.offers.queue_id = None

    async def _joined_then_answer(self, run: Any, joined: str, seats: list[str] | None, turn: TurnMetric) -> None:
        """B2 A1: the agent is ready when its answer has begun (its first words) or done, or after `JOIN_READY_S`:
        then the Advisor's "… has joined." (the seat lights as it is heard), then the answer."""
        try:
            task = run.task
            if task is not None and not task.done():
                first = asyncio.ensure_future(run.deltas.tap().get())
                try:
                    await asyncio.wait({first, task}, timeout=JOIN_READY_S, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    first.cancel()
            await self._say("conversation", joined, None, turn, keep=True, seats=seats, spoken=joined)  # said as is
            self._answer(run.run_id, turn)
        finally:
            self._answering -= 1
            if self._answering <= 0:
                self._answers_idle.set()

    # ------------------------------------------------------------------------------ B2 Part B: raised hands ✋
    async def _emit_hands(self) -> None:
        hands = list(self.manager.session(self.session_id).floor.hands)
        await self._emit({"type": "hands", "hands": hands})

    async def _raise_after(self, answered: str, answer: str = "", question: str = "") -> None:
        """B2 Part B (founder rule): after an agent's answer, the others at the table with something to add raise a
        hand (✋ on the seat): agents never take the floor. B2b item 1: "something to add" is read from their own
        findings against this answer and the meeting record. B4-fix6 D2 (founder decision, 1 Jan evening): when the
        agent has finished, the Advisor serves them one after the other (`_hands_round`), whoever he had asked."""
        raised = False
        while (agent := self.manager.point_after(self.session_id, answered, answer, question)) is not None:
            raised = True
            self._hand_reports.pop(agent, None)
            self._hand_quiet.discard(agent)
        if raised:
            await self._emit_hands()
            self._serve_hands()

    def _busy(self) -> bool:
        """Anything said, being said, or about to be: an answer on its way, a queued line, the owner talking."""
        return (
            not self._answers_idle.is_set()
            or self._turns_running > 0
            or not self._says.empty()
            or self._current is not None
            or self.speaking()
            or self._owner_speaking()
            # B4-fix3 F22 (31 Dec: "Arjun, any tax issue …?" was answered by "Okay, Priya's got something to add"): his
            # words are still being written down, or the agent he asked is still working on the answer
            or self._hearing > 0
            or self._agent_answer_coming(self.manager.session(self.session_id).floor.talking_to)
        )

    def _hands_up(self) -> list[str]:
        """The raised hands that have something to say, in the order they went up."""
        floor = self.manager.session(self.session_id).floor
        return [a for a in floor.hands if a in floor.points]

    def _serve_hands(self) -> None:
        if self._hands_up() and (self._hands_task is None or self._hands_task.done()):
            self._hands_task = self._spawn(self._hands_round())

    def _with_an_agent(self) -> bool:
        """He has chosen to talk with one agent (not one she handed the floor to for an answer)."""
        floor = self.manager.session(self.session_id).floor
        return floor.talking_to not in (None, HOST) and not floor.handed

    def _hands_wait(self, session: Any) -> bool:
        """Not now: he asked for quiet, no model answers, or she has just asked him something (the quiet is his)."""
        if self.quiet or self._asked_quiet or session.paused or session.floor.hushed or self.manager.basic_badge:
            return True
        if self._moderating is not None or self._closing_choice is not None or self._naming is not None:
            return True
        if self.manager.cost_waiting(session):
            return True  # "We've used about …. Shall I continue?": the team waits for his yes, so do the hands
        asked = self._owner_asked
        return asked is not None and self._turns_taken <= asked[1] and self.clock() < asked[0] + QUESTION_WAIT_S

    async def _hands_round(self) -> None:
        """B4-fix6 D2 (founder decision, 1 Jan evening): when the agent who has the floor finishes, the Advisor gives it
        to the first raised hand at once and asks for its point or concern briefly; she answers it, or brings in the
        agent it concerns; then the next one, until nobody has a hand up; then the floor is his again. Whenever he
        speaks the round stops, he is answered first, and it goes on after that answer."""
        quiet_since: float | None = None
        served = 0
        while not self._closed:
            await asyncio.sleep(0.05)
            session = self.manager.session(self.session_id)
            if session.floor.state.value in ("closing", "closed"):
                if self.manager.lower_hands(self.session_id):
                    await self._emit_hands()
                return
            if self._busy() or self._hands_wait(session):
                quiet_since = None
                continue
            now = self.clock()
            quiet_since = now if quiet_since is None else quiet_since
            if now - quiet_since < HAND_PAUSE_S:
                continue
            hands = self._hands_up()
            if not hands:
                break
            quiet_since = None
            await self._give_the_floor(hands[0], served, last=len(hands) == 1)
            served += 1
        self._hand_now = None
        if self._agenda_held and not self._turns_running:  # what is left of the findings round: her question to him
            if self._with_an_agent():
                if self.current_turn is not None:  # he talks with an agent: the floor is his, her question waits
                    self._spawn(self._resume_after_silence(self.current_turn))
            else:
                self._resume_agenda()

    async def _give_the_floor(self, agent: str, served: int, *, last: bool) -> None:
        """One raised hand: her line, its point in its own voice, and the answer to it. The seat he selected stays
        selected: she leads this round, and his next words go where they went before."""
        floor = self.manager.session(self.session_id).floor
        point = floor.points[agent]
        found = self._hand_reports.get(agent)
        self._hands_no += 1
        self._hand_now = (agent, point)
        floor.give_hand(agent)
        await self._emit_hands()
        give = self.manager.give_line(agent, served, report=found is not None, quiet=agent in self._hand_quiet)
        await self._hand_line(HOST, give, "hand_give")
        if found is not None:
            spoken, card, run_id = found
            await self._say("answer", point, run_id, None, speaker=agent, spoken=spoken, card=card, final=True,
                            kind="hand_report", hands_round=self._hands_no)  # fmt: skip
        else:
            await self._hand_line(agent, point, "hand_point")
        back = last and (self._with_an_agent() or not self._agenda_held)
        for who, line in self.manager.hand_reply(self.session_id, agent, point, report=found is not None, back=back):
            await self._hand_line(who, line, "hand_reply")

    async def _hand_line(self, speaker: str, line: str, kind: str) -> None:
        await self._say("conversation", line, None, None, keep=True, script=speaker == HOST, final=True,
                        speaker=speaker, kind=kind, hands_round=self._hands_no)  # fmt: skip

    def _hands_withdrawn(self, cut: list[_Say]) -> list[_Say]:
        """He speaks during the round of raised hands: what he has not heard of it is not said now. A point he has not
        heard to its end goes back to the front of the queue, and is given the floor after his answer."""
        if not any(getattr(s, "kind", "") in HAND_KINDS for s in cut):
            return cut
        now, self._hand_now = self._hand_now, None
        self._hands_no += 1
        # (her line that gives the floor was cut: then the point after it was not heard either)
        if now is not None and any(s.kind in ("hand_give", "hand_point", "hand_report") for s in cut):
            self.manager.session(self.session_id).floor.hand_back(*now)
            self._spawn(self._emit_hands())
            self._serve_hands()
        return [s for s in cut if s.kind not in HAND_KINDS]

    def _reports_as_hands(self, lines: Iterable[Any], run_id: str | None) -> list[_Say]:
        """B4-fix6 F46: what the team working in the background reports while he talks with an agent: each report is a
        raised hand, never a line over his turn. The calls and small talk of the findings round go with them (she
        gives the floor herself); what is left (her question on the findings) follows the round."""
        floor = self.manager.session(self.session_id).floor
        rest: list[_Say] = []
        for x in lines:
            silent = x.kind == "missing" or (x.kind == "nothing" and x.text not in boardroom.NOTHING_TO_ADD)
            if x.speaker != HOST and silent and x.speaker in floor.points:
                continue  # (it has something to say already)
            if x.speaker != HOST and (x.kind in ("report", "challenge", "add") or silent):
                # one hand per agent: what it found takes the place of a point still waiting, and joins another finding
                before = self._hand_reports.get(x.speaker) if x.speaker in floor.points else None
                text, spoken, card = x.text, x.spoken, x.card
                if before is not None and floor.points[x.speaker] != x.text and x.speaker not in self._hand_quiet:
                    was = floor.points[x.speaker]
                    text, card = f"{was} {x.text}", before[1] or x.card
                    spoken = f"{before[0] or was} {x.spoken or x.text}"
                floor.raise_point(x.speaker, text, floor.talking_to or "")
                floor.points[x.speaker] = text
                self._hand_reports[x.speaker] = (spoken, card, run_id)
                (self._hand_quiet.add if silent else self._hand_quiet.discard)(x.speaker)
            elif x.kind in ("concur", "options", "recommendation", "decide", "pre_mortem"):
                rest.append(_Say("answer", x.text, run_id, None, self.epoch, True, speaker=x.speaker, spoken=x.spoken,
                                 script=x.speaker == HOST, kind=x.kind))  # fmt: skip
            elif isinstance(x, _Say) and x.kind not in AGENDA_KINDS and not x.intro:
                rest.append(x)  # (nobody is introduced any more once the hands are served)
        return rest

    def _held_as_hands(self) -> bool:
        """The held findings round, while an agent has the floor: its reports go up as hands. False: none in it."""
        if not any(s.kind in ("report", "challenge") and s.speaker != HOST for s in self._agenda_held):
            return False
        held, self._agenda_held = self._agenda_held, []
        self._agenda_held = self._reports_as_hands(held, held[0].run_id)
        self._spawn(self._emit_hands())
        self._serve_hands()
        return True

    async def _hands_after_turn(self, outcome: Any) -> None:
        """B4-fix6 D2: the hands stay up, whatever he asks next, until each has had the floor: only the end of the
        meeting, a stop or "talk to you later" takes them down."""
        session = self.manager.session(self.session_id)
        over = outcome.kind == "stop" or not session.floor.in_meeting or session.paused
        if outcome.point_by or (over and self.manager.lower_hands(self.session_id)):
            await self._emit_hands()
        self._serve_hands()

    def _arriving(self, outcome: Any) -> list[str] | None:
        """B1 (part 8 d): an agent joining the table with this reply ("Sure, I'll bring in People & Ops.", "The
        Prioritiser isn't at the table yet. I'll bring them in."): the seats shown until that line is heard (the new
        seat comes with it). None: nothing arrives."""
        shown = self.manager.session(self.session_id).shown_seats
        new = outcome.seats or []
        agent = outcome.talking_to
        if shown is None or not outcome.reply or not agent or agent == HOST or agent not in new or agent in shown:
            return None
        return [a for a in shown if a in new] or [a for a in new if a != agent]

    # --------------------------------------------------------------------------------- MEETING_SPEC §11 helpers
    def _bias_stt(self) -> None:
        """§11.33 (F108): in a meeting the recogniser also expects its agents' names and key terms ("Dubai", "support
        team"). Outside a meeting, only the standing vocabulary."""
        if not hasattr(self.stt, "terms"):
            return
        floor = self.manager.session(self.session_id).floor
        self.stt.terms = meeting_terms(floor.objective, floor.seats() or []) if floor.in_meeting else []

    def _hands_heard(self, item: _Say) -> None:
        floor = self.manager.session(self.session_id).floor
        if item.hand:
            floor.raise_hand(item.hand)  # §11.5: ✋ on its face while the finding it answers is heard
        if item.gives:
            floor.give_hand(item.gives)
        now = asyncio.get_running_loop().time()
        self._heard_at = [h for h in self._heard_at if not h.cancelled() and h.when() > now]

    def _owner_name(self) -> str:
        with contextlib.suppress(Exception):
            return str(getattr(self.meeting.profiles.load(), "first_name", "") or "")
        return ""

    def _currency(self) -> str:
        with contextlib.suppress(Exception):
            return str(getattr(self.manager.global_context(), "currency", "") or "USD")
        return "USD"

    def _greeting_first(self, item: _Say) -> list[_Say]:
        """§11.14: the Advisor's first line of the session: her greeting by name, then the model notice, then the rest
        of what she was about to say. A first line that is not a greeting gets "Hello, <name>." in front of it."""
        # F155 (fix round 8): she names the model inside the greeting itself, one line ("Hello, Sreedhar. I'm using
        # your Groq key, …"), with no acknowledgement in front: the owner has not spoken yet.
        notice = self.model_notice()
        first, rest = _first_sentence(gate.line(item.text, replying=False))
        if GREETING_START.match(first):
            spoken_first, spoken_rest = _first_sentence(item.spoken) if item.spoken else ("", "")
            greeting = dataclasses.replace(
                item,
                text=gate.app_line(f"{first} {notice}"),
                spoken=f"{spoken_first} {notice}" if spoken_first else "",
                offer=None,
                change=None,
            )
            after = [dataclasses.replace(item, text=rest, spoken=spoken_rest, shown="")] if rest else []
            return [greeting, *after]
        try:
            line = named("Hello, {name}.", self.meeting.profiles.load())
        except Exception:  # no profile store: the greeting without a name
            line = named("Hello, {name}.", Profile())
        hello = dataclasses.replace(
            item,
            text=gate.app_line(f"{line.text} {notice}"),
            spoken=f"{line.spoken} {notice}" if line.spoken else "",
            offer=None,
            change=None,
            shown="",
        )
        return [hello, item]

    def model_notice(self) -> str:
        """§11.1: which model is in use, said once per session by the Advisor."""
        router = self.manager.orchestrator.router
        capped = getattr(router, "cloud_capped", None)
        if callable(capped) and capped():
            self._cap_noticed = True  # B3-fix2 item 22: the cap is said once, never "your Groq key, which is paid"
            return CAP_LOCAL
        cloud = router.cloud if router.cloud_allowed else None
        if cloud is None or not getattr(cloud, "is_cloud", False):
            return MODEL_LOCAL
        label = PROVIDER_LABELS.get(str(cloud.name), str(cloud.name).replace("_", " ").title())
        return gate.app_line(f"I'm using your {label} key, which is paid. You can switch to local in Settings.")

    async def _spec11_outcome(self, outcome: Any, turn: TurnMetric) -> None:
        """The floor changed hands in this turn: a tap or a talk request during the agenda holds it (§11.5); back
        with the Advisor, the agenda resumes where it was (§4). Work started: the holder acknowledges within about a
        second if nothing else has been said by then (§11.1)."""
        talking = outcome.talking_to
        if talking and talking != "advisor" and outcome.reply:
            await self._hold_agenda(talking)
            await self._drop_others(talking)  # §11.16: never the previous agent
        elif talking == "advisor":
            if outcome.resume and not self._agenda_held:
                # F135: nothing held to go on with: the question the meeting waits on is asked again
                floor = self.manager.session(self.session_id).floor
                again = {"concur": boardroom.CONCUR_ASK, "decide": boardroom.DECIDE_ASK}
                line = again.get(floor.waiting[1]) if floor.waiting is not None else None
                if line is not None:
                    await self._say("answer", line, floor.waiting[0] if floor.waiting else None, turn, keep=True)
            self._resume_agenda()
        if outcome.run_id and outcome.started_run:
            self._spawn(self._ack_if_silent(turn, outcome.run_id))
        if outcome.kind == "continue" and outcome.run_id:
            run = self.manager.orchestrator.runs.get(outcome.run_id)
            if run is not None and run.result is not None:
                charter = self._charter(run, run.result).as_dict()
                await self._emit(
                    {
                        "type": "meeting",
                        "run_id": run.run_id,
                        "charter": charter,
                        "continued": True,
                        "selected": outcome.selected or "advisor",
                    }
                )
        if outcome.go_to == "boardroom" and outcome.run_id and outcome.kind != "continue":
            run = self.manager.orchestrator.runs.get(outcome.run_id)
            if run is not None and run.plan is not None and run.agree:
                # §11.7: the charter is on screen from the moment the boardroom opens, not only once the team reports.
                floor = self.manager.session(self.session_id).floor
                charter = boardroom.charter(run.message, run.plan, None, floor.depth).as_dict()
                await self._emit(
                    {
                        "type": "meeting",
                        "run_id": run.run_id,
                        "charter": charter,
                        "speakers": [],
                        "selected": outcome.selected or "advisor",
                    }
                )
        if outcome.reply or outcome.started_run:
            self._silence = self._spawn(self._silence_after(turn, outcome.run_id))

    def _hold_quiet(self) -> bool:
        """B1e item 4: a holding line only into silence: never while a line plays, is being made or waits (an agent
        speaking, or about to)."""
        return not self.speaking() and self._current is None and self._says.empty()

    async def _hold(self, text: str, turn: TurnMetric | None, speaker: str, waits: Callable[[], bool]) -> None:
        """B4-fix5 F45: this turn's one holding line, as soon as it has been quiet for `hold_s` and he still waits
        (`waits`). From memory, so neither the model nor the voice engine, both perhaps busy, can hold it up; a line
        still being made does not stop it either. Exactly one per wait."""
        hold_s, quiet_from = self.manager.hold_s, self.clock() - self.manager.hold_s
        while not self._closed and waits() and not (turn is not None and turn.id in self._waited):
            if self._wait_is_over(turn):
                return
            now = self.clock()
            if self.speaking() or self._hearing or self._owner_speaking():
                quiet_from = now
            making = not self._hold_quiet()
            agent = self.manager.session(self.session_id).floor.talking_to
            who = agent if agent and agent != HOST and self._agent_answer_coming(agent) else speaker
            ready = getattr(self.tts, "ready", None)
            audio = ready(text, self.meeting.cast.voice(who)) if ready is not None else None
            if audio is None and ready is not None and is_long_hold(text):
                # B4-fix7 D1: another long one that is ready, before one that the busy voice still has to make
                for other in hold_lines(self._kept_for or "", hers=who == HOST)[: len(LONG_HOLDS)]:
                    audio = ready(other, self.meeting.cast.voice(who)) if is_long_hold(other) else None
                    if audio is not None:
                        text = other
                        break
            if now - quiet_from >= hold_s + (HOLD_GRACE_S if making else 0) and not self.quiet:
                since = now - self._ends.get(turn.id, now) if turn is not None else 0.0
                if audio is not None:
                    length = audio.size / OUT_RATE
                    if await self._play_held(text, turn, who, audio, waits):
                        logger.info("Waiting line {:.1f} s after his words, {:.1f} s long, from memory: {!r}",
                                    since, length, text)  # fmt: skip
                    return
                if not making:
                    logger.info("Waiting line {:.1f} s after his words, not ready, made now: {!r}", since, text)
                    await self._say("conversation", text, None, turn, keep=True, first=True, script=True, hold=True,
                                    speaker=who)  # fmt: skip
                    return
            await asyncio.sleep(0.05)

    def _wait_is_over(self, turn: TurnMetric | None) -> bool:
        """B4-fix6 F49 (1 Jan evening: "Shall we decide?" and then "One moment, Sreedhar."): the line belongs to an
        earlier sentence of his, and the one after it has been answered; or she has just asked him something."""
        now, last = self.current_turn, self._last_played
        if turn is not None and now is not None and now is not turn and now.id in self._replied:
            return True
        asked = last is not None and last.speaker == HOST and last.text.rstrip().endswith("?")
        answering = self._agent_answer_coming(self.manager.session(self.session_id).floor.talking_to)
        return asked and self._played_at_turn >= self._turns_taken and not answering

    async def _play_held(
        self, text: str, turn: TurnMetric | None, speaker: str, audio: np.ndarray, waits: Callable[[], bool]
    ) -> bool:
        item = _Say("conversation", text, None, turn, self.epoch, True, speaker=speaker, script=True, hold=True)
        item.shown = text
        async with self._sending:
            if item.epoch != self.epoch or not waits() or self._wait_is_over(turn):
                return False  # (a line of the answer went first)
            if turn is not None:
                self._waited.add(turn.id)
                self._turn_said.add(turn.id)
            await self._first_audio(item, self.clock())
            await self._set_state("speaking")
            await self._play(audio, item.epoch)
            self._played(item)
            return True

    async def _ack_if_silent(self, turn: TurnMetric, run_id: str) -> None:
        # B1e item 4: the acknowledgement is the turn's one holding line: after `hold_s` (6 s), never at 0.8 s
        await asyncio.sleep(max(self.config.ack_after_s, self._hold_in(turn)))
        run = self.manager.orchestrator.runs.get(run_id)
        if turn.id in self._turn_said or turn.first_audio_ms is not None or self.quiet or self.current_turn is not turn:
            return
        superseded = run_id in self.manager.session(self.session_id).superseded
        if run is None or run.task is None or run.task.done() or superseded:
            return
        floor = self.manager.session(self.session_id).floor
        if self.config.spec11 and _asked(run):
            return  # B2 A2: an agent asked directly: its seat shows "thinking…" (`_agent_watch`), nothing is said
        speaker = run.solo or floor.holder()
        if floor.hushed or not floor.may_speak(speaker):
            return
        if not self.manager.may_hold(self.manager.session(self.session_id)):
            return
        line = self.manager.hold_text(self.manager.session(self.session_id))  # B4-fix3 F27: varied, never twice running
        task = run.task
        await self._hold(
            line,
            turn,
            speaker,
            lambda: self.current_turn is turn and turn.id not in self._turn_said and not task.done(),
        )

    def _hold_in(self, turn: TurnMetric | None) -> float:
        """How long from now until `hold_s` after the end of his sentence."""
        end_t = self._ends.get(turn.id) if turn is not None else None
        return self.manager.hold_s if end_t is None else max(0.0, end_t + self.manager.hold_s - self.clock())

    async def _hold_agenda(self, agent: str) -> None:
        """§11.5: the owner's tap (or a talk request) during the agenda: the agenda's lines pause and are kept."""
        floor = self.manager.session(self.session_id).floor
        meeting = floor.meeting
        if meeting is None or agent == "advisor":
            return
        queued = list(self._says._queue)  # type: ignore[attr-defined]
        playing = [s for _, s in self._playing] + ([self._current] if self._current is not None else [])
        if not any(s.run_id == meeting and s.lane == "answer" for s in [*queued, *playing]):
            return
        turn = self.current_turn
        cut = [s for s in await self._interrupt("tap") if not self._answered_now(s, turn)]
        kept = [s for s in cut if (s.run_id == meeting and s.lane == "answer") or self._earlier(s, turn)]
        self._agenda_held = [*kept, *self._agenda_held]
        self._unask_held(kept)
        for s in cut:
            if not any(s is k for k in kept):
                self._says.put_nowait(dataclasses.replace(s, epoch=self.epoch))

    def _unask_held(self, kept: list[_Say]) -> None:
        """Fix round 3 (F131): "Do you agree with the findings…?" was sent ahead but not yet heard when the owner spoke.
        A clear "I agree" still answers it; any other turn is not the answer to a question not yet heard: it is
        answered, the findings go on, and the question is asked (and waited for) when it is heard (`_take_turn`)."""
        self._concur_unheard = None
        floor = self.manager.session(self.session_id).floor
        for i, s in enumerate(kept):
            if s.text != boardroom.CONCUR_ASK or floor.waiting != (s.run_id, "concur"):
                continue
            findings_ahead = any(k.kind in ("call", "report") and k.run_id == s.run_id for k in kept[:i])
            if findings_ahead and self._concur_heard_at.get(s.run_id or "", 0.0) > self.clock():
                self._concur_unheard = s.run_id  # the owner spoke during the findings, not to the question

    def _agenda_line(self, s: _Say, turn: TurnMetric | None = None) -> bool:
        """A line of the meeting's agenda (not the reply to this turn)."""
        return s.kind in AGENDA_KINDS and s.turn is not turn and s.lane == "answer"

    @staticmethod
    def _answered_now(s: _Say, turn: TurnMetric | None) -> bool:
        """B1e: her own question from an earlier turn ("Shall I continue?"), cut by the owner speaking now: the owner is
        answering it, so it is never said again after the reply (the agenda's own questions keep their rules)."""
        said = (s.words or s.text).rstrip()
        return s.lane == "conversation" and s.speaker == HOST and said.endswith("?") and s.turn is not turn

    @staticmethod
    def _earlier(s: _Say, turn: TurnMetric | None) -> bool:
        """F163 (fix round 9): a line still unheard from an earlier turn (the Advisor's framing, say). It waits with
        the held agenda, so it never comes between a hand-over and that agent's answer."""
        return s.turn is not None and turn is not None and s.turn is not turn

    def _held_line(self, s: _Say, turn: TurnMetric | None) -> bool:
        return self._agenda_line(s, turn) or self._earlier(s, turn)

    async def _hold_for_owner(self) -> None:
        """§11.42: the owner speaks during the agenda (introductions, findings round, summary): the agenda pauses at
        once (the line being heard is said again from its start later), the owner's turn is answered, and only then
        does the agenda resume (`_resume_after`). Lines that no longer fit the state are dropped there."""
        self._concur_unheard = None
        turn = self.current_turn
        queued = list(self._says._queue)  # type: ignore[attr-defined]
        playing = [s for _, s in self._playing] + ([self._current] if self._current is not None else [])
        heard_until = self.clock()
        unheard = [s for end, s in self._playing if end > heard_until] + [*queued]
        if self._current is not None:
            unheard.append(self._current)
        if not any(self._agenda_line(s, turn) or s.kind in HAND_KINDS for s in unheard):
            return
        del playing
        cut = [s for s in await self._interrupt("owner") if not self._answered_now(s, turn)]
        kept = [s for s in cut if self._held_line(s, turn)]
        self._agenda_held = [*kept, *self._agenda_held]
        self._unask_held(kept)
        for s in cut:
            if not self._held_line(s, turn):
                self._says.put_nowait(dataclasses.replace(s, epoch=self.epoch))

    def _with_seats(self, message: dict[str, Any]) -> dict[str, Any]:
        """F134, B1b item 5: every outcome sent to the screen says who is seated, and it is the record's seats (the
        ones the voice has shown, while a new seat waits for its line). One that said nothing (a face tapped, an offer
        answered, a recovery) made the screen draw every agent for a moment."""
        outcome = message.get("outcome")
        if not isinstance(outcome, dict) or outcome.get("seats") is not None:
            return message
        state = self.manager.session(self.session_id)
        seats = state.shown_seats if state.shown_seats is not None else self.manager.turn_step.seats(state)
        return {**message, "outcome": {**outcome, "seats": list(seats)}}

    async def _after_owner_turns(self, limit_s: float = 15.0) -> None:
        """F132: waits until the owner's current turn has its reply under way (its first line heard), or has nothing
        to say. Bounded: a notice is never held back for long."""
        waited = 0.0
        while waited < limit_s:
            turn = self.current_turn
            if turn is None or turn.first_audio_ms is not None:
                return
            if self._turns_running == 0 and not self._turn_says(turn):
                return
            await asyncio.sleep(0.05)
            waited += 0.05

    async def _notice_after_reply(self, text: str, run_id: str | None) -> None:
        await asyncio.sleep(0)
        await self._after_owner_turns()
        await self._answers_idle.wait()  # after the short answer, never over it
        await self._say("conversation", text, run_id, None, keep=True)

    def _turn_says(self, turn: TurnMetric) -> bool:
        """A line of this turn's reply (not an agenda line tagged with it) is still waiting to be said."""
        queued = list(self._says._queue)  # type: ignore[attr-defined]
        current = [self._current] if self._current is not None else []
        return any(s.turn is turn and s.kind not in AGENDA_KINDS for s in [*queued, *current])

    async def _resume_after(self, turn: TurnMetric) -> None:
        """§11.42: the agenda resumes once the owner's turn has been answered (its reply said), if the floor is with
        the Advisor; with an agent the owner asked for it waits for "back to the Advisor" (§11.5). Closing or closed:
        it is over. F131 (8 Dec): nothing waits for ever. A turn that produces no reply within `HELD_WAIT_S` (a slow
        model, a run that never answers, a hand-over the owner did not ask for) lets the agenda resume then."""
        await asyncio.sleep(0)
        started = self.clock()
        given = self.manager.session(self.session_id).floor
        floor_then = (given.talking_to, given.agent_since)  # B1e: whose floor it was when this turn began to wait
        replied = False
        while self.clock() - started < HELD_WAIT_S:
            if turn.first_audio_ms is not None or self._turn_says(turn):
                replied = True
                break
            quiet = self._answers_idle.is_set() and not self.speaking() and self._says.empty()
            if self._turns_running == 0 and quiet and self.clock() - started > 0.5:
                break  # the turn is done and said nothing: nothing to wait for
            await asyncio.sleep(0.05)
        if replied:
            await self._idle_after_turn(turn, limit_s=60.0)
        if self.current_turn is not turn or not self._agenda_held:
            return  # a newer turn owns the agenda now
        floor = self.manager.session(self.session_id).floor
        outcome = self._last_outcome
        hers = outcome is None or outcome.talking_to in (None, "advisor")
        given_since = floor.talking_to not in (None, "advisor") and (floor.talking_to, floor.agent_since) != floor_then
        if given_since and hers and not floor.handed:
            # B1e (Windows CI): another turn (typed, or a face tapped) gave an agent the floor while this one waited:
            # the owner's choice, never taken back as "a hand-over that gave no answer"; the agenda waits for the quiet
            if not self._held_as_hands():
                self._spawn(self._resume_after_silence(turn))
            return
        coming = self._agent_answer_coming(floor.talking_to)
        if floor.talking_to not in (None, "advisor") and not floor.handed and (replied or coming) and not hers:
            # The owner chose to talk with one agent: the agenda waits for "back to the Advisor" (§11.5), or for
            # 8 s of silence after that agent's answer (F135). B1f item 1: a slow answer (throttled cloud, a fallback)
            # is still coming: never "a hand-over that gave no answer", the floor stays with the agent.
            # B4-fix6 D2: the reports of the team go up as hands, served as soon as the agent has finished
            if not self._held_as_hands():
                self._spawn(self._resume_after_silence(turn))
            return
        if floor.talking_to not in (None, "advisor"):
            # F131: a hand-over that gave no answer ends; F135: so does an agent's line the owner broke into with a
            # question she answered herself. The Advisor takes the agenda on.
            floor.back()
        self._resume_agenda()

    def _agent_answer_coming(self, agent: str | None) -> bool:
        """B1f item 1: the answer of the agent holding the floor to the owner's question is still being made."""
        if agent in (None, "advisor"):
            return False
        session = self.manager.session(self.session_id)
        runs = [r for r in self.manager.orchestrator.runs.values() if _asked(r) == agent and r.message]
        latest = runs[-1] if runs else None
        return (
            latest is not None
            and latest.task is not None
            and not latest.task.done()
            and latest.run_id not in session.superseded
            and not getattr(latest, "cancel_requested", False)
        )

    async def _resume_after_silence(self, turn: TurnMetric) -> None:
        """F135 (8 Dec): a held agenda never waits for ever. Once everything is said, 8 s with no owner turn and no
        speech resume it (the Advisor takes the floor back)."""
        await self._idle_after_turn(turn, limit_s=60.0)
        quiet_since = self.clock()
        while self.clock() - quiet_since < HELD_WAIT_S:
            if self.current_turn is not turn or not self._agenda_held:
                return
            if self.speaking() or not self._says.empty() or self._current is not None or self._turns_running:
                quiet_since = self.clock()
            await asyncio.sleep(0.05)
        if self.current_turn is not turn or not self._agenda_held:
            return
        floor = self.manager.session(self.session_id).floor
        if floor.talking_to not in (None, "advisor"):
            floor.back()
        logger.info("The held agenda resumes after {:.0f} s of silence", HELD_WAIT_S)
        self._resume_agenda()

    def _before_reply(self, item: _Say) -> bool:
        """§11.42: an agenda line from before the owner's current turn, which has not been answered yet."""
        turn = self.current_turn
        if not self.config.spec11 or turn is None or self._released is turn:
            return False
        floor = self.manager.session(self.session_id).floor
        # B4-fix6 F46 (1 Jan evening: "Arjun, any tax issue …?" was answered by Emma): "One moment." is no answer, nor
        # is "… is joining us.": the one he asked speaks first, however long it takes
        if turn.id in self._replied and not (self._turns_running or self._asked_still_answers(floor)):
            return False
        others = self._with_an_agent() and item.speaker not in (HOST, floor.talking_to)
        if others and self._earlier(item, turn) and floor.in_meeting:
            return True  # an agent's answer to an earlier sentence, still unheard: not before the one he asked now
        return self._agenda_line(item, turn) and floor.in_meeting

    def _asked_still_answers(self, floor: Any) -> bool:
        agent = floor.talking_to
        return agent not in (None, HOST) and not floor.handed and self._agent_answer_unsaid(agent)

    async def _release_after(self, turn: TurnMetric) -> None:
        """The agenda lines held by `_before_reply` go on once the turn's reply has been said (at most once a turn,
        so a turn with no spoken reply delays the agenda only until it is done). Never before the turn has been
        worked out: on a slow machine the queue can be empty while the reply is still being written."""
        await asyncio.sleep(0)
        waited = 0.0
        while self._turns_running > 0 and self.current_turn is turn and waited < 60.0:
            await asyncio.sleep(0.05)
            waited += 0.05
        await self._idle_after_turn(turn, limit_s=60.0)
        if self.current_turn is not turn:
            return  # a newer turn owns the held agenda now: it resumes after that turn's reply
        self._released = turn
        floor = self.manager.session(self.session_id).floor
        if floor.talking_to not in (None, "advisor") and not floor.handed:
            self._held_as_hands()
            return
        self._resume_agenda()

    def _stale(self, item: _Say) -> bool:
        """§11.42-11.43: a queued line that no longer fits the state: "Let's go to the boardroom." when the owner is
        already there, or an agenda or agent line once the meeting is closing or closed."""
        if not self.config.spec11:
            return False
        floor = self.manager.session(self.session_id).floor
        if item.text.startswith(TO_BOARDROOM) and item.speaker == HOST:
            return self._in_the_room()
        if item.intro and item.speaker == HOST and item.text.startswith(BRING_IN):
            # B1e (Windows CI): the owner spoke while "Let me bring in the team on …" was being heard; the introductions
            # resume after her reply, but that opening line, already begun, is never said again in the room
            return (item.run_id, item.text) in self._leads_begun
        if item.text == boardroom.CLOSE_REMIND:
            # B1c item 5: the owner answered "memo, or keep it open?" (or is answering it): never asked again
            asked = self.manager.session(self.session_id).asked
            return asked is None or asked.kind != "close_next" or bool(self._turns_running or self._hearing)
        if item.text.endswith(DEEPER) and item.turn not in (None, self.current_turn) and self._in_the_room():
            return True  # B4-fix6: her offer from Home, cut by his "Yes" and held: never made again in the meeting
        if item.text.endswith((DEEPER, DEEPER_AGAIN)) and floor.talking_to not in (None, HOST):
            return True  # B4-fix7: he went to an agent before he heard her offer: it comes back with her ("Anyway, …")
        if item.text in TEAM_COMING and item.turn is not self.current_turn:
            return not self.manager.planning(self.session_id)  # B4-fix7 F51: the team has been named since
        closing = floor.state.value in ("closing", "closed")
        if closing and item.kind in AGENDA_KINDS:
            return True
        if floor.state.value == "closed" and item.turn is not None and item.turn is not self.current_turn:
            # B3-fix2 item 10 (15 Dec): after "Okay, I'll keep it open… Thank you, everyone." the close summary was
            # heard again. A line of an earlier turn (the summary, cut by the owner's answer and put back to be said
            # again from its start) is over once the meeting is closed or kept: nothing follows the thanks.
            return True
        return closing and item.speaker != HOST and not item.intro and item.turn is not self.current_turn

    @property
    def place(self) -> str:
        return self._place

    @place.setter
    def place(self, value: str) -> None:
        self._place = value
        # F174: the manager knows where the owner's screen is, so a hand-over there never says "go to the boardroom"
        session = getattr(self.manager, "sessions", {}).get(self.session_id)
        if session is not None:
            session.in_boardroom = value == "boardroom"
            session.away = session.away and value != "boardroom"

    def _meeting_open_here(self) -> bool:
        """F168, F174: the owner's screen is in the boardroom and the meeting is open there: under way, or its team
        seated before the agenda begins (a restarted meeting's own agreement line is still said once: `_go_ok`)."""
        if not self.config.spec11 or self.place != "boardroom":
            return False
        floor = self.manager.session(self.session_id).floor
        return self._in_the_room() or bool(floor.seats())

    def _in_the_room(self) -> bool:
        """§11.42: the owner is in the boardroom with the meeting under way (its agenda has begun to be heard)."""
        floor = self.manager.session(self.session_id).floor
        return self._agenda_heard is not None and floor.meeting == self._agenda_heard and floor.in_meeting

    def _waits_for_owner(self, item: _Say) -> bool:
        """§11.42: after a question to the owner, nothing else until the owner replies or QUESTION_WAIT_S pass."""
        asked = self._owner_asked
        if asked is None:
            return False
        until, turns = asked
        if self._turns_taken > turns or self.clock() >= until + QUESTION_WAIT_S:
            self._owner_asked = None
            return False
        if item.text in (boardroom.CLOSE_REMIND, SILENCE_ASK):
            return False  # the one reminder into the silence is itself the wait for the owner
        return item.turn is None or self._turn_no.get(item.turn.id, 0) <= turns

    async def _drop_others(self, agent: str) -> None:
        """§11.16 (F80): at a hand-over, what another agent still has to say (its one-to-one answer, queued or being
        said) is dropped: after "Sure, I'll hand over to <agent>." only that agent speaks. The agenda's own lines were
        set aside by `_hold_agenda` and are kept."""

        def other(s: _Say) -> bool:
            return s.speaker not in (HOST, agent) and not s.intro and s.epoch == self.epoch

        playing = [s for _, s in self._playing] + ([self._current] if self._current is not None else [])
        if any(other(s) for s in playing):
            turn = self.current_turn
            cut = [s for s in await self._interrupt("hand-over") if not self._answered_now(s, turn)]
            for s in cut:
                if s.intro and any(s is p for p in playing):
                    continue  # B1b: an introduction line already sent is never said (or sent) a second time
                if not other(dataclasses.replace(s, epoch=self.epoch)):
                    self._says.put_nowait(dataclasses.replace(s, epoch=self.epoch))
            return
        for s in _drain(self._says):
            if not other(s):
                self._says.put_nowait(s)

    def _resume_agenda(self) -> None:
        if self._hands_up() and not self._hands_wait(self.manager.session(self.session_id)):
            self._serve_hands()  # B4-fix6 D2: the raised hands first; the agenda goes on after them
            return
        held, self._agenda_held = self._agenda_held, []
        self._moderating = None
        floor = self.manager.session(self.session_id).floor
        if held and self.manager.basic_badge:
            self._agenda_held = held
            return
        if not held or not floor.in_meeting or floor.state.value not in ("round", "agent"):
            return  # (closing or closed: the held agenda is over, never said after "Thanks, let's close.")
        for s in held:  # the agenda resumes where it was (§4); raised hands are served in it
            self._says.put_nowait(dataclasses.replace(s, epoch=self.epoch))

    def _moderate(self, agent: str) -> None:
        """§11.10: after a one-to-one answer, about two minutes in, while others have findings ready."""
        floor = self.manager.session(self.session_id).floor
        others = list(
            dict.fromkeys(s.speaker for s in self._agenda_held if s.speaker not in (HOST, agent) and not s.script)
        )
        if floor.talking_to != agent or not floor.moderation_due(others):
            return
        self._moderating = agent
        names = _joined([self.meeting.cast.get(a).name for a in others])
        who = _the(self.meeting.cast.get(agent).name)
        line = f"We still have {names} to hear from. Shall we come back to {who} after?"
        self._spawn(self._say("answer", line, None, None, keep=True, script=True))

    async def _moderation_answer(self, text: str, turn: TurnMetric) -> bool:
        agent, self._moderating = self._moderating, None
        words = plain(text)
        if CARRY_ON.search(words):
            turn.kind = "carry_on"  # she never asks again about this agent in this meeting (the floor remembers)
            return True
        if COME_BACK.match(words):
            turn.kind = "come_back"
            self.manager.talk_to(self.session_id, "advisor")
            self.manager.session(self.session_id).floor.back()
            self._resume_agenda()
            return True
        del agent
        return False

    async def _conclude(self, run_id: str, turn: TurnMetric | None) -> None:
        run = self.manager.orchestrator.runs.get(run_id)
        if run is None or run.result is None:
            return
        floor = self.manager.session(self.session_id).floor
        self.manager.session(self.session_id).options_given = run_id  # F168: a next step asked again is not a repeat
        for item in boardroom.conclusion_lines(run.result, depth=floor.depth):
            fixed = item.speaker == HOST and item.kind in SCRIPTED
            await self._say(
                "answer",
                item.text,
                run_id,
                turn,
                speaker=item.speaker,
                spoken=item.spoken,
                script=fixed,
                kind=item.kind,
            )

    async def _conclude_after(self, run_id: str, turn: TurnMetric) -> None:
        """The owner's point is answered first, then the options (§11.6)."""
        await self._idle_after_turn(turn)
        floor = self.manager.session(self.session_id).floor
        if floor.meeting != run_id or floor.state.value not in ("round", "agent"):
            return
        if floor.talking_to is not None and not floor.handed:
            # 6 Dec simulator: the owner turned to an agent meanwhile (not the Advisor's own hand-over). The
            # options wait, never said over the one-to-one; concurrence is asked for again once she has the floor.
            floor.waiting = (run_id, "concur")
            return
        await self._conclude(run_id, turn)

    async def _idle_after_turn(self, turn: TurnMetric, limit_s: float = 120.0) -> None:
        """Waits until what this turn started has been said: its run done, nothing queued, the audio over."""
        waited = 0.0
        while waited < limit_s:
            run_id = self._last_outcome.run_id if self._last_outcome is not None else None
            run = self.manager.orchestrator.runs.get(run_id) if run_id else None
            busy = run is not None and run.task is not None and not run.task.done()
            idle = self._answers_idle.is_set() and self._says.empty() and self._current is None
            idle = idle and not self._turns_running  # B4-fix6 F46: after "One moment." it is still being worked out
            if not busy and idle and not self.speaking():
                return
            await asyncio.sleep(0.05)
            waited += 0.05

    async def _silence_after(self, turn: TurnMetric, run_id: str | None) -> None:
        """§11.8: after an answer, about 20 s of silence: "Anything else you'd like to discuss on this?", once."""
        if self.config.silence_ask_s <= 0:
            return
        await asyncio.sleep(0.1)
        await self._idle_after_turn(turn)
        await asyncio.sleep(self.config.silence_ask_s)
        session = self.manager.session(self.session_id)
        floor = session.floor
        if self.current_turn is not turn or self.speaking() or not self._says.empty() or self._current is not None:
            return
        if floor.state.value in ("closing", "closed") or floor.hushed or floor.waiting or floor.pending is not None:
            return
        if session.asked is not None or self._moderating is not None or self._closing_choice is not None:
            return
        if session.paused:
            return  # B1d item 7: she waits until the owner is ready
        if self._last_played is not None and is_floor_line(self._last_played.text):
            return  # B4-fix4 F38: she has just asked him what is next
        if not self._findings_done(session):
            return  # B3-fix2 item 12: never "anything else?" before the team's findings have been heard
        self.manager.turn_step.event(session, "silence")  # B1: an app event goes through the turn step
        await self._say("conversation", SILENCE_ASK, None, None, keep=True)
        self._silence = None

    def _findings_done(self, session: Any) -> bool:
        """B3-fix2 item 12 (15 Dec: "Still working on it." then "Alright, anything else you want to go over on this?"
        before any finding): with a team at work, or a meeting whose findings round has not reached "Do you agree with
        the findings…?", the round is not done."""
        running = self.manager._running(session)
        if running is not None and not getattr(running, "solo", False) and not getattr(running, "lookup", False):
            return False
        meeting = session.floor.meeting if session.floor.in_meeting else None
        if meeting and self.config.spec11:
            run = self.manager.orchestrator.runs.get(meeting)
            return run is not None and run.result is not None and meeting in self._concur_heard_at
        return True

    def _why_not_said(self, run: Any) -> str:
        """Why an answer to the owner is not said ("" when the owner still waits for it): "superseded" (a newer
        question to the agent), "stopped", "closed", or "moved_on" (the owner turned to someone else)."""
        session = self.manager.session(self.session_id)
        if run.run_id in session.superseded:
            return "superseded"
        if run.run_id in self._stopped or getattr(run, "cancel_requested", False):
            return "stopped"
        if session.floor.state.value in ("closing", "closed"):
            return "closed"
        if session.floor.moved_on(_asked(run), getattr(run, "asked_at", 0.0)):
            return "moved_on"
        return ""

    def _owner_still_waits(self, run: Any) -> bool:
        """B1f item 1 (founder rule, 13 Dec): an answer to the owner's question is always said, unless the owner
        explicitly moved on to someone else since she asked (a face tapped, another agent or the Advisor named, a new
        question to someone else), stopped it, closed the meeting or asked the agent something newer. Never dropped
        because the floor is None (the app's own resets: an agenda resuming, a hand-over that timed out)."""
        return not self._why_not_said(run)

    def _same_question(self, run: Any) -> bool:
        """The owner asked this agent the same thing again: the floor's recap ("I covered that earlier") answers it."""
        from app.conversation.floor import _key

        floor = self.manager.session(self.session_id).floor
        key = _key(str(run.message or ""))
        return bool(key) and any(sp == _asked(run) and q == key for sp, _r, q in floor.answers.values())

    async def _turn_waits(self) -> None:
        """B4-fix3 F27: his turn is being worked out. After `hold_s` (about 1.5 s) her seat shows "thinking…" (the turn
        step says the one holding line); in an open meeting the piano starts by itself after about 10 s."""
        m = self.manager
        started = self.clock()
        await asyncio.sleep(m.hold_s * 0.9)  # just before the holding line, which would be her "first audio"
        session = m.session(self.session_id)
        turn = self.current_turn
        if m.for_an_agent(session) is None and (turn is None or turn.first_audio_ms is None):
            await self._seat(HOST, "thinking")
        while True:
            await asyncio.sleep(0.25)
            if self.music_on or self.clock() - started < WAIT_S or not session.floor.in_meeting:
                continue
            if self.quiet or not self._hold_quiet() or self._hearing or self._owner_speaking():
                continue
            if self.meeting.profiles.load().music:
                await self._music(True, f"waiting for her answer, {self.clock() - started:.0f} s so far")

    def _waits_for(self, turn: TurnMetric) -> Callable[[], bool]:
        """Does he still wait for the first word of an answer to this turn?"""

        def waits() -> bool:
            agent = self.manager.session(self.session_id).floor.talking_to
            unanswered = turn.id not in self._turn_said or self._agent_answer_coming(agent)
            return self.current_turn is turn and unanswered and (self._turns_running > 0 or self._answers_due())

        return waits

    def _worked_out(self) -> bool:
        """B4-fix4 F38: something he waits for is on its way: his turn, an agent's answer, the team, a line."""
        session = self.manager.session(self.session_id)
        run = self.manager._running(session)
        at_work = run is not None and not self.manager._pending_agreement(run)
        return (
            self._turns_running > 0
            or self._answers_due()
            or self._taken is not None
            or not self._says.empty()
            or at_work
            or self._agent_answer_coming(session.floor.talking_to)
            or (bool(self._hands_up()) and not self._hands_wait(session))
        )

    def _answers_due(self) -> bool:
        """An answer is being made. A team that is only proposed is none: it waits for his yes, perhaps for ever (B4b
        hardening: he went on with something else, and the piano came back after every line). Nor is a memo: it is
        written in the background, and the next meeting does not wait for it."""
        runs = [run for r in self._answer_runs if (run := self.manager.orchestrator.runs.get(r)) is not None]
        waits = sum(1 for run in runs if self.manager._pending_agreement(run) or self._is_memo(run))
        return self._answering > waits

    @staticmethod
    def _is_memo(run: Any) -> bool:
        return run.plan is not None and any(i.type == "memo_writer" for i in run.plan.team)

    def _live(self, session: Any) -> bool:
        """B4-fix4 F38: a meeting is open in the room he is in, and nobody has asked for quiet."""
        floor = session.floor
        return bool(
            self.place == "boardroom"
            and floor.in_meeting
            and floor.state.value not in ("closing", "closed")
            and not (floor.hushed or session.paused or self.quiet or self.manager.basic_badge or self._asked_quiet)
        )

    async def _floor_watch(self) -> None:
        """B4-fix4 F38 (founder rule, 31 Dec): while a meeting is live there is never more than about 3 s of silence
        without a line or music. Something on its way: the piano, once the one holding line is over. Nothing on its way
        and the last word was not a question to him: Meera takes the floor back with one short line. After a question
        the quiet is his: he is thinking. The seat he selected stays selected."""
        quiet_since, mine, lines, of = self.clock(), False, 0, 0
        while True:
            await asyncio.sleep(0.1)
            session, now = self.manager.session(self.session_id), self.clock()
            if of != self._turns_taken:  # B4-fix7: his sentence starts a wait of its own: her waiting line comes first
                of, quiet_since = self._turns_taken, now
            live = self.config.floor_back_s > 0 and self._live(session)
            if not live or self.speaking() or self._current is not None or self._hearing or self._owner_speaking():
                quiet_since = now
                if mine and not live:
                    await self._music(False, "the meeting is not live")
                mine = mine and live and self.music_on
                continue
            quiet, last = now - quiet_since, self._last_played
            # B4b hardening: "No" to a question of hers that nothing followed: he has answered, the quiet is not his
            replied = self._played_at_turn >= self._turns_taken
            asked = replied and last is not None and hands_over(last.words or last.text)
            if self._worked_out() and not (asked and self._waits_on_him()):
                if quiet >= self.config.wait_music_s and not self.music_on and self.meeting.profiles.load().music:
                    mine = True
                    await self._music(True, f"waiting in the meeting, quiet for {quiet:.0f} s")
                continue
            if mine and self.music_on:
                await self._music(False, "the floor is free")
            mine = False
            stop = self._last_outcome is not None and self._last_outcome.kind == "stop"
            if asked or last is None or stop or quiet < self.config.floor_back_s:
                continue
            who = "" if last.speaker == HOST or not replied else first_name(last.speaker) or cast_name(last.speaker)
            waiting = session.floor.waiting
            why = "concur" if waiting is not None and waiting[1] == "concur" else "held" if self._agenda_held else ""
            line, lines = floor_line(lines, who, why, self.meeting.profiles.load().first_name or ""), lines + 1
            logger.info("The floor was empty for {:.1f} s: she takes it back", quiet)
            quiet_since = now
            await self._say("conversation", line, None, None, keep=True, script=True, final=True)

    async def _still_with_him(self) -> None:
        """B4-fix7 D1 (2 Jan: 4.6 s of silence after the first question): where the piano never plays (Home, a
        one-to-one), a wait that goes on `wait_music_s` after the last line gets one short line, and a second one if it
        is very long: never more than about 3 s of silence. The meeting has its piano (`_floor_watch`)."""
        quiet_since, said, of = self.clock(), 0, -1
        while True:
            await asyncio.sleep(0.1)
            m, now = self.manager, self.clock()
            session = m.session(self.session_id)
            planning = m.planning(self.session_id)
            waits = self._turns_running > 0 or self._answers_due() or planning
            # (on the way into the room the piano is held back, F28: then the line is hers there too)
            piano = self._live(session) and not self._arriving_in_room
            still = self.quiet or session.paused or session.floor.hushed or m.basic_badge or piano
            talks = self.speaking() or self._current is not None or self._hearing or self._owner_speaking()
            if self.config.floor_back_s <= 0 or not waits or still or talks:
                quiet_since = now
                continue
            if of != self._turns_taken:
                said, of = 0, self._turns_taken
            last = self._last_played
            if last is None or self._played_at_turn < self._turns_taken:
                continue  # his sentence has had no line yet: the waiting line comes first (`_hold`)
            asked = hands_over(last.words or last.text) and not self._turns_running
            lines = STILL_PLANNING if planning else STILL_HERE
            if asked or said >= len(lines) or now - quiet_since < self.config.wait_music_s:
                continue
            name = self.meeting.profiles.load().first_name
            line, said, quiet_since = lines[said].format(name=f", {name}" if name else ""), said + 1, now
            logger.info("The wait goes on, {:.1f} s of quiet: {!r}", self.config.wait_music_s, line)
            agent = session.floor.talking_to
            who = agent if agent and agent != HOST and self._agent_answer_coming(agent) else HOST
            ready = getattr(self.tts, "ready", None)
            audio = ready(line, self.meeting.cast.voice(who)) if ready is not None else None
            if audio is not None:  # the voice engine may be busy too
                await self._play_held(line, None, who, audio, lambda: True)
                continue
            await self._say("conversation", line, None, self.current_turn, keep=True, first=True, script=True,
                            hold=True, speaker=who, kind="still")  # fmt: skip

    def _waits_on_him(self) -> bool:
        """The only lines on their way wait for his answer to what she asked."""
        queued = list(self._says._queue)  # type: ignore[attr-defined]
        return bool(queued) and self._turns_running == 0 and all(self._waits_for_owner(s) for s in queued)

    async def _agent_watch(self, run: Any, turn: TurnMetric | None) -> None:
        """B1d item 5 (design part 7): an agent asked directly that has not answered after `hold_s` (6 s): one short
        holding line; at the limit (25 s local, 10 s cloud) it says it is still working on it, and its answer follows
        when ready. Cancelled as soon as the answer (or an early figure) is out."""
        m = self.manager
        session = m.session(self.session_id)
        agent = _asked(run)
        if agent and agent != HOST:
            # B2 A2 (founder rule, 13 Dec): the Advisor says nothing over a question addressed to an agent: its seat
            # shows "thinking…" while the answer is made (and "still thinking…" past `SEAT_SLOW_S`).
            # B4-fix3 F27 (31 Dec: "every wait gets exactly one"): the agent says one short line itself, in its voice.
            await self._seat(agent, "thinking")
            began = self.clock()
            await asyncio.sleep(self._hold_in(turn))

            def waits() -> bool:
                return (
                    not run.task.done()
                    and run.run_id not in self._answers_heard
                    and self._owner_still_waits(run)
                    and session.floor.may_speak(agent)
                )

            if waits() and m.may_hold(session):
                self._spawn(self._hold(m.hold_text(session), turn, agent, waits))
            await asyncio.sleep(max(0.0, began + SEAT_SLOW_S - self.clock()))
            if not run.task.done() and self._owner_still_waits(run):
                await self._seat(agent, "slow")
            return
        await asyncio.sleep(self._hold_in(turn))
        if run.task.done() or not self._owner_still_waits(run):
            return
        held = m.may_hold(session)  # B1e item 4: once per turn, only into silence
        if held:
            self._spawn(self._hold(m.hold_text(session), turn, HOST,
                                   lambda: not run.task.done() and self._owner_still_waits(run)))  # fmt: skip
        rest = m.agent_limit_s(session) - m.hold_s
        # B3-fix2 item 2: a holding line said is followed by a real line within 8 s (the still-working line)
        await asyncio.sleep(max(0.0, min(rest, HOLD_FOLLOW_S) if held else rest))
        if run.task.done() or not self._owner_still_waits(run):
            return
        if held and self._one_wait_line():
            return
        await self._say("answer", AGENT_STILL, run.run_id, turn, speaker=agent or HOST, script=True, hold=True,
                        kind="still")  # fmt: skip

    def _one_wait_line(self) -> bool:
        """B4-fix4 (founder answer 2, 31 Dec evening): one waiting line per wait, never Meera's and the agent's; the
        piano covers the rest. With the music off in Settings a second line may follow: never a long silence."""
        return self.config.floor_back_s > 0 and bool(self.meeting.profiles.load().music)

    async def _seat(self, agent: str, status: str | None) -> None:
        """B2 A2: the seat indicator of an agent the owner is waiting on: "thinking" (shown "thinking…"), "slow"
        ("still thinking…"), or None (cleared: its answer is out, or it is not coming)."""
        if status is None and agent not in self._seats_shown:
            return
        if status is None:
            self._seats_shown.discard(agent)
        else:
            self._seats_shown.add(agent)
        await self._emit({"type": "seat", "agent": agent, "status": status})

    def _more_asked(self) -> list[Any]:
        """The lane's own record of the offer of more (founder W3) is not a question that blocks the voice's offer."""
        asked = self.manager.session(self.session_id).asked
        return [asked] if asked is not None and asked.kind == "more" else []

    def _offer_out(self, segment: Segment) -> bool:
        """Has this offer been said, or is it on its way out (waiting to be said, or being made right now)?"""
        if any(s is segment for s in self._offers_said):
            return True
        waiting = _drain(self._says)
        for s in waiting:
            self._says.put_nowait(s)
        current = self._current
        return any(s.offer is segment and s.epoch == self.epoch for s in [*waiting, *([current] if current else [])])

    def _change_out(self, amendment_id: str, *, or_said: bool = True) -> bool:
        """Has this change's offer been said (`or_said`), or is it on its way out (founder re-test T3)?"""
        if or_said and amendment_id in self._changes_said:
            return True
        waiting = _drain(self._says)
        for s in waiting:
            self._says.put_nowait(s)
        current = self._current
        return any(
            s.change == amendment_id and s.epoch == self.epoch for s in [*waiting, *([current] if current else [])]
        )

    async def _voice_command(self, text: str, turn: TurnMetric) -> bool:
        """Spoken answers to what is on offer: approve the team, ask a queued question, restart with a change."""
        orchestrator = self.manager.orchestrator
        # The lane's own question comes first ("Stop the team? Say yes to stop.", "Restart with your change?", "Did
        # you mean two people?"): its yes or no goes to the lane, typed or spoken.
        if self.manager.has_question(self.session_id, text):
            return False
        # Founder re-test T2: an answer is the same answer whatever its case and marks ("Yes?", "Restart!").
        said, text = text, plain(text)
        if self.config.spec11:
            # §11.25/§11.26 (F98, F103): with the floor in charge, the team is agreed only through the conversation
            # (the manager's "Anyone else, or fewer?" answer, which moves to the boardroom), and nothing is queued or
            # offered on the side. The legacy shortcuts ("Running it now.", "ask it", "the risks") are off.
            return False
        run_id = self.offers.approval_run
        if run_id and (_APPROVE.match(text) or _HOLD.match(text)):
            approve = bool(_APPROVE.match(text))
            if orchestrator.approve(run_id, approved=approve):
                self.offers.approval_run = None
                turn.kind = "approved" if approve else "held"
                await self._say(
                    "conversation", "Running it now." if approve else "Holding the team back.", run_id, turn
                )
                if approve:
                    self._spawn(self._still_working(run_id))
                return True
        if self.offers.queue_id and (_ASK_IT.match(text) or _DROP_IT.match(text)):
            queue_id, self.offers.queue_id = self.offers.queue_id, None
            return await self._offer_answered("queue", queue_id, bool(_ASK_IT.match(text)), turn)
        if self.offers.amendment_id and (_RESTART.match(text) or _KEEP.match(text)):
            amendment_id, self.offers.amendment_id = self.offers.amendment_id, None
            return await self._offer_answered("amendment", amendment_id, bool(_RESTART.match(text)), turn)
        if self.offers.more and (_MORE.match(text) or _NO_MORE.match(text)):
            self.manager.more_taken(self.session_id)
            if _NO_MORE.match(text):
                # Founder W3: "no" to the offer does nothing (the rest is on screen).
                self.offers.more = []
                turn.kind = "more_declined"
                return True
            turn.kind = "more"
            await self._say_more(said, turn)
            return True
        return False

    async def _offer_answered(self, what: str, ref: str, accept: bool, turn: TurnMetric) -> bool:
        """An offer answered by voice goes the way its button does, and the screen is told (founder re-test R8: a
        restart accepted by voice ran, but the canvas was never told and kept showing the old answer)."""
        outcome = self.manager.answer_offer(self.session_id, what, ref, accept)
        if outcome is None:
            return False  # the offer has closed: the words are an ordinary turn
        turn.kind = _ANSWERED[what, accept]
        await self._emit({"type": "turn", "text": turn.text, "outcome": outcome.model_dump(mode="json")})
        await self._say("conversation", outcome.reply, None, turn, keep=True, first=True)
        if accept and outcome.run_id:
            self.offers.more = []
            self._answer(outcome.run_id, turn)
        return True

    async def _team_waits(self, every_s: float = 20.0) -> None:
        """Every wait for the team, for as long as this session lives. B4-fix2 F16: the watch used to start with the
        "team" event of a run and to end with it, so a wait after a reload, or one the team grew into, had none."""
        while True:
            await asyncio.sleep(0.25)
            session = self.manager.sessions.get(self.session_id)
            run = self.manager._running(session) if session is not None else None
            if run is None or run.plan is None or not (run.agent_tasks or session.floor.in_meeting):
                continue
            if self.manager._pending_agreement(run):
                continue  # the team is only proposed: nobody works, she waits for him
            log = WaitLog(run.run_id, self.clock())
            try:
                await self._watch_wait(run, log, every_s)
            except Exception as exc:  # the music is never the reason that a session breaks
                logger.warning("The watch over the team's wait stopped: {}", exc)
            finally:
                await self._music(False, "the team is done")
            log.close(self.clock())

    async def _watch_wait(self, run: Any, log: WaitLog, every_s: float) -> None:
        """B3-fix2 items 1-2 (15 Dec evening: seats said "thinking…" for minutes and nothing was said): while the team
        works in the room and nothing has been heard for `HOLD_FOLLOW_S`, she says who is still working ("The team is
        still working; Leo is nearly done."), at most once every `every_s`. Never over speech or an owner turn.

        F27 and F28 (founder, 31 Dec): a wait of about 10 s, expected or already had, gets the piano by itself, without
        a word; a long one (`LONG_S`) is explained first, once in a meeting; past a minute a short progress line. Never
        on Home without the team, and never a line of hers while an agent makes its answer to him."""
        run_id = run.run_id
        quiet_since = started = self.clock()
        said_at = -every_s
        wait = TeamWait(self.manager.team_seconds)
        log_on: set[str] = set()  # the piano has played in this wait: it comes back soon after a line
        while True:
            await asyncio.sleep(0.25)
            session = self.manager.sessions.get(self.session_id)
            if session is None or self.manager._running(session) is not run:
                return
            now = self.clock()
            left = wait.left((i for i, t in run.agent_tasks.items() if not t.done()), now)
            asked_one = _asked(run)  # one agent, answering him: its seat says "thinking…"; nothing is said over it
            if not session.floor.in_meeting or (asked_one and run_id in self._answers_heard):
                await self._music(False, "no team is at work here")
                log.why_not = "no team was at work in the room"
                quiet_since = now
                continue
            busy = self.speaking() or not self._says.empty() or self._current is not None
            heard = self._hearing or self._owner_speaking()
            if busy or heard or self.quiet:
                why = "someone speaks" if busy else "you speak" if heard else "you asked for quiet"
                await self._music(False, why)
                log.why_not = why
                quiet_since = now
                continue
            if self._turns_running:
                quiet_since = now  # his turn is being answered: `_turn_waits` looks after that wait
                continue
            if self._closing_choice is not None or session.floor.state.value in ("closing", "closed") or session.paused:
                # a question of hers waits for the owner (simulator f125_close_restart: "Shall I write the memo, or
                # keep this open for later?" then "The team is still working"): his answer comes first
                await self._music(False, "the meeting is closing or paused")
                log.why_not = "the meeting is closing or paused"
                quiet_since = now
                continue
            quiet = now - quiet_since
            asked = session.asked is not None or self._moderating is not None
            if asked and quiet < WAIT_S:
                log.why_not = "a question to you was open"
                continue  # he may be thinking about his answer; after this long he is waiting for the team too
            profile = self.meeting.profiles.load()
            agents_turn = bool(asked_one) or self._agent_answer_unsaid(session.floor.talking_to or "")
            meeting = session.floor.meeting or run_id
            if (
                not agents_turn
                and not asked
                and meeting not in self._music_said
                and quiet >= MUSIC_AFTER_S
                and (left > LONG_S or quiet >= LONG_S)
            ):
                # F27: why first, then the piano; once in a meeting, never over an agent's turn (F28)
                self._music_said.add(meeting)
                self._still_said.add(run_id)
                said_at = quiet_since = now
                line = long_wait_line(profile.first_name, profile.music)
                await self._say("conversation", line, run_id, None, keep=True)
                continue
            if not profile.music:
                await self._music(False, "music is off in Settings")
                log.why_not = "music is off in Settings"
            elif not self.music_on and quiet >= (MUSIC_AFTER_S if left > WAIT_S or run_id in log_on else QUIET_S):
                log.played = True
                log_on.add(run_id)
                await self._music(True, f"waiting for the team, {now - started:.0f} s so far")
            elif not self.music_on:
                log.why_not = "a short wait was expected"
            if asked or agents_turn:
                continue
            # the music stands for "still working": a line over it only when the wait is really long
            if quiet < (MUSIC_LINES_S if profile.music else HOLD_FOLLOW_S) or now - said_at < every_s:
                continue
            line = self.manager.work_state(session)
            if not line:
                continue
            said_at = quiet_since = now
            self._still_said.add(run_id)  # this covers the one "Still working on it."
            await self._say("conversation", line, run_id, None, keep=True)

    async def _still_working(self, run_id: str | None) -> None:
        """Founder decision R4: silent while the team works, but for one short line if it takes long."""
        wait = self.config.still_working_s
        if not wait or run_id is None or run_id in self._still_said or run_id in self._still_started:
            return
        self._still_started.add(run_id)
        await asyncio.sleep(wait)
        if run_id in self._still_said:
            return  # B3-fix2: the quiet room's line has been said
        self._still_said.add(run_id)
        run = self.manager.orchestrator.runs.get(run_id)
        session = self.manager.sessions.get(self.session_id)
        working = run is not None and run.task is not None and not run.task.done()
        if working and session is not None and session.run_id == run_id:
            await self._say("conversation", STILL_WORKING, run_id, None)

    async def _say_more(self, text: str, turn: TurnMetric) -> None:
        """The next part on offer, or the one the founder named ("go through the risks"); then the next offer."""
        named = next(
            (s for s in self.offers.more if s.key.rstrip("s") in text.lower() and s.key != "rest"), self.offers.more[0]
        )
        self.offers.more.remove(named)
        for line in named.lines:
            await self._say("answer", line, None, turn)
        if self.offers.more:
            await self._say("answer", self.offers.more[0].offer, None, turn, offer=self.offers.more[0])
        else:
            await self._say("answer", "That's the summary. The rest is on screen.", None, turn)

    def _answer(self, run_id: str, turn: TurnMetric) -> None:
        self._answering += 1
        self._answer_runs.append(run_id)
        self._answers_idle.clear()
        self._spawn(self._answered(run_id, turn))

    async def _answered(self, run_id: str, turn: TurnMetric) -> None:
        try:
            await self._speak_answer(run_id, turn)
        finally:
            self._answer_runs.remove(run_id)
            self._answering -= 1
            if self._answering <= 0:
                self._answers_idle.set()

    def _only_reply(self, item: _Say) -> bool:
        """B4b hardening: her reply to a turn of his that has had no word yet, or the answer of the agent he asked, of
        which nothing has been heard: dropped as a repeat, he gets silence."""
        turn = item.turn
        run = self.manager.orchestrator.runs.get(item.run_id or "")
        if item.lane == "answer" and run is not None and run.solo and item.speaker == _asked(run):
            floor = self.manager.session(self.session_id).floor
            unheard = run.run_id not in self._answers_heard and self._owner_still_waits(run)
            return bool(unheard and floor.may_speak(item.speaker) and not floor.hushed)
        replies = turn is not None and turn is self.current_turn and turn.first_audio_ms is None
        floor = self.manager.session(self.session_id).floor
        return bool(replies and item.speaker == HOST and floor.may_speak(HOST) and not floor.hushed)

    def _figure_again(self, item: _Say) -> bool:
        """B4-fix1 F9 (e): in basic mode a figure asked for is said as it is, never "I covered that earlier: …"."""
        run = self.manager.orchestrator.runs.get(item.run_id) if item.run_id and self.manager.basic_badge else None
        team = run.plan.team if run is not None and run.plan is not None else []
        return item.lane == "answer" and len(team) == 1 and bool(team[0].fast_metric)

    def _early_metric(self, run_id: str) -> str:
        """A one-metric lookup: its spoken line as soon as the routine has the figure, before the run wraps up."""
        run = self.manager.orchestrator.runs.get(run_id)
        plan = run.plan if run is not None else None
        if plan is None or len(plan.team) != 1 or not plan.team[0].fast_metric:
            return ""
        for event in self.manager.bus.history(run_id):
            card = event.data.get("artifact") if event.type == "agent.artifact" else None
            if card and card.get("kind") == "metric_card":
                data = card.get("data") or {}
                if "label" in data and "unit" in data:
                    return metric_lead(
                        str(data["label"]), data.get("value"), str(data["unit"]), str(data.get("metric", ""))
                    )
        return ""

    async def _speak_answer(self, run_id: str, turn: TurnMetric) -> None:
        """The outcome, said short (founder decision B and C): never the on-screen answer read aloud.

        A summary built by code from the run's result: the outcome, the one thing that matters, then an offer of
        more. A metric's own line is said as soon as its routine has the figure; the rest follows the finished run.
        """
        run = self.manager.orchestrator.runs.get(run_id)
        if run is None or run.task is None:
            return
        self.offers.voiced_runs.add(run_id)
        said_early = ""
        agent = _asked(run)  # B1f item 1: the agent asked, even when its run gave no answer of its own
        solo = bool(self.config.spec11 and agent)
        watch = asyncio.ensure_future(self._agent_watch(run, turn)) if solo else None
        first = asyncio.ensure_future(run.deltas.tap().get())  # the canvas reads the queue itself; this is a copy
        try:
            await asyncio.wait({first, run.task}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            first.cancel()
        if not run.task.done():
            said_early = self._early_metric(run_id)
            if said_early:
                if watch is not None:
                    watch.cancel()
                await self._say("answer", said_early, run_id, turn, speaker=agent or HOST)
        try:
            await asyncio.wait({run.task})
        finally:
            if watch is not None:
                watch.cancel()
            if solo and agent:
                await self._seat(agent, None)  # B2 A2: the answer is out (or not coming): the seat's "thinking…" ends
        result = run.result
        if run.task.cancelled() or run.task.exception() is not None or result is None or result.status != "done":
            why = self._why_not_said(run) if solo else ""
            if solo and not why:
                # B1d item 5: an agent asked directly whose answer failed still answers (never silence)
                line = self.manager.own_answer(self.session_id, agent, str(run.message or ""))
                await self._say("answer", line, run_id, turn, speaker=agent)
            elif why:
                self._answers_heard.add(run_id)
                await self._emit({"type": "dropped", "run_id": run_id, "agent": agent, "why": why})
            return  # the lane says it was cancelled, failed or held back
        if run_id in self._stopped or run.cancel_requested:
            return  # founder re-test S1: a run the founder stopped is never summarised
        if self.config.spec11 and getattr(run, "approved", True) is False:
            return  # §11.26 (F99): never "I held the team back because it was not approved."
        session = self.manager.session(self.session_id)
        closed = run_id in session.superseded or session.floor.state.value in ("closing", "closed")
        if self.config.spec11 and getattr(run, "agree", False) and not run.reuse and closed:
            # §11.43 (F125): the meeting was closed while its team worked: nothing of it is said (its findings are on
            # screen); never "Nothing to add" or "Do you agree…?" after "Thank you, everyone.".
            return
        if self.config.spec11 and getattr(run, "agree", False) and not run.reuse:
            elsewhere = self.manager.finished_elsewhere(session, run)
            if elsewhere:
                await self._say("conversation", elsewhere, None, None, keep=True, script=True, final=True)
                return
        why = self._why_not_said(run) if solo else ""
        if why:
            # B1e item 7, B1f item 1 (founder rules): the Advisor chairs. The owner moved on to someone else since she
            # asked (or stopped it, asked it something newer, closed the meeting): an agent never starts unasked with
            # an answer nobody is waiting for (it is on screen). The simulator counts any other drop.
            logger.info("{}'s answer is not said ({}; the floor is {})", agent, why, session.floor.talking_to)
            self._answers_heard.add(run_id)  # B4-fix5 F45: it never comes: her lines do not wait for it (up to 30 s)
            await self._emit({"type": "dropped", "run_id": run_id, "agent": agent, "why": why})
            return
        spoken = summarise(result)
        # M7g-2a: the agent the founder asked for alone answers in its own voice. M7g-2b (founder re-test R5): so does
        # the one agent a decision was agreed with ("No." to "shall I add Market Scout?").
        voice_of = (
            (agent if solo else None) or (boardroom.solo_speaker(result) if self.config.meeting else None) or HOST
        )
        if not solo and run.plan is not None and len(run.plan.team) == 1 and run.plan.team[0].fast_metric:
            # B4-fix1 F9: a figure on Home is hers from first to last (the warning after it came from an empty seat),
            # and the same warning is not said again after every figure
            voice_of = HOST
            spoken.lead = [x for x in spoken.lead if x not in self._warned]
            self._warned.update(x for x in spoken.lead if x.startswith("One warning:"))
        # B1f item 1a: the agent's run gave no answer of its own (the Advisor wrote one for the screen): the agent
        # answers in its own voice from its findings and the record, never the Advisor in its place
        own = solo and not run.solo
        table = [] if own else self._meeting_lines(run, result)
        if table and self.manager.basic_badge:
            await self._say("conversation", basic_mode.LATER, None, None, keep=True)
        if self.config.spec11 and getattr(run, "agree", False) and not run.reuse and not solo:
            # B3 0.9: whose seat shows done (the simulator checks each is heard, or said to be missing)
            await self._emit({"type": "team_done", "run_id": run_id, "done": boardroom.done_agents(result)})
        if table:
            await self._emit(
                {
                    "type": "meeting",
                    "run_id": run_id,
                    "speakers": [x.speaker for x in table],
                    "charter": self._charter(run, result).as_dict(),
                }
            )
        talks_with = session.floor.talking_to
        if table and self.config.spec11 and talks_with not in (None, HOST) and not session.floor.handed:
            # B4-fix6 F46: he is talking with an agent: the team's reports wait as raised hands (D2)
            self._agenda_held = [*self._agenda_held, *self._reports_as_hands(table, run_id)]
            await self._emit_hands()
            self._serve_hands()
            return
        for item in table:
            fixed = (item.speaker == HOST and item.kind in SCRIPTED) or item.kind == "nothing"
            text = item.text if item.speaker == HOST else gate.no_self_intro(item.text, cast_name(item.speaker))
            if not text:
                continue  # B1e item 8: nothing but "<Agent> here." is no line of the agenda
            await self._say(
                "answer",
                text,
                run_id,
                turn,
                speaker=item.speaker,
                spoken=item.spoken,
                script=fixed,
                hand=item.hand,
                gives=item.gives,
                card=item.card,
                kind=item.kind,
            )
        lead = [] if table else list(spoken.lead)
        if own:
            lead = [self.manager.own_answer(self.session_id, agent, str(run.message or ""))]
        elif solo and not table and lead and not self._same_question(run):
            # B1d item 5: a new question gets a new answer, never the agent's findings said again
            lead = self.manager.new_answer(self.session_id, agent, str(run.message or ""), lead)
        body = [x for x in lead if x.strip() != REGULATORY_NOTE]  # fix round 11: "OK." and the note is no answer
        if solo and not table and len(" ".join(body).split()) < SHORT_ANSWER_WORDS:
            # F128: an agent asked directly never answers just "OK.": it answers from its findings and brain, or
            # says what it would need.
            lead = [self.manager.own_answer(self.session_id, agent, run.message)]
        if solo and not table and lead:
            # B2b item 2: a yes/no question gets its verdict first, then the figures behind it, then it stops
            lead = self.manager.straight_answer(self.session_id, agent, str(run.message or ""), lead)
        if solo and not table and room.options_asked(str(run.message or "")) and getattr(run.context, "by_code", ""):
            lead = [run.context.by_code]  # B4-fix5 F44: every option of the meeting, whoever he asked
        if solo and not table and lead and turn is not None and lead[0] != said_early:
            # (B4-fix1 F9 (e): the figure said a moment ago, as soon as it was there, is this very answer)
            # F178: never silence; B1c item 4: "covered earlier" only for the same question asked again
            lead[0] = self.manager.session(self.session_id).floor.asked_again(lead[0], str(run.message or ""))
        for line in lead:
            if voice_of != HOST:
                line = gate.no_self_intro(line, cast_name(voice_of))  # B1e item 8: never re-introduced in an answer
            if line and line != said_early:
                await self._say("answer", line, run_id, turn, speaker=voice_of)
        if self.config.spec11 and not table and not solo and getattr(run, "agree", False) and not run.reuse:
            # B3 0.9: a meeting with no findings round (fewer than two reported): every agent whose seat shows done is
            # heard in the summary's voice, or says itself why it has nothing (B4-fix2 F22: no promise to come back)
            for missing in boardroom.done_agents(result, without_finding=True):
                if missing != voice_of:
                    line = boardroom.nothing_because(next(a for a in result.agents if a.type == missing))
                    await self._say("answer", line, run_id, turn, speaker=missing, kind="missing")
        if solo and agent:
            self._moderate(agent)
            if self.config.spec11 and not table:
                # B2 Part B: an agent at the table with something to add: ✋ (B2b item 1: judged on this answer)
                await self._raise_after(agent, " ".join(lead), str(run.message or ""))
        if run_id != self.manager.session(self.session_id).run_id:
            return  # the founder has moved on to another run: its summary owns the offers
        self.offers.more = spoken.more
        session = self.manager.sessions.get(self.session_id)
        waiting = session is not None and any(q.status in ("queued", "offered") for q in session.queue)
        change = (
            next((a for a in session.amendments.values() if a.status == "offered" and a.run_id == run_id), None)
            if session is not None
            else None
        )
        if change is not None:
            # Founder re-test S4: a change said while the team worked and not yet answered. This answer does not have
            # it, so no offer of more is made: "yes" means the restart, never "go through the risks".
            # Founder re-test T3: one change, one offer. Its offer was said when the founder asked for it; only a
            # change whose offer was never said aloud (typed in the box, or cut off) is asked about here.
            self.offers.amendment_id = change.id
            self.offers.more = []
            # Founder decision 2026-11-15: the summary ends on one short reminder of it.
            reminder = f"{change.id}:reminder"
            if not self._change_out(reminder):
                await self._say("answer", change_reminder(change.text), run_id, turn, change=reminder)
        elif spoken.more and not waiting and not run.solo and not table and not self.config.spec11:
            # §11.23: no "Want me to go through the risks?" after every answer (the owner asks for more).
            # One question at a time: a queued question's offer comes first. §5 (F59): a one-to-one answer never ends
            # on "Want me to go on?"; the owner simply asks the agent the next thing. A meeting ends on its own
            # question (§4: decide, ask more, or park it), so no offer follows it.
            await self._say("answer", spoken.more[0].offer, run_id, turn, offer=spoken.more[0])

    def _meeting_lines(self, run: Any, result: Any) -> list[boardroom.Line]:
        """M7g-2b (brief items 1, 3): a decision with two or more agents is reported at the table. One challenge round
        per decision: a change re-run or a memo of the same decision is not challenged again."""
        if not self.config.meeting or run.reuse or run.solo:
            return []
        frame = getattr(result, "decision_frame", None)
        topic = (getattr(frame, "subject", "") or run.message or "").strip().lower()
        first = topic not in self._challenged
        floor = self.manager.session(self.session_id).floor
        profile = self.meeting.profiles.load()
        build = boardroom.agenda_lines if self.config.spec11 else boardroom.meeting_lines
        lines = build(
            result,
            challenge=first,
            owner=getattr(profile, "first_name", "") or "",
            objective=run.message,
            depth=floor.depth,
            plan=run.plan,
            **({"open_line": False} if self.config.spec11 and run.run_id in self._opened else {}),
        )
        if lines and any(x.kind == "challenge" for x in lines):
            self._challenged.add(topic)
        return boardroom.with_missing(lines, result) if self.config.spec11 else lines

    def _charter(self, run: Any, result: Any) -> boardroom.Charter:
        floor = self.manager.session(self.session_id).floor
        frame = getattr(result, "decision_frame", None)
        return boardroom.charter(run.message, run.plan, frame, floor.depth)

    async def _say(
        self,
        lane: str,
        text: str,
        run_id: str | None,
        turn: TurnMetric | None,
        *,
        keep: bool = False,
        first: bool = False,
        after_reply: bool = False,
        offer: Segment | None = None,
        change: str | None = None,
        speaker: str = HOST,
        spoken: str = "",
        intro: bool = False,
        about: str | None = None,
        script: bool = False,
        hand: str | None = None,
        gives: str | None = None,
        card: dict[str, Any] | None = None,
        kind: str = "",
        seats: list[str] | None = None,
        hold: bool = False,
        final: bool = False,
        hands_round: int = 0,
    ) -> None:
        shown = text.strip()
        if self.config.spec11:
            # §11.31 (F106): speech, never read-out text: no lists, headings, markdown, source tags or internal notes.
            text, spoken = speakable(text), speakable(spoken)
            # (the team's own wait, after his turn is over, is another one: F27's line before the piano is always said)
            waiting_for = turn or (self.current_turn if self._turns_running else None)
            if waiting_for is not None and lane == "conversation" and kind != "still" and is_waiting_line(text):
                # B4-fix5 F45 (founder answer 2; 1 Jan: "What's our burn?" got "One moment." and "On it."): one a wait
                if waiting_for.id in self._waited:
                    return
                self._waited.add(waiting_for.id)
        # Fix round 8: every line, whichever path or model wrote it, passes the one output gate. F155: no
        # acknowledgement in front of a line when the owner has not spoken (it answers no turn of theirs).
        replying = turn is not None or self._owner_spoke
        text = gate.line(text, replying=replying)
        spoken = gate.line(spoken, replying=replying) if spoken else spoken
        if self.manager.basic_badge:  # B4-fix1 F9: nothing is asked while no model answers
            text, spoken = basic_mode.statements(text), basic_mode.statements(spoken)
        card = gate.card(card)
        if self.quiet or not text.strip():
            if turn is not None and not self.speaking() and self._says.empty():
                # F160 (fix round 9): whatever the gate drops, the owner's turn still ends and listening starts.
                await self._set_state("listening" if self.config.mode == "duplex" else "idle")
            return
        if text.strip() in ONCE_A_MEETING:
            # B3-fix2 item 5 (15 Dec evening: "The cloud model is busy" and "We're near our time" each twice): a notice
            # is said once per meeting (once on Home)
            meeting = self.manager.session(self.session_id).floor.meeting or "home"
            if (meeting, text.strip()) in self._notices_said:
                return
            self._notices_said.add((meeting, text.strip()))
        if self.config.spec11 and (intro or speaker != HOST) and self.place != "boardroom":
            await self.go_to_boardroom()
        if turn is not None:
            self._turn_said.add(turn.id)
        if lane == "answer" and run_id is not None and run_id in self._stopped:
            return  # founder re-test S1: nothing of a stopped run's answer is spoken
        if offer is not None and self._offer_out(offer):
            return  # founder re-test S2: each offer is said once
        if lane == "conversation" and extract_figures(text):
            if self.config.spec11:
                # §11.8: no "I've put that on screen" filler: the line is said, its figures rounded the spoken way.
                spoken = spoken_text(spoken or text, self._currency())
            else:
                text, spoken = ON_SCREEN, ""  # the conversation lane never speaks a number; the screen has it
        waiting = _drain(self._says)
        if lane == "answer":
            # The outcome has begun: older narration still waiting to be spoken is out of date.
            waiting = [s for s in waiting if s.lane == "answer" or s.keep]
        item = _Say(
            lane,
            text,
            run_id,
            turn,
            self.epoch,
            keep or lane == "answer",
            offer,
            change,
            speaker,
            spoken,
            intro,
            about,
            script,
            hand,
            gives,
            card,
            kind,
            seats=seats,
            hold=hold,
            final=final,
            shown=shown,
            hands_round=hands_round,
        )
        new = [item]
        if self.config.spec11 and not self._model_noticed and lane == "conversation" and speaker == HOST and not intro:
            # §11.1: once per session the Advisor says which model is in use. §11.14 (F78): her first line of the
            # session greets the owner by name, and the notice follows it as a short second sentence.
            # §11.38 (F130): when her first line is the reply to the owner's question, no "Hello." and no notice stand
            # in for the reply: the reply comes first, and the notice is added to her first line that asks nothing.
            if turn is None and self.manager.session(self.session_id).floor.in_meeting and self._owner_spoke:
                pass  # B4-fix6 F42: "Hello, Sreedhar." is no line for the middle of a meeting, after George's answer
            elif turn is None:
                self._model_noticed = True
                new = self._greeting_first(item)
            elif "?" not in text and not _asks_owner(item):
                self._model_noticed = True
                notice = dataclasses.replace(
                    item, text=self.model_notice(), spoken="", offer=None, change=None, shown="", final=True
                )
                new = [item, notice]
        elif (
            self.config.spec11
            and not self._cap_noticed
            and lane == "conversation"
            and speaker == HOST
            and not intro
            and "?" not in text
            and callable(getattr(self.manager.orchestrator.router, "cloud_capped", None))
            and self.manager.orchestrator.router.cloud_capped()
        ):
            # B3-fix2 item 22: the cap reached during the session is said once, after her next line that asks nothing
            self._cap_noticed = True
            new = [
                item,
                dataclasses.replace(item, text=CAP_LOCAL, spoken="", offer=None, change=None, shown="", final=False),
            ]
        # A reply to what the founder just said comes before narration that was waiting for them to finish.
        ahead = 0  # `after_reply`: behind the lines of this same turn at the head of the queue, before all the others
        if after_reply:
            ahead = next((i for i, s in enumerate(waiting) if s.turn is not turn), len(waiting))
        for s in [*waiting[:ahead], *new, *waiting[ahead:]] if first or after_reply else [*waiting, *new]:
            self._says.put_nowait(s)

    async def _speaker(self) -> None:
        while not self._closed:
            self._taken = None
            item = await self._says.get()
            self._taken = item  # B4-fix4 F38: a line being worded is on its way: the floor is not empty
            if not self._floor.is_set() and not (item.hold and not self._owner_speaking()):
                # Never start a line while the founder is speaking or being understood (B1c: the holding line is
                # said while the turn is being worked out, never while the owner is still speaking). It goes back to
                # the head of the queue, so the reply to what they are saying can still be put in front of it.
                for s in [item, *_drain(self._says)]:
                    self._says.put_nowait(s)
                if await self._floor_free():
                    continue
                item = self._says.get_nowait()  # waited long enough: speak
            if item.epoch != self.epoch or self.quiet or self._dropped(item) or self._stale(item):
                if self.state == "speaking":  # B4-fix6: it was still queued when the last line ended: idle comes now
                    self._taken = None
                    self._spawn(self._idle_after(self.speaking_until, self.epoch))
                continue
            if self.config.spec11 and self._waits_for_owner(item):
                # §11.42: the room waits for the owner's answer; a reply to a newer turn can still go in front.
                for s in [item, *_drain(self._says)]:
                    self._says.put_nowait(s)
                await asyncio.sleep(0.05)
                continue
            if self.config.spec11 and self._advisor_waits(item):
                # B3-fix item 7 (15 Dec): the Advisor never speaks while an agent holds the floor and its answer is
                # still being made: her line waits; anything else queued (the agent's answer) goes first
                waiting = [item, *_drain(self._says)]
                ready = next((s for s in waiting if not self._advisor_waits(s)), None)
                for s in waiting:
                    if s is not ready:
                        self._says.put_nowait(s)
                if ready is None:
                    await asyncio.sleep(0.05)
                    continue
                item = ready
                if item.epoch != self.epoch or self.quiet or self._dropped(item) or self._stale(item):
                    continue
            if self.manager.basic_badge and item.kind in AGENDA_KINDS and item.lane == "answer":
                self._agenda_held.append(item)  # B4-fix1 F9: no meeting flow in basic mode: it waits for the model
                continue
            if self._before_reply(item):
                # §11.42 (Windows CI): an agenda line queued once the owner's turn had begun (or resumed before the
                # reply was said) waits with the held agenda until the owner has been answered.
                self._agenda_held.append(item)
                turn = self.current_turn
                if self._release is None or self._release.done() or self._release_turn is not turn:
                    self._release, self._release_turn = self._spawn(self._release_after(turn)), turn
                continue
            spoken = for_speech(item.spoken or item.text)
            if not spoken:
                continue
            # §5 "nothing ever loops": the floor decides whether the line may be said (never the same line twice in
            # a row; a word-for-word repeat of an earlier answer becomes "I covered that earlier: …"; once the
            # meeting is CLOSED no agent speaks).
            # "Covered earlier" is for a question asked again of one agent (a one-to-one answer); a restarted or
            # re-run summary is said in full.
            run = self.manager.orchestrator.runs.get(item.run_id) if item.run_id else None
            answer = item.lane == "answer" and not item.script and not item.intro and bool(getattr(run, "solo", None))
            question = str(getattr(run, "message", "") or "") if answer else ""  # B1c item 4: the question answered
            if self.config.spec11 and item.kind == "call" and not await self._call_answered(item):
                logger.info("Voice: {!r} is not said: no answer to it follows", item.text)
                continue
            # (a report's text on screen keeps its exact figures: it is said in its own rounded words)
            exact = item.kind in ("report", "hand_report")
            checked = self.manager.right_names(self.session_id, item.speaker, item.text, exact=exact)
            if checked != item.text:  # B4-fix3 F22: no member of the team denied, no point given to the wrong one
                if not checked:
                    continue
                item = dataclasses.replace(item, text=checked, spoken="")
                spoken = for_speech(checked)
            allowed = self.manager.session(self.session_id).floor.guard(
                item.speaker,
                item.text,
                answer=answer,
                question=question,
                asked=item.kind == "record" or self._figure_again(item),
            )
            if allowed is None and self._only_reply(item):
                floor = self.manager.session(self.session_id).floor
                allowed = floor.guard(item.speaker, once_more(item.text), asked=True)
            if allowed is None:
                if answer and item.run_id:
                    self._answers_heard.add(item.run_id)  # nothing of it comes: nobody waits for it (30 s of piano)
                continue
            if allowed != item.text:
                item = dataclasses.replace(item, text=allowed, spoken="")
                spoken = for_speech(allowed)
            if self.config.spec11 and not self._hand_check(item):
                continue
            speech = self.manager.speech
            by_rule = item.turn is not None and getattr(item.turn, "id", item.turn) in self._rule_turns
            fixed = item.spoken or by_rule or item.final or item.hold  # F45: a holding line never waits for a model
            if speech is not None and item.lane != "answer" and not fixed:
                # §12.12: said in the moment, from the style guide (fixed lines and agents' own findings as they are)
                who = "the Advisor" if item.speaker == HOST else self.meeting.cast.get(item.speaker).name
                words = await speech.render(item.text, speaker=who)
                replying = item.turn is not None or self._owner_spoke
                words = gate.line(words, replying=replying) or item.text  # fix round 8: the gate
                if words != item.text:
                    item = dataclasses.replace(item, words=words)
                    spoken = for_speech(words)
            if self.config.spec11 and item.speaker != HOST and not item.script and not item.intro:
                # B3-fix2 item 15 (15 Dec: George on the local model, "about one and a half months … about two weeks";
                # his card said -0.79 months): every figure an agent says is one the engine computed for this run
                known = self.manager.engine_values(self.session_id, item.run_id)
                said = item.words or item.text
                kept = spoken_figures.backed(said, known, item.speaker)
                if kept != said.strip():
                    if not kept and item.turn is None:
                        continue
                    kept = kept or FIGURES_ON_CARD  # an owner turn still gets its answer
                    item = dataclasses.replace(item, text=kept, words="", spoken="")
                    spoken = for_speech(kept)
            agreed_go = item.speaker == HOST and bool(self._go_ok) and item.text == self._go_ok
            if agreed_go:
                self._go_ok = ""  # G36: said once
            elif self._meeting_open_here() and BOARDROOM_GO.search(item.words or item.text):
                # F168, F174 (fix round 11): in the boardroom with the meeting open (its team seated, whether or not
                # the agenda has begun), no line of any speaker says to go to the boardroom.
                said = item.words or item.text
                kept = " ".join(x for x in re.split(r"(?<=[.!?])\s+", said) if x and not BOARDROOM_GO.search(x))
                if kept != said.strip():
                    if not kept and item.turn is None:
                        continue
                    kept = kept or WE_ARE_THERE  # an owner turn still gets its answer
                    item = dataclasses.replace(item, text=kept, words="", spoken="")
                    spoken = for_speech(kept)
            # §11.20, §11.24: what is said goes on the meeting record and into its transcript.
            if not item.intro:  # the introductions are not part of the meeting's talk
                self.manager.note_said(self.session_id, item.speaker, item.words or item.text, item.run_id, item.kind)
            self._current = item
            if item.intro and item.speaker == HOST and item.text.startswith(BRING_IN):
                self._leads_begun.add((item.run_id, item.text))
            try:
                await self._speak(item, spoken)
            finally:
                self._current = None

    async def _call_answered(self, call: _Say) -> bool:
        """B4-fix1 F13 (founder, 26 Dec: "Librarian, what do we know?" and nobody answered): she calls on a member only
        when that member's line comes next and will be said."""
        floor = self.manager.session(self.session_id).floor
        for _ in range(20):
            queued = [s for s in self._says._queue if s.run_id == call.run_id and s.lane == call.lane]  # type: ignore[attr-defined]
            if queued:
                answer = queued[0]
                return (
                    answer.speaker != HOST and not self._dropped(answer) and floor.may_say(answer.speaker, answer.text)
                )
            await asyncio.sleep(0.05)  # it is being queued
            if call.epoch != self.epoch:
                return False
        return False

    def _advisor_waits(self, item: _Say) -> bool:
        """B3-fix item 7: a line of hers that is no reply to the owner, while the agent holding the floor is still
        making its answer to him. At most `ADVISOR_WAIT_S`: then she may speak (the room is never silent for ever)."""
        if item.speaker != HOST or item.intro:
            return False
        session = self.manager.session(self.session_id)
        agent = session.floor.talking_to
        if agent in (None, HOST) or not self._agent_answer_unsaid(agent):
            self._advisor_held.clear()
            return False
        if item.turn is not None and item.turn is self.current_turn and not item.hold:
            return False  # her reply to what the owner just said to her
        since = self._advisor_held.setdefault(id(item), self.clock())
        return self.clock() - since < ADVISOR_WAIT_S

    def _agent_answer_unsaid(self, agent: str) -> bool:
        """B3-fix item 7: the answer of the agent holding the floor to the owner is still being made, or made and not
        yet begun to be said."""
        if self._agent_answer_coming(agent):
            return True
        session = self.manager.session(self.session_id)
        runs = [r for r in self.manager.orchestrator.runs.values() if _asked(r) == agent and r.message]
        latest = runs[-1] if runs else None
        if latest is None or latest.run_id in self._answers_heard or latest.run_id in session.superseded:
            return False
        return latest.run_id in self.offers.voiced_runs and not getattr(latest, "cancel_requested", False)

    def _hand_check(self, item: _Say) -> bool:
        """F147 (9 Dec): "<Agent>, you had a point?" is said only when that agent's hand actually went up (the line
        that raises it was said, not dropped); otherwise neither it nor that agent's "add" is said."""
        if item.gives and item.hand != item.gives:
            if item.gives not in self._hands_said:
                self._skip_add = item.gives
                logger.info("Voice: no hand went up for {}: its 'you had a point?' is not said", item.gives)
                return False
            self._hands_said.discard(item.gives)
            return True
        if item.kind == "add" and self._skip_add is not None and item.speaker == self._skip_add:
            self._skip_add = None
            return False
        if item.hand:
            self._hands_said.add(item.hand)
        return True

    def _check_in_out(self) -> _Say | None:
        """B4-fix1 F12 (simulator b1e_room): "We've used about … so far. Shall I continue?" when it is being heard, or
        waits to be said: the owner spoke in the same moment, so it is also the answer to that turn."""
        waiting = _drain(self._says)
        for s in waiting:
            self._says.put_nowait(s)
        out = [s for end, s in self._playing if end > self.clock()] + [s for s in (self._current, *waiting) if s]
        return next((s for s in out if s.epoch == self.epoch and COST_CHECK_IN.match(s.text)), None)

    def _dropped(self, item: _Say) -> bool:
        """A line that must not be said after all: the answer of a run the founder stopped (S1), or an offer that
        has already been said (S2)."""
        if item.lane == "answer" and item.run_id is not None and item.run_id in self._stopped:
            return True
        if item.kind in HAND_KINDS and item.hands_round != self._hands_no:
            return True  # B4-fix6 D2: he spoke meanwhile: that round was withdrawn
        run = self.manager.orchestrator.runs.get(item.run_id or "") if self.config.spec11 else None
        here = self.manager.session(self.session_id)
        if run is not None and run.agree and not run.reuse and self.manager.finished_elsewhere(here, run):
            # B4b hardening: he opened another discussion while this one's team was being introduced: its
            # introductions and its "Our objective: …" are not said in there
            return True
        if item.turn is None and COST_CHECK_IN.match(item.text) and self.clock() - self._check_in_again < 3.0:
            return True  # B4-fix1 F12: his turn came first and has just been answered with this same question
        return item.offer is not None and any(s is item.offer for s in self._offers_said)

    async def _speak(self, item: _Say, spoken: str) -> None:
        announced = False
        for chunk in speech_chunks(spoken):
            started = self.clock()
            try:
                audio = await asyncio.to_thread(self.tts.synthesize, chunk, self.meeting.cast.voice(item.speaker))
            except Exception as exc:
                logger.warning("TTS failed: {}", exc)
                await self._emit({"type": "error", "message": f"speech failed: {exc}"})
                break
            await self._floor_free()
            async with self._sending:  # never mixed with a holding line from memory
                if item.epoch != self.epoch or self.quiet or (not announced and self._dropped(item)):
                    break  # interrupted, or stopped, while it was being made
                if not announced:
                    announced = True
                    await self._first_audio(item, started)
                await self._set_state("speaking")
                await self._play(audio, item.epoch)
                if item.epoch == self.epoch:
                    self._played(item)

    def _played(self, item: _Say) -> None:
        """Records a chunk that went out. Only lines already heard are forgotten: a fixed-size list dropped the
        line still playing once many chunks were sent ahead, and the app lost who was mid-point."""
        self._playing.append((self.speaking_until, item))
        line = item.spoken or item.text
        if self._own_words and self._own_words[-1][1] == line:
            # B3-fix item 1: "just said" counts from the end of the line's audio, so a long line stays its own echo
            self._own_words[-1] = (max(self._own_words[-1][0], self.speaking_until), line)
        now = self.clock()
        while len(self._playing) > PLAYING_KEEP and self._playing[0][0] <= now:
            self._playing.popleft()

    async def _floor_free(self) -> bool:
        """Waits until the founder has finished and been answered. False: still not free after `FLOOR_WAIT_S`."""
        if self._floor.is_set():
            return True
        # Not `asyncio.wait_for`: on Python 3.11 it swallows a cancellation that lands as the wait completes, and the
        # speaker then outlives `close()`.
        try:
            async with asyncio.timeout(FLOOR_WAIT_S):
                await self._floor.wait()
        except TimeoutError:
            return False
        return True

    async def _first_audio(self, item: _Say, started: float) -> None:
        now = self.clock()
        if not item.hold and not item.intro and item.text.strip() not in gate.line(self._arriving_in_room):
            # B4-fix6 F28: somebody speaks in the room (B4-fix7: the introductions are still the way in)
            self._arriving_in_room = ""
        if item.turn is not None and not (item.hold or is_waiting_line(item.text) or is_hold(item.text)):
            self._replied.add(item.turn.id)
        if item.offer is not None:
            self._offers_said.append(item.offer)
        if item.change is not None:
            self._changes_said.add(item.change)
        self._own_words.append((now, item.spoken or item.text))
        if item.lane == "answer" and item.run_id is not None:
            self._answers_heard.add(item.run_id)  # B3-fix item 7
        self._last_played, self._played_at_turn = item, self._turns_taken
        turn = item.turn
        if turn is not None:
            end_t = self._ends.get(turn.id, now)
            if turn.first_audio_ms is None:
                turn.first_audio_ms = (now - end_t) * 1000
                turn.first_audio_lane = item.lane
                turn.tts_first_ms = (now - started) * 1000
            if item.lane == "answer" and turn.first_answer_audio_ms is None:
                turn.first_answer_audio_ms = (now - end_t) * 1000
            await self._emit({"type": "metrics", "turn": turn.as_dict()})
        voice = self.meeting.cast.get(item.speaker)
        starts_in = max(0.0, self.speaking_until - now)
        if self.config.spec11 and item.lane == "answer" and item.run_id and item.text == boardroom.CONCUR_ASK:
            # §11.6: the agenda stops at "Do you agree with the findings…?" and waits for the owner's answer, from
            # the moment the question is said (a question asked during the findings is not the answer to it).
            self.manager.session(self.session_id).floor.wait_for_owner(item.run_id, "concur")
            self._concur_heard_at[item.run_id] = now + starts_in  # when the owner starts to hear it
        if self.config.spec11 and item.run_id and item.text == boardroom.DECIDE_ASK:
            self.manager.decide_asked(self.session_id, item.run_id)  # the owner's next turn may decide
        if self.config.spec11 and item.kind in ("open", "call") and item.run_id:
            self._agenda_heard = item.run_id
        if item.kind == "open" and item.run_id:
            self._opening_heard_at.setdefault(item.run_id, now + starts_in)
        if self.config.spec11 and _asks_owner(item):
            # §11.42: a question to the owner: the room waits for the answer (from when its audio ends)
            ends = self.speaking_until + len((item.spoken or item.text).split()) * 0.35
            self._owner_asked = (max(ends, now), self._turns_taken)
        if item.hand or item.gives:
            # §11.4, §11.5: the hand goes up (or is given the floor) when the line is heard, not when it is made.
            self._heard_at.append(asyncio.get_running_loop().call_later(starts_in, self._hands_heard, item))
        seats = item.seats
        # a team's report answers no single sentence: its run began at the question, he agreed to it two turns later
        team = bool(getattr(self.manager.orchestrator.runs.get(item.run_id or ""), "agree", False))
        if item.intro and seats is not None:
            # B1b (item 5): an introduction line sent once its introduction is over (the meeting's roster is in the
            # record; on a slow machine the line goes out after it) carries the record's seats, never the faces as
            # they stood when the line was queued
            step, state = self.manager.turn_step, self.manager.session(self.session_id)
            now_seated = step.seats(state)  # a meeting's roster in the record ends the introduction's own table
            if self.session_id not in step.intros:
                seats = now_seated
        await self._emit(
            {
                "type": "say",
                # §11.4: the audio of the lines before it is still playing; the face lights up when this one is heard
                "starts_in_ms": round(starts_in * 1000),
                "hand": item.hand,
                "gives": item.gives,
                "lane": item.lane,
                "text": item.words or item.text,
                **({"shown": item.shown} if item.shown not in ("", item.words or item.text) else {}),  # F12
                "run_id": item.run_id,
                **({"turn": item.turn.id} if item.turn is not None and not team else {}),
                # M7g-1: the caption names the speaker; an introduction lights up the face it is about.
                "speaker": item.speaker,
                "name": voice.name,
                "intro": item.intro,
                "kind": item.kind,
                "about": item.about or (item.speaker if item.intro and item.speaker != HOST else None),
                # §11.18: the presenter card, shown beside the speaker's face while this line is heard
                **({"card": item.card} if item.card else {}),
                # B1 (part 8 d): the seat of an agent joining the table shows as its announcement is heard
                **({"seats": seats} if seats is not None else {}),
            }
        )

    async def _play(self, audio: np.ndarray, epoch: int) -> None:
        now = self.clock()
        pcm = float_to_pcm16(audio)
        step = CHUNK_SAMPLES * 2
        for i in range(0, len(pcm), step):
            if epoch != self.epoch:
                return
            await self._emit(pcm[i : i + step])
        self.speaking_until = max(self.speaking_until, now) + audio.size / OUT_RATE
        self._audio_end = self.speaking_until
        self._spawn(self._idle_after(self.speaking_until, epoch))

    async def _idle_after(self, until: float, epoch: int) -> None:
        # B4-fix6: a sleep can end a hair early (up to 16 ms on Windows): looked at once, the screen then said
        # "speaking" for good after her last line
        while self.clock() < until:
            await asyncio.sleep(max(0.005, until - self.clock()))
        if (
            epoch == self.epoch
            and self.paused_at is None
            and self.clock() >= self.speaking_until
            and self._says.empty()
        ):
            await self._set_state("listening" if self.config.mode == "duplex" else "idle")

    # ------------------------------------------------------------------------------------------------ the meeting
    def _idle_state(self) -> str:
        return "listening" if self.config.mode == "duplex" else "idle"

    async def _skip(self) -> None:
        """M7g-1: skip the line being said. What was waiting after it is still said; the team works on."""
        was_speaking = self.speaking() or self._current is not None
        cut = await self._interrupt("skip")
        self._cut = (0.0, [])
        waiting = cut[1:] if was_speaking else cut  # the first is the line being heard: that one goes
        heard = cut[0] if was_speaking and cut else None
        if self.config.spec11 and heard is not None and not heard.intro:
            # §11.40 (F115): one press silences that speaker: the rest of its lines go too, and a one-to-one answer of
            # its still being prepared is never said. Other speakers' lines (and the agenda's) stay.
            waiting = [w for w in waiting if w.speaker != heard.speaker or w.intro]
            run = self.manager.orchestrator.runs.get(heard.run_id) if heard.run_id else None
            if heard.lane == "answer" and run is not None and getattr(run, "solo", None) == heard.speaker:
                self._stopped.add(run.run_id)
        for s in waiting:
            s.epoch = self.epoch
            self._says.put_nowait(s)
        if was_speaking and not waiting and not self.ptt_active:
            await self._set_state(self._idle_state())

    def _in_meeting(self) -> bool:
        return bool(self.manager.session(self.session_id).floor.in_meeting)

    async def _raise_hand(self, by: str, *, paused: bool = False, seq: int | None = None) -> None:
        """§11.35 (F110): the owner raises a hand (✋ on the owner's place). The speaker finishes the line being heard,
        then the Advisor gives the owner the floor ahead of any agent's raised hand ("Sreedhar, you have your hand
        up. Go ahead."); what was waiting is said after the owner has been answered, as after a Join in."""
        if self._hand_timer is not None:
            return  # already up
        await self._emit({"type": "hand", "up": True, "by": by})
        busy = self.speaking() or self._current is not None or not self._says.empty()
        if not busy:
            await self._give_owner_hand(by)
            return
        now = self.paused_at if paused and self.paused_at is not None else self.clock()
        ends = [end for end, s in self._playing if end > now and s.epoch == self.epoch]
        wait = min(min(ends) - now, HAND_WAIT_MAX_S) if ends else 0.0
        if paused:
            await self._resume(seq)  # the line carries on to its end
        self._hand_timer = self._spawn(self._hand_wait(wait, by))

    async def _hand_wait(self, wait: float, by: str) -> None:
        if wait > 0:
            await asyncio.sleep(wait)
        self._hand_timer = None
        await self._give_owner_hand(by)

    async def _give_owner_hand(self, by: str) -> None:
        await self._join_in(by, ack=hand_ack(self.meeting.profiles.load()))
        await self._emit({"type": "hand", "up": False, "by": by})

    async def _join_in(self, by: str, ack: Line | None = None) -> None:
        """M7g-1 (brief item 5): the member asks for the floor. The speaker stops politely, the Advisor gives the
        floor ("Yes, Sreedhar, go ahead."), and what was cut off is said again once the member has been answered.
        The team's research and number work are never touched."""
        if self._hand_timer is not None and ack is None:
            self._hand_timer.cancel()  # Join in wins over a raised hand: the floor is given at once
            self._hand_timer = None
            await self._emit({"type": "hand", "up": False, "by": by})
        if self._naming is not None:
            # M7g-2a (F44): she is waiting for the member's name. Join in only quietens her and listens: there is no
            # "go ahead" and nothing to resume, and the answer still counts as the name.
            if self.speaking() or self._current is not None:
                await self._interrupt("join_in")
            await self._emit({"type": "join_in", "by": by, "resume": 0, "naming": True})
            return
        if self.speaking() or self._current is not None or not self._says.empty():
            await self._interrupt("join_in")
        at, cut = self._cut
        resume = cut if self.clock() - at <= CUT_KEEP_S else []
        self._cut = (0.0, [])
        # Lines of a run the member stopped, and the Advisor's own "go ahead", are never resumed.
        resume = [s for s in resume if not self._dropped(s) and s.text not in self._acks_given]
        self._joined = [*(self._joined or []), *resume]
        line = ack or join_ack(self.meeting.profiles.load())
        self._acks_given.add(line.text)
        await self._say("conversation", line.text, None, None, keep=True, first=True, spoken=line.spoken)
        await self._emit({"type": "join_in", "by": by, "resume": len(self._joined)})
        if self._join_timer is not None:
            self._join_timer.cancel()
        self._join_timer = self._spawn(self._join_wait())

    async def _join_wait(self) -> None:
        """Join in with nothing said: the speaker carries on after a while."""
        await asyncio.sleep(JOIN_WAIT_S)
        # The member is speaking, or being answered: their turn resumes it. Bounded, like the speaker's own wait.
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(FLOOR_WAIT_S):
                await self._floor.wait()
        if self._joined is not None:
            self._join_timer = None
            await self._resume_joined()

    async def _resume_joined(self) -> None:
        items, self._joined = self._joined or [], None
        if self._join_timer is not None and self._join_timer is not asyncio.current_task():
            self._join_timer.cancel()
        self._join_timer = None
        first = True
        for s in items:
            if self._dropped(s) or self._stale(s):
                continue  # (never said, so never the line that carries "As I was saying, ")
            s.epoch = self.epoch
            if first:
                s.text = f"{RESUME}{s.text}"
                s.spoken = f"{RESUME}{s.spoken}" if s.spoken else ""
                first = False
            self._says.put_nowait(s)

    async def _skip_intro(self) -> None:
        """M7g-1: "Skip intro". The introduction's lines go; anything else waiting is still said."""
        heard = self.speaking() or self._current is not None
        cut = await self._interrupt("skip") if heard else [s for s in _drain(self._says) if s.epoch == self.epoch]
        self._cut = (0.0, [])
        for s in [s for s in cut if not s.intro]:
            s.epoch = self.epoch
            self._says.put_nowait(s)
        # M7g-2b (F47): who the introduction had not reached yet, for "Continue the intros".
        left = [s.about or s.speaker for s in cut if s.intro and (s.about or s.speaker != HOST)]
        self._intro_left = list(dict.fromkeys(a for a in left if a and a != HOST))
        self._intro_run = next((s.run_id for s in cut if s.intro), self._intro_run)
        await self._emit({"type": "intro_skipped", "left": self._intro_left})

    async def _continue_intros(self, turn: TurnMetric | None) -> None:
        """M7g-2b (F47): "Continue the intros" / "introduce the rest of the team": the agents a skipped introduction
        did not reach. With nobody left, the whole team again ("From the beginning")."""
        # Pressed right after Skip intro, the cut line may still be winding down (slow machines): give it a moment.
        for _ in range(100):
            if not self._intro_playing():
                break
            await asyncio.sleep(0.02)
        else:
            return
        left, self._intro_left = self._intro_left, []
        if not left:
            await self._meet_team(turn)
            return
        lead = "Let me introduce the rest of the team."
        await self._introduce(left, self._intro_run, full=True, turn=turn, lead=lead)

    async def _introduce(
        self,
        team: list[str],
        run_id: str | None,
        *,
        topic: str = "",
        approval: bool = False,
        full: bool = False,
        turn: TurnMetric | None = None,
        lead: str = "",
    ) -> None:
        """M7g-1 (brief item 3): the team joins one by one. The Advisor introduces each agent in one line and the
        agent says one line in its own voice; after the first time in this workspace, an agent says only its name.
        These lines are narration: the team is already working, and an answer that is ready drops what is left."""
        cast = self.meeting.cast
        seats = [a for a in dict.fromkeys(team) if a and a not in (HOST, "planner", "verifier")][:8]
        turn = turn or self.current_turn
        if len(seats) < 2 and not full:
            if approval:
                await self._say("conversation", APPROVAL_ASK, run_id, turn, keep=True)
            return
        profile = self.meeting.profiles.load()
        known = set(profile.introduced)
        if not full and self._straight_in():
            # B3-fix2 item 11: "jump straight into the analysis": no introductions; the faces take their seats
            state = self.manager.session(self.session_id)
            for agent in seats:
                self.manager.turn_step.event(state, "introduced", agent=agent)
            await self._emit({"type": "meet", "team": seats, "run_id": run_id})
            if approval:
                await self._say("conversation", APPROVAL_ASK, run_id, turn, keep=True)
            return
        lead = lead or (f"{BRING_IN} on {topic}." if topic else f"{BRING_IN}.")
        self._intro_left = []
        # B1b (part 3): the faces are the record's seats: the team being introduced is the record's table, and each
        # face takes its seat with the first line of its own introduction (the screen has no intro seating of its own)
        state = self.manager.session(self.session_id)
        table = self.manager.turn_step.introducing(state, seats)
        # (B4-fix6 F28: as written: the first line in the room does not wait for a model)
        before = [a for a in table if a not in seats]
        await self._say("conversation", lead, run_id, turn, intro=True, seats=before, final=True)
        for i, agent in enumerate(seats):
            voice = cast.get(agent)
            joined = [a for a in table if a not in seats] + seats[: i + 1]
            self.manager.turn_step.event(state, "introduced", agent=agent)
            if full or agent not in known:
                # (B4-fix7 F28: as written too: while the team works, the model takes seconds over each of them)
                await self._say(
                    "conversation", voice.intro, run_id, turn, intro=True, about=agent, seats=joined, final=True
                )
                await self._say("conversation", voice.hello, run_id, turn, intro=True, speaker=agent, final=True)
            else:
                # B3-fix2 item 11 (15 Dec: "Financial Analyst here." / "Librarian here."): the B2 names
                name = f"{first_name(agent) or voice.name}, {meet_the(voice.name)}."
                await self._say("conversation", name, run_id, turn, intro=True, speaker=agent, seats=joined, final=True)
        if any(a not in known for a in seats):
            self.meeting.profiles.update(introduced=sorted(known | set(seats)))
        await self._emit({"type": "meet", "team": seats, "run_id": run_id})
        if approval:
            await self._say("conversation", APPROVAL_ASK, run_id, turn, keep=True)

    def _straight_in(self) -> bool:
        """B3-fix2 item 11: the owner asked to skip the introductions ("jump straight into the analysis") in one of
        their last turns."""
        state = self.manager.session(self.session_id)
        said = [t.text for t in state.local.recent() if t.role == "founder"][-6:]
        return any(STRAIGHT_IN.search(t) for t in said)

    async def _open_now(self, run_id: str | None) -> None:
        """B2b item 3 (14 Dec): the start in the boardroom was silent: the Advisor's opening ("Our objective: … Let's
        hear from each of you.") came only with the finished run. Now, right after the introductions, she opens the
        discussion while the team still works (the agreed team started on the owner's yes); the agenda then begins
        with the findings (`_meeting_lines` leaves its own opening out). A run already finished keeps its agenda."""
        if not (self.config.spec11 and self.config.meeting) or run_id is None:
            return
        run = self.manager.orchestrator.runs.get(run_id)
        if run is None or not getattr(run, "agree", False) or run.plan is None or run.reuse:
            return
        if run.task is None or run.task.done() or run_id in self._opened:
            return
        floor = self.manager.session(self.session_id).floor
        profile = self.meeting.profiles.load()
        frame = getattr(run.plan, "frame", None)
        line = boardroom.charter(run.message, run.plan, frame, floor.depth).opening(
            getattr(profile, "first_name", "") or ""
        )
        self._opened.add(run_id)
        # on the conversation lane, kept: an answer-lane line would drop the introductions still waiting to be said
        await self._say("conversation", line, run_id, self.current_turn, keep=True, script=True, kind="open")

    async def _meet_team(self, turn: TurnMetric | None) -> None:
        """ "Meet the team (again)": the full introduction of the team at the table, or of the first advisors when no
        decision is open."""
        if self._intro_playing():
            return  # M7g-2a (F48): "Meet the team" while an introduction plays never starts a second copy
        session = self.manager.sessions.get(self.session_id)
        run = self.manager.orchestrator.runs.get(session.run_id) if session and session.run_id else None
        plan = run.plan if run is not None else None
        team = [m.type for m in plan.team] if plan is not None and len(plan.team) >= 2 else ROSTER
        await self._introduce(team, run.run_id if run is not None else None, full=True, turn=turn)

    async def _talk_opening(self, agent: str | None, turn: TurnMetric | None, opening: str = "") -> None:
        """M7g-2a (brief item 3): the agent the founder asked for opens in its own role and voice, after the Advisor's
        "Sure, here's the Financial Analyst." (the code review found the opening could come first). §11.36: a member
        who has just joined the table says only its one line ("Prioritiser here.")."""
        if agent and agent != HOST and agent != "advisor":
            await self._say("conversation", opening or talk_opening(agent), None, turn, keep=True, speaker=agent)

    def _took_a_turn(self) -> bool:
        return self.manager.session(self.session_id).situation.turn > 0

    def _intro_playing(self) -> bool:
        """An introduction is being said or waits to be said."""
        if self._current is not None and self._current.intro:
            return True
        waiting = _drain(self._says)
        for s in waiting:
            self._says.put_nowait(s)
        return any(s.intro and s.epoch == self.epoch for s in waiting)

    async def go_to_boardroom(self) -> None:
        """§11.25: the app moves to the boardroom (before any introduction or agent line)."""
        self.place = "boardroom"
        await self._emit({"type": "go_to", "place": "boardroom"})

    async def _greet(self, hour: int, place: str = "home", *, sound: bool = True) -> None:
        """M7g-1 (brief items 1, 2): entering the Boardroom with nothing open. Once per conversation.

        B4b (A9): `sound` False: the browser blocks sound until the first tap. The line is shown and nothing is said;
        the browser asks again on that tap, and she says it then, once. "Greeted" is set when it starts to play
        (`opening_played`), so a line the browser never played is not lost. Not said if he spoke or left Home first."""
        self._hour = hour
        with contextlib.suppress(TimeoutError):  # B4-fix1 F9: no question in the greeting with no model to follow it
            await asyncio.wait_for(self.manager.no_model(), 2.5)
        if place != "home" or self.session_id in self.meeting.greeted or self.meeting.opened:
            return  # B3-fix item 16: once per app start, on Home only (never on the Decisions page or a new socket)
        if self._opening_said or (self._shown_opening is not None and self._took_a_turn()):
            return
        profile = self.meeting.profiles.load()
        if not sound:
            if self._shown_opening is None:
                asks = not profile.first_name and not profile.asked
                waiting = "" if self.manager.basic_badge else self.manager.greeting_thread(self.session_id)
                self._shown_opening = ASK_NAME if asks else opening(profile, hour, place, waiting).text
                await self._emit({"type": "opening", "text": self._shown_opening})
            return
        self._opening_said = True
        if not profile.first_name and not profile.asked:
            self.meeting.profiles.update(asked=True)  # asked once, whatever the answer
            self._naming = "name"
            await self._say("conversation", ASK_NAME, None, None, keep=True)
            return
        waiting = (
            "" if self.manager.basic_badge else self.manager.greeting_thread(self.session_id) if place == "home" else ""
        )  # B3-fix5 C3
        line = opening(profile, hour, place, waiting)
        await self._say("conversation", line.text, None, None, keep=True, spoken=line.spoken)

    async def _name_turn(self, text: str) -> bool:
        """The answers to "What should I call you?" and "Did I say it right?". False: not an answer, so the words
        are an ordinary turn (and the naming is over)."""
        stage, store = self._naming, self.meeting.profiles
        if stage in ("name", "say_as"):
            name = parse_name(text)
            if not name:
                self._naming = None
                return False
            try:
                profile = store.update(first_name=name, say_as="") if stage == "name" else store.update(say_as=name)
            except ValueError:
                self._naming = None
                return False
            self._name_rounds += stage == "say_as"
            await self._emit({"type": "profile", "first_name": profile.first_name, "say_as": profile.say_as})
            if self._name_rounds >= NAME_ROUNDS:
                self._naming = None
                await self._say("conversation", GOT_IT, None, None, keep=True, first=True)
                return True
            self._naming = "check"
            line = check_name(profile)
            await self._say("conversation", line.text, None, None, keep=True, first=True, spoken=line.spoken)
            return True
        if stage == "check":
            words = plain(text)
            if said_yes(words):
                self._naming = None
                line = named(
                    "Thank you, {name}. Would you like to meet the team, or shall we get started on a decision?",
                    store.load(),
                )
                await self._say("conversation", line.text, None, None, keep=True, first=True, spoken=line.spoken)
                return True
            if said_no(words):
                self._naming = "say_as"
                await self._say("conversation", ASK_SAY_AS, None, None, keep=True, first=True)
                return True
        self._naming = None
        return False

    # ------------------------------------------------------------------------------------------------ lane events
    async def _listen_to_lane(self) -> None:
        """Narration, status and offers for this session, from the same bus the canvas reads."""
        # Only what happens from now on: a reconnect to an existing session must not say its old lines again.
        past = self.manager.bus.history()
        async for event in self.manager.bus.subscribe(since=past[-1].seq if past else 0):
            if event.data.get("session_id") != self.session_id and event.type != "team.proposed":
                continue
            if event.type == "team.proposed":
                session = self.manager.sessions.get(self.session_id)
                if session is not None and event.run_id == session.run_id and event.data.get("needs_approval"):
                    self.offers.approval_run = event.run_id
                continue
            if event.type == "queue.offered" and self.config.spec11:
                continue  # §11.26: never a queued-question offer beside the floor
            if event.type == "queue.offered":
                self.offers.queue_id = event.data.get("queue_id")
                await self._answers_idle.wait()  # after the summary of the run that has just ended, not before it
                await self._say("conversation", QUEUE_OFFER, None, None, keep=True)
                continue
            if event.type == "recap" and event.data.get("status") == "cancelled" and event.run_id:
                # Founder re-test S1: however the run was stopped (by voice, by typing, by the Cancel button), any
                # line of its answer still waiting to be said goes, and none is said later.
                self._stopped.add(event.run_id)
                for s in [s for s in _drain(self._says) if not self._dropped(s)]:
                    self._says.put_nowait(s)
            if event.type == "spend" and not event.data.get("spoken"):
                continue
            if event.type == "spend" and event.data.get("text"):
                # Founder F12: the cost, said after the answer's summary (never over it).
                await self._answers_idle.wait()
                await self._say("conversation", str(event.data["text"]), event.run_id, None, keep=True)
                continue
            if event.type == "slow.offered" and event.data.get("text"):
                # Founder F8: a slow cloud agent is said at once; the choice is on the card.
                await self._say("conversation", str(event.data["text"]), event.run_id, self.current_turn, keep=True)
                continue
            if self.config.intros and event.type == "narration" and event.data.get("kind") in ("team", "approval"):
                team = [str(m.get("type") or "") for m in event.data.get("team") or []]
                await self._introduce(
                    team,
                    event.run_id,
                    topic=str(event.data.get("topic") or ""),
                    approval=event.data["kind"] == "approval",
                )
                if event.data.get("kind") == "team":
                    await self._open_now(event.run_id)  # B2b item 3: the Advisor opens while the team works
                if event.data.get("kind") == "team":
                    self._spawn(self._still_working(event.run_id))
                continue
            kind = event.data.get("kind") if event.type == "narration" else None
            if kind == "talk":
                continue  # said right after the Advisor's hand-over line (`_talk_opening`), never before it
            if kind in ("busy", "record"):
                # §5: the agent itself says it is busy in the team's work, in its own voice. §11.20: an agent repeats
                # what it said, from the meeting record, in its own voice.
                speaker = str(event.data.get("speaker") or HOST)
                await self._say(
                    "conversation",
                    str(event.data.get("text", "")),
                    event.run_id,
                    self.current_turn,
                    keep=True,
                    speaker=speaker,
                    kind=kind,  # B3-fix2 item 16: a repeat he asked for is never "covered earlier", never dropped
                )
                continue
            if kind in ("agree", "deeper"):
                # M7g-2a: the team proposal ("Anyone else, or fewer?"); MEETING_SPEC §1.2: "Want a deeper look?".
                text = str(event.data.get("text", ""))
                await self._say("conversation", text, event.run_id, self.current_turn, keep=True, speaker=HOST)
                continue
            if kind == "cost_check":
                # §11.12: the one cost check-in, said at once (the Continue button sits beside the cost line).
                text = str(event.data.get("text", ""))
                await self._say("conversation", text, event.run_id, None, keep=True, first=True, script=True)
                continue
            if kind == "hold":
                # B1c item 1: the turn step has no answer yet after 3 s: one short holding line, at once
                turn = self.current_turn
                if turn is not None:
                    self._spawn(self._hold(str(event.data.get("text", "")), turn, HOST, self._waits_for(turn)))
                continue
            if kind == "hold_follow":
                # B3-fix2 item 2: her holding line had no answer after it: what is happening, said into silence
                if self._turns_running and self._hold_quiet() and not self._one_wait_line():
                    await self._say("conversation", str(event.data.get("text", "")), None, self.current_turn,
                                    keep=True, first=True, script=True, hold=True, kind="still")  # fmt: skip
                continue
            if kind == "limit":
                # F132: a model notice follows her answer to the owner, never leads it (its own task: the lane's
                # other events are never held up behind it)
                self._spawn(self._notice_after_reply(str(event.data.get("text", "")), event.run_id))
                continue
            if kind in (
                "explore_question",
                "focus",
                "time",
                "resume",
                "ask_decided",
                "model_back",
            ):  # §11.39: at the next pause
                await self._answers_idle.wait()  # after the short answer, never over it
                await self._say("conversation", str(event.data.get("text", "")), event.run_id, None, keep=True)
                continue
            text = self._spoken_line(event)
            if text:
                keep = event.type == "recap" or event.data.get("kind") in ("approval", "held", "team")
                await self._say("conversation", text, event.run_id, self.current_turn, keep=keep)
                if event.data.get("kind") == "team":
                    self._spawn(self._still_working(event.run_id))

    def _spoken_line(self, event: Any) -> str:
        """What the voice says for a lane event (founder decision R4, 2026-11-13): ONE opening turn on who is on the
        team, then nothing while they work (no line per agent or stage, no Verifier line, no figure, no assumption
        question: the screen has all of that), and a run that ended without an answer."""
        data = event.data
        if self.config.spec11 and data.get("chatter") is True:
            return ""  # §11.38 (F113): status chatter is never spoken (the Agents window has it)
        if event.type == "recap":
            # A finished run's summary is spoken by `_speak_answer`, and a held-back team by its own line; a
            # cancelled or failed run has only this one.
            status = data.get("status", "done")
            if status == "rejected" or (status == "done" and event.run_id in self.offers.voiced_runs):
                return ""
            return str(data.get("text", ""))
        if event.type != "narration":
            return ""
        kind = data.get("kind")
        topic = str(data.get("topic") or "")
        if kind == "team":
            return team_line(list(data.get("team") or []), topic)
        if kind == "approval":
            team = team_line(list(data.get("team") or []), topic) or str(data.get("text", ""))
            return f"{team} This needs your approval. Say approve, or hold it."
        if kind in ("held", "check"):
            return str(data.get("text", ""))  # "check": F52, the one line said while an exploring lookup runs
        return ""


_CONTRACTIONS = {
    "i'll": "i will",
    "i'm": "i am",
    "it's": "it is",
    "isn't": "is not",
    "don't": "do not",
    "didn't": "did not",
    "you'd": "you would",
    "i've": "i have",
    "that's": "that is",
    "won't": "will not",
}


def echo_of(heard: list[str], said: list[str]) -> bool:
    """B3-fix item 1: are the words heard a line it said, as the recogniser wrote it? Word for word ("Okay, I will
    leave it as it is."), or, for 4 words or more, at least 80 % of them in runs of 2+ words of that line, in order: the
    founder heard "I'm sorry Mira, I interrupted without raising my hand." over "I'm sorry, Meera, I interrupted …".
    A founder's barge-in that quotes a few of its words ("Wait, the travel-led pilot costs what?") stays his."""
    n = len(heard)
    if not n or not said:
        return False
    if any(said[i : i + n] == heard for i in range(len(said) - n + 1)):
        return True
    if n < ECHO_MIN_WORDS:
        return False
    blocks = difflib.SequenceMatcher(None, heard, said, autojunk=False).get_matching_blocks()
    return sum(b.size for b in blocks if b.size >= 2) >= ECHO_SHARE * n


def _words(text: str) -> list[str]:
    """Words for comparing what was said with what was heard: Whisper writes "I'll" as "I will" (founder re-test U2)."""
    out: list[str] = []
    for word in re.findall(r"[a-z0-9']+", text.lower().replace("\u2019", "'")):
        out.extend(_CONTRACTIONS.get(word, word).split())
    return out


def _asks_owner(item: Any) -> bool:
    """§11.42: a line of hers that ends on a question to the owner."""
    text = str(getattr(item, "words", "") or getattr(item, "text", ""))
    return getattr(item, "speaker", None) == HOST and text.rstrip().endswith(OWNER_QUESTIONS)


def _queued(queue: asyncio.Queue[Any]) -> bool:
    return not queue.empty()


def _asked(run: Any) -> str | None:
    """B1f item 1: the agent the owner asked for this run (kept when its run gave no answer of its own)."""
    return getattr(run, "solo", None) or getattr(run, "asked_agent", None)


def _drain(queue: asyncio.Queue[_Say]) -> list[_Say]:
    items = []
    while not queue.empty():
        items.append(queue.get_nowait())
    return items


def _log_failure(task: asyncio.Task[Any]) -> None:
    if not task.cancelled() and task.exception() is not None:
        logger.opt(exception=task.exception()).error("Voice task failed")


def _joined(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1] if parts else ""


def _the(name: str) -> str:
    from app.conversation.agree import the

    return the(name)
