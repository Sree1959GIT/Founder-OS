"""B4-fix3 F33, F22, F26 (founder re-test, 31 Dec 2026): every team member is known by name and role, seated or not.

- `mend_names`: "Mira", "Neera" (Meera), "Arjan" (Arjun), "Pria" (Priya) … as Whisper writes them, put right once, where
  a turn comes in, so every rule and every model reads the right name.
- `member_asked`: "Is Arjun around?", "Who is Priya?", "Where is Emma?": a question about a member of the team.
- `asked_of`: "I'm asking Priya" (said when a question of his went to someone else).
- `view_asked`: "Meera, what do you think?" with nothing else in it: her view on the topic at the table.
- `right_credit`: "Emma said …" about a point Victor made is said with Victor's name.

Words only; nothing here calls a model.
"""

from __future__ import annotations

import re

from app.agents.registry import REGISTRY
from app.voice.cast import first_names

# How the recogniser writes a first name when he said it. Only words that are nobody else on the team; one that is also
# an ordinary word or a product ("judge", "Miro") is left to `manager.HEARD_AS`, which reads it as an address only.
SPELLED: dict[str, tuple[str, ...]] = {
    "advisor": ("mira", "meara", "mera", "neera", "nira", "meerah", "mirah", "miera", "meira", "neerah", "meeraa"),
    "regulatory_tax": ("arjan", "arjen", "arjoon", "arjune", "arjunn", "argun", "urjun"),
    "people_ops": ("pria", "preya", "prya", "priyah", "preeya", "pryia", "prea"),
    "devils_advocate": ("viktor", "vikter", "victer", "wiktor"),
    "librarian": ("ema", "emmah", "emmer"),
    "financial_analyst": ("jorge", "georg", "gorge", "georges"),
    "market_scout": ("lio", "leyo", "leeo", "lyo"),
    "prioritiser": ("sara", "sarrah", "zara"),
    "revenue_customer": ("ravee", "raavi", "rahvi"),
    "perspective_lens": ("isabelle", "isobel", "isabell", "izabel"),
    "memo_writer": ("alys", "allice", "alis"),
}
# after these the word is a name whatever its case ("ask pria", "is arjan around")
_BEFORE = (
    r"(?:ask|asking|tell|with|to|from|is|who's|hey|hi|hello|ok|okay|and|get|bring|bring\s+in|add|invite|let|does|did|"
    r"what's|where's|about|thanks|thank\s+you|sorry|yes|no|so)"
)


def _spelled() -> dict[str, str]:
    """Each heard spelling -> the right first name (never one that is itself a member's name in voices.json)."""
    names = first_names()
    taken = {n.lower() for n in names.values()}
    return {w: names[a] for a, words in SPELLED.items() if a in names for w in words if w not in taken}


def mend_names(text: str) -> str:
    """The same words with a team member's name put right. A name in the vault with a surname ("Mira Patel") or an
    ordinary word in lower case ("a gorge") is left alone."""
    heard = _spelled()
    if not heard or not text:
        return text
    words = "|".join(sorted(map(re.escape, heard), key=len, reverse=True))

    def put(match: re.Match[str]) -> str:
        word, before, after = match[0], text[: match.start()], text[match.end() :]
        address = re.match(r"\s*[,:?.!]|\s*$|'s\b|\u2019s\b", after) is not None or not before.strip()
        called = re.search(rf"\b{_BEFORE}[\s,]+$", before, re.I) is not None
        if re.match(r"\s+(?!(?:I|I'm|I'd|I'll|I've)\b)[A-Z][a-z]+", after) and not _known_next(after):
            return word  # "Mira Patel": a person with a surname, not the team
        if word[:1].isupper() or address or called:
            return heard[word.lower()]
        return word

    return re.sub(rf"(?<![\w'-])(?:{words})(?![\w-])", put, text, flags=re.I)


