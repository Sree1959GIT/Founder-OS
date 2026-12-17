"""How the meeting sounds (M7g-1, founder brief `docs/design/M7G_BRIEF.md`): the opening, the name, the intros,
Join in, skipping a line and the two kinds of stop. Plain functions and patterns; the voice session uses them.

- Opening: the Advisor alone greets the member by name with the time of day (the browser's local hour).
- Name: asked once if none is stored ("What should I call you?", then "Did I say it right?"). Speech uses "say it
  as", text the spelling, and a line uses the name at most once.
- Join in: the speaker pauses politely, the member speaks, the team answers, then the speaker resumes.
- A bare "stop" or "quiet" stops the speech only; only "stop the team" or "cancel" stops the work.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.profile import MAX_NAME, NAME_PATTERN, Profile, ProfileStore
from app.voice.cast import Cast, load_cast

ASK_NAME = "What should I call you?"
ASK_SAY_AS = "Sorry. How do you say it?"
GOT_IT = "Okay, thanks."  # F162 (fix round 9): no line opens with "Got it"
RESUME = "As I was saying, "
JOIN_WAIT_S = 8.0  # Join in with nothing said: the speaker carries on after this long
HUSHED_NOTE = "Speech stopped. The team keeps working. Say “stop the team” to stop the work."

# The member asks for the floor (brief item 5). Said while someone speaks, or on its own.
JOIN_IN = re.compile(
    r"^(excuse me|one moment|one sec(ond)?|i have a point|i've got a point|can i add something|may i add something|"
    r"can i say something|can i jump in|i'd like to add something)\b[\s.!,?]*(please)?[\s.!?]*$",
    re.I,
)
# §11.35 (F110): the owner raises a hand. The speaker finishes the line first (Join in interrupts at once).
HAND_UP = re.compile(
    r"^(i want to speak|i'd like to speak|i would like to speak|i have a question|i've got a question|"
    r"can i say something|may i say something|can i ask something|can i ask a question)\b[\s.!,?]*(please)?[\s.!?]*$",
    re.I,
)
# Speech only, never the work (brief item 5).
HUSH = re.compile(
    r"^(ok(ay)?,?\s+)?(stop|quiet|be quiet|quiet please|hush|shh+|stop talking|stop speaking|that's enough)"
    r"[\s.!,]*(please)?[\s.!]*$",
    re.I,
)
# The work itself: these stop the team at once, spoken or typed.
STOP_WORK = re.compile(
    r"^(please\s+)?(stop the (team|work|run)|cancel( it| that| the (run|team|work))?)[\s.!,]*(please|now)?[\s.!]*$",
    re.I,
)
MEET_TEAM = re.compile(
    r"^(yes,?\s+)?(i'd like to\s+|let me\s+|let's\s+|please\s+)?(meet|introduce|introduce me to)\s+(the|my|your)\s+"
    r"(whole\s+|entire\s+)?team"
    r"(\s+again)?[\s.!,]*(please)?[\s.!]*$",
    re.I,
)
# M7g-2b (F47): after Skip intro, the agents not yet introduced.
INTRO_REST = re.compile(
    r"^(please\s+)?(introduce|continue with|carry on with|go on with|finish)\s+(the\s+)?"
    r"(rest(\s+of\s+(the|my|your)\s+team)?|other(s| advisors| agents)|remaining( advisors| agents)?|intro(duction)?s)"
    r"[\s.!,]*(please)?[\s.!]*$|^continue the intro(duction)?s[\s.!,]*(please)?[\s.!]*$",
    re.I,
)
# M7g-2b (F49): the answers to "Shall I finish the summary, or move on?".
FINISH = re.compile(r"^(yes|yeah|finish( it| the summary)?( please)?|go on|carry on|continue|please do)\b", re.I)
MOVE_ON = re.compile(r"^(no|nope|move on|let's move on|skip it|leave it|never mind)\b", re.I)
_YES = re.compile(r"^(yes|yeah|yep|yup|right|correct|that's right|perfect|spot on|exactly|you did)\b", re.I)
_NO = re.compile(r"^(no|nope|nah|not quite|wrong|not really)\b", re.I)
_NAME_LEAD = re.compile(
    r"^(you can call me|please call me|call me|my name is|my name's|i'm|i am|it's|it is|this is|just)\s+", re.I
)


def part_of_day(hour: int) -> str:
    if 5 <= hour < 12:
        return "morning"
    if 12 <= hour < 17:
        return "afternoon"
    return "evening"


@dataclass(frozen=True)
class Line:
    """What the screen shows and what the voice says: they differ only where the name is spelled and said."""

    text: str
    spoken: str = ""

    @property
    def said(self) -> str:
        return self.spoken or self.text


def named(template: str, profile: Profile) -> Line:
    """`template` with `{name}` once: the spelling on screen, "say it as" in speech. No name: the phrase without it."""
    if not profile.first_name:
        bare = re.sub(r",?\s*\{name\}", "", template)
        return Line(bare)
    return Line(template.format(name=profile.first_name), template.format(name=profile.spoken))


def opening(profile: Profile, hour: int, place: str = "home", waiting: str = "") -> Line:
    """The Advisor's greeting. On Home, where the member meets her (M7g-2a, F45); opening Workspace directly with
    nothing open: "Welcome to the boardroom, Shreedhar. What shall we look at?". B3-fix5 C3: `waiting`, a discussion
    kept open ("Still open on Dubai office: the costs. Shall we pick it up?"), takes the place of first-time words."""
    if place == "boardroom":
        return named("Welcome to the boardroom, {name}. What shall we look at?", profile)
    if waiting:
        return named(f"Good {part_of_day(hour)}, {{name}}. " + waiting.replace("{", "(").replace("}", ")"), profile)
    return named(
        f"Good {part_of_day(hour)}, {{name}}. Would you like to meet the team, or shall we get started on a decision?",
        profile,
    )


def hand_ack(profile: Profile) -> Line:
    """§11.35: the Advisor gives the owner's raised hand the floor, ahead of any agent's hand."""
    return named("{name}, you have your hand up. Go ahead.", profile)


def join_ack(profile: Profile) -> Line:
    return named("Yes, {name}, go ahead.", profile)


def check_name(profile: Profile) -> Line:
    return named("Did I say it right, {name}?", profile)


def thanks(profile: Profile) -> Line:
    return named("Thank you, {name}.", profile)


def yes(text: str) -> bool:
    return bool(_YES.match(text.strip()))


def no(text: str) -> bool:
    return bool(_NO.match(text.strip()))


def parse_name(text: str) -> str:
    """ "Call me Sreedhar." -> "Sreedhar". At most three words, letters only; "" when it is not a name."""
    words = re.sub(r"[.!?,]+$", "", text.strip())
    words = _NAME_LEAD.sub("", words).strip(" .,!?")
    parts = words.split()
    if not parts or len(parts) > 3:
        return ""
    name = " ".join(p[:1].upper() + p[1:] for p in parts)
    if len(name) > MAX_NAME or not NAME_PATTERN.match(name):
        return ""
    return name


@dataclass
class Meeting:
    """What the meeting keeps beyond one voice connection: the member's profile, the cast, and which conversations
    have had their opening (a reconnect never greets twice)."""

    profiles: ProfileStore = field(default_factory=ProfileStore)
    cast: Cast = field(default_factory=load_cast)
    greeted: set[str] = field(default_factory=set)
    opened: bool = False  # B3-fix item 16: her opening greeting was said (once per app start, on Home only)
