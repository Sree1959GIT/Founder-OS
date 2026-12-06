# FounderOS Meeting Spec (founder, 4 Dec 2026)

Purpose: the whole team helps the owner make a better decision, with a high success rate. Every rule below serves that. This spec replaces ad-hoc turn rules; where older code or briefs disagree, this spec wins.

## 1. The journey
1. Home: the owner always starts with the Advisor. She works out the intent (explore questions, one clarifying question at a time). Plain facts get a direct answer.
2. If the answer is already known, she answers, then offers: "Want a deeper look? I can have the team work on it."
3. Only on a yes: she proposes the team ("Anyone else, or fewer?"), the owner agrees, she opens the boardroom and introduces the members. The team never runs without the owner's yes.
4. Boardroom: the meeting runs through the agenda (section 4), the Advisor chairs.
5. Close: summary, decision or "keep it open", next actions. Tomorrow continues from the decision record (section 8), never from zero.

## 2. Meeting charter (set by the Advisor when the meeting opens, shown on screen)
- Objective: the decision in one line ("Should we open a small office in Dubai?").
- Decision type: one-way door / two-way door (already computed today).
- Done when: options with cost and runway effect, a recommendation, the owner decides or parks it.
- Time box (a guide, never a limit): Quick ~5 min of talk / Thorough ~15 min. Near the end the Advisor offers once: "We're near our time. Shall we move to options, or keep deliberating?" If the owner wants to keep going, there is no limit and she does not ask again in that meeting; she still keeps the talk on the objective.
- Known constraints and goals from the company context (runway goal, budget cap).
The Advisor uses the charter to bring talk back on track.

## 3. Roles (each agent gets a role card in a data file, read at every turn)
Card fields: purpose; may speak about; must not speak about; sources it may use; how it reports (1–2 sentences aloud, details on screen); when it says "I don't know" and what it would need.
- Advisor (chair): runs the agenda, gives the floor, keeps time and focus, takes the owner's interruptions first, sums up. Never presents another agent's findings as her own; never invents numbers.
- Financial Analyst: costs, runway, burn, scenarios, from the engine only.
- Market Scout: demand, competitors, local costs; does new research only for what is missing in her section of the record.
- Librarian: what the company's own documents and past decisions say.
- Regulatory & Tax, People & Ops, others: their own domain only.
- Devil's Advocate: challenges the leading option once per round, names the biggest risk and what would prove it wrong. Never blocks; never repeats a challenge already answered.
Three layers of context for every agent: its role card, the decision record (this project), the company context (vault). Each speaks only within its role.

## 4. Agenda (fixed phases; the Advisor announces each in one short line)
1. Open: charter in 2 sentences; "Sreedhar has this question. Let's hear from each of you."
2. Findings round: each agent in turn, 1–2 sentences, own voice. Order: Librarian (what we know), Financial Analyst, Market Scout, others. Agents still working are called when ready; nobody waits silently.
3. Challenge: Devil's Advocate challenges; the owning agent replies once; the Advisor notes it.
4. Options: the Advisor lists 2–4 options, always including "wait / do nothing", each with cost and runway effect.
5. Pre-mortem (Thorough only): "Imagine it failed in a year. Why?" One line each from the two most relevant agents.
6. Recommendation: the Advisor gives the leading option, confidence (low/medium/high) and the assumptions to confirm.
7. Decide: owner decides, asks more, or parks it. Then close (section 7).
The owner may interrupt at any phase; the agenda resumes where it was.

