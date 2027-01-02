"""B3 Part 0 (founder retests of PR #27, 14 Dec 21:25-21:50 IST): rules that read "where we are" in the room, by words
and the record, with no model.

- 0.1 `missing_role`: "Is there a political analyst in Dubai who can also participate?" names a role the team does not
  have: she says so in one line and offers the closest agents by role card (`closest`).
- 0.3 `still_thinking`: "Leo, are you still thinking?" is a status question about that agent, never a new question.
- 0.5 `near_switch`: "SHO is the cloud model." (a misheard "Switch to the cloud model"): she asks "Switch to the cloud
  model?", never an echo.
- 0.8 `silence_complaint`: "Nobody is speaking." / "The team is not responding at all.": she answers the state.
"""

from __future__ import annotations

import re

from app.voice.cast import first_names

# --- 0.1 a role the team does not have -----------------------------------------------------------------------------
_ROLE_NOUN = (
    r"(?:analyst|advis[eo]r|expert|consultant|lawyer|accountant|specialist|economist|strategist|officer|marketer|"
    r"engineer|scientist|planner|banker|broker|auditor|attorney|researcher|cfo|cto|cmo|coo|recruiter|agent)s?"
)
_ROLE = r"(?P<role>(?:[a-z&'-]+\s+){0,2}?" + _ROLE_NOUN + r")"
_ART = r"(?:an?|the|any|our|some)\s+"
# "Is there a political analyst …?", "Do we have a lawyer …?", "Can we get the political analyst in the boardroom?"
_ASK_ROLE = re.compile(
    r"\b(?:is\s+there|are\s+there|do\s+we\s+have|have\s+we\s+got|(?:can|could|may)\s+(?:i|we|you)\s+(?:please\s+)?"
    r"(?:get|have|bring(?:\s+in)?|add|invite|call(?:\s+in)?|talk\s+to|speak\s+to|speak\s+with|hear\s+from)|"
    r"(?:bring|get|add|invite|call)(?:\s+in)?|(?:talk|speak)\s+(?:to|with)|hear\s+from|i\s+(?:want|need|'d\s+like)"
    r"(?:\s+to\s+(?:get|have|talk\s+to|speak\s+to|bring\s+in))?)\s+" + _ART + _ROLE + r"\b",
    re.I,
)
# …the role must be wanted in the room: participate, join, sit in, in the boardroom, talk to, …
_IN_ROOM = re.compile(
    r"\b(?:participat\w*|join\w*|sit\s+in|be\s+(?:a\s+)?part|in(?:to)?\s+(?:the|this|our)\s+(?:boardroom|board\s+room|"
    r"meeting|room|discussion|team|call)|talk|speak|hear\s+from|bring|invite|on\s+the\s+team|with\s+us|help\s+us)\b",
    re.I,
)
_NOT_A_ROLE = re.compile(r"\b(?:rep|reps|representative|hire|hires|employee|staff)\b", re.I)

# B4-fix2 F26 (29 Dec: "Do you have a recruitment manager?" was answered by People & Ops): asked about who is on the
# team, in any words: a role that ends in what people are called
_HAVE_ROLE = re.compile(
    r"^\W*(?:(?:so|and|ok(?:ay)?|but|hey|well)[,\s]+)*(?:do\s+you\s+(?:guys\s+)?(?:also\s+)?have|have\s+you\s+got|(?P<any>is\s+there|"
    r"are\s+there|do\s+we\s+have))\s+(?:an?|any)\s+(?P<role>(?:[a-z&-]+\s+){0,3}(?:manager|officer|specialist|expert|"
    r"recruiter|lawyer|accountant|engineer|designer|consultant|coordinator|director|strategist|planner))s?"
    r"(?P<here>\s+(?:on|in|with)\s+(?:the|this|your|our)\s+(?:team|room|meeting|table|boardroom))?(?:\s+(?:here|too|as\s+well))?"
    r"[\s.!?]*$",
    re.I,
)