def _known_next(after: str) -> bool:
    following = re.match(r"\s+([A-Za-z]+)", after)
    return following is not None and following[1].lower() in {n.lower() for n in first_names().values()}


def members() -> dict[str, str]:
    """Every member of the team who can sit at the table: agent -> first name."""
    return {a: n for a, n in first_names().items() if a in REGISTRY}


_WHO = r"(?P<{0}>[A-Za-z][\w&']*(?:\s+(?:&\s+)?[A-Za-z][\w&']*){{0,2}}?)"
_LEAD = r"^\W*(?:(?:so|and|but|ok(?:ay)?|hey|hi|well|sorry|then|now|yes|no)[,\s]+)*"
_MEMBER_ASKED = re.compile(
    _LEAD
    + r"(?:"
    + rf"is\s+{_WHO.format('a')}\s+(?:still\s+|also\s+|even\s+)?(?:around|here|there|available|free|about|in|with\s+us|"
    + r"joining(?:\s+us)?|(?:in|at|on|part\s+of)\s+(?:the|this|our|your)\s+(?:team|meeting|table|room|boardroom|call))"
    + rf"|(?:who(?:'s|\s+is)|who\s+exactly\s+is|what\s+does)\s+{_WHO.format('b')}(?:\s+do|\s+again)?"
    + rf"|where(?:'s|\s+is)\s+{_WHO.format('c')}"
    + rf"|do\s+(?:we|you)\s+(?:have|know)\s+(?:an?\s+)?{_WHO.format('d')}(?:\s+(?:on|in|at)\s+(?:the|this|our|your)\s+"
    + r"(?:team|meeting|table|room))?"
    + r")\s*[?.!]*\s*$",
    re.I,
)


def member_asked(text: str) -> tuple[str, str] | None:
    """(the name said, "here" | "who") for "Is Arjun around?" / "Who is Priya?"; None: not that kind of question."""
    said = text.strip().replace("\u2019", "'")
    found = _MEMBER_ASKED.match(said)
    if found is None:
        return None
    name = found["a"] or found["b"] or found["c"] or found["d"] or ""
    return name.strip(), "who" if found["b"] else "here"


_ASKED_OF = re.compile(
    r"\b(?:i(?:'m|\s+am|\s+was)\s+(?:only\s+|just\s+)?(?:asking|talking\s+to|speaking\s+to|speaking\s+with|talking\s+with)"
    r"|i\s+asked|that\s+(?:was|is)\s+(?:a\s+question\s+)?for|my\s+question\s+(?:was|is)\s+(?:for|to)|"
    r"(?:the|this|that)\s+question\s+(?:was|is)\s+for)\s+(?P<who>(?:the\s+)?[A-Za-z][\w&']*(?:\s+[A-Za-z&][\w&']*){0,2})",
    re.I,
)


def asked_of(text: str) -> str | None:
    """The name in "Park it and start this one. I'm asking Priya.", or None."""
    found = _ASKED_OF.search(text.strip().replace("\u2019", "'"))
    return found["who"].strip() if found is not None else None


_VIEW = re.compile(
    _LEAD + r"(?:and\s+)?(?:what(?:'s|\s+is|\s+are)\s+your\s+(?:own\s+)?"
    r"(?:view|take|opinion|thoughts?|recommendation|advice)s?"
    r"|what\s+(?:do|would)\s+you\s+(?:think|say|recommend|advise|suggest|do)"
    r"|(?:your|any)\s+(?:view|take|opinion|thoughts)|how\s+do\s+you\s+see\s+(?:it|this))"
    r"(?:\s+(?:about|on|of)\s+(?:it|this|that|all\s+(?:of\s+)?this))?(?:\s+(?:so\s+far|then|now|here|yourself))?\W*$",
    re.I,
)


def view_asked(text: str) -> bool:
    """ "What do you think?" with no topic of its own."""
    return _VIEW.match(text.strip().replace("\u2019", "'")) is not None