## 5. Floor control (one state machine, the single source of truth)
States: ADVISOR (Home or boardroom), AGENT(x) (one-to-one with agent x), ROUND (agenda in progress, the Advisor gives turns), CLOSING, CLOSED.
- One speaker at a time, always, through the shared audio player. Every line is spoken in its speaker's voice and the LIVE bar names the floor holder.
- "I want to speak to X" / tap X: state AGENT(x). X answers every question directly, with its own context, until the owner says "back to the Advisor", addresses another agent, or the Advisor must step in (below). A new "speak to Y" switches to Y at once.
- The Advisor steps into AGENT(x) only for: a decision question; a meeting command; the owner addressing her by name; drift (section 6). Never with filler ("On it", "Want me to go on?").
- Newest request wins: a talk request pauses a pending proposal; a new decision replaces a pending one; a plain question during a proposal is answered now, then she returns once: "Anyway, shall I bring in the team?" Nothing counts as agreement except a clear yes.
- While the team works, a one-to-one question is answered at once by that agent; if busy: "I'm in the middle of the numbers; give me a moment."
- Command priority (highest first): Stop / Voice off > Close meeting > Join in > memo / keep open > everything else. Commands always go to the Advisor, whoever holds the floor.
- Close meeting: "Shall I let <speaker> finish the point, or stop now?" "Finish" → that one line ends, then CLOSING. "Stop now" → all speech and queued turns end at once (research may finish quietly in the background), then CLOSING. CLOSING: one summary, one question ("Shall I write the memo, or keep it open?"), at most one reminder after 20 s, then silence. Repeated presses ignored. CLOSED: agents leave the table; no agent speaks again until a new meeting.
- Nothing ever loops: the same line is never spoken twice in a row; any turn that would repeat an earlier answer word-for-word is replaced by "I covered that earlier: <one-line recap>."

## 6. Etiquette and moderation
- Turns: 1–2 sentences aloud, details on screen; figures only from the engine, rounded aloud, exact on screen; name the source when it matters.
- Stay in role; say "I don't know; I'd need X" instead of guessing.
- Drift: after about 4 one-to-one turns off the charter, or an off-topic question, the Advisor: "Let's stay focused on <objective>. Anything else you'd like to ask <agent> before we move on?"
- Domination/repetition: an agent who repeats itself is cut short by the Advisor ("Thanks, noted.").
- Disagreement between agents is welcome but bounded: one exchange, then the Advisor records it as an open point.

## 7. Close and actions
Summary (2–3 sentences: found, leading option, still open), then decide/memo/keep open, then up to 3 next actions with owners ("Confirm the rent quote: you; review in 30 days: me"). The memo records options, recommendation, confidence, assumptions, kill criteria and the review date (existing calibration).

## 8. Memory and continuity
- One shared decision record per decision (vault): charter, agenda state, findings, challenge and reply, options, decision, open points, actions, transcript summary.
- Each agent has its own section in the record: what it found (with sources and date), what is still missing. Before working, an agent reads its section and does only the new part (no repeat research).
- Cross-day: on "What's happening with Dubai?" or "Can I hire two people instead?", the Advisor reads the record and continues: "Last time we leaned towards a travel-led pilot. Shall we look at two hires against that?" Only new work is done.
- Records live in the member's workspace; deleted with the workspace (M7e rules).

## 9. Models and privacy (founder, 4 Dec)
Every agent turn, including one-to-one answers, follows the member's privacy setting: the cloud API key where the setting allows it (so Market Scout can research), otherwise the local LLM (Qwen on our server). At most one approval per meeting. Explore lookups follow the same rule. Replaces the M7g-2a/2b "one-to-one always local" choice.