COVERS = {
    "regulatory_tax": "rules and tax",
    "market_scout": "the market",
    "financial_analyst": "the money",
    "people_ops": "hiring and operations",
    "revenue_customer": "customers and sales",
    "librarian": "our own records",
    "devils_advocate": "the risks",
    "prioritiser": "priorities",
    "perspective_lens": "a stakeholder's view",
}
# The role's words -> the agents whose role cards cover it, closest first
_NEAR: tuple[tuple[re.Pattern[str], tuple[str, str]], ...] = tuple(
    (re.compile(p, re.I), pair)
    for p, pair in (
        (r"politic|geopolit|government|policy|public\s+affairs|diploma", ("regulatory_tax", "market_scout")),
        (r"legal|law|lawyer|attorney|complian|regulat|visa|licen", ("regulatory_tax", "financial_analyst")),
        (r"tax|account|audit", ("regulatory_tax", "financial_analyst")),
        (r"cfo|financ|bank|invest|broker|money|treasur", ("financial_analyst", "regulatory_tax")),
        (r"econom", ("market_scout", "financial_analyst")),
        (r"market|cmo|brand|research|competit|real\s+estate|property", ("market_scout", "revenue_customer")),
        (r"sales|customer|revenue|commercial|business\s+develop", ("revenue_customer", "market_scout")),
        (r"\bhr\b|recruit|hiring|people|talent|operat|coo|engineer|cto|tech", ("people_ops", "financial_analyst")),
        (r"risk|security|critic", ("devils_advocate", "regulatory_tax")),
        (r"strateg|ceo|consult|planner|priorit", ("prioritiser", "devils_advocate")),
    )
)
_DEFAULT_NEAR = ("market_scout", "financial_analyst")


def missing_role(text: str, agent_named: object) -> str | None:
    """0.1: the role the owner asks for that no agent has ("political analyst"), or None. `agent_named` resolves a
    name to an agent (None: nobody); a role an agent has is never missing."""
    said = text.strip().replace("\u2019", "'")
    have = _HAVE_ROLE.match(said)
    if have is not None and have["any"] and not have["here"]:
        have = None  # "Do we have a sales manager?" asks about the business, not about the table
    found = have or _ASK_ROLE.search(said)
    if found is None:
        return None
    role = re.sub(r"\s+", " ", found["role"]).strip(" ,").lower()
    if _NOT_A_ROLE.search(role) or not (have or _IN_ROOM.search(said)):
        return None
    resolve = agent_named if callable(agent_named) else (lambda _w: None)
    if resolve(role) is not None or resolve(re.sub(r"s$", "", role)) is not None:
        return None
    return role


_THE_TEAM = re.compile(
    r"\b(?:(?:on|in|at|to|of)\s+(?:your|the|this|our)\s+(?:team|table|meeting|room|boardroom|discussion)|with\s+us|"
    r"participat\w*|join\w*|sit\s+in|bring|invite|who\s+can)\b",
    re.I,
)


def about_the_team(text: str) -> bool:
    """B4-fix3 F26: does "do you have a <role>?" ask about who is on this team (hers to answer), not about the business
    (the agent's he is talking to)?"""
    return bool(_THE_TEAM.search(text)) or _HAVE_ROLE.match(text.strip().replace("\u2019", "'")) is None


def closest(role: str) -> tuple[str, str]:
    """0.1: the two agents whose role cards come closest to the role asked for."""
    return next((pair for pattern, pair in _NEAR if pattern.search(role)), _DEFAULT_NEAR)


def no_such_line(role: str, again: bool = False) -> str:
    """ "We don't have a political analyst. Arjun covers rules and tax, Leo the market. Want one of them?"; asked
    again: "There's still no political analyst on the team, I'm afraid. The closest are Arjun and Leo. Shall I bring
    one in?" """
    names = first_names()
    a, b = closest(role)
    article = "an" if role[:1] in "aeiou" else "a"
    first, second = names.get(a, a), names.get(b, b)
    if again:
        closest_two = f"The closest are {first} and {second}. Shall I bring one in?"
        return f"There's still no {role} on the team, I'm afraid. {closest_two}"
    return f"We don't have {article} {role}. {first} covers {COVERS[a]}, {second} {COVERS[b]}. Want one of them?"


