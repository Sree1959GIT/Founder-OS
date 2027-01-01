"""Meeting simulator (MEETING_SPEC §11.24): replay the founder's scripted turns against the real backend.

    python scripts/meeting_sim.py                         start the backend here (real local model), 1 meeting
    python scripts/meeting_sim.py --runs 5                5 meetings in a row
    python scripts/meeting_sim.py --url http://127.0.0.1:8000
                                                          use the backend run.bat already started
    python scripts/meeting_sim.py --fake --strict         fake models (CI): fails on any loop, misroute, filler or
                                                          new run inside a meeting
    python scripts/meeting_sim.py --local --script all    your own Ollama qwen3:8b only (fix round 8): no keys, no
                                                          cloud, a fresh workspace; text only (no voice models)
    python scripts/meeting_sim.py --local --script b1     B1 (Context & deliberation): the four item a-d scripts on
                                                          your Ollama qwen3:8b, no keys
    python scripts/meeting_sim.py --local --provider strata --script all
                                                          the same on Strata (start it first; --model for another id)
    python scripts/meeting_sim.py --list                  the scripted sequences

Each founder turn is typed into `/ws/voice` exactly as the boardroom's text box does, so the floor, the meeting
record and the agents run as in the app (team approval stays as configured; the started backend uses `always`, as on
the founder's PC). Everything said comes back with its speaker. For every meeting the backend writes its own
transcript to `data/<workspace>/meetings/<date>-<topic>.md` (time, speaker, line, floor state, which agent run
answered); the simulator also writes what it heard, and a short report counting:

- loops: a line said again (twice in a row, or word for word later in the same meeting)
- misroutes: a turn answered by someone other than the speaker the script expects
- filler: "The answer is ready", "Want me to go on?", "Want me to go through the risks?", "Anyway, shall I bring in
  the team?", "I've put that on screen"
- new runs inside a meeting: a team proposed, "Team: …", or "Want a deeper look?" while a meeting is open
- silences over 3 s: from the founder's turn to the first line after it

Output: `<out>/report.md`, `<out>/sim-<n>-<script>.md` and, when this script started the backend, the backend's own
transcripts under `<out>/data/meeting_sim/meetings/` (the simulator's own workspace, never yours). Exit code 0;
with `--strict`, 1 when any count above (other than silences, and slow close on a real model) is not zero.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import math
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from itertools import pairwise
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from stall_watch import MARK, StallWatch

ROOT = Path(__file__).resolve().parents[1]

DEEPER = "Want a deeper look?"
DEEPER_LINE = "Want a deeper look? I can have the team work on it."  # her whole offer line
DEEPER_AGAIN = "Shall I have the team dig into that?"  # B3-fix4: her offer again, while the first is unanswered
PROPOSAL = "Anyone else, or fewer?"
CONCUR = "Do you agree with the findings, or should we look into something?"
DECIDE = "Would you like to decide, ask more, or park it?"
CLOSE_ASK = "Shall I write the memo, or keep this open for later?"
THREAD_ASK = "Pick that up, or is this new?"  # B3 A3: a new topic that matches an open or kept thread
BACK_TO = "Back to "  # B3 A2: Continue says where the thread stands ("Back to Dubai office: on 14 Dec …")
THANKS = "Thank you, everyone."
MUSIC_LINE = "I'll play some light music."  # B4-fix3 F27: the end of the one line that explains a long wait
TIME_ASK = "We're near our time. Shall we move to options, or keep deliberating?"  # §2 (F168)
CLOSING = "Thanks, let's close."  # §11.43: the closing has started
RECOVERY = "I lost my thread"  # F117/F118: the Advisor's line when a turn failed inside the backend
# F117/F118: in the backend's log, a turn that failed (recovered or not) or a brain layer left out.
LOG_ERRORS = ("Owner turn failed", "Voice turn failed", "Voice task failed", "layer failed", "brain failed")
# Legacy lines beside the floor (MEETING_SPEC §11.25-11.26): counted as filler.
LEGACY = (
    "I'll keep that for when this run finishes",
    "once this run finishes",
    "Your next question is ready",
    "I held the team back",
    "Running it now.",
    "This needs your approval",
)
FILLER = (
    "The answer is ready",
    "Want me to go on?",
    "Want me to go through the risks?",
    "Anyway, shall I bring in the team?",
    "I've put that on screen",
    # §11.37-11.38 (F112, F113): status chatter and the old hand-over before a new run
    "That's one for",
    "is waiting for a cloud model",
    "finished on Qwen",
    "The Verifier sent",
    "This decision cost",
    "While the team works",
    *LEGACY,
)
NEW_RUN = ("Team:", DEEPER, PROPOSAL)
# Lines the founder's own request brings again (a second hand-over to the same agent): not a loop
ASKED_AGAIN = ("Sure, I'll hand over to", "Let me look at that", "Okay, let's finish", "Let's go to the boardroom")
# B1c item 1: her holding line while the model works (no line out after 3 s): not the answer, never a loop
HOLD = (
    "One moment", "Just a second", "Bear with me", "I'm just coming in.", "Let me think about that for a second.",
    # B4-fix6 D1: the longer ones after a question, with and without his name (LONG_HOLDS in conversation/floor_back.py)
    *(f"{start}{name}{rest}" for name in ("", ", Sreedhar") for start, rest in (
        ("Good question", ". Let me pull the team's view"), ("Good question", ". Give me a moment to go through"),
        ("Let me look at that properly", ""), ("Right", ". Let me go over what we know"))),
)  # fmt: skip
HOLD_FOLLOW_S = 8.0  # B3-fix2 item 2: a holding line is followed by a real line within this long
# B3-fix2 item 5: her protocol questions, counted by their own checks (never "repeated question")
PROTOCOL_QUESTIONS = (
    "Want a deeper look?", "Anyone else, or fewer?", "Do you agree with the findings", "Would you like to decide",
    "Shall I write the memo", "Pick that up, or is this new?", "Shall we move to options", "Shall I continue?",
    "finish the point, or stop now?", "Shall I have the team dig into that?", "Shall we start there?",
)  # fmt: skip
# Lines that acknowledge a turn but are not its answer: the next scripted turn waits for the answer itself (6 Dec).
ACKS = (
    *HOLD,
    "Let me look at that",
    "Let me check",
    "Sure, I'll hand over to",
    "Sure, I'll bring in",
    "isn't at the table yet",
)
# An owner's request answered by the action itself (fix round 3: these count as an answer)
ACTED = ("Sure, I'll hand over to", "Sure, I'll bring in", "Let's go to the boardroom", "Okay, let's finish")
SILENCE_S = 3.0
# §11.42: questions to the owner after which nothing else is said until the owner replies or 8 s pass
OWNER_QUESTIONS = (CONCUR, DECIDE, CLOSE_ASK)
QUESTION_WAIT_S = 8.0
# §11.42: the agenda's own lines (the Advisor chairing): an owner turn is answered before the next one of these
AGENDA = re.compile(
    r"^(?:Our objective:|Let me bring in the team on|Anything to add before I sum up\?|Now the challenge\.|"
    r"Noted\. That risk|Do you agree with the findings)|(?:, what do we know\?|, you had a point\?|, your reply\?|"
    r", what would change that\?)$|^(?!Switch to the )[A-Z][\w&' ]{2,30}\?$|"
    r"^[A-Z][\w' -]{1,20}, (?:your hand is up\.|you're next\.|anything from you\?)|"
    r"^Over to you, |^And you, "  # B4-fix6 D2: the findings as raised hands
)
GREETING_ONLY = re.compile(
    r"^(?:Hello|Hi|Good (?:morning|afternoon|evening))\b[^.?!]{0,30}[.!]$|runs locally on our "
    r"server|key, which is paid",
    re.I,
)  # §11.38 (F130): not a reply to the owner's question
# Fix round 3 (founder test 8 Dec on 8bf629b): the model notices, which never stand in for her answer (F132)
NOTICES = (
    "Just so you know, I'm on simpler understanding",
    "We're hitting the",
    "is available again",
    "Shall I switch back?",
    "Everything runs locally on our server",
)
DEFINE_ASK = re.compile(r"\bwhat (?:does|do) (?:the (?:word|term) )?(?P<term>[\w' -]{2,40}?) mean\b", re.I)
NOT_WITH_YOU = "not quite with you"  # F141 (8 Dec): her line when the floor refuses what the model understood
OFFER_ASK = re.compile(r"\bdoes that sound good\b", re.I)  # F150: an offer where a hand-over was asked for
WARMING_LINE = "My full model is still warming up; I can start with the basics."  # B4a, once per warm-up
LIMIT_SWITCH = "I'm switching to local mode for now."  # F146: the one switch line, once per meeting
SWITCH_ASK = re.compile(r"^Switch to the (?:cloud|local) model\?$")
SWITCH_SAID = re.compile(r"\bswitch\w*\b[^.?!]{0,30}\b(?:local|cloud)\s+(?:mode|model)\b|\bswitch over\b", re.I)
HELD_RESUME_S = 10.0  # F131: a held agenda goes on within this long after the owner's turn was answered
FULL_ROSTER = 10  # F134: an outcome with no seats shows every advisor at the table
ARRIVAL = re.compile(r"^[\w&' ]{2,30} here\.$|^Hi\. I'll ")  # "Prioritiser here." (§11.36)
# B1b item 7: the findings round's own calls ("Market Scout, what do we know?", "Prioritiser?"); a follow-up, a point
# given ("…, you had a point?"), the challenge and the owner's reply are no presentation and carry no card (F165)
ROUND_CALL = re.compile(r", what do we know\?$|^(?!Now the challenge)[A-Z][\w&' ]{2,30}\?$")
SHORT_ANSWER_WORDS = 4  # F128: an agent asked directly answers in a real sentence
# B3-fix item 12: a memory answer (about an earlier meeting: "On 15 Dec I said …", "we decided", "Emma's record says";
# not §11.20's "What did X say?" in the same meeting, which repeats the line), and a figure as the engine wrote it
MEMORY_ANSWER = re.compile(r"\bon \d{1,2} \w+,? I said\b|\bwe (?:haven't )?decided\b|\brecord says\b", re.I)
RAW_FIGURE = re.compile(r"[$₹€£]\s?\d[\d,]*\.\d\d|(?<![\w.])-?\d+\.\d{2}\b|\(assumption", re.I)
# B3-fix item 15: what qwen3:8b answered to every Home line (a restatement and a question back)
QWEN_CHAT = "So you want to talk about this. Can you tell me more about what you mean?"
# B3-fix4 (17 Dec, real qwen3:8b): what its understanding step answered. The first line: the decision at once
# (her sum-up and the offer, no exploring); the context line: no action it could carry out (her "Sorry, I'm not quite
# with you", heard as its variant "Sorry, I didn't follow that. Could you say it another way?"); the timing line: a new
# decision in his raw words ("Sounds like the real question is whether to it running before March.")
QWEN17_INTENT = {
    "Should we open an office in Dubai?": {
        "action": "new_decision", "decision": "open an office in Dubai", "reply": "", "confidence": 0.9,
    },
    "Our clients there keep asking for local support": {
        "action": "clarify", "decision": "", "reply": "I see, local support matters to them.", "confidence": 0.6,
    },
    "We'd want it running before March": {
        "action": "new_decision", "decision": "it running before March", "reply": "", "confidence": 0.9,
    },
}  # fmt: skip
CARD_RUN = 6  # §11.41: a run of 6+ words of a card line spoken word for word
COSTS_ONLY = "Costs only: no new revenue from this decision is assumed."  # app.agents.decision_frame.COSTS_ONLY
CONTINUE_TURN = re.compile(r"\b(?:continue|go on|carry on|keep going)\b", re.I)  # F163
NOTHING_LINE = re.compile(
    r"^(?:Nothing|No (?:challenge|figures)|No, that covers it|All said|I couldn.t finish my part)"
    r"|\bnothing to (?:add|present)\b",
    re.I,
)  # F129: a seated agent with nothing to present says why (no card)
HELLO_LINE = re.compile(r"^[\w&' ]+ here\.$")  # an intro hello ("Financial Analyst here."), not a presentation
PLACEHOLDER_TOPIC = re.compile(r"^(?:this|that|the|a|an|it)\b(?:\s+\w+)?$", re.I)  # F127: "on This hire."
CLOSE_ACK_S = 1.0  # "Close the meeting" is acknowledged within a second (founder, 6 Dec)
MEMO_TURN = re.compile(r"\b(?:memo|write it up|record the decision)\b", re.I)  # F169: the memo asked for
AGENDA_OPEN = re.compile(r"^Our objective:|^Let me bring in the team on")  # F168: the meeting is open in the room
BOARDROOM_GO = re.compile(
    r"\b(?:go|head|move|come(?:\s+on)?\s+through|step|walk|get)\s+(?:on\s+|over\s+|in\s+|back\s+)?(?:to|into)\s+"
    r"the\s+board\s?room\b",
    re.I,
)  # F168: never once the meeting is open there
NEXT_STEP_TURN = re.compile(r"\bnext\s+steps?\b|\bmov(?:e|ing)\s+on\b|\boptions\b", re.I)
# Fix round 11 (founder test 10 Dec ~11:00-11:15 IST on 18cd4bb)
HAND_OVER = re.compile(r"^Sure, I'll hand over to (?:the )?(?P<who>[\w&' ]+?)\.")  # F173, F178
BACK_TURN = re.compile(
    r"\b(?:back to (?:the )?advisor|advisor\b|bring (?:the others|everyone) back)"
    r"|^\W*(?:(?:ok(?:ay)?|great)[\s,]+)?(?:thank you|thanks|that'?s all)\b",  # B1 (founder decision 3)
    re.I,
)
COMMAND_TURN = re.compile(
    r"\b(?:close|memo|keep it open|park it|next steps?|move on|options|local|continue|go on|carry on|"
    r"deliberat\w*)\b",
    re.I,
)  # the Advisor's to answer, whoever has the floor (F57, F168, F176, F163)
APP_TURN = re.compile(
    r"\b(?:local\s+(?:model|llm|mode)|ollama|api\s+keys?|settings?|microphone|mic)\b|\bon\s+local\b", re.I
)
STATUS_TURN = re.compile(r"^(?:are|is)\b.*\b(?:local|groq|cloud)\b.*\?$", re.I)
# B1d (founder voice test 11 Dec on 383734f, qwen3:8b)
SEPARATE_TURN = re.compile(
    r"\b(?:separately|one[\s-]to[\s-]one|one[\s-]on[\s-]one|privately|in (?:another|a separate|a different) room)\b",
    re.I,
)  # item 1: the only words that ask for a separate room
PARK_TURN = re.compile(r"\b(?:park|shelve|start\s+(?:this|the\s+new|that)(?:\s+one)?)\b", re.I)  # item 2
PARKED = re.compile(r"\bI'll park\b|\bparked\b")  # her line parking the decision
NEW_QUESTION_OFFER = "park it and start this one"  # her offer: counted only for a turn that is no new question
NOT_A_QUESTION = re.compile(
    r"\b(?:don'?t|do not|stop)\s+(?:keep\s+)?ask(?:ing)?\b|\balready\s+(?:told|said|answered)\b|\btold you\b|"
    r"\bthat'?s not what i\b|\bnext time\b|\bfrom now on\b|\bmake sure (?:i|you)\b|\bjust (?:tell|answer)\b",
    re.I,
)  # a complaint, a correction or an instruction to an agent (B1d items 2 and 8): never a new decision
PAUSED_LINE = "I'll hold the decision until you're back with me"  # a pending proposal left for a one-to-one
INTRO = re.compile(r"^(?P<who>[A-Z][\w&' ]{2,30}) here\.")
# B3: "Continue a discussion" / "Let's continue the Dubai office" / "Pick it up" (owner turns that continue a thread)
CONTINUE_THREAD = re.compile(
    r"\b(?:continue (?:a|the|our) (?:discussion|dubai)|let's continue|pick (?:that|it) up)\b", re.I
)
RECONFIRM = re.compile(r"\bIs that right\?|^So you(?:'d like| want) to\b|^So the question is\b.*\?$|\bGot it\b", re.I)
LAST_TIME_SAID = re.compile(r"^(?:Still the same: |Nothing has changed: )?[Oo]n \d{1,2} \w{3} I said:")
FIGURE = re.compile(
    r"[$₹€£]\s?\d[\d,]*(?:\.\d+)?|\b\d+(?:\.\d+)?\s?(?:%|months?\b|lakh\b)"
)  # item 3: "Financial Analyst here. Which numbers ...?"
FLOOR_ASK = re.compile(
    r"\b(?:can|could|may)\s+(?:i|we)\s+(?:get|have|speak|talk)\b|\b(?:speak|talk)\s+to\b|\bbring\s+in\b|"
    r"\bis\s+that\s+(?:it|right)\b",
    re.I,
)  # a question that asks for someone (or confirms), not one the agent answers
CORRECTION_TURN = re.compile(r"\b(?:next time|from now on|in future|make sure (?:i|you))\b", re.I)
# B1e item 2: a yes to "Shall I continue?" (the spend check-in)
APPROVE_TURN = re.compile(
    r"^\W*(?:(?:yes|yeah|yep|ok(?:ay)?|sure)\W+)*(?:please\s+)?(?:continue|carry on|go on|go ahead|keep going)\b"
    r"|^\W*(?:yes|yeah|yep)\b",
    re.I,
)
RESPOND_TURN = re.compile(r"\brespond\b|\b(?:speak|talk)\s+to\b|\byour\s+(?:take|view|answer)\b|\bgo\s+ahead\b", re.I)
LOCAL_TURN = re.compile(r"\blocal\s+(?:model|mode)\b|\b(?:switch|change|move|go)\s+(?:over\s+)?to\s+(?:the\s+)?local\b",
                        re.I)  # fmt: skip
KEEP_WITH_TASK = "I want to deliberate bit more. I want regulatory and tax to counter Devil's Advocate's inputs."
LICENCES = "What are the specific licenses that we need to apply for?"
LOCAL_ASK = "Continue. You can change over to the local model."
DA_POINT = "A partner could test the demand there first, for a fraction of the office's cost."  # B2b-fix item 3
HOME_TURNS = [
    "So we are discussing about opening an office in Dubai. What are your inputs on that?",
    "Now I want Devil's Advocate to give me an input on that.",
    "What's your take on the licensing costs?",
    "I don't see Devil's Advocate giving input. I only see you talking to me.",
    "Which risk worries you the most?",
]
DA_ANSWERS = {  # fix round 11 (F178): Devil's Advocate's answer to each one-to-one turn (the fake model's text)
    "What are your inputs on that?": "The Dubai office assumes demand we have not yet seen in the pipeline.",
    "give me an input on that": "My main input: a free-zone licence and a year's rent are committed before revenue.",
    "licensing costs": "Licensing is the fixed cost to challenge; it is paid every year whether customers come or not.",
    "I only see you talking to me": "Here is my challenge: support could start remote, without an office at all.",
    "worries you the most": "What worries me most is runway: the office shortens it before any Dubai revenue arrives.",
}
WORKSPACE = "meeting_sim"  # the simulator's own workspace: never the founder's vault


@dataclass
class Step:
    say: str
    expect: str | None = None  # the agent type that must answer this turn ("advisor" for her)
    until: str | None = None  # wait for a line containing this (else: the expected speaker, then quiet)
    timeout: float = 240.0
    then: str = ""  # §11.30: said right after `say` with a short pause (two sentences, one turn after §11.28)
    at_once: bool = False  # §11.42: the next turn is said as soon as `until` is heard, while the agenda still runs
    heard_first: bool = False  # with at_once: the next turn waits until `until` has been heard (it may queue behind)
    linger: float = 0.0  # seconds to keep listening after this step (a line said late, after the close, is caught)
    before: dict[str, Any] | None = None  # a control message sent just before `say` (a face tapped, a usage limit)
    # B1f: the owner goes on after this many seconds with no wait (one question cut into utterances by her pauses)
    cut: float = 0.0


# §11.31: on Home she explores first (one question per turn) and confirms the real decision before the deeper look.
def intent(first: str) -> list[Step]:
    return [
        Step(first, "advisor", until="?"),
        Step("Our clients there keep asking for local support", "advisor", until="?"),
        # B2b-fix item 2 (founder rule, 14 Dec): no "Is that it?": she sums it up and offers the deeper look
        Step("We'd want it running before March", "advisor", until=DEEPER),
    ]


B1_ANSWERS = {  # B1 (Context & deliberation): the agent's answer to each one-to-one question (the fake model's text)
    "What worries you most?": "The licence and a year's rent are committed before any revenue comes in.",
    "Who would run the office?": "You would own it at first; a local operations lead would follow in month three.",
    "What comes first?": "First the customer support need, then the office; support can start remote this quarter.",
    "What are the first steps?": "Name an office lead, then pick the free zone; the visas follow the lease.",
    # B1d (b1d_room): the founder's questions at the table
    "spend that kind of money": "We can, but only just: the office takes about a third of the cash we hold for it.",
    "whether we have money": "Yes, we have the money for the first year; a second year needs revenue from Dubai.",
    "priorities as set by": "I'm not: the office is first on that list, but the demand behind it is still unproven.",
    # B1e (b1e_room): the founder's turns of 12 Dec
    "What should be our priority now?": "Prove the demand first: three signed clients before any lease.",
    "Is the answer ready?": "Yes: I'm fine with the order, as long as the demand check comes before the lease.",
    # B1f (b1f_room): the founder's turns of 13 Dec; the agent-to-agent questions quote the other agent's point
    'just said: "Prove the demand first': "Three clients first is right: the lease would take much of the cash.",
    'just said: "Three clients first': "Then the lease waits; three signed clients this quarter come first.",
    "Respond to the Financial Analyst's points": "The cash may hold, but the demand behind the office is unproven.",
    "Devil's Advocate just said": "The risk is fair: a remote rep tests the demand for far less money.",
    "remote rep in Dubai in January": "Yes, one remote rep from January 2027 fits our cash; the full office does not.",
    "what would a remote rep cost": "Far less than the office: the remote rep's monthly cost is in the options.",
}


# The founder's 5 Dec sequence (MEETING_SPEC §11.24), in the founder's own words.
SCRIPTS: dict[str, list[Step]] = {
    "dubai_5dec": [
        *intent("Should we open an office in Dubai?"),
        Step("Yes", "advisor", until=PROPOSAL),
        Step("Good to go", "advisor", until=CONCUR, timeout=900),
        Step("I agree", "advisor", until=DECIDE, timeout=600),
        Step("I want to speak to Devil's Advocate", "devils_advocate"),
        Step("Repeat what you said", "devils_advocate"),
        Step("I want to speak to the Financial Analyst", "financial_analyst"),
        Step("I want to hire five people in Dubai", "financial_analyst"),
        Step("Devil's Advocate, your take?", "devils_advocate"),
        Step("Close the meeting", "advisor", until=CLOSE_ASK, timeout=120),
        Step("Write the memo", "advisor", until=THANKS, timeout=300),
    ],
    "dubai_talk_to": [
        *intent("Should we open an office in Dubai?"),
        Step("Sounds good", "advisor", until=PROPOSAL),
        Step("Let's do it", "advisor", until=CONCUR, timeout=900),
        Step("I agree", "advisor", until=DECIDE, timeout=600),
        Step("I want to speak to a Financial Analyst", "financial_analyst"),
        Step("What about two people?", "financial_analyst"),
        Step("What did the Financial Analyst say?", "financial_analyst"),
        Step("Back to the Advisor", "advisor"),
        Step("Should we open a shop in London?", "advisor", until="That's a new question."),
        Step("Let's finish Dubai first", "advisor"),
        Step("Close the meeting", "advisor", until=CLOSE_ASK, timeout=120),
        Step("Keep it open", "advisor", until=THANKS, timeout=300),
    ],
    # §11.30: the founder's messy 6 Dec session: talk-to during the run, "you didn't take me to the boardroom", a
    # misheard "speed to Prioritiser", two sentences with a short pause, restart the meeting.
    "messy_6dec": [
        *intent("Should we open an office in Dubai?"),
        Step("Yes", "advisor", until=PROPOSAL),
        Step("Add the Prioritiser", "advisor", until="Let's go to the boardroom"),
        Step("You didn't take me to the boardroom", "advisor", until="boardroom"),
        Step("speed to Prioritiser", "prioritiser"),
        Step("What should we do first?", "prioritiser"),
        Step("I want to speak to the", "financial_analyst", then="Financial Analyst"),
        Step("What is our runway?", "financial_analyst"),
        Step("Back to the Advisor", "advisor"),
        Step("Close the meeting", "advisor", until=CLOSE_ASK, timeout=300),
        Step("Keep it open", "advisor", until=THANKS, timeout=300),
        Step("Can I restart the meeting?", "advisor", until="What should we focus on this time?"),
        Step("The hiring plan for Dubai", "advisor", until="Shall we bring back the team"),
        Step("Bring back the same team", "advisor", until=PROPOSAL),
        Step("Good to go", "advisor", until="Let's go to the boardroom", timeout=300),
        Step("Close the meeting", "advisor", until=CLOSE_ASK, timeout=600),
        Step("Write the memo", "advisor", until=THANKS, timeout=300),
    ],
    # §11.32-11.40 (F107-F115): the founder's 6 Dec afternoon session: respond requests, an agent not at the table, a
    # related question as a turn (no new run, no "That's one for"), adding a member mid-discussion.
    "floor_6dec_pm": [
        *intent("Should we open an office in Dubai?"),
        Step("Yes", "advisor", until=PROPOSAL),
        Step("Good to go", "advisor", until=CONCUR, timeout=900),
        Step("I agree", "advisor", until=DECIDE, timeout=600),
        Step("I'm thinking of hiring three people for my support team in Dubai", None),
        Step("I want to speak to the Market Scout", "market_scout"),
        Step("What would three support hires cost us?", "market_scout"),
        Step("Can I get response from Financial Analyst?", "financial_analyst"),
        Step("Can I have Devil's Advocate comment on that?", "devils_advocate"),
        Step("I want Financial Analyst to answer my question", "financial_analyst"),
        Step("I want to speak to the Prioritiser", "prioritiser"),
        Step("Can I get the Perspective Lens for this meeting?", "perspective_lens"),
        Step("I have a question", "advisor", until="you have your hand up. Go ahead."),  # §11.35
        Step("What did the Financial Analyst say?", None),
        Step("Close the meeting", "advisor", until=CLOSE_ASK, timeout=300),
        Step("Write the memo", "advisor", until=THANKS, timeout=300),
    ],
    # --- fix round 2 (founder test on 34e7e41, 7 Dec): one script per case -------------------------------------------
    # F124 (§11.42): the owner speaks while the agenda runs; the turn is answered first, never a stale line after it.
    "f124_owner_first": [
        *intent("Should we open an office in Dubai?"),
        Step("Yes", "advisor", until=PROPOSAL),
        Step("Good to go", "advisor", until="what do we know?", timeout=900, at_once=True),
        Step("You didn't take me to the boardroom", "advisor", until=CONCUR, timeout=300),
        Step("I agree", "advisor", until=DECIDE, timeout=600),
        Step("Close the meeting", "advisor", until=CLOSE_ASK, timeout=120),
        Step("Write the memo", "advisor", until=THANKS, timeout=300, linger=3),
    ],
    # F125 (§11.43): the restarted meeting is closed while its team still works: nothing is said after "Thank you,
    # everyone.", and its summary never reuses the first meeting's findings.
    "f125_close_restart": [
        *intent("Should we open an office in Dubai?"),
        Step("Yes", "advisor", until=PROPOSAL),
        Step("Good to go", "advisor", until=CONCUR, timeout=900),
        Step("I agree", "advisor", until=DECIDE, timeout=600),
        Step("Close the meeting", "advisor", until=CLOSE_ASK, timeout=120),
        Step("Keep it open", "advisor", until=THANKS, timeout=300),
        Step("Can I restart the meeting?", "advisor", until="What should we focus on this time?"),
        Step("The hiring plan for Dubai", "advisor", until="Shall we bring back the team"),
        Step("Bring back the same team", "advisor", until=PROPOSAL),
        # 7 Dec: closed while the restarted meeting's team still works (the founder's run): its findings come after
        Step("Good to go", "advisor", until="Let's go to the boardroom", timeout=300, at_once=True),
        # The owner takes a while to answer "memo or keep open?" (30 s here): the team finishes during the closing,
        # as on the PC (FOUNDEROS_STAGE_DELAY_S in SCRIPT_ENV). On 34e7e41 its agenda was then said after the close.
        Step("Close the meeting", "advisor", until=CLOSE_ASK, timeout=300, linger=30),
        Step("Write the memo", "advisor", until=THANKS, timeout=300, linger=10),
    ],
    # F126 (§11.44): a talk request without a clear name is answered with a question, never a guess.
    "f126_no_name": [
        *intent("Should we open an office in Dubai?"),
        Step("Yes", "advisor", until=PROPOSAL),
        Step("Good to go", "advisor", until=CONCUR, timeout=900),
        Step("I agree", "advisor", until=DECIDE, timeout=600),
        Step("I want to speak to the", "advisor", until="Who would you like to hear from?", timeout=60),
        Step("The Financial Analyst", "financial_analyst"),
        Step("Close the meeting", "advisor", until=CLOSE_ASK, timeout=300),
        Step("Write the memo", "advisor", until=THANKS, timeout=300),
    ],
    # F127 (§11.45): "Let me bring in the team on …" names the question in plain words.
    "f127_topic": [
        *intent("Should we hire two engineers in Dubai?"),
        Step("Yes", "advisor", until=PROPOSAL),
        # the topic line is what this script checks; the hiring answer is then given in full before the close
        Step("Good to go", "advisor", until="Let me bring in the team on", timeout=300, linger=25),
        Step("Close the meeting", "advisor", until=CLOSE_ASK, timeout=300),
        Step("Keep it open", "advisor", until=THANKS, timeout=300),
    ],
    # F128: an agent asked directly answers from its findings and brain, or says what it would need.
    "f128_ask_agent": [
        *intent("Should we open an office in Dubai?"),
        Step("Yes", "advisor", until=PROPOSAL),
        Step("Add the Prioritiser", "advisor", until=CONCUR, timeout=900),
        Step("I agree", "advisor", until=DECIDE, timeout=600),
        Step("I want to speak to the Prioritiser", "prioritiser"),
        Step("What should we do first?", "prioritiser"),
        Step("I want to speak to the Financial Analyst", "financial_analyst"),
        Step("What is our runway?", "financial_analyst"),
        Step("Back to the Advisor", "advisor"),
        Step("Close the meeting", "advisor", until=CLOSE_ASK, timeout=300),
        Step("Write the memo", "advisor", until=THANKS, timeout=300),
    ],
    # F129: every seated agent presents, or says in one line why it has nothing.
    "f129_all_present": [
        *intent("Should we open an office in Dubai?"),
        Step("Yes", "advisor", until=PROPOSAL),
        Step("Add the Prioritiser", "advisor", until=CONCUR, timeout=900),
        Step("I agree", "advisor", until=DECIDE, timeout=600),
        Step("Close the meeting", "advisor", until=CLOSE_ASK, timeout=300),
        Step("Keep it open", "advisor", until=THANKS, timeout=300),
    ],
    # --- fix round 3 (founder test on 8bf629b, 8 Dec): Groq hits its limit mid-findings and understanding falls
    # back to the local model; the owner asks what a word means. F131: answered, then the agenda goes on. F132: no
    # notice in place of the answer, no "Shall I switch back?". F134: a face tapped keeps the agreed seats.
    "f131_runway_local": [
        *intent("Should we open an office in Dubai?"),
        Step("Yes", "advisor", until=PROPOSAL),
        Step("Good to go", "advisor", until="what do we know?", timeout=900, at_once=True, heard_first=True),
        Step(
            "Hang on. What does runway mean?",
            "advisor",
            until=CONCUR,
            timeout=120,
            before={"type": "dev_usage_limit", "provider": "groq", "clear_s": 2.0},
        ),
        Step("I agree", "advisor", until=DECIDE, timeout=600),
        Step("What about the rival firms?", "market_scout", before={"type": "talk_to", "agent": "market_scout"}),
        Step("Back to the Advisor", "advisor"),
        Step("Close the meeting", "advisor", until=CLOSE_ASK, timeout=300),
        Step("Write the memo", "advisor", until=THANKS, timeout=300),
    ],
    # F134: a turn that fails inside in the findings round: the recovery keeps the agreed seats (on 8bf629b it sent
    # none, and the table showed all 11)
    "f134_seats_recovery": [
        *intent("Should we open an office in Dubai?"),
        Step("Yes", "advisor", until=PROPOSAL),
        Step("Good to go", "advisor", until=CONCUR, timeout=900),
        Step("What about rent?", "advisor", until=DECIDE, timeout=300, before={"type": "dev_fail_turn"}),
        Step("Close the meeting", "advisor", until=CLOSE_ASK, timeout=300),
        Step("Write the memo", "advisor", until=THANKS, timeout=300),
    ],
    # F120: the local model restates a caveat in its own words ("Costs only; no new revenue is assumed"); it is said
    # once. (The fake model answers with that sentence, see SCRIPT_ENV.)
    "f120_caveat": [
        *intent("Should we open an office in Dubai?"),
        Step("Yes", "advisor", until=PROPOSAL),
        Step("Good to go", "advisor", until=CONCUR, timeout=900),
        Step("I agree", "advisor", until=DECIDE, timeout=600),
        Step("Close the meeting", "advisor", until=CLOSE_ASK, timeout=300),
        Step("Write the memo", "advisor", until=THANKS, timeout=300),
    ],
    # --- fix round 5 (founder test on 9031bec, 8 Dec evening), F141: on Home with Local only, a new decision in 3
    # wordings. The fake local model answers as qwen did on 8 Dec (confirm_intent with no decision, see SCRIPT_ENV);
    # each wording reaches "So the question is whether to … Is that right?", never "not quite with you".
    # --- fix round 7 (founder test 9 Dec, run_9756a7242a), F150: a forced switch to local mid-meeting. "Can somebody
    # explain more about the runway?" goes straight to the Financial Analyst (the fake cloud model would offer him:
    # "Does that sound good?"); later she offers the Market Scout, the call falls to local, and the yes still hands
    # the question to the Market Scout (never the options, which the agenda's older question would give).
    "f150_switch_context": [
        *intent("Should we open an office in Dubai?"),
        Step("Yes", "advisor", until=PROPOSAL),
        Step("Good to go", "advisor", until=CONCUR, timeout=900),
        Step(
            "Can somebody explain more about the runway?",
            "financial_analyst",
            before={"type": "dev_usage_limit", "provider": "groq", "clear_s": 600.0},
        ),
        Step("Back to the Advisor", "advisor"),
        Step("Who has looked at the rivals there?", "advisor", until="Shall I bring them in?", timeout=60),
        Step("Yes", "market_scout"),
        Step("Close the meeting", "advisor", until=CLOSE_ASK, timeout=300),
        Step("Write the memo", "advisor", until=THANKS, timeout=300),
    ],
    # --- fix round 9 (founder test 9 Dec 21:31-21:49 IST), F163: "continue" while talking to an agent goes to that
    # agent; "I want Devil's Advocate to continue" too. F165: every agent in the round presents with its card.
    "f163_continue": [
        *intent("Should we open an office in Dubai?"),
        Step("Yes", "advisor", until=PROPOSAL),
        Step("Good to go", "advisor", until=CONCUR, timeout=900),
        Step("I want to speak to Devil's Advocate", "devils_advocate"),
        Step("Continue", "devils_advocate"),
        Step("Back to the Advisor", "advisor"),
        Step("I want Devil's Advocate to continue", "devils_advocate"),
        Step("Close the meeting", "advisor", until=CLOSE_ASK, timeout=300),
        Step("Write the memo", "advisor", until=THANKS, timeout=300),
    ],
    # --- fix round 10 (founder test 10 Dec 07:23-07:35 IST on 32e5184), F168: after "Continue" to Devil's Advocate
    # she asks "We're near our time. Shall we move to options, or keep deliberating?" (a short time box, SCRIPT_ENV);
    # "Yeah. Let's look at the next steps." and "Can we move to the next step?" get the options and the
    # recommendation, never silence or "Let's head to the boardroom.". F169: "Yeah. Prepare the memo." seats only the
    # agreed team and the Memo Writer.
    "f168_next_steps": [
        *intent("Should we open an office in Dubai?"),
        Step("Yes", "advisor", until=PROPOSAL),
        Step("Good to go", "advisor", until=CONCUR, timeout=900),
        Step("I want to speak to Devil's Advocate", "devils_advocate"),
        Step("Continue", "devils_advocate", until=TIME_ASK, timeout=120),
        Step("Yeah. Let's look at the next steps.", "advisor", until=DECIDE, timeout=120),
        Step("Can we move to the next step?", "advisor"),
        Step("Close the meeting", "advisor", until=CLOSE_ASK, timeout=300),
        Step("Yeah. Prepare the memo.", "advisor", until=THANKS, timeout=300, linger=3),
    ],
    # --- fix round 11 (founder test 10 Dec ~11:00-11:15 IST on 18cd4bb, voice, Groq). F173: two questions to the
    # agent who already has the floor (the understanding step reads each as a talk-to, as Groq did): no hand-over line
    # again. F175: "keep deliberating" with a task for another agent at the time-box question: that agent answers.
    # F176: "Continue. You can change over to the local model." at the cost check: the switch line, then local.
    # F178: five turns to Devil's Advocate from Home: always Devil's Advocate, never a hand-over again.
    "f173_same_agent": [
        *intent("Should we open an office in Dubai?"),
        Step("Yes", "advisor", until=PROPOSAL),
        Step("Good to go", "advisor", until=CONCUR, timeout=900),
        Step("I want to speak to Regulatory & Tax", "regulatory_tax"),
        Step(LICENCES, "regulatory_tax"),
        Step("Which of those licences costs the most?", "regulatory_tax"),
        Step("Close the meeting", "advisor", until=CLOSE_ASK, timeout=300),
        Step("Write the memo", "advisor", until=THANKS, timeout=300),
    ],
    "f175_keep_deliberating": [
        *intent("Should we open an office in Dubai?"),
        Step("Yes", "advisor", until=PROPOSAL),
        Step("Good to go", "advisor", until=CONCUR, timeout=900),
        Step("I want to speak to Devil's Advocate", "devils_advocate"),
        Step("Continue", "devils_advocate", until=TIME_ASK, timeout=120),
        Step(KEEP_WITH_TASK, "regulatory_tax"),
        Step("Close the meeting", "advisor", until=CLOSE_ASK, timeout=300),
        Step("Write the memo", "advisor", until=THANKS, timeout=300),
    ],
    "f176_local_on_request": [
        *intent("Should we open an office in Dubai?"),
        Step("Yes", "advisor", until=PROPOSAL),
        Step("Good to go", "advisor", until=CONCUR, timeout=900),
        Step(LOCAL_ASK, "advisor", until=LIMIT_SWITCH, before={"type": "dev_cost_check"}),
        Step("I want to speak to the Financial Analyst", "financial_analyst"),
        Step("Can we afford it?", "financial_analyst"),
        Step("Close the meeting", "advisor", until=CLOSE_ASK, timeout=300),
        Step("Write the memo", "advisor", until=THANKS, timeout=300),
    ],
    "f178_one_to_one_home": [
        Step("I want to speak to Devil's Advocate", "devils_advocate"),
        *[Step(said, "devils_advocate") for said in HOME_TURNS],
    ],
    # --- B1 of Context & deliberation (design part 8 a-d) ------------------------------------------------------------
    # a: "Thank you" ends a one-to-one (decision 3). b: a one-to-one after a closed meeting seats only its agent.
    # c: "add X" from the boardroom outside a meeting. d: an absent agent's seat shows with its announcement.
    "b1_thank_you": [
        Step("I want to speak to Devil's Advocate", "devils_advocate"),
        Step("What worries you most?", "devils_advocate"),
        Step("Thank you.", "advisor", until="I'm back"),
        Step("What should we look at next?", "advisor"),
    ],
    "b1_seats_after_close": [
        *intent("Should we open an office in Dubai?"),
        Step("Yes", "advisor", until=PROPOSAL),
        Step("Good to go", "advisor", until=CONCUR, timeout=900),
        Step("Close the meeting", "advisor", until=CLOSE_ASK, timeout=300),
        Step("Keep it open", "advisor", timeout=120),
        Step("I want to speak to Devil's Advocate", "devils_advocate"),
        Step("What worries you most?", "devils_advocate"),
        Step("That's all, thanks.", "advisor", until="I'm back"),
    ],
    "b1_add_from_boardroom": [
        Step("I want to speak to Devil's Advocate", "devils_advocate"),
        Step("Can I get People & Ops in the boardroom?", "people_ops", until="People & Ops here."),
        Step("Who would run the office?", "people_ops"),
        Step("Thank you.", "advisor", until="I'm back"),
    ],
    "b1_absent_agent": [
        *intent("Should we open an office in Dubai?"),
        Step("Yes", "advisor", until=PROPOSAL),
        Step("Good to go", "advisor", until=CONCUR, timeout=900),
        Step("I want to speak to the Prioritiser", "prioritiser", until="has joined."),
        Step("What comes first?", "prioritiser"),
        Step("Thanks, that's all.", "advisor"),
        Step("Close the meeting", "advisor", until=CLOSE_ASK, timeout=300),
        Step("Write the memo", "advisor", until=THANKS, timeout=300),
    ],
    # --- B1b (founder test 11 Dec on cc98561, his own words) ---------------------------------------------------------
    # switch to local in natural words (by rule, no re-confirm, no offer, no topic); a status question answered from the
    # record; a second "add" of a member already seated; "Close the meeting." with no meeting open
    "b1_local_natural": [
        Step("Advisor, can we switch over to the local model?", "advisor", until="local"),
        Step("Now I want you to change over to the local LLM, that is AI model.", "advisor", until="local"),
        Step("Yes.", "advisor", timeout=60),
        Step("Are you on local model now?", "advisor", until="local model"),
    ],
    "b1_status": [
        Step("Are you on local model now?", "advisor", until="We're on"),
        Step("Is it on local or Groq?", "advisor", until="on the local model"),
        Step("Can you check my API keys?", "advisor", until="Settings"),
    ],
    "b1_second_add": [
        Step("I want to speak to Devil's Advocate", "devils_advocate"),
        Step("Can I get People & Ops in the boardroom?", "people_ops", until="People & Ops here."),
        Step("Can I get People & Ops in the boardroom?", "advisor", until="People & Ops is "),
        Step("Who would run the office?", "people_ops"),
    ],
    "b1_close_no_meeting": [
        Step("Close the meeting.", "advisor", until="no meeting open"),
        Step(
            "I'm sorry. Can I get Prioritiser? I want to speak to Prioritiser.",
            "prioritiser",
            until="Prioritiser here.",
        ),
        Step("What comes first?", "prioritiser"),
        Step("Thank you.", "advisor", until="I'm back"),
    ],
    # --- B1c (founder test 11 Dec ~15:30-16:30 IST on 7d2d230, Local qwen3:8b; his own words) -----------------------
    # every owner turn gets an answer (a holding line, then the answer or a plain fallback); "Please speak up."; status
    # questions in more words and a yes to her own question about the model; talk to the agent just seated; a new
    # question to an agent is answered, not "I covered that earlier"
    "b1_dubai_speak_up": [
        Step("Advisor, can we switch over to the local model?", "advisor", until="local"),
        Step("I want to start the Dubai office.", "advisor", timeout=60),
        Step("Please speak up.", "advisor", until="I'm here", timeout=30),
    ],
    "b1_status_more": [
        Step("Advisor, can we switch over to the local model?", "advisor", until="local"),
        Step("Are you on local model now?", "advisor", until="local model"),
        Step("I asked you, are you on local model now?", "advisor", until="local model"),
        Step("Did you switch?", "advisor", until="local model"),
        Step("Which model now?", "advisor", until="local model"),
        Step("Yeah, you could answer that.", "advisor", timeout=60),
    ],
    "b1_seated_agent": [
        Step("I want to speak to Devil's Advocate", "devils_advocate"),
        Step("Can I get Prioritiser?", "prioritiser", until="Prioritiser here."),
        Step("I want to speak to Prioritiser.", None, until="Prioritiser", timeout=60),
        Step("What comes first?", "prioritiser"),
        Step("Thank you.", "advisor", until="I'm back"),
    ],
    "b1_new_question": [
        Step("I want to speak to People & Ops", "people_ops"),
        Step("Who would run the office?", "people_ops"),
        Step("What are the first steps?", "people_ops"),
        Step("Thank you.", "advisor", until="I'm back"),
    ],
    # --- B1d (founder voice test 11 Dec on 383734f, Local qwen3:8b; his own words) ---------------------------------
    # in an open meeting a question to a named agent is answered at the table (never a separate one-to-one), the agent
    # answers the question (never "Financial Analyst here. Which numbers ...?"), a complaint is never a new question
    # (nothing parked), a name only mentioned keeps the floor holder, a correction is acknowledged, the close by rule,
    # "talk to you later" pauses
    "b1d_room": [
        *intent("Should we open an office in Dubai?"),
        Step("Yes", "advisor", until=PROPOSAL),
        Step("Good to go", "advisor", until=CONCUR, timeout=900),
        Step("Financial Analyst, do you think we can spend that kind of money?", "financial_analyst"),
        Step("I want Financial Analyst to respond", "financial_analyst"),
        Step(
            "Don't ask me that question again\u2026 tell me whether we have money or not.",
            "financial_analyst",
        ),
        Step("I want Devil's Advocate to respond.", "devils_advocate"),
        Step("Are you okay with our priorities as set by Prioritiser?", "devils_advocate"),
        Step("Next time, make sure I get an answer directly.", "advisor", until="Understood."),
        Step("Let's close this meeting.", "advisor", until=CLOSE_ASK, timeout=300),
        Step("I want to talk to you later. Not now.", "advisor", until="I'll be here when you're ready", linger=3.0),
    ],
    # B1e (founder voice test 12 Dec on 65ddfa6): items 1 and 2 at the table, in the founder's words. The check-in
    # comes with a call waiting at the gate (the fake model waits there as a cloud call does, `dev_cost_check`).
    "b1e_room": [
        *intent("Should we open an office in Dubai?"),
        Step("Yes", "advisor", until=PROPOSAL),
        Step("Good to go", "advisor", until=CONCUR, timeout=900),
        Step("Can I get Prioritiser?", "prioritiser", until="has joined."),
        Step("What should be our priority now?", "prioritiser"),
        Step("Financial Analyst, do you think we can spend that kind of money?", "financial_analyst"),
        Step(
            "Devil's Advocate, are you okay with our priorities?",
            "advisor",
            until="Shall I continue?",
            before={"type": "dev_cost_check"},
        ),
        Step("Continue, please.", "advisor", until="carrying on"),
        Step("Is the answer ready?", "devils_advocate"),
    ],
    # B1f (founder cloud test 13 Dec on 23ab193, Groq): the founder's lines, in order. The Prioritiser is slow (as
    # throttled Groq was, longer than the 8 s a hand-over waits) and the Financial Analyst's own call fails once (the
    # 429): every answer to the owner is said, by the agent asked, never the Advisor in its place.
    "b1f_room": [
        *intent("Should we open an office in Dubai?"),
        Step("Yes", "advisor", until=PROPOSAL),
        Step("Good to go", "advisor", until=CONCUR, timeout=900),
        Step("I want to get Prioritiser.", "prioritiser", until="has joined."),
        Step(
            "What should be our priority now?",
            "prioritiser",
            before={"type": "dev_agent", "agent": "prioritiser", "delay_s": 10},
        ),
        Step("What should be our priority now?", "prioritiser"),
        Step("Financial Analyst, what's your take on that?", "financial_analyst"),
        Step("Prioritiser, what's your take on that?", "prioritiser"),
        Step(
            "Yeah. What did it? Devil's Advocate to speak about this whatever financial analyst spoke now.",
            "devils_advocate",
            before={"type": "dev_agent", "agent": "prioritiser", "delay_s": 0},
        ),
        Step("I want Devil's Advocate's input on Financial Analyst points.", "devils_advocate"),
        Step("I want Financial Analyst to respond.", "financial_analyst"),
        Step(
            "Financial Analyst, do you think we have that kind of money to spend?",
            cut=0.5,
            before={"type": "dev_agent", "agent": "financial_analyst", "delay_s": 3},
        ),
        Step("to appoint a remote rep in Dubai?", cut=0.5),
        Step("in January, 2027?", "financial_analyst"),
        Step("Let's do local.", "advisor", until="local"),
        Step(
            "Financial Analyst, what would a remote rep cost us then?",
            "financial_analyst",
            before={"type": "dev_agent", "agent": "financial_analyst", "fail": True},
        ),
        Step("Let's close this meeting.", "advisor", until=CLOSE_ASK, timeout=300),
    ],
    # B2b (14 Dec, cloud Groq): the founder's exact lines. A slow team (its research takes 20 s, as on a throttled
    # cloud model) agreed with "That's okay"; then the add phrasings, a hand from George's own findings, and the
    # yes/no question to George about what the Prioritiser mentioned
    "b2b_room": [
        *intent("Should we open an office in Dubai?"),
        Step("Yes", "advisor", until=PROPOSAL),
        Step("That's okay.", "advisor", until=CONCUR, timeout=900, before={"type": "dev_team", "delay_s": 40}),
        Step("Can we get People & Ops in the meeting, Neera?", "people_ops", until="has joined."),
        Step("I want to get Prioritiser into the boardroom.", "prioritiser", until="has joined."),
        Step("What should be our priority now?", "prioritiser"),
        Step(
            "George, do we have enough money to start Dubai office or whatever Prioritiser mentioned now?",
            "financial_analyst",
        ),
        Step("Let's close this meeting.", "advisor", until=CLOSE_ASK, timeout=300),
    ],
    # B3 C2: no re-confirm on the local path either; every turn that states a decision is summed up and offered
    "f141_home_decision": [
        Step("Can I start a Dubai office?", "advisor", until=DEEPER, timeout=30),
        Step(
            "I have a few customers in Dubai who require support. So I want to start an office over there.",
            "advisor",
            until="dig into that?",  # the offer again, in other words (never the same line twice)
            timeout=30,
        ),
        # B2b-fix item 2: an open decision ("planning to") is deliberated, never re-confirmed
        Step("We are planning to open a branch in Riyadh.", "advisor", until="?", timeout=30),
    ],
    # B2b-fix (founder Windows test 14 Dec 15:01-15:15 IST, cloud Groq, on 5479f5f): the founder's lines, in order. An
    # open decision on Home (no re-confirm), a raised hand that waits while the owner says "continue", the owner
    # pointing at it, the money verdict on Sarah's option, the four ways of bringing People & Ops in (one while the
    # spend check-in waits), and the switch to local with a call waiting at the gate.
    "b2b_fix_afternoon": [
        Step("I'm thinking of starting Dubai office.", "advisor", until="?"),
        Step("Our clients there keep asking for local support", "advisor", until="?"),
        Step("We'd want it running before March", "advisor", until=DEEPER),
        Step("Yes", "advisor", until=PROPOSAL),
        Step("That's okay.", "advisor", until=CONCUR, timeout=900),
        Step("I want to get Prioritiser into the boardroom.", "prioritiser", until="has joined."),
        Step("Sarah, what should we do first?", "prioritiser"),
        Step(
            "George, do you have enough money with us to whatever Sarah said?",
            "financial_analyst",
            until=DA_POINT,  # B4-fix6 D2: Victor's hand gets the floor when George has finished, with no word of his
            before={"type": "dev_agent", "agent": "devils_advocate", "disagree": DA_POINT},
        ),
        Step("Keep hashing out things."),
        Step("I think Devil's Advocate had a point. He had raised his hands."),
        Step("Can we get people and scout inside the boardroom?", "advisor", until="has joined."),
        Step("Meera, can you get People & Scout in the boardroom?", "advisor"),
        Step(
            "I wanted the People & Scout to be part of this discussion.",
            "advisor",
            before={"type": "dev_cost_check"},
        ),
        Step("Now I want Meera to get People & Scout in the boardroom.", "advisor"),
        Step("Change to the local model.", "advisor", until="local"),
        Step("Let's close this meeting.", "advisor", until=CLOSE_ASK, timeout=300),
    ],
    # B3 Part 0 (founder retests of PR #27, 14 Dec 21:25-21:50 IST, cloud Groq): the evening's lines in order
    "b3_evening": [
        Step("SHO is the cloud model.", "advisor", until="Switch to the cloud model?"),
        Step("No.", "advisor", until="we stay on the model", timeout=60),
        *intent("Should we open an office in Dubai?"),
        Step("Yes", "advisor", until=PROPOSAL),
        Step("Take me to the boardroom.", "advisor", until=CONCUR, timeout=900),
        Step("Is there a political analyst in Dubai who can also participate?", "advisor", until="Want one of them?"),
        Step("Can you get the political analyst in the boardroom?", "advisor", until="no political analyst"),
        Step("George, do we have enough money for the travel-led pilot?", "financial_analyst"),
        Step("Victor, what's your take on that?", "devils_advocate"),
        Step("Leo, what is the situation in Dubai?", "market_scout"),
        Step("Leo, are you still thinking?", "advisor"),
        Step("Nobody is speaking.", "advisor"),
        Step("Yeah, team is not responding at all.", "advisor"),
        Step("Close the meeting, Meera.", "advisor", until=CLOSE_ASK, timeout=300),
    ],
    # B3 D1 (design part 9): threads and memory. b3_dubai_kept keeps Dubai open; the backend is restarted before
    # b3_next_day (RESTART_BEFORE), which continues it the next day from Home (G11): no introductions, where it stands,
    # the open items first; then each agent's memory before and after a switch of model.
    "b3_dubai_kept": [
        *intent("Should we open an office in Dubai?"),
        Step("Yes", "advisor", until=PROPOSAL),
        Step("That's okay.", "advisor", until=CONCUR, timeout=900),
        Step("George, what would one remote rep cost us?", "financial_analyst"),
        Step("Close the meeting", "advisor", until=CLOSE_ASK, timeout=300),
        Step("Keep it open", "advisor", until=THANKS, timeout=300),
    ],
    "b3_next_day": [
        Step("Continue a discussion.", "advisor", until=BACK_TO, timeout=60),
        Step("Yes, let's start there.", "financial_analyst", until="I said"),
        Step("George, what did you say about the money last time?", "financial_analyst", until="I said"),
        Step("What did we decide last time about Dubai?", "advisor", until="decided"),
        Step("Switch to the local model.", "advisor"),
        Step("George, what did you say about the money last time?", "financial_analyst", until="I said"),
        Step("Close the meeting", "advisor", until=CLOSE_ASK, timeout=300),
        Step("Keep it open", "advisor", until=THANKS, timeout=300),
    ],
    # B3 A3: a one-to-one carries its thread: George, alone, answers from his memory of the Dubai thread
    "b3_one_to_one": [
        Step("I want to speak to the Financial Analyst", "financial_analyst"),
        Step("George, what did you say about the money last time?", "financial_analyst", until="I said"),
        Step("Thank you.", "advisor"),
    ],
    # B3 A3: a new topic that matches a kept thread: she asks, never merges; a different topic is never asked about
    "b3_thread_match": [
        Step("Should we open an office in Dubai?", "advisor", until="?"),
        Step("Our clients there keep asking for local support", "advisor", until="?"),
        Step("We'd want it running before March", "advisor", until=THREAD_ASK),  # said with the sum-up
        Step("It's new.", "advisor", until=DEEPER),
        Step("Not now, thanks.", "advisor"),
    ],
    # B3 C1: Home intent in at most 3 turns: a fact in her first reply, the sum-up with his time and limit, the offer
    "b3_home_intent": [
        Step("I'm thinking of hiring a CFO.", "advisor", until="?"),
        Step("Our books are getting complicated and investors ask for forecasts", "advisor", until="?"),
        Step("Before June, and under 40 lakh a year.", "advisor", until=DEEPER, timeout=60),
        Step("Not now, thanks.", "advisor"),
    ],
    # B3-fix item 15 (founder's Windows test 15 Dec, checklist steps 7, 7b, 7c, 8; his own lines). Run after
    # b3_dubai_kept (Dubai kept open). b3fix_*_qwen run the same lines with a fake local model that answers the
    # understanding step as qwen3:8b does (a chat reply of its own for every line; see SCRIPT_ENV).
    "b3fix_threads": [
        Step("Should we hire a CFO?", "advisor", until="?", timeout=30),  # 7: her CFO questions, nothing on Dubai
        Step("Not now, thanks.", "advisor", timeout=30),
        Step("Should we open a sales office in Dubai?", "advisor", until="?", timeout=30),  # 7b
        Step("Our clients there keep asking for local support", "advisor", until="?", timeout=30),
        Step("We'd want it running before March", "advisor", until=THREAD_ASK, timeout=30),
        Step("It's new.", "advisor", until=DEEPER, timeout=30),  # 7c
        Step("Not now, thanks.", "advisor", timeout=30),
        Step("Should we open a sales office in Dubai?", "advisor", until="?", timeout=30),
        Step("Our clients there keep asking for local support", "advisor", until="?", timeout=30),
        Step("We'd want it running before March", "advisor", until=THREAD_ASK, timeout=30),
        Step("Pick it up.", "advisor", until=BACK_TO, timeout=60),
        Step("Close the meeting", "advisor", until=CLOSE_ASK, timeout=90),
        Step("Keep it open", "advisor", until=THANKS, timeout=90),
    ],
    "b3fix_cfo": [  # 8
        Step("I'm thinking of hiring a CFO.", "advisor", until="?", timeout=30),
        Step("Our books are getting complicated and investors ask for forecasts.", "advisor", until="?", timeout=30),
        Step("Before June, and under 40 lakh a year.", "advisor", until=DEEPER, timeout=60),
        Step("Not now, thanks.", "advisor", timeout=30),
    ],
}
# B3-fix2 item 1 (15 Dec evening, Groq free tier): a team of six works against a fake Groq that refuses calls over
# 8,000 tokens a minute, while the founder talks to Meera. Her first words come within 2.5 s of each of his turns, and
# no silence in the room is longer than 8 s (counts "slow first words" and "silence over 8 s", this script only).
SCRIPTS["b3fix2_tpm"] = [
    *intent("Should we open an office in Dubai?"),
    Step("Yes", "advisor", until=PROPOSAL),
    # the team's research takes 25 s (as on the throttled cloud that evening): her two questions come while it works
    Step(
        "Add People & Ops and Regulatory & Tax.",
        "advisor",
        until="Our objective:",
        timeout=120,
        before={"type": "dev_team", "delay_s": 25},
    ),
    Step("Meera, how long will the team take?", "advisor", until="The team is still working", timeout=30),
    Step("Meera, what are they looking at first?", "advisor", until=CONCUR, timeout=300),
    Step("Close the meeting", "advisor", until=CLOSE_ASK, timeout=300),
    Step("Keep it open", "advisor", until=THANKS, timeout=300),
]
TIMED_FIRST_WORDS = {"b3fix2_tpm": 2.5}  # B3-fix2 item 1: her first words after every owner turn, at most this long
SCRIPTS["b3fix_threads_qwen"] = SCRIPTS["b3fix_threads"]
SCRIPTS["b3fix_cfo_qwen"] = SCRIPTS["b3fix_cfo"]
# B3-fix3 item 1/4 (founder's local test 16 Dec): the Dubai meeting kept open and continued the next day, with a fake
# local model that answers the understanding step as qwen3:8b does (a chat reply of its own for every line)
SCRIPTS["b3_dubai_kept_qwen"] = SCRIPTS["b3_dubai_kept"]
SCRIPTS["b3_next_day_qwen"] = SCRIPTS["b3_next_day"]
SCRIPTS["b3fix2_tpm_qwen"] = SCRIPTS["b3fix2_tpm"]
TIMED_FIRST_WORDS["b3fix2_tpm_qwen"] = TIMED_FIRST_WORDS["b3fix2_tpm"]
# B3-fix4 (founder's local test 17 Dec, real qwen3:8b on e4cf268): the same two days with a fake local model that
# returns the understanding step's real answers of that run (QWEN17_INTENT): the decision summed up at once from the
# first line, the context line not understood, the timing line read as a new decision in his raw words
SCRIPTS["b3_dubai_kept_qwen17"] = SCRIPTS["b3_dubai_kept"]
SCRIPTS["b3_next_day_qwen17"] = SCRIPTS["b3_next_day"]
# B3-fix5 (founder's live test 17 Dec, real qwen3:8b on 59bf965). Run after b3_dubai_kept (Dubai kept open).
# C4: a new decision on the kept topic, "It's new." ("she replies, but gets lost"; the simulator showed "owner turn with
# no reply 1" on it): a new thread with a distinct title, and the meeting goes on with the new question.
SCRIPTS["b3fix5_its_new"] = [
    Step("Should we open an office in Dubai before March?", "advisor", until="?", timeout=60),
    Step("Our clients there keep asking for local support", "advisor", until="?", timeout=60),
    Step("We'd want it running before March", "advisor", until=THREAD_ASK, timeout=60),
    Step("It's new.", "advisor", until=DEEPER, timeout=60),
    Step("Yes", "advisor", until=PROPOSAL),
    Step("That's okay.", "advisor", until=CONCUR, timeout=300),
    Step("Close the meeting", "advisor", until=CLOSE_ASK, timeout=120),
    Step("Keep it open", "advisor", until=THANKS, timeout=120),
]
# C1: her own "Sorry, I didn't follow that." comes back as his line right after she moves to the boardroom; the local
# model reads it as a new decision (as qwen3:8b did). No new decision, no new thread; the meeting carries on.
ECHO_LINE = "Sorry, I didn't follow that."
SCRIPTS["b3fix5_echo"] = [
    *intent("Should we hire a CFO?"),
    Step("Yes", "advisor", until=PROPOSAL),
    # the line comes once the opening round is over: said during the round it waits for the round (the floor queue, B4),
    # which a slow runner counts as a silence (CI Windows on d34d44f: 4.3 s and 8.1 s)
    Step("That's okay.", "advisor", until="boardroom", timeout=60, linger=25),
    Step(ECHO_LINE, "advisor", until="go over again", timeout=60),
    Step("Close the meeting", "advisor", until=CLOSE_ASK, timeout=120),
    Step("Keep it open", "advisor", until=THANKS, timeout=120),
]
QWEN17_ECHO = {
    ECHO_LINE: {"action": "new_decision", "decision": "sorry I didn't follow that", "reply": "", "confidence": 0.9},
    "Should we open an office in Dubai before March?": {
        "action": "new_decision", "decision": "open an office in Dubai before March", "reply": "", "confidence": 0.9,
    },
    "It's new.": {"action": "new_decision", "decision": "it's new", "reply": "", "confidence": 0.9},
}  # fmt: skip
SCRIPTS["b3fix5_its_new_qwen17"] = [  # qwen3:8b sums up the decision from the first line: her thread question at once
    Step("Should we open an office in Dubai before March?", "advisor", until=THREAD_ASK, timeout=60),
    *SCRIPTS["b3fix5_its_new"][3:],
]
SCRIPTS["b3fix5_echo_qwen17"] = SCRIPTS["b3fix5_echo"]
# B3-fix item 15: these start on their own backend (SCRIPT_ENV) with the kept threads and meeting records of the
# first backend copied in (the Dubai office kept open by b3_dubai_kept, run before them), as after an app restart
KEPT_THREADS_FROM_FIRST = {"b3fix_threads_qwen"}
# B3 D1: the backend is stopped and started again (same data folder) before these scripts: memory survives a restart
RESTART_BEFORE = {"b3_next_day", "b3_next_day_qwen", "b3_next_day_qwen17"}
# Scripts that need their own fake backend (started for them, with these settings on top).
SCRIPT_ENV: dict[str, dict[str, str]] = {
    # B1: each one-to-one question gets its own answer, as a real model gives (the fake's one line for everything would
    # be said twice: a loop the founder never hears)
    **{
        name: {"LLM_FAKE_TEXT": json.dumps({"by_turn": B1_ANSWERS})}
        for name in (
            "b1_thank_you",
            "b1_seats_after_close",
            "b1_add_from_boardroom",
            "b1_absent_agent",
            "b1_local_natural",
            "b1_status",
            "b1_second_add",
            "b1_close_no_meeting",
            "b1_dubai_speak_up",
            "b1_status_more",
            "b1_seated_agent",
            "b1_new_question",
            "b1d_room",
            "b1e_room",
            "b1f_room",
            "b2b_room",
            "b2b_fix_afternoon",
            "b3_evening",
            "b3_dubai_kept",
            "b3_next_day",
            "b3_one_to_one",
            "b3_thread_match",
            "b3_home_intent",
            "b3fix_threads",
            "b3fix_cfo",
        )
    },
    "b3fix2_tpm": {
        "LLM_FAKE_CLOUD_TPM": "8000",
        "CLOUD_ALLOWED": "true",
        "LLM_PRICES": json.dumps({"openai/gpt-oss-120b": [0.15, 0.6]}),  # the cap counts the fake Groq's calls
        "LLM_FAKE_TEXT": json.dumps({"by_turn": B1_ANSWERS}),
    },
    "f141_home_decision": {
        "LLM_FAKE_INTENT": '{"action": "confirm_intent", "decision": "", "reply": "", "confidence": 0.9}',
        "CLOUD_ALLOWED": "false",  # Local only, as on the founder's PC that evening
    },
    "f125_close_restart": {"FOUNDEROS_STAGE_DELAY_S": "4"},
    # F150: the understanding step answers these turns as a cloud model did on 9 Dec (an offer, a question); the rest
    # fall back to the rules, as before
    "f150_switch_context": {
        "LLM_FAKE_INTENT": json.dumps(
            {
                "by_turn": {
                    "Can somebody explain more about the runway?": {
                        "action": "chat",
                        "reply": "The Financial Analyst can walk you through the runway. Does that sound good?",
                        "confidence": 0.9,
                    },
                    "Who has looked at the rivals there?": {
                        "action": "chat",
                        "reply": "The Market Scout has looked at the rivals. Shall I bring them in?",
                        "confidence": 0.9,
                    },
                    "Yes": {"action": "offer_deeper_look", "reply": "", "confidence": 0.9},
                }
            }
        )
    },  # the team is still working when the meeting is closed
    "f120_caveat": {"LLM_FAKE_TEXT": "Costs only; no new revenue is assumed."},
    "f168_next_steps": {"VOICE_TIME_BOX_S": "5"},  # the time-box question comes after the next one-to-one answer
    # Fix round 11: the understanding step reads these turns as Groq did on 10 Dec (a talk-to the agent who already
    # has the floor; the licensing question as a chat of the Advisor's own)
    "f173_same_agent": {
        "LLM_FAKE_INTENT": json.dumps(
            {
                "by_turn": {
                    said: {"action": "talk_to", "agent": "regulatory_tax", "reply": "", "confidence": 0.9}
                    for said in (LICENCES, "Which of those licences costs the most?")
                }
            }
        )
    },
    "f175_keep_deliberating": {"VOICE_TIME_BOX_S": "5"},
    # B3-fix item 15: the understanding step answers as qwen3:8b did on 15 Dec: a chat reply of its own for each line
    # (it restates and asks back), never the action the rules expect
    **{
        name: {
            "LLM_FAKE_INTENT": json.dumps({"action": "chat", "reply": QWEN_CHAT, "decision": "", "confidence": 0.9}),
            "LLM_FAKE_TEXT": json.dumps({"by_turn": B1_ANSWERS}),
        }
        for name in (
            "b3fix_threads_qwen",
            "b3fix_cfo_qwen",
            "b3_dubai_kept_qwen",
            "b3_next_day_qwen",
            "b3fix2_tpm_qwen",
        )
    },
    "f178_one_to_one_home": {
        # each question gets its own answer, as a real model gives (the fake's one "OK." for everything would make
        # Devil's Advocate say its one fallback line five times: a loop the founder never heard)
        "LLM_FAKE_TEXT": json.dumps({"by_turn": DA_ANSWERS}),
        "LLM_FAKE_INTENT": json.dumps(
            {
                "by_turn": {
                    said: (
                        {"action": "chat", "reply": "Licences in Dubai depend on the free zone.", "confidence": 0.9}
                        if "licensing" in said
                        else {"action": "talk_to", "agent": "devils_advocate", "reply": "", "confidence": 0.9}
                    )
                    for said in ["I want to speak to Devil's Advocate", *HOME_TURNS]
                }
            }
        ),
    },
}
# B3-fix4: the understanding step's answers on the founder's PC (17 Dec, real qwen3:8b): exactly these, the rest the
# schema's minimal answer (the rules take it)
SCRIPT_ENV.update(
    {
        name: {
            "LLM_FAKE_INTENT": json.dumps({"by_turn": QWEN17_INTENT}),
            "LLM_FAKE_TEXT": json.dumps({"by_turn": B1_ANSWERS}),
            "CLOUD_ALLOWED": "false",
        }
        for name in ("b3_dubai_kept_qwen17", "b3_next_day_qwen17")
    }
)
# B3-fix5: as qwen3:8b answered on 17 Dec (the echo and "It's new." read as new decisions in their raw words)
SCRIPT_ENV.update(
    {
        name: {
            "LLM_FAKE_INTENT": json.dumps({"by_turn": {**QWEN17_INTENT, **QWEN17_ECHO}}),
            "LLM_FAKE_TEXT": json.dumps({"by_turn": B1_ANSWERS}),
            "CLOUD_ALLOWED": "false",
        }
        for name in ("b3fix5_its_new_qwen17", "b3fix5_echo_qwen17")
    }
)
KEPT_THREADS_FROM_FIRST.update({"b3fix5_its_new_qwen17", "b3fix5_its_new"})
# its own backend, as after a restart
SCRIPT_ENV["b3fix5_its_new"] = {"LLM_FAKE_TEXT": json.dumps({"by_turn": B1_ANSWERS})}
# C4: the plan takes 6 s, as qwen3:8b's planner does (longer on the founder's PC); her first words after "It's new."
# come at once all the same (on 59bf965 nothing was said until the plan was made: "owner turn with no reply")
SCRIPT_ENV["b3fix5_its_new_qwen17"]["FOUNDEROS_PLAN_DELAY_S"] = "6"
TIMED_FIRST_WORDS["b3fix5_its_new_qwen17"] = 2.5
# B3-fix3 item 4: the team run of b3fix2_tpm on Local only, as on the founder's PC on 16 Dec
SCRIPT_ENV["b3fix2_tpm_qwen"] = {**SCRIPT_ENV["b3fix2_tpm_qwen"], "CLOUD_ALLOWED": "false"}
# B4a (design 4.2): on a fake Strata that has only just loaded: she says it once, and the talk goes on by the rules
SCRIPTS["b4_warming_up"] = [
    Step("Should we open an office in Dubai?", "advisor", until=WARMING_LINE),
    Step("Our clients there keep asking for local support", "advisor", until="?"),
    Step("We'd want it running before March", "advisor", until=DEEPER),
]
SCRIPT_ENV["b4_warming_up"] = {"LLM_PROVIDER": "strata", "VOICE_INTENT_ON_FAKE": "true"}

# --- B4b (design section 9, A1-A10): the founder's lines of 17 Dec, each fails --strict -----------------------------
LEFT_OPEN = "Shall we start there?"
CLOSE_KEEP = [
    Step("Close the meeting", "advisor", until=CLOSE_ASK, timeout=120),
    Step("Keep it open", "advisor", until=THANKS, timeout=120),
]
THERE = ["Let's start over there", "Yes, let's begin there", "We can start there", "Let's go there first",
         "Sure, let's begin with that", "Start from there", "Go with that one first", "Okay, let's do that first",
         "Right, let's get into it", "Let's dive in", "That's a good place to start"]  # fmt: skip
AHEAD = ["Yeah, let's move ahead", "Yes, let's go ahead", "Let's carry on with it", "Let's go ahead with that",
         "Yes, let's continue", "Let's get going", "Sure, let's proceed", "Let's move forward", "Let's go for it",
         "Okay, let's get back to it", "Let's resume"]  # fmt: skip
# B4-fix2 F18: his ways of picking it up on 29 Dec (all but the last were "leave it open")
PICKS = ["Okay. Pick Dubai office.", "You picked it back up", "Pick that.", "That one.", "Yes, pick it up."]
# dev_restart: as the next day, in a new app process (within one process a kept meeting is "Welcome back. …", §11.13)
CONTINUE_DUBAI = Step("Continue a discussion", "advisor", until=LEFT_OPEN, timeout=30, before={"type": "dev_restart"})
SCRIPTS["b4_team_all"] = [  # A1: the agreed team is seated, and no team works before he says so
    CONTINUE_DUBAI,
    Step("Drop Victor", "advisor", timeout=60),
    Step("Bring the entire team", "advisor", timeout=60),
    *CLOSE_KEEP,
]
SCRIPTS["b4_talk_others_stay"] = [  # A2
    CONTINUE_DUBAI,
    Step("Talk to Market Scout with others present", "market_scout", timeout=60),
    Step("Back to the Advisor", "advisor", timeout=60),
    *CLOSE_KEEP,
]
SCRIPTS["b4_drop_restore"] = [
    CONTINUE_DUBAI,
    Step("Drop Victor", "advisor", timeout=60),
    Step("Bring the others back", "advisor", timeout=60),
    *CLOSE_KEEP,
]
# A3, A6: every wording is a meeting of its own: the open item goes to its owner; the thread is picked up, no interview
WORDINGS = {
    "b4_start_over_there": [
        [CONTINUE_DUBAI, Step(words, "financial_analyst", timeout=60), *CLOSE_KEEP] for words in THERE
    ],
    "b4_pickup_move_ahead": [
        [Step(words, "advisor", until=BACK_TO, timeout=30, before={"type": "sim_opening"}), *CLOSE_KEEP]
        for words in AHEAD
    ],
    "b4fix2_pick": [
        [Step(words, "advisor", until=BACK_TO, timeout=30, before={"type": "sim_opening"}), *CLOSE_KEEP]
        for words in PICKS
    ],
}
ALL_WORDINGS = {name: [f"{name}_{n + 1}" for n in range(len(steps))] for name, steps in WORDINGS.items()}
for _name, _all in WORDINGS.items():
    SCRIPTS.update(zip(ALL_WORDINGS[_name], _all, strict=True))
SCRIPTS["b4_raw_words"] = [  # A4, A5: what he tells her is context; only the choice he puts is the decision
    Step("Something has been on my mind lately", "advisor", until="?"),
    Step("Local customers are asking for a place to visit", "advisor", until="?"),
    Step("It's a local office for customers", "advisor", until="?"),
    Step("Our clients would love it", "advisor", until="?"),
    Step("Should we open a small office in Dubai?", "advisor", until="whether to open a small office in Dubai"),
    Step("Not now, thanks.", "advisor"),
]
NO_MODEL = "My full model isn't available right now"
SCRIPTS["b4_no_model"] = [  # A7: ten turns with nothing answering: honest, no question twice, no team
    Step("Should we open an office in Dubai?", "advisor", until=NO_MODEL, before={"type": "sim_model", "down": True}),
    *[
        Step(words, "advisor", timeout=30)
        for words in (
            "Our clients there keep asking for local support", "We'd want it running before March", "Yes",
            "What do you think about it?", "It is mostly for support", "Should we hire a CFO?", "Tell me more",
            "I think it would help", "So what now?",
        )
    ],
]  # fmt: skip
SCRIPTS["b4_model_returns"] = [  # requirement 9: said once, and the saved thread is offered; no meeting by itself
    Step("Should we sponsor a trade fair?", "advisor", until=NO_MODEL, before={"type": "sim_model", "down": True}),
    # the model answers again a moment later: her own line comes from the health watch, not from a turn of his
    Step("It would be in March", "advisor", until="My full model is back", timeout=90,
         before={"type": "sim_model", "down": False}),
    Step("Not now", "advisor", timeout=30),
]  # fmt: skip
SCRIPTS["b4_memory_echo"] = [  # A8: her own line heard back while the team is at the table, then the vault is read
    *SCRIPTS["b3fix5_echo"][:-2],
    *CLOSE_KEEP,
]
SCRIPTS["b4_reopen_date"] = [  # A10: reopen, look, close: "Kept open on 14 Dec" stays
    CONTINUE_DUBAI,
    Step("Yes, let's start there.", "financial_analyst", timeout=60),
    *CLOSE_KEEP,
]
SCRIPTS["b4fix1_each_line_once"] = [  # F12: with a model that words every line, and sometimes says it twice
    Step("Can I say something?", "advisor"),
    *intent("Should we open an office in Dubai?"),
    Step("Yes", "advisor", until=PROPOSAL),
    Step("Good to go", "advisor", until=CONCUR, timeout=900),
    Step("I agree", "advisor", until=DECIDE, timeout=600),
    *CLOSE_KEEP,
]
SCRIPTS["b4fix1_basic_mode"] = [  # F9: ten lines with nothing answering: figures and past decisions, never a question
    Step("What's our current runway?", "advisor", until=NO_MODEL, before={"type": "sim_model", "down": True}),
    Step("What's our burn?", "advisor", until="burn", timeout=30),
    *[
        Step(words, "advisor", timeout=30)
        for words in (
            "Let's go to the boardroom", "What do we decide last week?", "Should we raise prices by 10%?",
            "How much cash do we have?", "What's our MRR?", "Yes, please", "What's our churn?", "I agree",
        )
    ],
]  # fmt: skip
NO_MUSIC, MUSIC_AGAIN = "Okay, no music.", "I'll play it while the team works."
SCRIPTS["b4fix1_piano"] = [  # F16: a slow team: one line, soft piano, and "No music" is a wish, not a "no" or a "stop"
    *intent("Should we open an office in Dubai?"),
    Step("Yes", "advisor", until=PROPOSAL),
    Step("That's okay.", "advisor", until=MUSIC_LINE, timeout=120, linger=2.5,
         before={"type": "dev_team", "delay_s": 40}),
    Step("No music", "advisor", until=NO_MUSIC, timeout=30),
    Step("Meera, how long will the team take?", "advisor", until=CONCUR, timeout=300),
    Step("Play the music again", "advisor", until=MUSIC_AGAIN, timeout=30),  # the next scripts have it as it was
    *CLOSE_KEEP,
]  # fmt: skip
SCRIPTS["b4fix2_new"] = [  # F18: his new question beside a thread kept open: asked once, "new" in his words, never lost
    Step("Can we do a pop-up store at a trade fair in Dubai?", "advisor", until="?", before={"type": "sim_opening"}),
    Step("Our clients there keep asking for it", "advisor", until="?"),
    Step("We'd want it running before March", "advisor", until=THREAD_ASK, timeout=60),
    Step("This is something which came up to my mind", "advisor", until=DEEPER, timeout=60),
    Step("Not now, thanks.", "advisor"),
]
SCRIPTS["b4fix2_part_time"] = [  # F24: the team works on "part-time"; the full-time findings of before stay out
    Step("Should we hire a part-time CFO?", "advisor", until="?"),
    Step("The books take too much of my time", "advisor", until="?"),
    Step("We'd want it running before March", "advisor", until=DEEPER),
    Step("Yes", "advisor", until=PROPOSAL),
    Step("That's okay.", "advisor", until=CONCUR, timeout=300),
    Step("I agree", "advisor", until=DECIDE, timeout=60),
    *CLOSE_KEEP,
]
SCRIPTS["b4fix2_who"] = [  # F26, F23: Priya has the floor; the host's questions, her name, the whole team
    CONTINUE_DUBAI,
    Step("Can I speak to Priya?", "people_ops", timeout=60),
    # B4-fix3 F26 (31 Dec): with Priya selected this is hers; about Meera's team it stays Meera's
    Step("Do you have a recruitment manager?", "people_ops", timeout=60),
    Step("Is there a recruitment manager on your team?", "advisor", until="Priya covers hiring", timeout=60),
    Step("Priya, what is your name?", "people_ops", until="I'm Priya", timeout=60),
    Step("I want Meera to answer me.", "advisor", timeout=60),
    Step("I need to hear from the people.", "advisor", until="Here's everyone", timeout=60, linger=2.0),
    *CLOSE_KEEP,
]
SCRIPTS["b4fix2_mic"] = [  # F21: muted, then unmuted, at the table and on Home: his voice is heard with no other click
    CONTINUE_DUBAI,
    Step("What's our runway?", timeout=60, before={"type": "sim_mic"}),
    *CLOSE_KEEP,
    Step("What's our burn?", "advisor", timeout=60, before={"type": "sim_mic", "home": True}),
]
SCRIPTS["b4_kept"] = SCRIPTS["b3_dubai_kept"]  # the day before, in the same backend: the thread the next ones open
ON_THE_THREAD = [
    "b4_kept", "b4_reopen_date", "b4_team_all", "b4_talk_others_stay", "b4_drop_restore",
    *ALL_WORDINGS["b4_start_over_there"], *ALL_WORDINGS["b4_pickup_move_ahead"],
    *ALL_WORDINGS["b4fix2_pick"], "b4fix2_who", "b4fix2_mic", "b4fix2_new",
]  # fmt: skip
SEEDED = set(ON_THE_THREAD)
B4B = [*ON_THE_THREAD, "b4_raw_words", "b4_no_model", "b4fix1_basic_mode", "b4_model_returns", "b4_memory_echo"]
for _name in SEEDED:  # one backend for these, with the Dubai thread kept open (b4_kept)
    SCRIPT_ENV[_name] = {"FOUNDEROS_SIM_THREAD": "dubai", "LLM_FAKE_TEXT": json.dumps({"by_turn": B1_ANSWERS})}
SCRIPT_ENV["b4fix2_part_time"] = {"FOUNDEROS_SIM_THREAD": "none", "FOUNDEROS_SIM_FOUND": "cfo"}
SCRIPT_ENV["b4_raw_words"] = {"FOUNDEROS_SIM_THREAD": "none"}
SCRIPT_ENV["b4fix1_each_line_once"] = {
    "FOUNDEROS_SIM_THREAD": "none", "LLM_FAKE_TEXT": json.dumps({"by_turn": B1_ANSWERS, "reword": True}),
}  # fmt: skip
SCRIPT_ENV["b4_no_model"] = {"LLM_PROVIDER": "strata", "VOICE_INTENT_ON_FAKE": "true", "FOUNDEROS_SIM_MODEL": "1"}
SCRIPT_ENV["b4_model_returns"] = {**SCRIPT_ENV["b4_no_model"], "FOUNDEROS_SIM_MODEL": "2"}
SCRIPT_ENV["b4fix1_basic_mode"] = SCRIPT_ENV["b4_no_model"]
SCRIPT_ENV["b4_memory_echo"] = SCRIPT_ENV["b3fix5_echo_qwen17"]
DEFAULT_SCRIPTS = [
    "dubai_5dec",
    "dubai_talk_to",
    "messy_6dec",
    "floor_6dec_pm",
    *[k for k in SCRIPTS if re.match(r"f1\d\d_", k)],
    *[k for k in SCRIPTS if k.startswith(("b1_", "b1d_", "b1e_", "b1f_"))],
    # B3: in this order (kept, restarted, continued, one-to-one, matched); the evening's lines; Home intent
    "b3_dubai_kept",
    "b3_next_day",
    "b3_one_to_one",
    "b3_thread_match",
    "b3_evening",
    "b3_home_intent",
    # B3-fix item 15: checklist steps 7-8 with the fake, then as qwen3:8b answers them (Dubai is kept open by now)
    "b3fix_threads",
    "b3fix_cfo",
    "b3fix_threads_qwen",
    "b3fix_cfo_qwen",
    # B3-fix2 item 1: a team of six on a fake Groq with an 8,000-token minute
    "b3fix2_tpm",
    # B3-fix4 A1-A3: Dubai kept and continued next day, as qwen3:8b answered on 17 Dec
    "b3_dubai_kept_qwen17",
    "b3_next_day_qwen17",
    # B3-fix5 C4, C1: "It's new." on the kept Dubai topic; her echo right after the move to the boardroom
    "b3fix5_its_new",
    "b3fix5_its_new_qwen17",
    "b3fix5_echo",
    "b3fix5_echo_qwen17",
    # B4a: Strata still warming up
    "b4_warming_up",
    # B4b: section 9's carry-overs
    *B4B,
    # B4-fix1: the founder's Windows findings of 25-27 Dec
    "b4fix1_each_line_once",
    "b4fix1_piano",
    # B4-fix2: the founder's re-test of 29-30 Dec (F18, F21 and F26 run on the Dubai thread, in B4B)
    "b4fix2_part_time",
]


# --- the backend ----------------------------------------------------------------------------------------------------
def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def seed_records(data_dir: Path) -> Path:
    """F117/F118: the workspace already holds a meeting record written by the current code (options as strings, talk,
    an owner preference) before the first meeting, as on the founder's PC; later meetings also read the earlier ones."""
    sys.path.insert(0, str(ROOT / "backend"))
    from app.conversation.record import MeetingRecord  # the code that writes them in the app

    folder = data_dir / WORKSPACE / "meetings"
    record = MeetingRecord(
        meeting_id="seed", objective="Should we open an office in Dubai?", workspace=WORKSPACE,
        started=datetime(2026, 12, 6, 9, 0, tzinfo=UTC), folder=folder,
    )  # fmt: skip
    record.options = ["Open in Dubai now", "A travel-led pilot", "Wait a quarter"]
    record.leading = "A travel-led pilot"
    record.note("founder", "I'd rather not hire before we have a client there.")
    record.note("financial_analyst", "Shall I model a smaller team?")
    record.save()
    return folder


