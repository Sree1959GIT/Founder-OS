"""The meeting record (MEETING_SPEC §11.20, the in-meeting part of §8): the single context every agent turn reads.

One record per meeting, opened when the boardroom opens on an agreed team. It holds the charter (`Charter.as_dict()`),
the floor's state (`Floor.snapshot()`), every agent's findings so far with their figures and sources, the challenge
and the replies to it, the options and the leading option, and the talk itself (who said what, newest last). Every
agent turn inside the meeting, one-to-one answers included, reads `prompt_block()`; "Repeat what you said" and "What
did the Financial Analyst say?" are answered from it by code (`recall`), never by a model guessing.

It is written to `data/<workspace>/meetings/` (§11.24): `<date>-<topic>.json` (the record, for the cross-day memory of
§8 to build on) and `<date>-<topic>.md` (the transcript: time, speaker, line, floor state, which agent run answered).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from loguru import logger

from app.conversation import gate

HOST = "advisor"
TABLE_HEADER = "| Time | Speaker | Line | Via | Floor | Answered by run |\n|---|---|---|---|---|---|\n"
NOTHING_YET = "I haven't made a point in this meeting yet. What would you like me to look at?"
TALK_IN_PROMPT = 10  # §11.20: the last ~10 turns of talk go to every agent turn
COMPACT_LINE = 200  # B1f item 3: an agent follow-up's record: each line cut to about a sentence
COMPACT_TALK = 6  # B1f item 3: and its last six lines of talk
_FILLER = re.compile(r"^(?:let me look at that|sure, i'll hand over|okay|thank you, everyone|i said:|.* said:)", re.I)


def _substance(text: str) -> bool:
    """A line worth repeating: not an acknowledgement, a hand-over, a greeting question or an earlier repeat."""
    if re.match(r"^[\w&' ]{2,40} here\.", text):
        return False  # its opening ("Devil's Advocate here. I'll argue the other side …", B3-fix item 6)
    return not _FILLER.match(text) and not text.rstrip().endswith("?") and len(text.split()) > 3


# "Repeat what you said", "Can you say that again?", "What did you say?"
REPEAT = re.compile(
    r"^\W*(?:(?P<who>[\w&']+(?:\s[\w&']+)?)\s*[,:]\s*)?"  # B3-fix2 item 16: "George, please repeat."
    r"(?:(?:sorry|please|ok(?:ay)?|so|can you|could you|would you|will you)[,\s]+)*"
    r"(?:repeat(?: (?:what you (?:just )?said|that|it|yourself|your (?:point|challenge|answer|finding)))?|"
    r"say (?:that|it) again|what did you (?:just )?(?:say|find)|what was (?:that|your point|your challenge)|"
    r"come again)\b(?:\s+(?:again|please|that))*[\s.!?]*$",
    re.I,
)


def _sentences(text: str) -> list[str]:
    """B3-fix2 item 16: a point repeated in one or two sentences, never the whole card."""
    return [x for x in re.split(r"(?<=[.!?])\s+(?=[A-Z])", text.strip()) if x.strip()]


# "What did the Financial Analyst say?", "What did Market Scout find?"
WHAT_DID = re.compile(
    r"^\W*(?:(?P<to>[\w&']+)\s*,\s*)?(?:(?:and|so|ok(?:ay)?|sorry|remind me)[,\s]+)*"
    r"(?:what (?:did|was it) (?:the\s+)?(?P<who>[a-z' &]+?)\s+"
    r"(?:say|said|find|found|think|thought|challenge|recommend)\b|"
    # B3-fix2 item 18: "Priya, do you remember what Victor mentioned?"
    r"(?:do|can|could) you (?:remember|recall|tell (?:me|us)) what (?:the\s+)?(?P<who2>[a-z' &]+?)\s+(?:just\s+)?"
    r"(?:said|mentioned|found|suggested|proposed|brought up|raised|thought)\b)"
    r"(?:\s+(?:again|earlier|before|just now|about it))?[\s.!?]*$",
    re.I,
)


def _name(agent: str) -> str:
    """ "the Financial Analyst", "Devil's Advocate" (the cast's names, as the agents are called aloud)."""
    from app.conversation.agree import the
    from app.voice.cast import name_of

    return "the Advisor" if agent == HOST else the(name_of(agent))


def called(agent: str) -> str:
    """B3-fix2 item 18: "Victor (Devil's Advocate)": the first name the founder uses, with the role the record uses."""
    from app.voice.cast import first_name, name_of

    first = first_name(agent)
    return f"{first} ({name_of(agent)})" if first else name_of(agent)


def who_is_who(agents: list[str]) -> str:
    """B3-fix2 item 18 (15 Dec: "Priya, do you remember what Victor mentioned?" -> "I don't know about Victor's
    mention"): the record names agents by role; the founder names them by first name."""
    names = [called(a) for a in dict.fromkeys(agents) if a not in (HOST, "founder")]
    return ("Who is who: " + "; ".join(names) + ".") if names else ""


def slug(text: str, limit: int = 40) -> str:
    """A file-safe topic: lower-case words joined by hyphens (Windows-safe, no reserved characters)."""
    words = re.findall(r"[a-z0-9]+", text.lower())
    drop = {"should", "we", "shall", "can", "could", "a", "an", "the", "our", "to", "i", "is", "it", "in", "of", "for"}
    kept = [w for w in words if w not in drop] or words or ["meeting"]
    return "-".join(kept)[:limit].strip("-") or "meeting"


# B2 A4: lines about the app itself (a switch of model, the status, the spend check-in, a holding line) are not talk an
# agent answers about. They stay in the record (`talk`), but an agent's prompt never sees them as the last thing said:
# after "We're on the cloud model now." the follow-up "What would change your mind on that?" was read as being about
# the switch ("The Advisor switched the cloud model.").
_APP_TALK = re.compile(
    r"^(?:we're (?:still )?on the (?:local|cloud) model|yes, it's .*model|it's .*as the header shows|i'm switching to "
    r"local mode|there's no cloud model|okay, carrying on|okay, i'll finish on the local model|we've used about|the "
    r"cloud model is busy|switching to |one moment|just a moment|bear with me|let me look at that|i'm still working "
    r"that out|still working on it)",
    re.I,
)


def app_talk(text: str) -> bool:
    """B2 A4: a line about the app, never a point of the meeting."""
    said = " ".join(text.split())
    if _APP_TALK.match(said):
        return True
    sentences = [x for x in re.split(r"(?<=[.!?])\s+", said) if x.strip()]
    return bool(sentences) and all(gate.is_app_line(x) for x in sentences)


@dataclass
class Finding:
    agent: str
    text: str
    figures: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)