_CREDIT = re.compile(
    r"\b(?P<who>[A-Z][a-z]+)(?P<how>'s\s+(?:point|challenge|concern|view|worry|finding|warning|risk)\b|\s+(?:said|says|"
    r"pointed\s+out|points\s+out|raised|flagged|mentioned|noted|warned|warns|argued|argues|made\s+the\s+point|found|"
    r"thinks|sees|worries)\b)"
)
_SMALL = {"that", "this", "with", "would", "could", "about", "from", "have", "they", "their", "there", "said", "point",
          "what", "when", "more", "than", "into", "your", "were", "been", "will", "also", "which"}  # fmt: skip


def _content(text: str) -> set[str]:
    return {w[:6] for w in re.findall(r"[a-z]{4,}", text.lower()) if w not in _SMALL}


def right_credit(line: str, talk: list[tuple[str, str]]) -> str:
    """F22: a sentence that credits one member with a point another made ("Emma said nobody owns the launch", Victor's
    words) is said with the name of the one who made it. `talk`: (agent, line) said or found in this meeting."""
    names = members()
    by_name = {n: a for a, n in names.items()}
    out = []
    for sentence in re.split(r"(?<=[.!?;])(\s+)", line):
        found = _CREDIT.search(sentence)
        agent = by_name.get(found["who"]) if found is not None else None
        if found is None or agent is None:
            out.append(sentence)
            continue
        about = _content(sentence[found.end() :]) or _content(sentence[: found.start()])
        scores: dict[str, int] = {}
        for who, said in talk:
            if who in names and who != "advisor":
                scores[who] = max(scores.get(who, 0), len(about & _content(said)))
        best = max(scores, key=lambda a: scores[a]) if scores else agent
        if best != agent and scores[best] >= 3 and scores[best] >= 2 * scores.get(agent, 0) + 1:
            sentence = sentence[: found.start("who")] + names[best] + sentence[found.end("who") :]
        out.append(sentence)
    return "".join(out)


_NOT_ON_THE_TEAM = re.compile(
    r"\b(?:don't|do\s+not)\s+(?:have|know|see)\s+(?:anyone|anybody|someone|somebody|an?\s+\w+|any\s+\w+)\s+"
    r"(?:named|called|by\s+the\s+name)"
    r"|\bno(?:body|\s+one|\s+\w+)\s+(?:here\s+)?(?:named|called|by\s+the\s+name)"
    r"|\b(?:not\s+sure|don't\s+know|do\s+not\s+know|no\s+idea)\s+who\s+\w+\s+is\b"
    r"|(?:\bnot|n't)\s+(?:one\s+of|on|part\s+of|a\s+member\s+of)\s+(?:the|our|your|my)\s+(?:team|agents?)\b",
    re.I,
)
_NOT_SEATED = re.compile(
    r"(?:\bnot|n't)\s+(?:currently\s+)?(?:one\s+of|on|in|at|part\s+of)\s+(?:the\s+agents\s+in\s+)?(?:the|this|our)\s+"
    r"(?:meeting|table|room|call)\b",
    re.I,
)


def denied_member(line: str) -> tuple[str, str] | None:
    """F22, F26: the member a line says is not on the team ("I don't have anyone named Arjun", "I'm not sure who Priya
    is"): (agent, "team"), or is not at the table: (agent, "seat"), which may be true. None: nobody is denied."""
    said = line.replace("\u2019", "'")
    what = "team" if _NOT_ON_THE_TEAM.search(said) else "seat" if _NOT_SEATED.search(said) else ""
    if not what:
        return None
    denies = _NOT_ON_THE_TEAM if what == "team" else _NOT_SEATED
    for sentence in re.split(r"(?<=[.!?])\s+", said):
        if denies.search(sentence):
            for agent, name in members().items():
                if re.search(rf"\b{re.escape(name)}\b", sentence):
                    return agent, what
    return None