## 10. Golden conversations (automated, team approval ON, fakes; all must pass before the founder tests)
G1 Explore: "What's the situation in Dubai?" → short answer + one question; no team.
G2 Intent → offer: "I'm thinking of a small office" → restate + "Want a deeper look?" → "yes" → proposal → "That's fine" → boardroom, intros.
G3 Full agenda: open → findings round (each agent, own voice) → challenge → options incl. wait → recommendation with confidence → decide.
G4 Founder bug 3 Dec: "Can we open dubai office?" then during her answer "Can I speak to Market Scout?" → Market Scout answers; no team runs; "back to the Advisor" → proposal waits for yes.
G5 One-to-one: talking to Market Scout, three questions in a row → all answered by Market Scout in her voice; no Advisor lines, no filler.
G6 Switch: in AGENT(Market Scout) say "Can I speak to the Financial Analyst?" → the Financial Analyst answers next (founder bug F61).
G7 Drift: four off-topic one-to-one questions → one focus line from the Advisor.
G8 Join in during findings → the Advisor takes it, hands over if needed, agenda resumes.
G9 Commands while in AGENT(Devil's Advocate): "Create the memo" → the Advisor handles it (F57).
G10 Close mid-speech: "Close the meeting" → "Shall I let <x> finish, or stop now?" → "stop now" → silence at once, one summary, one question, one reminder max, then silence; Close pressed 5 times → no repeats (F58, F62).
G11 Next day: new process, "What's happening with Dubai?" → recap from the record; "Can I hire two people instead?" → only new work, Market Scout does not repeat earlier research.
G12 No loops: run G3–G10 and assert no line is spoken twice in a row and every line's voice matches its speaker (F60).

## 11. Addendum (founder re-test, 5 Dec 2026). Where it differs from sections 1–10, this section wins.
11.1 Instant acknowledgement (F68): within about 1 second of any owner turn, the floor holder answers or acknowledges ("Let me look at that…"); never a silent gap. Once per session the Advisor says which model is in use: "I'm using your Groq key, which is paid. You can switch to local in Settings." (or "Everything runs locally on our server.").
11.2 No repetition (F69): the intent is restated once. On Home the proposal names the members only ("I'd bring in the Financial Analyst, Market Scout and Devil's Advocate. Anyone else, or fewer?"). Role introductions happen only in the boardroom, only the first time per workspace.
11.3 Where talk happens (F65, F75): the boardroom is the meeting room. Talking to an agent from Home: "Let's go to the boardroom; <agent> is there." and the app moves there. In an open meeting everyone stays seated; the chosen agent speaks (highlighted), the others stay silent. Nobody leaves the table until the meeting is closed.
11.4 Highlight follows the voice (F70): a face is highlighted only while its line is actually being heard (playback), never while a line is being prepared.
11.5 Dialogue, not monologue (F71): after a speaker's finding the Advisor may ask that speaker one short follow-up question where it helps the objective. Any agent may raise a hand (✋ on its face) to respond to a finding; the Advisor gives it the floor when the current speaker finishes ("Devil's Advocate, you had a point?"). The owner's choice always wins: tapping any face, even while hands are raised, gives the floor to that agent ("Sreedhar would like to ask the Librarian…") and the agent answers the owner.
11.6 Concurrence before conclusions (F72): after the findings round and the challenge, the Advisor asks the team "Anything to add before I sum up?" (agents with something new raise a hand; others say "Nothing to add."), then asks the owner "Do you agree with the findings, or should we look into something?". Only after the owner's answer does she give options and the recommendation.
11.7 Meeting charter card (F73) is visible on screen in the boardroom while the meeting is open.
11.8 Silence and filler (F74): no "I put that on screen" or similar filler. If the owner is silent for about 20 seconds after an answer, the Advisor asks once: "Anything else you'd like to discuss on this?", then waits silently.
11.9 Talk-to routing (F76): "I want to talk to <agent>" always brings that exact agent, answered within about 1 second (11.1). Never another agent.
11.10 Time-aware moderation (F64): if a one-to-one runs about 2 minutes while other members have findings ready, the Advisor steps in once: "We still have <names> to hear from. Shall we come back to <agent> after?" "Carry on" means she does not ask again for that agent in this meeting.
11.11 Closing (F66): "Thanks, let's close. I'll sum up and ask a couple of quick questions first." → summary → memo or keep open → up to 3 next actions → "Thank you, everyone." → CLOSED: total silence; no line of any kind after "Thank you, everyone." until the owner starts something new.
11.12 Cost check-in (F67): when the team is agreed she gives an estimate ("This should cost about ₹15–30."). When the meeting's cloud spend passes the estimate she asks once ("We've used about ₹30 so far. Shall I continue?") and a highlighted Continue button appears beside the cost line; no further cloud calls until the owner says yes or presses it. Local-only turns never ask.
11.13 Continue a kept-open meeting (F77): a decision kept open shows "Continue the meeting" (Home and boardroom) instead of only "Meet the team again". Continuing re-seats the same team without introductions and the Advisor recaps in 2 sentences ("Welcome back. Last time we found … Shall we pick up from the options?"). The full cross-day memory (section 8) builds on this.
Golden conversations to add (team approval ON, both policies, with the G12 check): G13 instant acknowledgement and model notice; G14 talk-to from Home moves to the boardroom, team stays seated in a meeting; G15 highlight only during playback; G16 raised hand, then owner tap overrides it; G17 concurrence step before options; G18 close then total silence; G19 cost check-in at the estimate; G20 continue a kept-open meeting without intros; G21 "I want to talk to Devil's Advocate" brings Devil's Advocate.
11.14 Greeting first (F78): her first line greets the owner by name; the model notice (11.1) follows as a short second sentence.
11.15 Everyone stays seated (F79): in the boardroom the agreed team is always seated, whoever speaks (one-to-one, a presentation, a hand-over); only the speaker is highlighted and the others stay silent. Seats change only when the owner adds or removes members, and on close. Outside a meeting the boardroom shows the full roster. "Bring the others back", "I want the other members here", "get the entire team in" restore missing members without re-introductions.
11.16 Hand-over acknowledgement (F80): every talk-to request, in any phrasing ("I want to talk to…", "Can I speak to…", "Let me ask…", "<agent>, …") and from any state including a one-to-one, gets the Advisor's line "Sure, I'll hand over to <agent>." within about 1 second, then that agent speaks. Never the previous agent.
11.17 Cost estimate is spoken (F82): after "Let's take this to the boardroom." she always says "This should cost about ₹…–…" when any agent will use the cloud (11.12).
11.18 Presenter card (F81): while an agent speaks in a meeting, a reasonably sized card next to its face shows what it is presenting: the figures (exact, from the engine), their source and up to three key points, in step with the voice; it fades when the line ends.
11.19 Leaving mid-close (F83): if the owner leaves the boardroom or starts something else while she waits for "memo or keep open?", the meeting is kept open automatically (no memo), the closing completes quietly, and nothing waits on return. Returning via Continue the meeting or Meet the team starts normally.
Golden conversations to add: G22 greeting before model notice; G23 team stays seated through one-to-one, presentation and hand-over, and "bring the others back" works without intros; G24 hand-over acknowledgement for each phrasing, from a one-to-one; G25 estimate spoken; G26 presenter card shows the speaker's figures during playback; G27 leave during the closing question, then continue normally.

11.20 Meeting context (F89): every agent turn in a meeting, one-to-one answers included, receives the meeting record: the charter, every agent's findings so far (with their figures and sources), the challenge and replies, the options and the leading option, and the last ~10 turns of talk. "Repeat what you said", "What did the Financial Analyst say?", "What's your take on that?" are answered from the record. A one-to-one answer is a turn inside the meeting, never a new run with its own team.
11.21 Related follow-ups stay in the meeting (F85): a follow-up that refines the current decision ("I want to hire five people in Dubai" in the Dubai office meeting, "What about two people?", "What if rent is higher?") is handled inside the same meeting by the right agent as a scenario on the same record; the team stays seated; no new proposal. Only a clearly different decision gets: "That's a new question. Shall we finish Dubai first, or park it and start this one?"
11.22 Agreement phrases (F88): "Good to go", "I'm good to go", "Go ahead", "Okay", "Yes", "Sounds good", "Let's do it", "That's fine" all agree the proposed team.
11.23 Talk-to phrasing and filler (F84, F86): "I want to speak to a/the <agent>", with or without an article, is a talk-to request, never a new decision. Remove the old lines "The answer is ready. Want me to go on?", "Want me to go through the risks?" after every answer, and "Anyway, shall I bring in the team?" once a team has run.
11.24 Transcripts and simulator (F87 evidence): every meeting writes a transcript to data/<workspace>/meetings/<date>-<topic>.md (time, speaker, line, floor state, which agent run answered). scripts/meeting_sim.py replays scripted founder turns against the real backend and the local model, runs N meetings, and writes the transcripts plus a short report counting loops (a line repeated), misroutes (wrong speaker), filler lines, new runs started inside a meeting, and silences over 3 s. Ship scripts for the founder's 5 Dec sequences (Dubai office → speak to Devil's Advocate → "repeat what you said" → speak to the Financial Analyst → "I want to hire five people in Dubai" → Devil's Advocate's take → close).
Golden conversations to add: G28 Devil's Advocate repeats his earlier challenge from the record; G29 "I want to hire five people in Dubai" stays in the Dubai meeting, the Financial Analyst answers with the scenario, then "Devil's Advocate, your take?" comments on it, same team seated throughout; G30 "Good to go" agrees the team; G31 "I want to speak to a Financial Analyst" is a talk-to; G32 the founder's voice during an agent's line is heard (Join in by voice) and answered.
11.25 One place for the team (F98, F100, F102): Home is only the Advisor and the owner (explore, intent, proposal). The moment the team is agreed, or the owner asks for any agent, she says "Let's go to the boardroom." and the app navigates there before any introduction or agent line. No agent ever speaks on Home. "You didn't take me to the boardroom" / "take me to the boardroom" always navigates.
11.26 Newest request wins, also during a run (F103): a talk-to request while the team is working is answered at once by that agent (11.5/§5); never "once this run finishes" or a queued-question card. With VOICE_SPEC11 on, remove the legacy paths that conflict with the floor: the queued-question card, "I held the team back because it was not approved", and "Anyway, shall I bring in the team?" (F99) after any team has spoken.
11.27 Restart a meeting (F105): "Can I restart the meeting?" / "Can we discuss again?" → "Okay, let me check." then "What should we focus on this time?"; after the answer: "Shall we bring back the team from last time (<names>), or a different team for this?" Never restate the request as a decision question.
11.28 Speech-to-text robustness (F101): end-of-speech waits for a longer pause (about 1.2 s) so one sentence is not split into two; the live transcript of what was heard is shown under the input and can be corrected by typing before it is sent; a talk-to request is matched to agent names with fuzzy matching ("speed to Prioritiser" → "speak to the Prioritiser"); a misheard talk-to never becomes a decision question.
11.29 Voices (F104): the Prioritiser gets a clearly audible female voice (not a whispery one); check all voices for similar loudness.
11.30 Test the real app, not only the backend: Playwright end-to-end tests for 11.25 (navigation to the boardroom, no agent speech on Home, team seated) and the simulator gains messy-input scripts from the founder's 6 Dec session: talk-to during a run, "you didn't take me to the boardroom", "Can I restart the meeting?", a misheard "speed to Prioritiser", two sentences said with a short pause.
11.31 Natural conversation with the Advisor (F106, founder 6 Dec): on Home she talks like a counsellor in a chat (the way Claude or ChatGPT converse), not like someone reading a document. (a) Never echo or paraphrase the owner's words back ("So you want to…", "You said…"); only check back when something is genuinely unclear. (b) Spoken style: 1–3 short sentences per turn, contractions, everyday words, one question at a time; no lists, headings, "Firstly/Secondly", report phrasing or read-out structured text. (c) Respond to what he actually said: react, add one useful thought or a relevant fact from his workspace, then ask the next natural question. (d) Intent before action: she explores with open questions (what prompted this, the outcome he wants, constraints, timing) until she can state the real decision in one line, then confirms it briefly in her own words ("Sounds like the real question is whether to open Dubai before March. Is that it?"). Only after he agrees does she offer "Want a deeper look?" and propose a team. Never start a run, propose a team or create a decision from a first or vague message; small talk or a simple question gets a direct answer with no team offer. Golden G33: a 5-turn exploratory chat asserting no echo, no list formatting, at most 3 sentences per turn, and no team offer before the intent is confirmed.