def seed_findings(data_dir: Path) -> None:
    """B4-fix2 F24: what the agents kept from an earlier, full-time question (29 Dec, the founder's vault)."""
    sys.path.insert(0, str(ROOT / "backend"))
    from app.knowledge.brains import AgentBrain

    old = "A CFO adds $11,423.62 a month at your average loaded cost and takes 0.75 months off the runway."
    for agent in ("librarian", "financial_analyst", "people_ops"):
        AgentBrain(data_dir / "vault" / WORKSPACE, agent).add_found("Should we hire a CFO?", old, [])


def threads_now(base: str) -> dict[str, dict[str, Any]]:
    with contextlib.suppress(httpx.HTTPError, ValueError, KeyError):
        return {t["id"]: t for t in httpx.get(f"{base}/api/threads", timeout=10).json()["threads"]}
    return {}


def log_errors(log: Path) -> list[str]:
    try:
        text = log.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return [
        line.strip()[:200]
        for line in text.splitlines()
        if any(e in line for e in LOG_ERRORS) and "simulated fault" not in line  # a fault the script asked for
    ]


LIVE: dict[str, Meeting] = {}  # the meeting being played, for the watcher


def unanswered(base: str) -> tuple[float, str, str] | None:
    """The owner's last turn while nothing has been heard after it: (seconds, "meeting n: words", the backend)."""
    m = LIVE.get("meeting")
    if m is None or not m.turns:
        return None
    at, words = m.turns[-1]
    if any(h.at >= at for h in list(m.heard)[-5:]):
        return None
    return m.now() - at, f"meeting {m.number} turn {len(m.turns)}: {words}", base