# --- 0.3 "Leo, are you still thinking?" ---------------------------------------------------------------------------
_STILL = re.compile(
    r"^\W*(?:(?:so|and|okay|ok|hey|yeah)[,\s]+)*(?:(?P<who>[\w&' ]{2,30}?)\s*[,:]\s*)?"
    r"(?:are|is)\s+(?:you|he|she|they|(?P<who2>[\w&' ]{2,30}?))\s+(?:still\s+(?:thinking|working|there|on\s+it|"
    r"with\s+us|busy)|done|ready|finished)(?:\s+(?:with\s+it|yet|now))?(?:\s*,\s*(?P<who3>[\w&' ]{2,30}))?\W*$",
    re.I,
)


def still_thinking(text: str) -> str | None:
    """0.3: "Leo, are you still thinking?", "Is George still working?", "Are you done, Leo?": the name said ("" when
    none: the agent holding the floor), or None when this is not such a question."""
    found = _STILL.match(text.strip().replace("\u2019", "'"))
    if found is None:
        return None
    return (found["who"] or found["who2"] or found["who3"] or "").strip()


# --- B3-fix2: a question to her about the team's own work ----------------------------------------------------------
_PROGRESS = re.compile(
    r"\b(?:how\s+(?:long|much\s+longer)\s+(?:will|does|is|are|would)\s+(?:the\s+team|they|it|everyone)"
    r"|when\s+will\s+(?:the\s+team|they)\s+(?:be\s+)?(?:done|ready|finish(?:ed)?)"
    r"|(?:is|are)\s+(?:the\s+team|they|everyone)\s+(?:done|ready|finished)"
    r"|what\s+(?:are|is)\s+(?:the\s+team|they|everyone)\s+(?:looking\s+at|working\s+on|doing|checking)"
    r"|where\s+(?:is|are)\s+the\s+team\s+(?:up\s+)?(?:to|with\s+it))\b",
    re.I,
)


def team_progress(text: str) -> bool:
    """B3-fix2 (simulator, and the founder's "Let me check the numbers." on 15 Dec): "Meera, how long will the team
    take?", "What are they looking at first?", "Is the team done?": a question to her about the team's own work,
    answered from the run and the agenda, never a lookup of the numbers."""
    return bool(_PROGRESS.search(text.strip().replace("\u2019", "'")))


# --- B3-fix2 item 17: "Where is Priya?" ------------------------------------------------------------------------------
_WHERE = re.compile(
    r"\b(?i:where(?:'s|\s+is)|is)\s+(?P<who>[A-Z][\w&']*(?:\s+[A-Z][\w&']*){0,2})"
    r"(?i:\s+(?:here|there|still\s+here|with\s+us|in\s+the\s+(?:meeting|room|boardroom)|at\s+the\s+table))?\s*\?",
)


def where_is(text: str) -> str | None:
    """B3-fix2 item 17 (15 Dec: "Where is Priya? I want to speak to her." got "Let me check the numbers."): the name in
    "Where is Priya?" / "Where's George?" / "Is Leo here?", or None."""
    said = text.strip().replace("\u2019", "'")
    found = _WHERE.search(said)
    if found is None:
        return None
    if found.group(0).lower().startswith("is ") and not re.search(
        r"\b(?:here|there|with\s+us|in\s+the|at\s+the\s+table)\b", found.group(0), re.I
    ):
        return None  # "Is Dubai expensive?" is not a question about who is here
    return found["who"].strip()


# --- 0.5 a near-miss switch ----------------------------------------------------------------------------------------
_MODEL_NAMED = re.compile(r"\b(?P<which>cloud|local)\s+(?:model|llm|mode|ai)\b", re.I)


def near_switch(text: str) -> str | None:
    """0.5: a short turn that names the cloud or local model but asks nothing ("SHO is the cloud model."): the model it
    names, so she asks "Switch to the cloud model?". None: not such a turn."""
    said = text.strip().replace("\u2019", "'")
    found = _MODEL_NAMED.search(said)
    if found is None or "?" in said or len(re.findall(r"[\w']+", said)) > 8:
        return None
    if re.search(r"\b(?:slow|fast|expensive|cheap|better|worse|good|bad|works?|working|broken|down)\b", said, re.I):
        return None  # an opinion about the model, not a switch
    verbs = r"finish|use|go|switch|change|move|stay|keep|continue|run|do|try|put|take|carry|back|stick|answer"
    if re.search(rf"\b(?:{verbs})\b", said, re.I):
        return None  # a request in plain words ("No, finish it on the local model."): its own rules take it
    return found["which"].lower()