@dataclass
class Said:
    at: str  # HH:MM:SS
    speaker: str  # "founder" or an agent type
    text: str
    floor: str  # the floor state when it was said
    run: str | None = None  # which agent run answered (None: a line of the agenda or the Advisor's own)
    via: str = ""  # F149: an owner turn came by "voice" or "typed"


@dataclass
class MeetingRecord:
    meeting_id: str  # the agreed decision run
    objective: str
    workspace: str = "default"
    started: datetime = field(default_factory=lambda: datetime.now(UTC))
    charter: dict[str, Any] = field(default_factory=dict)
    floor: dict[str, Any] = field(default_factory=dict)
    findings: dict[str, list[Finding]] = field(default_factory=dict)
    challenge: list[tuple[str, str]] = field(default_factory=list)  # (speaker, line): the challenge, then replies
    options: list[str] = field(default_factory=list)
    leading: str = ""
    confidence: str = ""
    scenarios: list[tuple[str, str, str]] = field(default_factory=list)  # (agent, the founder's follow-up, answer)
    talk: list[Said] = field(default_factory=list)
    folder: Path | None = None  # data/<workspace>/meetings; None: memory only (tests)
    decision: str = ""  # the option the owner decided on (fix round 3: "I agree" at "decide, ask more, or park it?")
    dropped: bool = False  # §11.46: the owner dropped this decision (kept in the record, no longer offered)
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    owner_name: Callable[[], str] = field(default=lambda: "")  # F149: "Owner (<name>)" in the transcript
    # F152 (fix round 7): this session of the meeting has written its table header (a continued meeting writes a
    # "Continued hh:mm" heading and a header of its own first)
    _md_open: bool = field(default=False, repr=False)

    # ------------------------------------------------------------------------------------------------- writing
    def note(
        self, speaker: str, text: str, *, floor: str = "", run: str | None = None, kind: str = "", via: str = ""
    ) -> None:
        """One line of talk: the founder's turn (F149: as heard, with `via` "voice" or "typed") or a line said in the
        meeting (after the floor allowed it)."""
        text = " ".join(text.split())
        if not text:
            return
        self.talk.append(Said(self.clock().strftime("%H:%M:%S"), speaker, text, floor, run, via))
        del self.talk[:-400]
        if kind == "challenge" or (kind == "reply" and self.challenge):
            self.challenge.append((speaker, text))
        self._append_transcript(self.talk[-1])

    def add_finding(
        self, agent: str, text: str, figures: list[str] | None = None, sources: list[str] | None = None
    ) -> None:
        from app.conversation import gate

        text = " ".join(gate.findings(text).split())  # fix round 8: through the one output gate
        if not text or any(f.text == text for f in self.findings.get(agent, [])):
            return
        self.findings.setdefault(agent, []).append(Finding(agent, text, list(figures or []), list(sources or [])))
        self.save()

    def take_result(self, result: Any) -> None:
        """The agreed team's answer: each agent's findings (with the engine's figures and the sources), the options
        and the leading option, from the same code that builds the agenda's lines (`app.voice.boardroom`)."""
        from app.voice import boardroom  # the voice package imports the conversation lane

        for agent in boardroom.reporters(result):
            card = boardroom.presenter_card(agent) or {}
            figures = [f"{f.get('label', '')}: {f.get('value', '')}".strip(": ") for f in card.get("figures", [])]
            sources = [str(card["source"])] if card.get("source") else []
            sentences = boardroom.statements(agent)[:2] or [str(getattr(agent, "text", "")).strip()]
            self.add_finding(agent.type, " ".join(s for s in sentences if s), figures, sources)
        lead = boardroom.leading_option(result)
        frame = getattr(result, "decision_frame", None)
        if frame is not None:
            currency = boardroom._currency(result)
            self.options = [boardroom.option_line(o, currency) for o in boardroom._options(frame)]
        if lead is not None:
            self.leading, self.confidence = str(lead.name), boardroom.confidence(result)
        self.save()

    def scenario(self, agent: str, asked: str, answer: str) -> None:
        """§11.21: a follow-up on the same decision, answered as a scenario on the same record."""
        self.scenarios.append((agent, asked, " ".join(answer.split())))
        self.save()

    # -------------------------------------------------------------------------------------------------- reading
    def last_said_by(self, agent: str) -> str:
        """What `agent` last said that carried substance (its challenge, finding or answer; not a hand-over line)."""
        for said in reversed(self.talk):
            if said.speaker == agent and _substance(said.text):
                return said.text
        found = self.findings.get(agent)
        return found[-1].text if found else ""

    def said_by(self, agent: str, limit: int = 2) -> list[str]:
        lines = [s.text for s in self.talk if s.speaker == agent and _substance(s.text) and not app_talk(s.text)]
        if not lines:
            lines = [f.text for f in self.findings.get(agent, [])]
        return lines[-limit:]

    def recall(self, text: str, speaker: str | None, named: Callable[[str], str | None]) -> tuple[str, str] | None:
        """§11.20: (who answers, the words) for "repeat what you said" (to `speaker`) or "what did X say?" (anyone
        asks). From the record only. None: not such a question, or nothing on record to repeat."""
        text = text.replace("\u2019", "'")
        repeat = REPEAT.match(text)
        if repeat is not None and repeat["who"]:
            # B3-fix2 item 16 (15 Dec: "I covered that earlier." / "Nothing new from me beyond what I said earlier."
            # to "George, please repeat." and "So what did you find?"): the agent named repeats its point
            target = named(repeat["who"])
            if target is None and repeat["who"].lower() not in ("ok", "okay", "so", "sorry", "please"):
                return None
            speaker = target or speaker
        if repeat is not None and speaker and speaker != HOST:
            last = " ".join(_sentences(self.last_said_by(speaker))[:2])
            return speaker, (f"I said: {last}" if last else NOTHING_YET)
        match = WHAT_DID.match(text)
        agent = named(match["who"] or match["who2"]) if match else None
        if match is not None and match["to"]:
            to = named(match["to"])  # B3-fix2 item 19: the agent he named answers
            if to is None and match["to"].lower() not in ("and", "so", "ok", "okay", "sorry"):
                return None
            speaker = to or speaker
        if agent is None or agent == HOST:
            if REPEAT.match(text) and speaker in (None, HOST):
                last = self.last_said_by(HOST)
                return (HOST, f"I said: {last}") if last else None
            return None
        lines = self.said_by(agent)
        if not lines:
            return None
        if speaker == agent:
            return agent, f"I said: {' '.join(lines)}"
        from app.voice.cast import first_name

        asked = (match["who"] or match["who2"] or "").strip().lower()
        first = first_name(agent)
        who = first if first and asked == first.lower() else _name(agent)  # as he named the agent: "Victor said: …"
        point = " ".join(_sentences(lines[-1])[:2]) if match["who2"] else " ".join(lines)  # B3-fix2 item 18: short
        return speaker or HOST, f"{who[0].upper()}{who[1:]} said: {point}"

    def prompt_block(self, for_agent: str | None = None, *, compact: bool = False) -> str:
        """The record as one block for an agent's prompt (§11.20). `compact` (B1f item 3): an agent's follow-up in the
        meeting, kept small for a cloud model's per-minute limit: each finding, reply and line of talk cut to about
        one sentence, the options' figures whole (engine figures are never cut), the last lines of talk kept."""
        if compact:
            return self._compact(for_agent)
        parts = [
            "MEETING RECORD (you are in this meeting; answer from it when asked about it)",
            f"Objective: {self.objective}",
        ]
        if self.charter:
            parts.append(
                f"Charter: {self.charter.get('decision_type', '')}; done when {self.charter.get('done_when', '')}."
            )
        if self.findings:
            rows = []
            for agent, found in self.findings.items():
                for f in found:
                    extra = "; ".join([*f.figures, *(f"source {s}" for s in f.sources)])
                    rows.append(f"- {_name(agent)}: {f.text}" + (f" ({extra})" if extra else ""))
            parts.append("Findings so far:\n" + "\n".join(rows))
        if self.challenge:
            parts.append("Challenge and replies:\n" + "\n".join(f"- {_name(w)}: {t}" for w, t in self.challenge))
        if self.options:
            parts.append("Options:\n" + "\n".join(f"- {o}" for o in self.options))
        if self.leading:
            parts.append(f"Leading option: {self.leading} ({self.confidence} confidence).")
        if self.scenarios:
            parts.append(
                "Scenarios asked in this meeting:\n"
                + "\n".join(f"- {q} -> {_name(a)}: {ans}" for a, q, ans in self.scenarios[-4:])
            )
        recent = [t for t in self.talk if not app_talk(t.text)][-TALK_IN_PROMPT:]
        if recent:
            rows = [f"- {'Founder' if s.speaker == 'founder' else _name(s.speaker)}: {s.text}" for s in recent]
            parts.append("Last turns of talk:\n" + "\n".join(rows))
        if for_agent and self.said_by(for_agent):
            parts.append(f"What you ({_name(for_agent)}) said earlier: " + " ".join(self.said_by(for_agent)))
            parts.append(self._referent(for_agent))
        names = who_is_who([*self.findings, *(t.speaker for t in self.talk)])
        if names:
            parts.append(names)
        return "\n".join(parts)

    def _compact(self, for_agent: str | None) -> str:
        def cut(text: str, size: int = COMPACT_LINE) -> str:
            text = " ".join(text.split())
            return text if len(text) <= size else text[: size - 1].rsplit(" ", 1)[0] + "\u2026"

        parts = ["MEETING RECORD (you are in this meeting; answer from it)", f"Objective: {self.objective}"]
        if self.findings:
            rows = [f"- {_name(a)}: {cut(f.text)}" for a, found in self.findings.items() for f in found[:1]]
            parts.append("Findings so far:\n" + "\n".join(rows))
        if self.challenge:
            parts.append("Challenge:\n" + "\n".join(f"- {_name(w)}: {cut(t)}" for w, t in self.challenge[-2:]))
        if self.options:
            parts.append("Options (engine figures):\n" + "\n".join(f"- {o}" for o in self.options))
        if self.leading:
            parts.append(f"Leading option: {self.leading}.")
        if self.scenarios:  # recorded when computed: an answer still being said is not in the talk yet
            parts.append(
                "Scenarios asked in this meeting:\n"
                + "\n".join(f"- {cut(q)} -> {_name(a)}: {cut(ans)}" for a, q, ans in self.scenarios[-2:])
            )
        recent = [t for t in self.talk if not t.text.startswith("The options.") and not app_talk(t.text)]
        recent = recent[-COMPACT_TALK:]
        if recent:
            rows = [f"- {'Founder' if t.speaker == 'founder' else _name(t.speaker)}: {cut(t.text)}" for t in recent]
            parts.append("Last turns of talk:\n" + "\n".join(rows))
        if for_agent and self.said_by(for_agent):
            parts.append(f"What you ({_name(for_agent)}) said earlier: " + cut(" ".join(self.said_by(for_agent)), 300))
            parts.append(self._referent(for_agent, cut))
        return "\n".join(parts)

    def _referent(self, agent: str, cut: Callable[[str], str] | None = None) -> str:
        """B2 A4: what "that" / "it" in the owner's follow-up means: this agent's own last point (never a line about the
        app, such as a switch of model)."""
        last = self.said_by(agent, limit=1)[-1]
        return (
            f'Your last point, which "that" or "it" in the owner\'s follow-up refers to: {cut(last) if cut else last} '
            "(Lines about the app, such as a change of model, are not part of the discussion.)"
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "meeting_id": self.meeting_id,
            "workspace": self.workspace,
            "objective": self.objective,
            "started": self.started.isoformat(),
            "charter": self.charter,
            "floor": self.floor,
            "findings": {a: [f.__dict__ for f in fs] for a, fs in self.findings.items()},
            "challenge": [list(c) for c in self.challenge],
            "options": self.options,
            "leading": self.leading,
            "confidence": self.confidence,
            "scenarios": [list(s) for s in self.scenarios],
            "talk": [s.__dict__ for s in self.talk],
            "decision": self.decision,
            "dropped": self.dropped,
        }

    # ------------------------------------------------------------------------------------------------- the files
    @property
    def stem(self) -> str:
        """F152 (9 Dec): one file per meeting: its date and start time (a 04:29 meeting never goes into the 02:02
        one's file), and its id when another meeting started in the same minute on the same topic."""
        base = f"{self.started.strftime('%Y-%m-%d-%H%M')}-{slug(self.objective)}"
        if self.folder is not None:
            md = self.folder / f"{base}.md"
            try:
                head = md.read_text(encoding="utf-8")[:600] if md.is_file() else ""
            except OSError:
                head = ""
            if head and f"meeting `{self.meeting_id}`" not in head:
                return f"{base}-{slug(self.meeting_id, 12)}"
        return base

    def continued(self) -> None:
        """F152: a kept meeting goes on: its next line starts a "Continued hh:mm" part with its own header row."""
        self._md_open = False

    def paths(self) -> tuple[Path, Path] | None:
        if self.folder is None:
            return None
        return self.folder / f"{self.stem}.json", self.folder / f"{self.stem}.md"

    def save(self) -> None:
        """The record as JSON (the seam §8's cross-day memory builds on). A disk problem never stops the meeting."""
        paths = self.paths()
        if paths is None:
            return
        try:
            paths[0].parent.mkdir(parents=True, exist_ok=True)
            paths[0].write_text(json.dumps(self.as_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
        except OSError as exc:
            logger.warning("Meeting record not saved: {}", exc)

    def owner_label(self) -> str:
        """F149 (9 Dec): the owner's rows in the transcript: "Owner (Sreedhar)", or "Owner" with no name yet."""
        try:
            name = str(self.owner_name() or "").strip()
        except Exception:  # the profile is a nicety here: a missing one never stops the transcript
            name = ""
        return f"Owner ({name})" if name else "Owner"

    def _append_transcript(self, said: Said) -> None:
        paths = self.paths()
        if paths is None:
            return
        md = paths[1]
        try:
            md.parent.mkdir(parents=True, exist_ok=True)
            if not md.is_file():
                header = (
                    f"# Meeting: {self.objective}\n\n"
                    f"Started {self.started.strftime('%Y-%m-%d %H:%M')} UTC · workspace `{self.workspace}` · "
                    f"meeting `{self.meeting_id}`\n\n" + TABLE_HEADER
                )
                md.write_text(header, encoding="utf-8")
            elif not self._md_open:
                # F152: the same meeting again (kept open, then continued): its own part, with its own header row
                with md.open("a", encoding="utf-8") as out:
                    out.write(f"\n## Continued {self.clock().strftime('%H:%M')}\n\n" + TABLE_HEADER)
            self._md_open = True
            who = self.owner_label() if said.speaker == "founder" else _name(said.speaker)
            line = said.text.replace("|", "\\|")
            with md.open("a", encoding="utf-8") as out:
                out.write(f"| {said.at} | {who} | {line} | {said.via} | {said.floor} | {said.run or ''} |\n")
        except OSError as exc:
            logger.warning("Meeting transcript not written: {}", exc)
        if said.speaker == "founder" or len(self.talk) % 5 == 0:
            self.save()