def late_moments(log: Path) -> list[str]:
    """What the watcher in the backend wrote (scripts/stall_watch.py): the machine paused, the loop was held, or where
    a slow turn was waiting. Shown in the report, never counted."""
    try:
        text = log.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return [f"{line.strip()[:2000]} ({log.name})" for line in text.splitlines() if line.startswith(MARK)]


# Fix round 8: `--local` runs the scripts against the founder's own Ollama qwen3:8b, nothing cloud. Every key is
# blanked (an empty value overrides the one in .env) and cloud use is off; the workspace is the simulator's own fresh
# folder, so no AI model list or saved key is read. Text only: the voice models are not needed.
LOCAL_ONLY_ENV = {
    "LLM_PROVIDER": "ollama",
    "OLLAMA_CHAT_MODEL": "qwen3:8b",
    "FAST_LANE_MODEL": "",
    "DEEP_PROVIDER": "ollama",
    "DECISION_PROVIDER": "fake",
    "CLOUD_ALLOWED": "false",
    "ANTHROPIC_API_KEY": "",
    "GEMINI_API_KEY": "",
    "VERTEX_API_KEY": "",
    "OPENAI_API_KEY": "",
    "OPENAI_COMPATIBLE_API_KEY": "",
    "JEV_API_KEY": "",
    "VOICE_STT": "fake",
    "VOICE_TTS": "fake",
    "QDRANT_URL": "",
}