# --- 0.8 a complaint about silence ---------------------------------------------------------------------------------
_SILENCE = re.compile(
    r"\b(?:no\s*(?:one|body)|nobody)\s+(?:is\s+|'s\s+)?(?:speaking|talking|saying\s+anything|responding|answering)\b|"
    r"\b(?:the\s+)?(?:team|they|agents?|everyone|everybody|anyone|anybody|nobody)\s+(?:is|are|'s|'re)?\s*"
    r"(?:not|n't)\s+(?:responding|speaking|talking|answering|saying\s+anything)\b|"
    r"\b(?:why\s+is\s+(?:it|everyone|everybody|the\s+team)\s+so\s+|it'?s\s+(?:very\s+|so\s+|too\s+)?)(?:quiet|silent)\b|"
    r"\bi\s+(?:can'?t|cannot|don'?t)\s+hear\s+(?:anyone|anybody|anything|the\s+team)\b|"
    r"\b(?:is\s+)?any(?:one|body)\s+(?:there|speaking|talking)\b|\bhello\s*\?+\s*(?:anyone|anybody)?",
    re.I,
)


def silence_complaint(text: str) -> bool:
    """0.8: "Nobody is speaking.", "Yeah, team is not responding at all.", "Why is it so quiet?" """
    return bool(_SILENCE.search(text.strip().replace("\u2019", "'")))


def names(agents: list[str]) -> str:
    """ "Leo and George", "Leo, George and Arjun" """
    called = [first_names().get(a, a) for a in agents]
    if len(called) <= 1:
        return "".join(called)
    return f"{', '.join(called[:-1])} and {called[-1]}"


# --- B3 Part B: "What did we decide last time about Dubai?" / "George, what did you say about the money last time?" ---
_LAST_TIME = re.compile(
    r"\b(?:last\s+time|last\s+meeting|the\s+other\s+day|yesterday|before|earlier|previously|last\s+week)\b", re.I
)
_WE_DECIDED = re.compile(
    r"\bwhat\s+(?:did|have|had)\s+we\s+(?:decide|decided|agree|agreed|conclude|concluded|land\s+on|settle\s+on)\b", re.I
)
_WHEN_WORDS = r"(?:last\s+time|last\s+meeting|the\s+other\s+day|yesterday|before|earlier|previously|last\s+week)"
_TOPIC = re.compile(rf"\b(?:about|on|for|regarding)\s+(?P<topic>[\w\s'&-]{{2,40}}?)(?:\s+{_WHEN_WORDS})?\W*$", re.I)
_YOU_SAID = re.compile(
    r"^\W*(?:(?:so|and|okay|ok|hey|yeah)[,\s]+)*(?:(?P<who>[\w&' ]{2,30}?)\s*[,:]\s*)?what\s+(?:did|was\s+it)\s+"
    r"(?:you|he|she|(?P<who2>[\w&']{2,20}(?:\s+[\w&']{2,20})?))\s+(?:say|said|find|found|tell\s+(?:me|us)|think)"
    r"(?:\s+(?:about|on)\s+(?P<topic>[\w\s'&-]{2,40}?))?(?:\s+(?:last\s+time|before|earlier|previously|yesterday|"
    r"last\s+meeting|last\s+week))?(?:\s*,\s*(?P<who3>[\w&' ]{2,30}))?\W*$",
    re.I,
)

_DECIDED_WHO = re.compile(
    r"^\W*(?:(?:so|and|okay|ok|hey|yeah)[,\s]+)*(?P<who>[\w&']{2,20}(?:\s+[\w&']{2,20})?)\s*[,:]\s*what\s", re.I
)