def local_env(provider: str = "ollama", model: str = "", url: str = "") -> dict[str, str]:
    """B4a: `--local` on Ollama's qwen3:8b, or on Strata (`--provider strata`). No key and no cloud either way."""
    if provider != "strata":
        return {**LOCAL_ONLY_ENV, **({"OLLAMA_CHAT_MODEL": model} if model else {})}
    chosen = {"LLM_PROVIDER": "strata", "LOCAL_LLM_MODEL": model, "LOCAL_LLM_URL": url}
    return {**LOCAL_ONLY_ENV, **{k: v for k, v in chosen.items() if v}}


def warming_strata(switchable: bool = False) -> Any:
    """A fake Strata on this computer that has just loaded: the app's own first prompt gets no answer for two minutes,
    and every later first word takes 1.5 s."""
    sys.path.insert(0, str(ROOT / "backend"))
    from tests.fake_strata import FakeStrata

    if switchable:  # B4b: a quick one that the script takes away and gives back
        fake = FakeStrata(reply="That is worth a careful look.")
        fake.down = True  # not running yet, as when the founder forgot to start it
        return fake.__enter__()
    return FakeStrata(
        reply="That is worth a careful look.", slow_calls=1, slow_s=120.0, cold_s=1.5, cached_s=1.5
    ).__enter__()


def local_name(env: dict[str, str] | None) -> str:
    env = env or LOCAL_ONLY_ENV
    if env["LLM_PROVIDER"] == "strata":
        return f"Strata {env.get('LOCAL_LLM_MODEL', '')}".strip()
    return f"Ollama {env['OLLAMA_CHAT_MODEL']}"


def wait_for_strata(base: str, limit_s: float = 240.0) -> str:
    """The state of Strata once it has warmed up ("ready", "slow"), as the app sees it. Raises when it is not there."""
    deadline, state = time.time() + limit_s, "off"
    while time.time() < deadline:
        view = httpx.get(f"{base}/api/health", timeout=10).json().get("local_model") or {}
        state = view.get("state", "off")
        if state in ("ready", "slow"):
            return str(state)
        time.sleep(1.0)
    raise SystemExit(f"Strata is not ready ({state}: {view.get('detail', '')}). Start it, then run this again.")


class Backend:
    """The real backend on a free port with its own data folder (the Northwind sample data)."""

    def __init__(
        self,
        data_dir: Path,
        log: Path,
        *,
        fake: bool,
        approval: str,
        extra: dict[str, str] | None = None,
        local: dict[str, str] | None = None,
    ) -> None:
        self.extra = dict(extra or {})
        self.local = local
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.data_dir, self.log, self.fake, self.approval = data_dir, log, fake, approval
        self.proc: subprocess.Popen[bytes] | None = None

    def start(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.log.parent.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env.update(
            DATA_DIR=str(self.data_dir),
            WORKSPACE_ID=WORKSPACE,
            VAULT_PATH=str(self.data_dir / "vault"),
            VOICE_MODELS_DIR=str(ROOT / "data" / "models"),
            TEAM_APPROVAL=self.approval,
            CONVERSATION_AGREE_TEAM="true",
            VOICE_SPEC11="true",
            PYTHONUTF8="1",
            PYTHONPATH=os.pathsep.join(  # scripts/stall_watch.py: the app itself, with a watcher for late moments
                [str(ROOT / "backend"), str(ROOT / "scripts"), *filter(None, [os.environ.get("PYTHONPATH")])]
            ),
        )
        if self.fake:
            env.update(
                LLM_PROVIDER="fake",
                EMBED_PROVIDER="fake",
                DECISION_PROVIDER="fake",
                VOICE_STT="fake",
                VOICE_TTS="fake",
                QDRANT_URL="",
                DEEP_PROVIDER="ollama",
                # F117/F118: the understanding step runs (the fake gives no JSON, so the rules still decide), so the
                # Advisor's brain and the memory of earlier meetings are read on every turn, as on the PC.
                VOICE_INTENT_ON_FAKE="true",
            )
        if self.local:
            env.update(self.local)
        env.update(self.extra)
        python = ROOT / ".venv" / "Scripts" / "python.exe"
        exe = str(python if python.is_file() else sys.executable)
        args = [exe, "-m", "uvicorn", "--factory", "stall_watch:create_app", "--host", "127.0.0.1"]
        self.proc = subprocess.Popen(
            [*args, "--port", str(self.port)],
            cwd=ROOT / "backend",
            env=env,
            stdout=self.log.open("wb"),
            stderr=subprocess.STDOUT,
        )
        wait_for_health(self.base, self.proc, self.log)

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                self.proc.wait(15)
            if self.proc.poll() is None:
                self.proc.kill()


def engine_figures(base: str, run_ids: set[str]) -> list[tuple[float, str]]:
    """B3-fix2 item 15: the figures the engine computed for the meeting's runs (the decision frame, the impact, the cash
    risk, the metrics and the agents' checked answers), read from `/api/runs/<id>` as the app's own check reads them
    (`ConversationManager.engine_values`). Each with its kind: months, money, percent or unknown."""
    sys.path.insert(0, str(ROOT / "backend"))
    from app.agents.verifier import extract_figures, facts_from_fields
    from app.conversation import spoken_figures

    def written(text: str) -> list[tuple[float, str]]:
        out = [(q.value / spoken_figures.WEEKS_A_MONTH, "months") if q.unit == "weeks" else (q.value, q.unit)
               for q in spoken_figures.quantities(text)]  # fmt: skip
        return out + [(f.value, "money" if f.currency else "percent" if f.percent else "unknown")
                      for f in extract_figures(text)]  # fmt: skip

    values: list[tuple[float, str]] = []
    for run_id in sorted(run_ids):
        try:
            data = httpx.get(f"{base}/api/runs/{run_id}", timeout=10).json()
        except (httpx.HTTPError, ValueError):
            continue
        values.extend(written(str(data.get("message") or "")))
        result = data.get("result") or {}
        for part in (data.get("decision_frame"), result.get("decision_frame"), result.get("decision_impact"),
                     result.get("cash_risk")):  # fmt: skip
            if isinstance(part, dict):
                values.extend((f.value, f.kind) for f in facts_from_fields(part))
        for metric in result.get("metrics") or []:
            if isinstance(metric.get("value"), int | float):
                values.append((float(metric["value"]), "unknown"))
        for agent in result.get("agents") or []:
            values.extend(written(str(agent.get("text") or "")))
    return values


def wait_for_health(base: str, proc: subprocess.Popen[bytes] | None = None, log: Path | None = None) -> None:
    deadline = time.time() + 180
    while time.time() < deadline:
        if proc is not None and proc.poll() is not None:
            raise RuntimeError(f"backend exited, see {log}")
        with contextlib.suppress(httpx.HTTPError):
            if httpx.get(f"{base}/api/health", timeout=5).status_code == 200:
                return
        time.sleep(0.5)
    raise RuntimeError(f"backend at {base} did not answer /api/health in 180 s")


# --- one meeting ----------------------------------------------------------------------------------------------------
@dataclass
class Heard:
    at: float  # seconds since the meeting started, when the line starts to be heard (its audio queues behind others)
    speaker: str
    text: str
    ends: float = 0.0  # about when it has been heard to the end
    got: float = 0.0  # when the line arrived (it may be heard later, behind other lines)
    card: dict | None = None  # §11.18/11.41: the presenter card shown while it is heard
    cut: bool = False  # interrupted before it was heard (the client flushed its audio)
    cut_at: float = 0.0  # when it was flushed
    shown: str = ""  # B4-fix1 F12: the line on the screen that these words replace


SECONDS_PER_WORD = 0.35  # a generous speaking pace: a turn is over only once its lines have been heard


@dataclass
class Meeting:
    script: str
    number: int
    started: float = field(default_factory=time.perf_counter)
    clock: str = field(default_factory=lambda: f"{datetime.now():%H:%M:%S.%f}"[:-3])  # as in the backend's log
    heard: list[Heard] = field(default_factory=list)
    turns: list[tuple[float, str]] = field(default_factory=list)  # (when, the founder's words)
    misroutes: list[str] = field(default_factory=list)
    silences: list[str] = field(default_factory=list)
    slow_close: list[str] = field(default_factory=list)
    timeouts: list[str] = field(default_factory=list)
    meeting_open: list[tuple[int, int]] = field(default_factory=list)  # heard-index ranges while a meeting is open
    asked_agents: list[tuple[float, str]] = field(default_factory=list)  # (when, agent) a turn asked one agent
    threads_before: dict[str, dict[str, Any]] = field(default_factory=dict)  # B4b: /api/threads around the script
    threads_after: dict[str, dict[str, Any]] = field(default_factory=dict)
    vault: Path | None = None
    faults: int = 0  # owner turns the script made fail inside (dev_fail_turn): their recovery line is expected
    tapped: set[int] = field(default_factory=set)  # owner turns said right after a face was tapped (B1d)
    seats: list[tuple[float, list[str] | None, str]] = field(default_factory=list)  # (when, outcome seats, go_to)
    # B1: the situation record as each turn left it (when, brief), and every seats change the screen was sent
    records: list[tuple[float, dict[str, Any]]] = field(default_factory=list)
    # B1f: the backend's "dropped" notices (an agent's computed answer to the owner that was not said, and why)
    dropped: list[tuple[float, dict[str, Any]]] = field(default_factory=list)
    vad: int = 0  # B4-fix2 F21: how often the backend heard the owner's voice through the microphone
    mic_dead: list[str] = field(default_factory=list)
    music: list[tuple[float, bool]] = field(default_factory=list)  # B4-fix1 F16: the piano on, off
    # B3 0.9: (when, the agents whose seats show done) for each meeting run's result
    team_done: list[tuple[float, list[str]]] = field(default_factory=list)
    shown: list[tuple[float, list[str]]] = field(default_factory=list)
    # B2 A2: when an agent's seat showed "thinking…" (the founder's rule: no holding line for a named agent)
    thinking: list[float] = field(default_factory=list)
    replies: list[tuple[float, str]] = field(default_factory=list)  # B4-fix1 F12: her replies as the screen gets them
    thread_new: bool = False  # B3 A3: the simulator answered "It's new." to her thread question
    earlier: list[Meeting] = field(default_factory=list)  # B3 B: the meetings before this one, on the same backend
    run_ids: set[str] = field(default_factory=set)  # B3-fix2 item 15: every run the meeting's messages named
    engine: list[tuple[float, str]] = field(default_factory=list)  # B3-fix2 item 15: the figures those runs computed

    def now(self) -> float:
        # perf_counter: on Windows `time.monotonic` ticks every ~15.6 ms, so a reply sent at once could share the
        # owner turn's timestamp
        return time.perf_counter() - self.started

    # the counts
    def recoveries(self) -> list[str]:
        return [h.text for h in self.said() if RECOVERY in h.text][self.faults :]  # minus the faults asked for

    def loops(self) -> list[str]:
        out: list[str] = []
        seen: dict[str, int] = {}
        heard = self.said()
        for i, h in enumerate(heard):
            if h.text.startswith("Our objective:"):
                seen = {}  # a new meeting opens (§11.27 restart): its agenda is said afresh, not again
            key = " ".join(h.text.lower().split())
            if i and key == " ".join(heard[i - 1].text.lower().split()):
                out.append(f"twice in a row: {h.text}")
            elif key in seen and len(key.split()) > 4 and not h.text.startswith((*ASKED_AGAIN, *HOLD)):
                before = heard[seen[key]]
                # §11.42: the owner spoke over it, so the line is said again from its start once the turn is answered
                spoken_over = any(before.at <= t < before.ends for t, _ in self.turns)
                # B3 Part D: "Want a deeper look?" after a new sum-up offers a new decision (f141: Dubai, then Riyadh);
                # it is a loop only after the same sum-up
                new_offer = h.text == DEEPER_LINE and i and heard[i - 1].text != heard[seen[key] - 1].text
                if not spoken_over and not new_offer:
                    out.append(f"said again: {h.text}")
            seen[key] = i
        return out

    def filler(self) -> list[str]:
        return [h.text for h in self.said() if any(f in h.text for f in FILLER)]

    def new_runs(self) -> list[str]:
        out: list[str] = []
        for start, end in self.meeting_open:
            out += [
                h.text
                for h in self.heard[start:end]
                if not h.cut and any(h.text.startswith(n) or n in h.text for n in NEW_RUN)
            ]
        return out

    # --- fix round 2 (founder test on 34e7e41, MEETING_SPEC §11.41-11.45) ---------------------------------------------
    def said(self) -> list[Heard]:
        """What was heard: a line cut off before it was heard (the client flushed it) is not."""
        return [h for h in self.heard if not h.cut]

    def next_turn(self, after: float) -> float:
        return next((t for t, _ in self.turns if t > after), float("inf"))

    def rooms(self) -> list[tuple[int, int]]:
        """Index ranges of `said()` while a meeting is open in the boardroom: from the team being brought in (or the
        objective) to "Thank you, everyone." (inclusive)."""
        heard, out, start = self.said(), [], None
        for i, h in enumerate(heard):
            if start is None and h.text.startswith(("Let me bring in the team", "Our objective:")):
                start = i
            elif start is not None and THANKS in h.text:
                out.append((start, i))
                start = None
        if start is not None:
            out.append((start, len(heard) - 1))
        return out

    def after_close(self) -> list[str]:
        """§11.43: after "Thank you, everyone." nothing is said until the owner speaks again; once the closing has
        started ("Thanks, let's close."), the agenda is over: no agent's finding, no objective, no call on an agent is
        sent (counted even when the client happens to flush it before it is heard)."""
        heard, out = self.said(), []
        for i, h in enumerate(heard):
            if THANKS in h.text:
                stop = self.next_turn(h.got)
                out += [f"{x.speaker}: {x.text}" for x in heard[i + 1 :] if x.got < stop]
            elif h.speaker == "advisor" and h.text.startswith(CLOSING):
                # Due to be heard after the closing began and not flushed by the close itself. A later owner turn
                # whose flush happens to cut it is luck, not the fix (on the PC, 7 Dec, these lines were heard after
                # "Thank you, everyone.").
                thanks = next((x for x in self.heard if THANKS in x.text and x.got >= h.got), None)
                stop = self.next_turn(thanks.got) if thanks is not None else float("inf")
                for j, x in enumerate(self.heard):
                    if x is h or not h.at < x.at < stop:
                        continue
                    if x.cut and x.cut_at <= h.got + 1.0:
                        continue  # the close itself flushed it
                    if x.text.startswith("Our objective:") or AGENDA.search(x.text) or self._called(self.heard, j):
                        out.append(f"{x.speaker}: {x.text}")
        return out

    def _called(self, heard: list[Heard], i: int) -> bool:
        """Is line i an agent's finding in the round (said right after the Advisor called on it)? Not when the owner
        named that agent in between (Windows CI, messy_6dec: "speed to Prioritiser" just after "Let's hear from each of
        you." is answered by the Prioritiser, who was asked by him, never called by the agenda)."""
        before = heard[i - 1] if i else None
        call = before is not None and before.speaker == "advisor" and bool(AGENDA.search(before.text))
        if not call or heard[i].speaker == "advisor":
            return False
        asked = (w for t, w in self.turns if before.got <= t <= heard[i].got)
        return not any(_agent_of(w) == heard[i].speaker for w in asked)

    def old_findings(self) -> list[str]:
        """§11.43: a meeting's close summary is about the findings presented in THAT meeting. Counted: a summary that
        repeats an earlier meeting's word for word while this meeting heard other findings (or none at all)."""
        heard, out, earlier = self.said(), [], []
        for start, end in self.rooms():
            reports = tuple(sorted(heard[i].text for i in range(start, end + 1) if self._called(heard, i)))
            for h in heard[start : end + 1]:
                found = re.search(r"The team found that [^.]*\.", h.text)
                if found is None:
                    continue
                if any(f == found[0] and (r != reports or not reports) for f, r in earlier):
                    out.append(found[0])
                earlier.append((found[0], reports))
        return out

    def not_first(self) -> list[str]:
        """§11.42: an owner turn during the agenda is answered before the agenda's next line; after a question to the
        owner nothing else is said until the owner replies or 8 s pass; §11.38 (F130): a greeting or the model notice
        is never the reply to the owner's question."""
        heard, out = self.said(), []
        rooms = [(heard[a].got, heard[b].got if THANKS in heard[b].text else float("inf")) for a, b in self.rooms()]
        for n, (t, words) in enumerate(self.turns):
            after = sorted((h for h in heard if h.ends > t + 0.05), key=lambda h: h.at)
            if n == 0:
                for h in (h for h in after if h.got >= t):
                    if not GREETING_ONLY.search(h.text):
                        break  # the reply came first
                    out.append(f"{words!r} answered with {h.text!r}")
            in_room = any(a <= t < b for a, b in rooms)
            asked = [h for h in heard if h.got <= t and h.speaker == "advisor" and h.text.endswith(CONCUR)]
            opened = [h for h in heard if h.got <= t and h.text.startswith("Our objective:")]
            running = in_room and opened and (not asked or asked[-1].got < opened[-1].got)
            if not running:
                continue
            for h in after:
                if h.at <= t and h.got < t:
                    continue  # the line being heard ends at its sentence boundary (one sent after the turn never is)
                agenda = h.speaker == "advisor" and bool(AGENDA.search(h.text))
                i = heard.index(h)
                if agenda or self._called(heard, i):
                    out.append(f"{words!r}: the agenda went on first ({h.text[:60]!r})")
                    continue
                if h.got >= t:
                    break  # the owner's turn was answered
        for i, h in enumerate(heard):
            if h.speaker == "advisor" and h.text.rstrip().endswith(OWNER_QUESTIONS):
                stop = self.next_turn(h.got)
                for x in heard[i + 1 :]:
                    if x.got >= stop:
                        break
                    if x.at < h.ends + QUESTION_WAIT_S:
                        out.append(f"right after {h.text[-40:]!r}: {x.text[:60]!r}")
        return out

    def contradictions(self) -> list[str]:
        """§11.42: a line that no longer fits the state: "Let's go to the boardroom" (or the team brought in again)
        while the meeting is already open in the boardroom."""
        heard, out = self.said(), []
        for start, end in self.rooms():
            for h in heard[start + 1 : end + 1]:
                if h.text.startswith(("Let's go to the boardroom", "Let me bring in the team")):
                    out.append(h.text)
        return out

    def short_answers(self) -> list[str]:
        """F128: an agent asked directly answers in a real sentence (never just "OK.")."""
        heard, out = self.said(), []
        for t, agent in self.asked_agents:
            stop = self.next_turn(t)
            for h in heard:
                if h.got < t or h.got >= stop or h.speaker != agent or ARRIVAL.search(h.text):
                    continue
                if self._agenda_or_call(h):
                    continue  # B1e: the agenda's round ("Anything to add before I sum up?" "Nothing to add.") runs on
                    # around an agent answering at the table: its reply in the round is not its answer to the owner
                if not h.text.startswith(ACKS) and len(h.text.split()) < SHORT_ANSWER_WORDS:
                    out.append(f"{agent}: {h.text!r}")
        return out

    def card_read(self) -> list[str]:
        """§11.41 as the founder reads it (F165, fix round 9): the card lists the points and the agent explains them;
        reading a card line out word for word (a spoken sentence that is that line) is wrong, never the card."""
        out = []
        for h in self.said():
            if not h.card:
                continue
            spoken = {" ".join(_tokens(s)) for s in re.split(r"(?<=[.!?])\s+", h.text) if s.strip()}
            for line in [h.card.get("headline") or "", *(h.card.get("points") or [])]:
                if str(line).startswith(COSTS_ONLY):
                    continue  # the app's own caveat (F120), shown and said once, is no card read out
                if line and " ".join(_tokens(str(line))) in spoken:
                    out.append(f"{h.speaker}: {line!r}")
        for h in self.said():
            # B3-fix item 12: a memory answer ("On 15 Dec I said …") is spoken: rounded figures, one or two
            # sentences; never the remembered card line read out with its cents, asides and low/high cases
            if h.speaker == "founder" or not MEMORY_ANSWER.search(h.text):
                continue
            sentences = [s for s in re.split(r"(?<=[.!?])\s+", h.text) if s.strip()]
            if RAW_FIGURE.search(h.text) or len(sentences) > 2:
                out.append(f"{h.speaker} (memory): {h.text[:90]!r}")
        for h in self.said():
            # B3-fix3 item 4d: the close summary is spoken: rounded figures, never a figure with cents or an aside
            if h.speaker != "founder" and h.text.startswith("Thanks, let's close") and RAW_FIGURE.search(h.text):
                out.append(f"{h.speaker} (close summary): {h.text[:90]!r}")
        return out

    def card_missing(self) -> list[str]:
        """F165 (fix round 9): every agent presenting in the findings round shows its card."""
        heard, out = self.said(), []
        for i, h in enumerate(heard):
            silent = NOTHING_LINE.search(h.text) or HELLO_LINE.match(h.text)
            if self._called(heard, i) and ROUND_CALL.search(heard[i - 1].text) and not h.card and not silent:
                out.append(f"{h.at:.1f} s: {h.speaker} presented with no card: {h.text[:60]!r}")
        return out

    def memo_seats(self) -> list[str]:
        """F169 (fix round 10): when the memo is asked for after the close, the table is the agreed team and the Memo
        Writer; never every agent in the catalogue (an outcome with no seats shows all of them)."""
        out: list[str] = []
        agreed: set[str] | None = None
        asked_at = [t for t, words in self.turns if MEMO_TURN.search(words)]
        for when, seats, kind in self.seats:
            if kind == "boardroom" and seats:
                agreed = set(seats)
            if agreed is None or not any(t <= when for t in asked_at) or kind not in ("closed", "kept", ""):
                continue
            if not any(0 <= when - t < 30 for t in asked_at):
                continue
            words = " ".join(w.lower() for t, w in self.turns if t <= when)
            asked = {a for a, names in AGENT_NAMES.items() if any(x in words for x in names)}
            if seats is None:
                out.append(f"{when:.1f} s: no seats sent at the memo, the table shows all {FULL_ROSTER}")
            elif extra := set(seats) - agreed - asked - {"memo_writer"}:
                out.append(f"{when:.1f} s: seated at the memo beyond the agreed team: {sorted(extra)}")
        return out

    def boardroom_move(self) -> list[str]:
        """F168 (fix round 10): she never says "Let's head to the boardroom." (or another wording of it) while the
        meeting is already open there."""
        out: list[str] = []
        opened = False
        for h in self.said():
            if h.speaker == "advisor" and AGENDA_OPEN.search(h.text):
                opened = True
            if h.speaker == "advisor" and (CLOSING in h.text or THANKS in h.text):
                opened = False
            if opened and h.speaker == "advisor" and BOARDROOM_GO.search(h.text):
                out.append(f"{h.at:.1f} s: {h.text!r}")
        return out

    def no_reply(self) -> list[str]:
        """F168 (fix round 10): every owner turn in a meeting gets a reply (on 10 Dec "Yeah. Let's look at the next
        steps." got none)."""
        out = []
        for n, (_t, words) in enumerate(self.turns):
            if NEXT_STEP_TURN.search(words) and not self._replies(n):
                out.append(f"{words!r}: no reply")
        return out

    def _holders(self) -> list[str | None]:
        """Fix round 11: who had the floor (an agent handed the floor, or None: the Advisor) when each owner turn was
        said, from the hand-over lines heard."""
        out: list[str | None] = []
        holder: str | None = None
        heard = self.said()
        for n, (t, words) in enumerate(self.turns):
            for h in (h for h in heard if h.got < t and (n == 0 or h.got >= self.turns[n - 1][0])):
                found = HAND_OVER.match(h.text)
                if found is not None:
                    holder = _agent_of(found["who"])
                elif h.speaker == "advisor" and (
                    THANKS in h.text or CLOSING in h.text or "I'm back" in h.text or "You're welcome" in h.text
                ):
                    holder = None
            if BACK_TURN.search(words):
                holder = None
            out.append(holder)
        return out

    # --- B1 (design part 9) -------------------------------------------------------------------------------------------
    def _shown_at(self, t: float) -> list[str] | None:
        seats = None
        for at, shown in self.shown:
            if at <= t:
                seats = shown
        return seats

    def seats_off_record(self) -> list[str]:
        """The screen's seats once a turn settles are the record's seats; an agent speaks only from a seat shown."""
        out: list[str] = []
        for n, (t, words) in enumerate(self.turns):
            stop = self.turns[n + 1][0] if n + 1 < len(self.turns) else float("inf")
            records = [r for at, r in self.records if t <= at < stop]
            if not records:
                continue
            shown = self._shown_at(min(stop, self.now()) - 0.01)
            if shown is not None and sorted(shown) != sorted(records[-1].get("seats") or []):
                out.append(f"{words!r}: screen {shown}, record {records[-1].get('seats')}")
        for h in self.said():
            if h.speaker == "advisor":
                continue
            shown = self._shown_at(h.at + 0.05)
            if shown is not None and h.speaker not in shown:
                out.append(f"{h.speaker} spoke with no seat shown: {h.text[:60]!r}")
        return out

    def app_as_decision(self) -> list[str]:
        """B1b item 4: a request about the app itself (the model, keys, the mic, settings) is never taken as a decision:
        no "Is that right?", no "Want a deeper look?", no team proposal."""
        out: list[str] = []
        for n, (_t, words) in enumerate(self.turns):
            if not APP_TURN.search(words):
                continue
            for h in self._replies(n):
                if re.search(r"Is that right\?|deeper look|bring in the team|propose", h.text, re.I):
                    out.append(f"{words!r}: {h.text[:70]!r}")
        return out

    def status_off_record(self) -> list[str]:
        """B1b item 3: her answer to "Are you on local model now?" is the record's model status (the header's)."""
        out: list[str] = []
        for n, (t, words) in enumerate(self.turns):
            if not STATUS_TURN.search(words):
                continue
            rec = self._record_for(t + 0.01) or {}
            mode = str(rec.get("model") or "").split(":", 1)[0]
            first = next(iter(self._replies(n)), None)
            if first is None or not mode:
                continue
            says_local = "local model" in first.text.lower()
            if (mode == "local") != says_local:
                out.append(f"{words!r}: said {first.text[:60]!r}, record {rec.get('model')}")
        return out

    def _record_for(self, t: float) -> dict[str, Any] | None:
        """The record that the owner turn a line belongs to left (the line may be heard before that turn's record
        arrives); before any turn, the latest record."""
        n = next((i for i in range(len(self.turns) - 1, -1, -1) if self.turns[i][0] <= t), None)
        if n is not None:
            stop = self.turns[n + 1][0] if n + 1 < len(self.turns) else float("inf")
            mine = [r for at, r in self.records if self.turns[n][0] <= at < stop]
            if mine:
                return mine[0]
        before = [r for at, r in self.records if at <= t]
        return before[-1] if before else None

    def speaker_off_floor(self) -> list[str]:
        """In a one-to-one only the agent with the floor speaks (the record's floor), besides the Advisor."""
        out: list[str] = []
        for h in self.said():
            if h.speaker == "advisor":
                continue
            rec = self._record_for(h.got)
            if rec is None:
                continue
            if rec.get("place") == "one_to_one" and rec.get("floor") not in ("advisor", h.speaker):
                out.append(f"{h.speaker} spoke while {rec.get('floor')} had the floor: {h.text[:60]!r}")
        return out

    def advisor_calls(self) -> list[str]:
        """Part 2: at most ONE Advisor model call in an owner turn (rules take the rest with none)."""
        return [
            f"turn {r.get('turn')}: {r.get('advisor_calls')} calls ({r.get('rule') or 'model'})"
            for _at, r in self.records
            if int(r.get("advisor_calls") or 0) > 1
        ]

    # --- B1d (founder voice test 11 Dec on 383734f) -------------------------------------------------------------------
    def separate_unasked(self) -> list[str]:
        """Item 1: naming an agent in an open meeting (or with a team proposed) gives it the floor at the table. A
        separate one-to-one only when the owner asks for one ("separately", "one-to-one", "privately", ...)."""
        out: list[str] = []
        for n, (t, words) in enumerate(self.turns):
            if SEPARATE_TURN.search(words):
                continue
            before = self._record_for(t - 0.01) or {}
            stop = self.turns[n + 1][0] if n + 1 < len(self.turns) else float("inf")
            after = [r for at, r in self.records if t <= at < stop]
            at_table = before.get("place") == "meeting" or bool(before.get("pending"))
            moved = at_table and any(r.get("place") == "one_to_one" for r in after)
            paused = [h for h in self._replies(n) if PAUSED_LINE in h.text]
            if moved or paused:
                out.append(f"{words!r}: " + (repr(paused[0].text[:60]) if paused else "a one-to-one opened"))
        return out

    def parked_unasked(self) -> list[str]:
        """Item 2: a decision is parked (or the owner is offered to park it for a "new question") only when the owner
        asks to park; a complaint, a correction or an instruction to an agent is never a new decision."""
        out: list[str] = []
        for n, (_t, words) in enumerate(self.turns):
            if PARK_TURN.search(words):
                continue
            offer = bool(NOT_A_QUESTION.search(words))
            out += [
                f"{words!r}: {h.text[:70]!r}"
                for h in self._replies(n)
                if PARKED.search(h.text) or (offer and NEW_QUESTION_OFFER in h.text)
            ]
        return out

    def _pending_question(self, n: int) -> str:
        """The owner's question an agent given the floor answers: this turn's, or the turn before's when this one only
        gives the floor ("I want Financial Analyst to respond")."""

        def asked(words: str) -> str:
            questions = [s for s in re.split(r"(?<=[.!?…])\s+", words) if s.rstrip().endswith("?")]
            questions = [q for q in questions if not FLOOR_ASK.search(q)]
            return questions[-1] if questions else ""

        words = self.turns[n][1]
        if asked(words):
            return asked(words)
        if n > 0 and RESPOND_TURN.search(words):
            return asked(self.turns[n - 1][1])
        return ""

    def reintroduced(self) -> list[str]:
        """Item 3: an agent given the floor with the owner's question pending answers it; "<Agent> here. Which ...?"
        only when nothing is pending."""
        out: list[str] = []
        for n, (_t, words) in enumerate(self.turns):
            question = self._pending_question(n)
            if not question:
                continue
            for h in self._replies(n):
                if n in self.tapped and h.speaker != "advisor":
                    continue  # the face tapped before the question: its "<Agent> here." came first, nothing pending
                if h.speaker != "advisor" and INTRO.match(h.text):
                    out.append(f"{words!r} ({question!r} pending): {h.text[:60]!r}")
        return out

    def done_unsaid(self) -> list[str]:
        """B3 0.9 (founder, 14 Dec evening): every agent whose seat shows done is heard in the meeting (a line in its
        own voice: its finding, or why it has none).
        Counted at the end of the script."""
        out: list[str] = []
        for at, done in self.team_done:
            later = [h for h in self.heard if h.got >= at - 0.5]
            for agent in done:
                spoke = any(h.speaker == agent for h in later)
                if not spoke:
                    out.append(f"{agent} shows done but was never heard")
        return out

    def hold_unfollowed(self) -> list[str]:
        """B3-fix2 item 2 (15 Dec evening: "One moment." and then silence): every holding line is followed by a real
        line within 8 s of being heard."""
        out: list[str] = []
        for i, h in enumerate(self.heard):
            if h.speaker != "advisor" or not h.text.startswith(HOLD) or h.cut:
                continue
            after = [x for x in self.heard[i + 1 :] if not x.cut and not x.text.startswith(HOLD)]
            nxt = min((x.at for x in after), default=None)
            if nxt is None or nxt - h.ends > HOLD_FOLLOW_S:
                gap = "nothing after it" if nxt is None else f"{nxt - h.ends:.1f} s"
                out.append(f"{h.text!r} at {h.at:.1f} s: {gap}")
        return out

    def unbacked_figures(self) -> list[str]:
        """B3-fix2 item 15 (15 Dec: George on the local model, "about one and a half months … about two weeks"; his card
        said -0.79 months): every figure an agent says, in digits or in words, matches a figure the engine computed for
        the meeting's runs (`engine_figures`, as the app's own check reads them) or showed on a card, in this meeting
        or an earlier one on the same backend. With nothing computed there is nothing to check."""
        sys.path.insert(0, str(ROOT / "backend"))
        from app.agents.verifier import extract_figures
        from app.conversation import spoken_figures

        known: list[tuple[float, str]] = [v for m in [*self.earlier, self] for v in m.engine]
        for m in [*self.earlier, self]:
            for h in m.heard:
                card = h.card or {}
                text = " ".join(str(x) for x in [card.get("headline") or "", *(card.get("points") or []),
                                                 *(card.get("figures") or [])])  # fmt: skip
                for q in spoken_figures.quantities(text):
                    unit = "months" if q.unit == "weeks" else q.unit
                    known.append((q.value / spoken_figures.WEEKS_A_MONTH if q.unit == "weeks" else q.value, unit))
                known.extend((f.value, "money" if f.currency else "unknown") for f in extract_figures(text))
        if not known:
            return []
        return [
            f"{h.speaker}: {', '.join(bad)} in {h.text[:80]!r}"
            for h in self.said()
            if h.speaker not in ("advisor", "Founder") and (bad := spoken_figures.unbacked(h.text, known))
        ]

    def repeated_questions(self) -> list[str]:
        """B3-fix2 item 5 (15 Dec evening: "meet the team first, or jump straight into the analysis?" four times in
        other words): a question of hers is not asked again, in any words, while it is still open (no owner turn
        between them answered it: the second one comes before he has said anything, or right after a turn that was not
        an answer to it). Her protocol questions (the deeper look, the team, decide/close) are left out: their own
        counts cover them."""
        sys.path.insert(0, str(ROOT / "backend"))
        from app.conversation.manager import same_question  # the app's own test of "the same question"

        out: list[str] = []
        asked: list[tuple[float, str]] = []
        for h in self.said():
            if h.speaker != "advisor" or "?" not in h.text or h.cut:
                continue
            question = " ".join(q for q in re.split(r"(?<=[.!?])\s+", h.text) if q.endswith("?"))
            if any(p in question for p in PROTOCOL_QUESTIONS):
                continue
            for at, earlier in asked[-3:]:
                between = [t for t, _w in self.turns if at < t < h.at]
                if len(between) <= 1 and same_question(question, earlier):
                    out.append(f"{question!r} again at {h.at:.1f} s (first at {at:.1f} s)")
                    break
            asked.append((h.at, question))
        return out

    def raw_decisions(self) -> list[str]:
        """B4b (6.4): a decision, a topic or a title that is not a clean choice (his raw words, her own line)."""
        sys.path.insert(0, str(ROOT / "backend"))
        from app.conversation.decision_text import clean

        out = [
            f"thread {t['title']!r}: {t['question']!r}"
            for key, t in self.threads_after.items()
            if key not in self.threads_before and t["question"] and not clean(t["question"])
        ]
        out += [
            h.text for h in self.said() if re.search(r"\bgo ahead with (?:it's|that|sorry|our|local)\b", h.text, re.I)
        ]
        return out

    def in_two_wordings(self) -> list[str]:
        """B4-fix1 F12 (25 Dec: "most lines twice, in two wordings"): a reply on the screen and the line said for it are
        one line (the same words, or `shown` names it); and no line of hers holds the same sentence twice, or follows
        a line of hers in the same owner turn that says the same."""

        def words(text: str) -> set[str]:
            return {w for w in re.findall(r"[a-z']+", text.lower()) if len(w) > 3}

        def who(text: str) -> set[str]:
            return {n for n in FIRST.values() if re.search(rf"\b{n}\b", text)}

        def alike(a: str, b: str) -> bool:
            if who(a) and who(b) and not who(a) & who(b):
                return False  # "Emma couldn't finish …" and "George couldn't finish …" are two facts
            x, y = set(re.findall(r"\d[\d,.]*\d|\d", a)), set(re.findall(r"\d[\d,.]*\d|\d", b))
            if x and y and not x & y:
                return False  # two options with their own costs, in the close summary
            if a.endswith("is joining us.") and b.endswith("has joined."):
                return False  # B2 A1 (founder, 13 Dec): the hand-in, then the seat that lights up
            x, y = words(a), words(b)
            return min(len(x), len(y)) >= 2 and len(x & y) >= 0.65 * min(len(x), len(y))

        out: list[str] = []
        said = [h for h in self.said() if h.speaker == "advisor"]
        for at, reply in self.replies:
            after = [h for h in said if at - 2 <= h.got <= self.next_turn(at)]
            if any(reply in (h.text, h.shown) for h in after):
                continue
            out += [f"on screen {reply!r}, said {h.text!r}" for h in after if alike(reply, h.text)][:1]
        for a, b in pairwise(said):
            same_turn = self.next_turn(a.got) == self.next_turn(b.got)
            if same_turn and a.text != b.text and alike(a.text, b.text):
                out.append(f"{a.text!r} then {b.text!r}")
        for h in said:
            # (an older thread offered after the sum-up names the same subject: it is another fact)
            parts = [
                s for s in re.split(r"(?<=[.!?])\s+", h.text)
                if len(words(s)) >= 3 and not s.endswith("is still open from before.")
            ]  # fmt: skip
            if any(alike(a, b) for i, a in enumerate(parts) for b in parts[i + 1 :]):
                out.append(f"twice in one line: {h.text!r}")
        return out

    def wrong_piano(self) -> list[str]:
        """B4-fix1 F16: the piano plays never while anyone is heard or after "No music"; in its own script it must have
        played. B4-fix3 F27/F28: her line about it (a long wait explained) is said at most once in a meeting."""
        out: list[str] = []
        lines = [h for h in self.said() if h.text.endswith(MUSIC_LINE)]
        off = [t for t, words in self.turns if words == "No music"]
        back = [t for t, words in self.turns if words == "Play the music again"]
        played = [
            (at, next((t for t, on in self.music[i:] if not on), self.now()))
            for i, (at, on) in enumerate(self.music)
            if on
        ]
        for start, end in played:
            if any(t < start and not any(t < b < start for b in back) for t in off):
                out.append(f'played at {start:.1f} s after "No music"')
            out += [f"played over {h.text!r}" for h in self.said() if start + 0.05 < h.got < end - 0.3]
        if len(lines) > 1 or (self.script == "b4fix1_piano" and (not played or len(lines) != 1)):
            out.append(f"played {len(played)} times, her line said {len(lines)} times")
        return out

    def asked_twice(self) -> list[str]:
        """B4b (7.6): in basic mode and with an unclear answer, the very same question said twice."""
        if self.script not in ("b4_no_model", "b4_model_returns", "b4_raw_words", "b4fix1_basic_mode"):
            return []
        asked = Counter(
            q.strip() for h in self.said() if h.speaker == "advisor" and not h.cut
            for q in re.split(r"(?<=[.!?])\s+", h.text) if q.strip().endswith("?")
        )  # fmt: skip
        most = 0 if self.script == "b4fix1_basic_mode" else 1  # B4-fix1 F9: no question at all
        return [f"{q!r} {n} times" for q, n in asked.items() if n > most]

    def pick_up_asked_again(self) -> list[str]:
        """B4-fix2 F18: "pick it up, or is this new?" is asked once in a session (29 Dec: six times)."""
        if not self.script.startswith("b4fix2_"):
            return []
        again = re.compile(r"or is this (?:something )?new\?|which one: pick up")
        return [h.text for h in self.said() if again.search(h.text)][1:]

    def mixed_up(self) -> list[str]:
        """B4-fix2 F26: an agent that does not know itself, or says George's verdict on the money as its own."""
        out = []
        for h in self.said():
            own = FIRST.get(h.speaker, "")
            about = rf"\b(?:have|has|know) (?:a |an |no |any )?{own}\b|\b{own} (?:and|has)"
            stranger = own and re.search(about, h.text)
            money = h.speaker != "financial_analyst" and re.search(r"we have the money for", h.text)
            if h.speaker != "advisor" and (stranger or (money and self.script == "b4fix2_who")):
                out.append(f"{h.speaker}: {h.text}")
        return out

    def dead_mic(self) -> list[str]:
        """B4-fix2 F21: muted and heard, or unmuted and not heard."""
        return self.mic_dead

    def full_time_figures(self) -> list[str]:
        """B4-fix2 F24: a part-time hire with no price: never the full-time cost, never a free contractor."""
        if self.script != "b4fix2_part_time":
            return []
        wrong = re.compile(
            r"\b11[ ,.]?(?:423|thousand|4 thousand)|as asked: \$|(?:contractor|firm)[^;.]*no new cost", re.I
        )
        out = [h.text for h in self.said() if wrong.search(h.text)]
        if not any("not priced yet" in h.text for h in self.said()):
            out.append('"not priced yet" was never said')
        return out

    def bad_memories(self) -> list[str]:
        """B4b (7.7): an entry in an agent's memory under a question that is no decision."""
        sys.path.insert(0, str(ROOT / "backend"))
        from app.knowledge.brain_cleanup import bad_entries

        return [f"{e.agent}: {e.question!r}" for e in bad_entries(self.vault)] if self.vault else []

    def moved_dates(self) -> list[str]:
        """B4b (7.8): reopened, looked at and closed: the thread keeps its date."""
        if self.script != "b4_reopen_date":
            return []
        return [
            f"{t['title']}: {t['updated']} -> {self.threads_after[key]['updated']}"
            for key, t in self.threads_before.items()
            if key in self.threads_after and self.threads_after[key]["updated"] != t["updated"]
        ]

    def slow_first_words(self) -> list[str]:
        """B3-fix2 item 1: in a script timed for it, her (or the agent's) first words after every owner turn come within
        `TIMED_FIRST_WORDS` seconds, however busy the cloud model is."""
        limit = TIMED_FIRST_WORDS.get(self.script)
        if limit is None:
            return []
        out: list[str] = []
        for n, (t, words) in enumerate(self.turns):
            replies = [h for h in self._replies(n) if not h.cut]
            if replies and replies[0].at - t > limit:
                out.append(f"{words!r}: {replies[0].at - t:.1f} s")
        return out

    def long_silences(self) -> list[str]:
        """B3-fix2 item 1: in a script timed for it, no silence longer than 8 s while the room is waiting on the app (an
        owner turn not yet answered, or the team at work), from the first owner turn to the last line heard.
        B4-fix3 F27: the piano, which starts without a word, is no silence."""
        if self.script not in TIMED_FIRST_WORDS:
            return []
        out: list[str] = []
        heard = sorted((h for h in self.heard if not h.cut), key=lambda h: h.at)
        marks = [(t, "turn") for t, _w in self.turns] + [(h.at, "line") for h in heard]
        marks = sorted(marks + [(at, "piano" if on else "piano off") for at, on in self.music])
        last_end = None
        for at, kind in marks:
            if kind == "turn":
                last_end = max(last_end or at, at)
                continue
            if last_end is not None and at - last_end > HOLD_FOLLOW_S:
                out.append(f"{at - last_end:.1f} s before the {kind} at {at:.1f} s")
            if kind != "line":
                last_end = at if last_end is not None else None
                continue
            line = next(h for h in heard if h.at == at)
            last_end = max(last_end or line.ends, line.ends)
            if line.speaker == "advisor" and line.text.rstrip().endswith("?") and len(line.text.split()) > 4:
                last_end = None  # her question to the owner: the quiet after it is the owner's, until they speak
        return out

    def thread_lost(self) -> list[str]:
        """B3 A2 (design part 9): "Continue a discussion" / "Let's continue the Dubai office" always picks the thread
        up ("Back to Dubai office: on 14 Dec …") or asks which; never "nothing to continue" or a new topic."""
        out: list[str] = []
        for n, (_t, words) in enumerate(self.turns):
            if not CONTINUE_THREAD.search(words):
                continue
            replies = [h for h in self._replies(n) if h.speaker == "advisor"]
            if not any(h.text.startswith(BACK_TO) or "Which one" in h.text for h in replies):
                out.append(f"{words!r}: {[h.text[:60] for h in replies][:2]}")
        return out

    def reintroduced_on_continue(self) -> list[str]:
        """B3 A2: on a continued thread the team is re-seated with no introductions ("George, the Financial Analyst,
        here." / "<Agent> here.") and no "is joining us" for an agent already in the thread."""
        heard = self.said()
        start = next((i for i, h in enumerate(heard) if h.speaker == "advisor" and h.text.startswith(BACK_TO)), None)
        if start is None:
            return []
        out: list[str] = []
        # who sat down with the thread; a member he brings in for the first time may say who it is
        back = next((set(seats) for _, seats, _ in self.seats if seats), set())
        for h in heard[start + 1 :]:
            if (
                h.speaker in back
                and h.speaker != "advisor"
                and (INTRO.match(h.text) or h.text.startswith(f"{FIRST.get(h.speaker, '?')}, the "))
            ):
                out.append(f"{h.speaker}: {h.text[:60]!r}")
        return out

    def echo_reconfirm(self) -> list[str]:
        """B3 0.4/0.5/C2 (founder rule): no "Got it", no "So you want to … Is that right?", and never the owner's own
        words said back to him."""
        out: list[str] = []
        for n, (_t, words) in enumerate(self.turns):
            own = " ".join(words.lower().rstrip(".!?").split())
            for h in self._replies(n):
                if h.speaker != "advisor":
                    continue
                if RECONFIRM.search(h.text) or (len(own.split()) >= 4 and h.text.lower().startswith(own)):
                    out.append(f"{words!r}: {h.text[:70]!r}")
        return out

    def memory_contradicted(self) -> list[str]:
        """B3 B1 (design part 9): an agent's "last time" answer ("On 14 Dec I said: …") carries only figures that
        agent said before (this meeting or an earlier one on the same backend): never a figure from model memory."""
        said: dict[str, set[str]] = {}
        for m in [*self.earlier, self]:
            for h in m.said():
                if h.speaker == "advisor" or h.speaker == "Founder":
                    continue
                if m is self and LAST_TIME_SAID.match(h.text):
                    figures = set(FIGURE.findall(h.text))
                    unknown = sorted(f for f in figures if f not in said.get(h.speaker, set()))
                    if unknown:
                        return [*([] if not unknown else [f"{h.speaker}: {', '.join(unknown)} in {h.text[:70]!r}"])]
                said.setdefault(h.speaker, set()).update(FIGURE.findall(h.text))
        return []

    def answer_dropped(self) -> list[str]:
        """B1f item 1 (founder rule, 13 Dec): an answer to the owner's question is always said, unless the owner
        explicitly moved on: asked the agent something newer, stopped it, closed the meeting, or turned to another
        agent (or tapped/named the Advisor) after asking. Any other computed answer that was not said is counted
        (13 Dec: "None's late answer is not said: the floor is financial_analyst")."""
        out: list[str] = []
        for at, msg in self.dropped:
            agent, why = str(msg.get("agent") or ""), str(msg.get("why") or "")
            if why in ("superseded", "stopped", "closed"):
                continue
            asked = [t for t, a in self.asked_agents if a == agent and t < at]
            since = asked[-1] if asked else 0.0
            moved = [
                (n, words)
                for n, (t, words) in enumerate(self.turns)
                if since < t < at
                and (
                    n in self.tapped
                    or any(t2 == t and a != agent for t2, a in self.asked_agents)
                    or re.match(r"^\W*(?:advisor|thank you)\b", words, re.I)
                )
            ]
            if not agent or why != "moved_on" or not moved:
                question = next((w for t, w in reversed(self.turns) if t <= since), "") if asked else ""
                out.append(f"{agent or 'None'}'s answer to {question!r} was not said ({why or 'no reason'})")
        return out

    def approval_unresumed(self) -> list[str]:
        """B1e item 2: a yes to "Shall I continue?" lets the meeting go on: "Okay, carrying on." (or the switch to
        local), and the owner's next turn is answered, never met with silence or the check-in again."""
        out: list[str] = []
        heard = self.said()
        for n, (t, words) in enumerate(self.turns):
            hers = [h for h in heard if h.got < t and h.speaker == "advisor" and not h.text.startswith(HOLD)]
            if not hers or not hers[-1].text.endswith("Shall I continue?") or not APPROVE_TURN.search(words):
                continue
            if not any("carrying on" in h.text or "local" in h.text.lower() for h in self._replies(n)):
                out.append(f"{words!r}: the meeting did not go on")
                continue
            if n + 1 < len(self.turns):
                after = [h for h in self._replies(n + 1) if not h.text.startswith(HOLD)]
                if not after or any(h.text.endswith("Shall I continue?") for h in after):
                    out.append(f"{self.turns[n + 1][1]!r} after the approval: {'asked again' if after else 'nothing'}")
        return out

    def silent_turns(self) -> list[str]:
        """Item 5: every owner turn gets a reply heard (on a slow model the holding line, then the answer). A turn the
        owner followed within a second (said over the agenda) may be answered after the next one."""
        out: list[str] = []
        for n, (t, words) in enumerate(self.turns):
            stop = self.turns[n + 1][0] if n + 1 < len(self.turns) else float("inf")
            if stop - t < 1.0 or self._replies(n):
                continue
            out.append(f"{words!r}: nothing heard")
        return out

    def repeated_hand_over(self) -> list[str]:
        """F173, F178 (fix round 11): no hand-over line to the agent who already has the floor."""
        out: list[str] = []
        holders = self._holders()
        for n, (_t, words) in enumerate(self.turns):
            for h in self._replies(n):
                found = HAND_OVER.match(h.text)
                if found is not None and holders[n] is not None and _agent_of(found["who"]) == holders[n]:
                    out.append(f"{words!r}: {h.text!r} while {holders[n]} had the floor")
        return out

    def advisor_answered(self) -> list[str]:
        """F178 (fix round 11): in a one-to-one, an owner turn for that agent is answered by that agent, never by the
        Advisor in its place (a command of hers, another agent named or "back to the Advisor" excepted)."""
        out: list[str] = []
        holders = self._holders()
        for n, (_t, words) in enumerate(self.turns):
            agent = holders[n]
            if agent is None or COMMAND_TURN.search(words) or BACK_TURN.search(words):
                continue
            if CORRECTION_TURN.search(words):
                continue  # B1d item 8: how the app should behave is hers to acknowledge ("Understood.")
            named = {a for a, names in AGENT_NAMES.items() if any(x in words.lower() for x in names)}
            if named - {agent}:
                continue
            replies = [h for h in self._replies(n) if not h.text.startswith(NOTICES) and not ARRIVAL.search(h.text)]
            replies = [h for h in replies if h.text != TIME_ASK and not h.text.startswith("We've used about")]
            # her floor lines are not answers in the agent's place: a hand-over ("Sure, I'll hand over to …") or the
            # floor given ("…, you have your hand up. Go ahead.")
            replies = [h for h in replies if not HAND_OVER.match(h.text) and "Go ahead." not in h.text]
            if replies and replies[0].speaker == "advisor":
                out.append(f"{words!r}: answered by the Advisor ({replies[0].text[:60]!r}), not {agent}")
        return out

    def local_not_switched(self) -> list[str]:
        """F176 (fix round 11): a spoken request for the local model gets the switch (her line names it)."""
        out = []
        for n, (_t, words) in enumerate(self.turns):
            if LOCAL_TURN.search(words) and not any("local" in h.text.lower() for h in self._replies(n)):
                out.append(f"{words!r}: no switch to local")
        return out

    def continue_wrong(self) -> list[str]:
        """F163 (fix round 9): "continue" or "go on" while talking to an agent (or with the agent named) is answered by
        that agent, never by the Advisor's agenda ("Right, let's keep going.")."""
        out: list[str] = []
        talking: str | None = None
        for n, (_t, words) in enumerate(self.turns):
            replies = [h for h in self._replies(n) if not h.text.startswith(ACTED) and not ARRIVAL.search(h.text)]
            named = [a for a, names in AGENT_NAMES.items() if any(x in words.lower() for x in names)]
            target = None
            if CONTINUE_TURN.search(words):
                target = named[0] if len(named) == 1 else talking
            if target is not None and target != "advisor":
                first = replies[0] if replies else None
                if first is None or first.speaker != target:
                    who = first.speaker if first is not None else "nobody"
                    out.append(f"{words!r}: answered by {who}, not {target}")
            speakers = {h.speaker for h in replies}
            talking = next(iter(speakers)) if len(speakers) == 1 else ("advisor" if "advisor" in speakers else talking)
        return out

    def caveats(self) -> list[str]:
        """F120: in the findings round (up to "Do you agree with the findings…?"), a caveat (any sentence) presented
        again: within one line, or by anyone called on, also in other words ("Costs only; no new revenue is assumed").
        A one-to-one answer the owner asked for may come back to a finding."""
        heard, out = self.said(), []
        for start, end in self.rooms():
            spoken: list[set[str]] = []
            lines: set[tuple[str, str]] = set()
            for j in range(start, end + 1):
                h = heard[j]
                if h.speaker == "advisor" and h.text.endswith(CONCUR):
                    break  # the round is over: later answers may come back to a point
                if not self._called(heard, j) or (h.speaker, h.text) in lines:
                    continue  # only what the round presents; the same speaker's whole line again is a loop
                lines.add((h.speaker, h.text))
                for sentence in re.split(r"(?<=[.!?])\s+", h.text):
                    key = _content(sentence)
                    if len(key) >= 3 and any(_similar(key, k) for k in spoken):
                        out.append(f"{h.speaker}: {sentence!r}")
                    elif len(key) >= 3:
                        spoken.append(key)
        return out

    def silent_seats(self) -> list[str]:
        """F129: every agent seated at the table presents, or says in one line why it has nothing."""
        heard, out = self.said(), []
        for start, end in self.rooms():
            seg = heard[start : end + 1]
            concur = next((i for i, h in enumerate(seg) if h.text.endswith(CONCUR)), None)
            objective = next((i for i, h in enumerate(seg) if h.text.startswith("Our objective:")), None)
            if concur is None or objective is None:
                continue  # the round did not happen (closed early)
            seated = {h.speaker for h in seg[:objective] if h.speaker != "advisor"}
            spoke = {h.speaker for h in seg[objective:concur]}
            out += [f"{who} was seated but said nothing" for who in sorted(seated - spoke)]
        return out

    def topic_labels(self) -> list[str]:
        """§11.45 (F127): "Let me bring in the team on …" names the question in plain words."""
        out = []
        for h in self.said():
            found = re.match(r"Let me bring in the team on (.+?)\.?$", h.text)
            if found and (re.match(r"(?:A|An|The|This|That|It)\b", found[1]) or PLACEHOLDER_TOPIC.match(found[1])):
                out.append(h.text)
        return out

    # --- fix round 3 (founder test on 8bf629b, 8 Dec) -------------------------------------------------------------
    def _replies(self, n: int) -> list[Heard]:
        """What was heard after owner turn n (sent after it, before the next turn), in the order it was heard."""
        t = self.turns[n][0]
        stop = self.turns[n + 1][0] if n + 1 < len(self.turns) else float("inf")
        return sorted((h for h in self.said() if t <= h.got < stop), key=lambda h: h.at)

    def _agenda_or_call(self, h: Heard) -> bool:
        heard = self.said()
        i = heard.index(h)
        return (h.speaker == "advisor" and bool(AGENDA.search(h.text))) or self._called(heard, i)

    def _answer(self, h: Heard, before: set[str]) -> bool:
        """A line that answers the owner: not a notice, not the agenda, not an arrival, not a line said again."""
        if h.text.startswith(NOTICES) or any(n in h.text for n in NOTICES[1:4]):
            return False
        if self._agenda_or_call(h) or ARRIVAL.search(h.text) or h.text.startswith(ACKS):
            return False
        return " ".join(h.text.lower().split()) not in before

    def unanswered(self) -> list[str]:
        """F131: every owner turn gets an answer of its own: a line that is not a model notice, not the agenda's next
        line and not something said before the turn (a replayed finding is not an answer)."""
        out = []
        for n, (t, words) in enumerate(self.turns):
            before = {" ".join(h.text.lower().split()) for h in self.said() if h.got < t}
            replies = self._replies(n)
            if not replies:
                continue  # nothing at all is counted by silences and timeouts
            last = [h for h in self.said() if h.got < t and h.speaker == "advisor"]
            if last and last[-1].text.endswith(OWNER_QUESTIONS):
                continue  # her question answered by the owner: the agenda's next step is the answer
            asked = DEFINE_ASK.search(words)
            if asked:  # "What does runway mean?" is answered with what the word means, not with a finding
                term = asked.group("term").lower()
                ok = any(term in h.text.lower() and re.search(r"\b(?:is|are|means?)\b", h.text) and
                         self._answer(h, before) and not h.text.startswith(("From what I found", "A full"))
                         for h in replies)  # fmt: skip
            else:  # a request for an action (bring in, hand over, go to the boardroom) is answered by doing it
                ok = any(self._answer(h, before) or h.text.startswith(ACTED) for h in replies)
            if not ok:
                out.append(f"{words!r}: heard only {[h.text[:50] for h in replies[:3]]}")
        return out

    def never_resumed(self) -> list[str]:
        """F131 (b): an owner turn while the agenda runs pauses it; once the turn is answered the agenda goes on within
        10 s (or 10 s after a turn that produced no answer). Nothing waits for ever."""
        heard, out = self.said(), []
        rooms = [(heard[a].got, heard[b].got if THANKS in heard[b].text else float("inf")) for a, b in self.rooms()]
        for n, (t, words) in enumerate(self.turns):
            if not any(a <= t < b for a, b in rooms):
                continue
            # by when each line was heard: a line sent ahead and cut by the owner's turn was never asked
            asked = [h for h in heard if h.at <= t and h.speaker == "advisor" and h.text.endswith(CONCUR)]
            opened = [h for h in self.heard if h.at <= t and h.text.startswith("Our objective:")]
            if not opened or (asked and asked[-1].at >= opened[-1].at):
                continue  # the round is over (or not begun): nothing is held
            if any(h.at <= t and h.at >= opened[-1].at and (CLOSING in h.text or CLOSE_ASK in h.text) for h in heard):
                continue  # the closing has started: the agenda is over, never resumed (§11.43)
            replies = self._replies(n)
            if any(h.text.startswith("Sure, I'll hand over to") for h in replies):
                continue  # the owner chose to talk with one agent: the agenda waits for "back to the Advisor"
            before = {" ".join(h.text.lower().split()) for h in heard if h.got < t}
            answers = [h for h in replies if self._answer(h, before)]
            answered = min((h.ends for h in answers), default=t)  # the owner's turn answered: the agenda goes on
            nxt = next((h for h in replies if self._agenda_or_call(h) and h.at >= answered - 0.05), None)
            stop = self.turns[n + 1][0] if n + 1 < len(self.turns) else float("inf")
            if nxt is None and stop - answered > HELD_RESUME_S:
                out.append(f"{words!r}: the agenda never went on")
            elif nxt is not None and nxt.at - answered > HELD_RESUME_S:
                out.append(f"{words!r}: the agenda went on only {nxt.at - answered:.0f} s after the answer")
        return out

    def notice_first(self) -> list[str]:
        """F132: a model notice is said after her answer, never in its place: the first line after an owner turn is
        never a notice."""
        out = []
        for n, (_t, words) in enumerate(self.turns):
            for h in self._replies(n):
                if self._agenda_or_call(h) or ARRIVAL.search(h.text):
                    continue
                if h.text.startswith(NOTICES):
                    out.append(f"{words!r} answered with {h.text[:60]!r}")
                break
        return out

    def lost_thread(self) -> list[str]:
        """F150: "Can somebody explain X?" is never met with an offer ("Does that sound good?"), and a yes after her
        offer is never met with the options and the recommendation (the agenda's older question)."""
        out = [f"{h.at:.1f} s: {h.text}" for h in self.heard if OFFER_ASK.search(h.text) and h.speaker == "advisor"]
        for n, (_t, words) in enumerate(self.turns):
            if not re.match(r"^(?:yes|yeah|yep|sure|ok(?:ay)?)\b", words, re.I):
                continue
            last = [h for h in self.said() if h.got < _t and h.speaker == "advisor"]
            if last and last[-1].text.endswith((TIME_ASK, CONCUR)):
                continue  # F168: a yes to "move to options?" or to the findings rightly gives the options
            for h in self._replies(n)[:2]:
                if h.text.startswith(("The options", "Options:", "My recommendation", "I recommend")):
                    out.append(f"{words!r} answered with {h.text[:60]!r}")
        return out

    def switch_talk(self) -> list[str]:
        """F146: the one switch line is "I'm switching to local mode for now." (once); a model's own is never said."""
        own = [
            h
            for h in self.heard
            if SWITCH_SAID.search(h.text) and LIMIT_SWITCH not in h.text and not SWITCH_ASK.match(h.text)
        ]  # B3 0.5: her own question to a near-miss ("Switch to the cloud model?") is the app's, not a model's
        twice = [h for h in self.heard if LIMIT_SWITCH in h.text][1:]
        return [f"{h.at:.1f} s: {h.text}" for h in [*own, *twice]]

    def not_understood(self) -> list[str]:
        """F141: "Sorry, I'm not quite with you" to an owner turn that states a decision."""
        return [f"{h.at:.1f} s: {h.text}" for h in self.heard if NOT_WITH_YOU in h.text]

    def extra_seats(self) -> list[str]:
        """F134: in a meeting only the Advisor and the agreed team (plus anyone the owner asked for) are seated; an
        outcome that names no seats shows the full roster."""
        out: list[str] = []
        agreed: set[str] | None = None
        asked: set[str] = set()
        for when, seats, kind in self.seats:
            words = " ".join(w.lower() for t, w in self.turns if t <= when)
            asked |= {a for a, names in AGENT_NAMES.items() if any(x in words for x in (*names, FIRST[a].lower()))}
            if kind == "boardroom" and seats:
                agreed = set(seats)
                continue
            if kind in ("closed", "kept"):
                agreed = None
                continue
            if agreed is None:
                continue
            if seats is None:
                out.append(f"{when:.1f} s: no seats sent, the table shows all {FULL_ROSTER}")
            else:
                extra = set(seats) - agreed - asked
                if extra:
                    out.append(f"{when:.1f} s: seated beyond the agreed team: {sorted(extra)}")
        return out


def _agent_of(name: str) -> str | None:
    """ "Devil's Advocate" -> "devils_advocate" (the names the hand-over line uses)."""
    low = name.lower()
    return next((a for a, names in AGENT_NAMES.items() if any(x in low for x in names)), None)


AGENT_NAMES = {
    "librarian": ("librarian",),
    "financial_analyst": ("financial analyst", "finance"),
    "market_scout": ("market scout",),
    "people_ops": ("people", "hr"),
    "revenue_customer": ("revenue", "customer"),
    "regulatory_tax": ("regulatory", "tax"),
    "prioritiser": ("prioritiser", "prioritizer"),
    "perspective_lens": ("perspective",),
    "devils_advocate": ("devil",),
    "memo_writer": ("memo writer",),
}

# B3 0.9: first names as the Advisor says them (voices.json)
FIRST = {"financial_analyst": "George", "market_scout": "Leo", "librarian": "Emma", "people_ops": "Priya",
         "revenue_customer": "Ravi", "regulatory_tax": "Arjun", "prioritiser": "Sarah", "perspective_lens": "Isabel",
         "devils_advocate": "Victor", "memo_writer": "Alice"}  # fmt: skip

_STOP = {
    "the",
    "a",
    "an",
    "is",
    "are",
    "was",
    "be",
    "of",
    "to",
    "and",
    "or",
    "from",
    "this",
    "that",
    "for",
    "on",
    "in",
    "it",
    "its",
    "we",
    "our",
    "you",
    "your",
    "with",
    "at",
    "by",
}


def _tokens(text: str) -> list[str]:
    return re.findall(r"[\w$%]+", text.lower())


def _content(sentence: str) -> set[str]:
    return {w for w in _tokens(sentence) if len(w) > 2 and w not in _STOP}


def _similar(a: set[str], b: set[str]) -> bool:
    return len(a & b) / min(len(a), len(b)) >= 0.75


async def run_meeting(
    ws_url: str,
    script: str,
    number: int,
    settle: float,
    fake: bool = False,
    fake_voice: bool = False,
    model: Any = None,
) -> Meeting:
    """`fake`: fake models (template wording); `fake_voice`: the backend's fake TTS (60 ms a word, as `--fake` and
    `--local` start it), so a line is heard at that pace, not at a person's (B1c: the 20 s close reminder fired
    while the simulator was still "hearing" the close question at 0.35 s a word: owner not answered first)."""
    import websockets  # uvicorn[standard] installs it

    m = LIVE["meeting"] = Meeting(script, number)
    opened_at: int | None = None
    async with websockets.connect(ws_url, max_size=None) as ws:
        reader_done = asyncio.Event()

        async def read() -> None:
            nonlocal opened_at
            try:
                async for raw in ws:
                    if isinstance(raw, bytes):
                        continue
                    with contextlib.suppress(json.JSONDecodeError):
                        msg = json.loads(raw)
                        if msg.get("type") == "interrupt":
                            now = m.now()
                            for h in m.heard:  # §11.42: lines not yet heard are flushed by the client
                                if h.at > now and not h.cut:
                                    h.cut, h.cut_at = True, now
                        if msg.get("type") == "vad" and msg.get("speech") is True:
                            m.vad += 1
                        if msg.get("type") == "music":
                            m.music.append((m.now(), msg.get("on") is True))
                        if msg.get("type") == "dropped":
                            m.dropped.append((m.now(), msg))
                        if msg.get("type") == "team_done" and isinstance(msg.get("done"), list):
                            m.team_done.append((m.now(), [str(a) for a in msg["done"]]))
                        if msg.get("type") == "seat" and msg.get("status"):
                            m.thinking.append(m.now())
                        if msg.get("type") == "situation" and isinstance(msg.get("situation"), dict):
                            m.records.append((m.now(), msg["situation"]))
                        if msg.get("type") == "say" and isinstance(msg.get("seats"), list):
                            starts = float(msg.get("starts_in_ms") or 0) / 1000
                            m.shown.append((m.now() + starts, [str(a) for a in msg["seats"]]))
                        if msg.get("run_id"):
                            m.run_ids.add(str(msg["run_id"]))  # B3-fix2 item 15: the runs whose figures may be said
                        if msg.get("type") == "turn" and isinstance(msg.get("outcome"), dict):
                            outcome = msg["outcome"]
                            if outcome.get("run_id"):
                                m.run_ids.add(str(outcome["run_id"]))
                            if str(outcome.get("reply") or "").strip():
                                m.replies.append((m.now(), str(outcome["reply"]).strip()))
                            seats = outcome.get("seats")
                            if isinstance(seats, list):
                                m.shown.append((m.now(), [str(a) for a in seats]))
                            m.seats.append((m.now(), list(seats) if isinstance(seats, list) else None,
                                            str(outcome.get("go_to") or outcome.get("meeting") or "")))  # fmt: skip
                        if msg.get("type") == "say" and msg.get("text"):
                            text = str(msg["text"])
                            got = m.now()
                            at = got + float(msg.get("starts_in_ms") or 0) / 1000
                            ends = at + len(text.split()) * (0.06 if fake or fake_voice else SECONDS_PER_WORD)
                            card = msg.get("card") if isinstance(msg.get("card"), dict) else None
                            m.heard.append(Heard(at, msg.get("speaker") or "advisor", text, ends, got, card,
                                                 shown=str(msg.get("shown") or "")))  # fmt: skip
                            if text.startswith("Our objective:") and opened_at is None:
                                opened_at = len(m.heard) - 1
                            if THANKS in text and opened_at is not None:
                                m.meeting_open.append((opened_at, len(m.heard) - 1))
                                opened_at = None
            finally:
                reader_done.set()

        reader = asyncio.create_task(read())
        await asyncio.sleep(1.0)
        for step in SCRIPTS[script]:
            mark = len(m.heard)
            m.turns.append((m.now(), step.say))
            if step.expect not in (None, "advisor"):
                m.asked_agents.append((m.now(), str(step.expect)))
            if step.before is not None:
                m.faults += step.before.get("type") == "dev_fail_turn"
                if step.before.get("type") == "talk_to":
                    m.tapped.add(len(m.turns) - 1)
                if step.before.get("type") == "sim_opening":  # B4b: the next day's opening, heard to its end
                    for control in ("dev_restart", "dev_new_app"):
                        await ws.send(json.dumps({"type": control}))
                    await ws.send(json.dumps({"type": "greet", "hour": 9, "place": "home"}))
                    for _ in range(250):
                        await asyncio.sleep(0.1)
                        offer = [h for h in m.heard[mark:] if h.text.endswith("Shall we pick it up?")]
                        if offer and m.now() > offer[-1].ends + 0.5:
                            break
                    mark = len(m.heard)
                    m.turns[-1] = (m.now(), step.say)
                elif step.before.get("type") == "sim_mic":
                    await try_mic(ws, m, bool(step.before.get("home")))
                    mark = len(m.heard)
                    m.turns[-1] = (m.now(), step.say)
                elif step.before.get("type") == "sim_model":  # B4b: its fake model goes away, or answers again
                    model.down = bool(step.before["down"])
                else:
                    await ws.send(json.dumps(step.before))
                await asyncio.sleep(0.3)
            sent = time.perf_counter()
            # §11.28: with end of speech at about 1.2 s, two sentences said with a short pause are one turn.
            words = f"{step.say} {step.then}".strip() if step.then else step.say
            await ws.send(json.dumps({"type": "text", "text": words}))
            if step.cut:
                await asyncio.sleep(step.cut)  # B1f: she goes on after a short pause (the same question, cut)
                continue

            async def say(text: str) -> None:
                await ws.send(json.dumps({"type": "text", "text": text}))

            ok = await wait_step(m, step, mark, settle, say, loose=not fake)
            if step.linger:
                await asyncio.sleep(step.linger)
            if not ok:
                got = [h.text for h in m.heard[mark:]]
                waited = f"no line with {step.until!r}" if step.until else "no answer"
                m.timeouts.append(
                    f"{step.say!r}: {waited} in {step.timeout:.0f} s" + (f" (heard {got[-1]!r})" if got else "")
                )
            after = m.heard[mark:]
            if after:
                gap = after[0].at - (sent - m.started)
                # B2 A2: a question to a named agent shows "thinking…" on its seat instead of a holding line
                shown = any(0 <= t - (sent - m.started) <= SILENCE_S for t in m.thinking)
                if gap > SILENCE_S and not shown:
                    m.silences.append(f"{gap:.1f} s after {step.say!r}")
                if step.say.lower().startswith("close the meeting") and gap > CLOSE_ACK_S:
                    m.slow_close.append(f"{gap:.1f} s to acknowledge {step.say!r}")
            if step.expect is not None:
                speakers = [step.expect if joined(h, step.expect) else h.speaker for h in after]
                answered = step.expect in speakers
                others = [s for s in speakers if s not in ("advisor", step.expect)]
                first_other = speakers.index(others[0]) if others else len(speakers)
                if not answered or (step.expect != "advisor" and first_other < speakers.index(step.expect)):
                    m.misroutes.append(f"{step.say!r}: expected {step.expect}, heard {speakers or 'nothing'}")
        if opened_at is not None:
            m.meeting_open.append((opened_at, len(m.heard)))
        await ws.close()
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(reader_done.wait(), 5)
        reader.cancel()
    return m


_ROLES = {
    "devils_advocate": "Devil's Advocate",
    "people_ops": "People & Ops",
    "revenue_customer": "Revenue & Customer",
    "regulatory_tax": "Regulatory & Tax",
}


def joined(h: Heard, expect: str | None) -> bool:
    """B2 A1 (founder, 13 Dec): an absent agent joins with the Advisor's "Sarah, the Prioritiser, has joined." (its
    seat lights with it) and says nothing of its own until asked: that line is the turn going to that agent."""
    if not expect or expect == "advisor" or h.speaker != "advisor" or not h.text.endswith("has joined."):
        return False
    role = _ROLES.get(expect, expect.replace("_", " ").title())
    return role.lower() in h.text.lower()


def answers(h: Heard, expect: str) -> bool:
    """A line by the addressed agent that is its answer, not an acknowledgement ("Let me look at that…"), or the
    Advisor's line that it has joined (B2 A1)."""
    return (h.speaker == expect and not h.text.startswith(ACKS)) or joined(h, expect)


CLOSE_CHOICE = "finish the point, or stop now?"  # §5: "Close the meeting" said while an agent speaks


# B1c: a real model rewords these template lines (qwen3:8b: "So the goal is support before March, right?" for "Is
# that it?"): on a real model any question of hers after the turn is the line the step waits for
REWORDED = ("Is that it?", "Is that right?", DEEPER, PROPOSAL)


_FILLER_WORDS = {"you", "we", "i", "so", "do", "would", "shall", "should", "can", "could", "okay", "ok", "right", "now"}


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9&']+", text.lower().replace("\u2019", "'"))


def means(until: str, text: str) -> bool:
    """B1d item 11: the step waits on meaning, not exact wording. A line means `until` when it contains it, or when
    every content word of `until` (two at least) is in the line, in any order and with filler around it ("You want a
    deeper look?" for "Want a deeper look?"). A question waited for is only met by a question."""
    if until in text or (until == DEEPER and DEEPER_AGAIN in text):
        return True
    wanted = [w for w in _words(until) if w not in _STOP and w not in _FILLER_WORDS]
    if len(wanted) < 2:
        return False
    if until.rstrip().endswith("?") and "?" not in text:
        return False
    said = set(_words(text))
    return all(w in said for w in wanted)


def mic_sound(seconds: float, level: float) -> list[bytes]:
    """The owner's voice (a plain tone; 0: silence) as the page sends it: 16 kHz, 16 bit, 32 ms at a time."""
    wave = [int(32767 * level * math.sin(2 * math.pi * 220 * n / 16000)) for n in range(int(seconds * 16000))]
    return [struct.pack(f"<{len(part)}h", *part) for part in (wave[i : i + 512] for i in range(0, len(wave), 512))]


async def try_mic(ws: Any, m: Meeting, home: bool) -> None:
    """B4-fix2 F21: Mute, then unmute, as the page does it (also after a turn on "hold to talk"), and a word into the
    microphone each time. The word is dropped by a last Mute, so that it is no turn of the script."""
    where = "on Home" if home else "in the boardroom"

    async def control(**message: Any) -> None:
        await ws.send(json.dumps(message))

    async def word() -> bool:
        before = m.vad
        for frame in mic_sound(0.4, 0.2):
            await ws.send(frame)
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.4)
        return m.vad > before

    if home:
        await control(type="left_boardroom")
    await control(type="mode", mode="ptt")
    await control(type="mute", muted=True)
    if await word():
        m.mic_dead.append(f"muted {where}, and still heard")
    await control(type="mute", muted=False)
    await control(type="mode", mode="duplex")
    if not await word():
        m.mic_dead.append(f"unmuted {where}, and not heard")
    await control(type="mute", muted=True)
    await control(type="mute", muted=False)
    await asyncio.sleep(0.5)