def last_time(text: str) -> tuple[str, str, str] | None:
    """B3: ("decided", "", topic) for "What did we decide last time about Dubai?"; ("said", name, topic) for "George,
    what did you say about the money last time?" ("" name: the agent holding the floor). Only when the turn points
    back in time; None otherwise."""
    said = text.strip().replace("\u2019", "'")
    if not _LAST_TIME.search(said):
        return None
    if _WE_DECIDED.search(said):
        topic = _TOPIC.search(said)
        lead = _DECIDED_WHO.match(said)  # B3-fix item 14: "George, what did we decide last time?" is George's
        return ("decided", lead["who"].strip() if lead else "", topic["topic"].strip() if topic else "")
    found = _YOU_SAID.match(said)
    if found is not None:
        who = (found["who"] or found["who2"] or found["who3"] or "").strip()
        return ("said", who, (found["topic"] or "").strip())
    return None


_MONEY = re.compile(r"[$₹€£]|\b(?:cost|costs|money|cash|runway|budget|spend|lakh|crore|price|revenue|month)\b", re.I)


def about(topic: str, text: str) -> bool:
    """Whether a remembered line is about the topic asked ("the money" -> a line with a figure or cost)."""
    if not topic:
        return True
    if re.search(r"\b(?:money|cost|costs|cash|numbers|figures|budget|runway)\b", topic, re.I):
        return bool(_MONEY.search(text))
    words = {w for w in re.findall(r"[a-z]{4,}", topic.lower())}
    return not words or any(w in text.lower() for w in words)


_FIGURE = re.compile(r"[$₹€£]\s?\d|\b\d[\d,.]*\s?(?:lakh|crore|months?)\b", re.I)


def money_topic(topic: str) -> bool:
    return bool(re.search(r"\b(?:money|cost|costs|cash|numbers|figures|budget|runway|spend)\b", topic, re.I))


def has_figure(text: str) -> bool:
    return bool(_FIGURE.search(text))


# --- B3 A2: who an open item belongs to ("the costs are assumptions to confirm" -> the Financial Analyst) ----------
_OWNERS = (
    ("financial_analyst", r"cost|figure|money|cash|runway|budget|price|spend|salar|rent|number"),
    ("market_scout", r"market|demand|competitor|customer|prospect|pipeline"),
    ("regulatory_tax", r"licen[cs]e|visa|tax|rule|legal|regulat|permit"),
    ("people_ops", r"hire|hiring|people|staff|recruit|team size"),
    ("revenue_customer", r"revenue|sales|deal|contract"),
)


def owner_of(item: str, roster: list[str]) -> str | None:
    """The seated agent an open item belongs to, by what it is about; else the first seated agent (None: nobody)."""
    for agent, words in _OWNERS:
        if agent in roster and re.search(words, item, re.I):
            return agent
    return next((a for a in roster if a not in ("advisor", "planner", "verifier")), None)


# --- B3-fix3 item 3: questions about the meeting itself, answered from its record ---------------------------------
_OPTIONS_ASKED = re.compile(
    r"\bwhat\s+(?:are|were)\s+(?:our|the)\s+options\b|\bwhat\s+options\s+(?:do\s+we\s+have|have\s+we\s+got|are\s+there)"
    r"\b|\boptions\s+so\s+far\b|\b(?:remind\s+me\s+of|list)\s+(?:our|the)\s+options\b",
    re.I,
)
_SUMMARY_ASKED = re.compile(
    r"\b(?:summary|summari[sz]e|sum\s+up|recap)\b.*\b(?:discussions?|meeting|so\s+far|conversation|talk)\b"
    r"|\b(?:give|get|have)\s+(?:me\s+|us\s+)?a\s+(?:quick\s+|short\s+)?(?:summary|recap)\b"
    r"|\bwhat\s+have\s+we\s+(?:discussed|covered|talked\s+about)\b",
    re.I,
)


def options_asked(text: str) -> bool:
    """ "What are our options so far?" """
    return bool(_OPTIONS_ASKED.search(text.replace("\u2019", "'")))


def summary_asked(text: str) -> bool:
    """ "Can you please give me a summary of the discussions?" """
    return bool(_SUMMARY_ASKED.search(text.replace("\u2019", "'")))