async def wait_step(m: Meeting, step: Step, mark: int, settle: float, answer: Any = None, loose: bool = False) -> bool:
    """Until the expected line (or the expected speaker, then `settle` s of quiet), within the step's timeout. Asked
    "Shall I let <agent> finish the point, or stop now?" on the way, the owner says "Stop now" (`answer`)."""
    deadline = time.monotonic() + step.timeout
    chose = False
    while time.monotonic() < deadline:
        after = m.heard[mark:]
        if answer is not None and not chose and any(h.text.endswith(CLOSE_CHOICE) for h in after):
            chose = True
            m.turns.append((m.now(), "Stop now"))
            await answer("Stop now")
        if (
            answer is not None
            and step.until != THREAD_ASK
            and not m.thread_new
            and any(h.text.endswith(THREAD_ASK) for h in after)
        ):
            # B3 A3: a later script raising Dubai again is asked whether it picks up the thread an earlier script kept
            # open; the scripts written before B3 start something new, as they did
            m.thread_new = True
            m.turns.append((m.now(), "It's new."))
            await answer("It's new.")
        if step.until is not None:
            reworded = (
                loose
                and step.until in REWORDED
                and any(
                    h.speaker == "advisor" and h.text.rstrip().endswith("?") and not h.text.startswith(ACKS)
                    for h in after
                )
            )
            if reworded or any(means(step.until, h.text) for h in after):
                if step.at_once:
                    if step.heard_first:  # fix round 3: the owner speaks once the line is heard, mid-findings
                        line = next((h for h in after if means(step.until, h.text)), after[-1])
                        await asyncio.sleep(max(0.0, line.ends - m.now()))
                    await asyncio.sleep(0.2)  # §11.42: the owner speaks while the agenda goes on
                    return True
                await asyncio.sleep(max(0.0, max(h.ends for h in after) - m.now()) + settle)
                return True
        elif after and (step.expect is None or any(answers(h, step.expect) for h in after)):
            quiet = m.now() - max(h.ends for h in after)  # everything said has been heard, then a pause
            if quiet >= settle:
                return True
        await asyncio.sleep(0.1)
    return False


# Fix round 2 (founder test on 34e7e41): each fails --strict
ROUND2 = {
    "speech after close": "after_close",
    "findings from a previous meeting": "old_findings",
    "owner not answered first": "not_first",
    "contradicts the state": "contradictions",
    "agent answers under 4 words": "short_answers",
    "card read out": "card_read",
    "caveat repeated": "caveats",
    "seated but silent": "silent_seats",
    "placeholder topic": "topic_labels",
}


# Fix round 3 (founder test on 8bf629b, 8 Dec): each fails --strict
ROUND3 = {
    "owner turn with no answer": "unanswered",
    "held agenda never resumed (>10 s)": "never_resumed",
    "notice instead of an answer": "notice_first",
    "seats beyond the agreed team": "extra_seats",
}
# Fix round 5 (founder test on 9031bec, 8 Dec evening): fails --strict
ROUND5 = {"decision not understood": "not_understood"}
# Fix round 7 (founder test 9 Dec, run_9756a7242a): each fails --strict
ROUND7 = {"thread lost on a switch": "lost_thread", "switch said by a model": "switch_talk"}
# Fix round 9 (founder test 9 Dec 21:31-21:49 IST on 87b8611): each fails --strict
ROUND9 = {"card missing": "card_missing", "continue went to the wrong speaker": "continue_wrong"}
# Fix round 10 (founder test 10 Dec 07:23-07:35 IST on 32e5184): each fails --strict
ROUND10 = {
    "seats beyond the agreed team at the memo": "memo_seats",
    "boardroom move in an open meeting": "boardroom_move",
    "next-step turn with no reply": "no_reply",
}
# Fix round 11 (founder test 10 Dec ~11:00-11:15 IST on 18cd4bb): each fails --strict
ROUND11 = {
    "repeated hand-over line": "repeated_hand_over",
    "agent turn answered by the Advisor": "advisor_answered",
    "local request not switched": "local_not_switched",
}
# B1 of Context & deliberation (design part 9): each fails --strict
ROUNDB1 = {
    "seats not as in the record": "seats_off_record",
    "app request taken as a decision": "app_as_decision",
    "status not as in the record": "status_off_record",
    "speaker without the floor": "speaker_off_floor",
    "more than one Advisor call in a turn": "advisor_calls",
}
# B1d (founder voice test 11 Dec on 383734f, qwen3:8b): each fails --strict
ROUNDB1D = {
    "separate one-to-one not asked for": "separate_unasked",
    "parked without asking": "parked_unasked",
    "agent re-introduced with a question pending": "reintroduced",
    "owner turn with no reply": "silent_turns",
}
# B1e (founder voice test 12 Dec on 65ddfa6, local and cloud): each fails --strict
ROUNDB1E = {"approval not resumed": "approval_unresumed"}
# B1f (founder cloud test 13 Dec on 23ab193, Groq): each fails --strict
ROUNDB1F = {"answer dropped": "answer_dropped"}
# B3 (founder retests of PR #27, 14 Dec evening, and the design's part 9 counts): each fails --strict
# B3-fix2 (founder Windows re-test, 15 Dec evening): each fails --strict
ROUNDB3FIX2 = {
    "one moment with no follow-up": "hold_unfollowed",
    "repeated question": "repeated_questions",
    "spoken figure not from the engine": "unbacked_figures",
    "slow first words": "slow_first_words",
    "silence over 8 s": "long_silences",
}
ROUNDB3 = {
    "done but never said": "done_unsaid",
    "thread lost": "thread_lost",
    "re-introduction on a continued thread": "reintroduced_on_continue",
    "echo or re-confirm": "echo_reconfirm",
    "memory contradicted": "memory_contradicted",
}
ROUND2 = {**ROUND2, **ROUND3, **ROUND5, **ROUND7, **ROUND9, **ROUND10, **ROUND11}
# B4b (design section 8.3): each fails --strict
ROUNDB4B = {
    "decision text not clean": "raw_decisions",
    "question asked twice": "asked_twice",
    "pick it up or new, asked again": "pick_up_asked_again",
    "full-time figures for a part-time hire": "full_time_figures",
    "an agent mixed up with another": "mixed_up",
    "microphone not live after unmute": "dead_mic",
    "refused memory written": "bad_memories",
    "thread date moved without a change": "moved_dates",
}
# B4-fix1 (the founder's Windows findings, 25-27 Dec): each fails --strict
ROUNDB4FIX1 = {"line in two wordings": "in_two_wordings", "piano at the wrong time": "wrong_piano"}
ROUND2 = {**ROUND2, **ROUNDB1, **ROUNDB1D, **ROUNDB1E, **ROUNDB1F, **ROUNDB3, **ROUNDB3FIX2, **ROUNDB4B, **ROUNDB4FIX1}


# --- report ---------------------------------------------------------------------------------------------------------
def prepared(m: Meeting) -> tuple[float | None, float | None, float | None]:
    """B2b item 3: (boardroom open, the Advisor's opening, the first finding), seconds after the boardroom opened: from
    "Let's go to the boardroom." to her "… Let's hear from each of you." and to the first agent's line after her
    "<Agent>, what do we know?". None where it never came."""
    heard = sorted(m.heard, key=lambda h: h.at)
    if not any(h.text.startswith("Our objective:") for h in heard):
        # B3-fix item 20: no team meeting opened (a one-to-one, b3_one_to_one): no opening and no findings round to
        # time, so the script is not measured (it showed "never" for both)
        return None, None, None
    opened = next((h.at for h in heard if h.speaker == "advisor" and "go to the boardroom" in h.text.lower()), None)
    if opened is None:
        opened = next((h.at for h in heard if h.text.startswith("Let me bring in the team")), None)
    if opened is None:
        return None, None, None
    opening = next((h.at for h in heard if h.at >= opened and h.text.endswith("Let's hear from each of you.")), None)
    call = next((h.at for h in heard if h.at >= opened and h.text.endswith("what do we know?")), None)
    first = None
    if call is not None:
        first = next((h.at for h in heard if h.at >= call and h.speaker not in ("advisor", "Founder")), None)
    return opened, None if opening is None else opening - opened, None if first is None else first - opened


def transcript(m: Meeting) -> str:
    rows = ["| Time | Speaker | Line |", "|---|---|---|"]
    heard = [(h.at, h.speaker, h.text + (" *(cut, not heard)*" if h.cut else "")) for h in m.heard]
    events = sorted([(t, "Founder", s) for t, s in m.turns] + heard)
    for at, who, text in events:
        rows.append(f"| {at:6.1f} s | {who} | {text.replace('|', '/')} |")
    return f"# Simulated meeting {m.number}: {m.script}\n\n" + "\n".join(rows) + "\n"


def report(
    meetings: list[Meeting],
    backend: str,
    out: Path,
    errors: list[str] | None = None,
    late: list[str] | None = None,
) -> tuple[str, int]:
    """`errors`: lines of the backend's log where a turn failed (F117/F118); each one fails --strict."""
    totals = {
        "turn errors": len(errors or []),
        "recoveries": 0,
        "loops": 0,
        "misroutes": 0,
        "filler": 0,
        "new runs in a meeting": 0,
        "slow close": 0,
        "silences > 3 s": 0,
        "timeouts": 0,
        **{key: 0 for key in ROUND2},
    }
    lines = [
        f"# Meeting simulator report ({datetime.now(UTC).strftime('%Y-%m-%d %H:%M')} UTC)",
        "",
        f"Backend: {backend}. Meetings: {len(meetings)}.",
        "",
        "| # | Script | Recoveries | Loops | Misroutes | Filler | New runs in a meeting | Slow close | Silences > 3 s "
        "| Timeouts | " + " | ".join(k.capitalize() for k in ROUND2) + " |",
        "|---|---|---|---|---|---|---|---|---|---|" + "---|" * len(ROUND2),
    ]
    details: list[str] = []
    for m in meetings:
        counts = {
            "recoveries": m.recoveries(),
            "loops": m.loops(),
            "misroutes": m.misroutes,
            "filler": m.filler(),
            "new runs in a meeting": m.new_runs(),
            "slow close": m.slow_close,
            "silences > 3 s": m.silences,
            "timeouts": m.timeouts,
            **{key: getattr(m, method)() for key, method in ROUND2.items()},
        }
        for key, items in counts.items():
            totals[key] += len(items)
        lines.append(f"| {m.number} | {m.script} | " + " | ".join(str(len(v)) for v in counts.values()) + " |")
        for key, items in counts.items():
            details += [f"- meeting {m.number} {key}: {item}" for item in items]
    lines += ["", "Totals: " + ", ".join(f"{k} {v}" for k, v in totals.items()), ""]
    # B2b item 3: how soon the room speaks after the boardroom opens (reported, never a strict count)
    timed = [(m, prepared(m)) for m in meetings]
    timed = [(m, t) for m, t in timed if t[0] is not None]
    if timed:
        lines += ["## Boardroom open to the Advisor's opening and to the first finding (B2b item 3)", ""]
        lines += ["| # | Script | Opening (s) | First finding (s) |", "|---|---|---|---|"]
        for m, (_at, opening, first) in timed:
            show = [f"{x:.1f}" if x is not None else "never" for x in (opening, first)]
            lines.append(f"| {m.number} | {m.script} | {show[0]} | {show[1]} |")
        lines.append("")
    details += [f"- backend log: {line}" for line in errors or []]
    if details:
        lines += ["## Details", "", *details, ""]
    if late:
        slow = [m for m in meetings if m.silences]
        lines += ["## Late moments (why a line came late; clock times, never counted)", ""]
        lines += [f"- meeting {m.number} ({m.script}) began at {m.clock}" for m in slow]
        lines += [f"- {line}" for line in late] + [""]
    lines += [f"Transcripts: `{out}`", ""]
    strict_failures = sum(v for k, v in totals.items() if k not in ("silences > 3 s",))
    if "slow close" in totals and not backend.startswith("started here (fake"):
        strict_failures -= totals["slow close"]  # timing on a real model is reported, not failed
    return "\n".join(lines), strict_failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument(
        "--url",
        help="a running backend; it writes into THAT backend's workspace, so it needs --use-its-workspace "
        "(default: start a backend here on its own data folder and workspace)",
    )
    parser.add_argument(
        "--use-its-workspace", action="store_true", help="allow --url to write meetings and memos into its workspace"
    )
    parser.add_argument("--fake", action="store_true", help="start the backend with fake models (CI)")
    parser.add_argument(
        "--local",
        action="store_true",
        help="start the backend on your own Ollama qwen3:8b only: no keys, nothing cloud (fix round 8)",
    )
    parser.add_argument("--provider", default="ollama", choices=["ollama", "strata"], help="with --local: whose model")
    parser.add_argument("--model", default="", help="with --local: another model id")
    parser.add_argument("--llm-url", default="", help="with --provider strata: its address on this computer")
    parser.add_argument("--runs", type=int, default=1, help="meetings per script")
    parser.add_argument(
        "--script", nargs="*", default=["dubai_5dec"], help=f"scripts: {', '.join(SCRIPTS)}, 'all', 'b1' or 'b4b'"
    )
    parser.add_argument("--approval", default="always", choices=["always", "cloud_only", "never"])
    parser.add_argument("--out", type=Path, help="output folder (default: data/meeting_sim/<time>)")
    parser.add_argument("--settle", type=float, help="seconds of quiet that end a turn (default 4, fake 1.5)")
    parser.add_argument("--strict", action="store_true", help="exit 1 on any loop, misroute, filler or new run")
    parser.add_argument("--list", action="store_true", help="list the scripts and exit")
    args = parser.parse_args(argv)
    if args.list:
        for name, steps in SCRIPTS.items():
            print(f"{name}: " + " → ".join(s.say for s in steps))
        return 0
    if args.local and (args.fake or args.url):
        parser.error("--local starts its own backend on your local model: leave out --fake and --url")
    if not args.local and (args.provider != "ollama" or args.model or args.llm_url):
        parser.error("--provider, --model and --llm-url go with --local")
    local = local_env(args.provider, args.model, args.llm_url) if args.local else None
    if args.script == ["all"]:
        args.script = DEFAULT_SCRIPTS
    # B4b: "b4_start_over_there" is all its wordings; "b4_start_over_there_3" is one of them
    args.script = [one for name in args.script for one in ALL_WORDINGS.get(name, [name])]
    if args.script == ["b4b"]:
        args.script = list(B4B)
    if args.script == ["b1"]:
        # B1 of Context & deliberation: the short set the founder runs with --local on his PC (no keys)
        args.script = [k for k in SCRIPTS if k.startswith(("b1_", "b1d_", "b1e_"))]
    unknown = [s for s in args.script if s not in SCRIPTS]
    if unknown:
        parser.error(f"unknown script(s): {', '.join(unknown)}")
    if args.fake and SEEDED & set(args.script) and "b4_kept" not in args.script:
        args.script.insert(0, "b4_kept")  # they open the thread it leaves
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    out: Path = args.out or (ROOT / "data" / "meeting_sim" / stamp)
    out.mkdir(parents=True, exist_ok=True)
    settle = args.settle if args.settle is not None else (1.0 if args.fake else 3.0)
    backends: dict[tuple[tuple[str, str], ...], Backend] = {}
    servers: list[Any] = []  # B4a: fake Strata servers
    models: dict[tuple[tuple[str, str], ...], Any] = {}  # B4b: …by the backend that asks them

    def backend_for(script: str) -> Backend:
        """The fake backend for this script: one for all, plus one per extra setting (SCRIPT_ENV)."""
        extra = tuple(sorted(SCRIPT_ENV.get(script, {}).items())) if args.fake else ()
        if extra not in backends:
            n = len(backends)
            data = out / "data" if not args.fake else Path(tempfile.mkdtemp(prefix="meeting_sim_"))
            log = out / ("backend.log" if not n else f"backend-{n}.log")
            env = dict(extra)
            if env.get("LLM_PROVIDER") == "strata":
                servers.append(warming_strata("FOUNDEROS_SIM_MODEL" in env))
                models[extra] = servers[-1]
                env["LOCAL_LLM_URL"] = servers[-1].url
            started = Backend(data, log, fake=args.fake, approval=args.approval, extra=env, local=local)
            if args.fake:
                seed_records(data)
                first = next(iter(backends.values()), None)
                if script in KEPT_THREADS_FROM_FIRST and first is not None:
                    for part in ("threads", "meetings"):
                        source = first.data_dir / WORKSPACE / part
                        if source.is_dir():
                            shutil.copytree(source, data / WORKSPACE / part, dirs_exist_ok=True)
            started.start()
            if "FOUNDEROS_SIM_FOUND" in env:  # after the sample notes are copied; the vault watcher indexes it
                seed_findings(data)
            if "FOUNDEROS_SIM_THREAD" in env:  # B4b: her opening then offers the thread, instead of asking his name
                httpx.put(f"{started.base}/api/profile", json={"first_name": "Sreedhar"}, timeout=10).raise_for_status()
            backends[extra] = started
            if args.provider == "strata":
                print(f"Strata: {wait_for_strata(started.base)}", flush=True)
        return backends[extra]

    late: list[str] = []
    watch = StallWatch(late.append, "simulator")
    try:
        if args.url and not args.use_its_workspace:
            parser.error(
                "--url writes the simulated meetings and memos into that backend's workspace (6 Dec: a Dubai memo "
                "in the founder's vault). Leave out --url to use the simulator's own workspace, or add "
                "--use-its-workspace."
            )
        if args.url:
            wait_for_health(args.url.rstrip("/"))
            label = f"{args.url.rstrip('/')} (running)"
        else:
            kind = "real local model"
            if args.fake or args.local:
                kind = "fake models" if args.fake else f"{local_name(local)} only, no cloud"
            label = f"started here ({kind}, approval {args.approval})"
        meetings: list[Meeting] = []
        watch.start()
        number = 0
        for script in args.script:
            if script in RESTART_BEFORE and not args.url:
                restarted = backend_for(script)
                restarted.stop()  # B3 B2: the same data folder, a new process: threads and memory come from disk
                restarted.start()
            base = args.url.rstrip("/") if args.url else backend_for(script).base
            watch.unanswered = partial(unanswered, base)
            ws_url = base.replace("http", "ws", 1) + "/ws/voice?mode=ptt"
            for _ in range(args.runs):
                number += 1
                print(f"meeting {number}: {script} …", flush=True)
                url = f"{ws_url}&session_id=sim{stamp.replace('-', '')}{number}"
                before = threads_now(base)
                model = models.get(tuple(sorted(SCRIPT_ENV.get(script, {}).items())))
                m = asyncio.run(
                    run_meeting(
                        url, script, number, settle, fake=args.fake, fake_voice=args.fake or args.local, model=model
                    )
                )
                m.threads_before, m.threads_after = before, threads_now(base)
                if not args.url:
                    m.vault = backend_for(script).data_dir / "vault"
                m.earlier = list(meetings)  # B3: "memory contradicted" reads what each agent said before
                m.engine = engine_figures(base, m.run_ids)  # B3-fix2 item 15: before a restart forgets the runs
                (out / f"sim-{number}-{script}.md").write_text(transcript(m), encoding="utf-8")
                meetings.append(m)
        errors: list[str] = []
        for backend in backends.values():
            if args.fake:
                meetings_dir = backend.data_dir / WORKSPACE / "meetings"
                if meetings_dir.is_dir():
                    shutil.copytree(meetings_dir, out / "data" / WORKSPACE / "meetings", dirs_exist_ok=True)
            errors += log_errors(backend.log)
            late += late_moments(backend.log)
        text, failures = report(meetings, label, out, errors, late)
        (out / "report.md").write_text(text, encoding="utf-8")
        print(text)
        return 1 if args.strict and failures else 0
    finally:
        watch.stop()
        for backend in backends.values():
            backend.stop()
        for server in servers:
            server.__exit__(None, None, None)


if __name__ == "__main__":
    sys.exit(main())
