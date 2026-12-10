# M7g-2 brief (founder, 2 Dec 2026)
M7g-2 is split: M7g-2a "the conversation" (Medium gate), then M7g-2b "the meeting" (Major gate). M7g-3 is parked (see the end). Numbers always come from the engine; agents only say them.

## M7g-2a: the conversation (Medium)
1. Start from Home (F45). Home is where you meet the Advisor: her face is on Home; "Talk" (or typing) talks to her there. When a discussion is agreed (item 2), she says "Let's take this to the boardroom" and the app moves to Workspace with her already seated. Opening Workspace directly still works: "Welcome to the boardroom, Shreedhar. What shall we look at?"
2. Explore, then intent, then agree the team (replaces "every decision question calls the team at once"):
   - A fact question ("What is our runway?") gets a direct answer, as today.
   - An exploring question ("What's the situation in Dubai?") gets a short answer from the data and vault plus ONE helpful question back. No team yet.
   - When it becomes a decision ("I'm thinking of a small office"), she restates it in one line ("So the question is whether to open a small office in Dubai. That's worth a proper discussion."), proposes the team with a few words each, and asks "Anyone else, or fewer?". The founder adds or removes people by voice or in the approval panel; the founder's choice wins (e.g. "just the Financial Analyst"). Only then does the team start. A typed full decision question still goes through this one short turn.
3. Talk to one agent (F46). "I want to speak to Devil's Advocate" (or tapping a face) brings ONLY that agent; it says hello in its own voice and opens in its role ("Devil's Advocate here. What would you like me to challenge?"), then answers as itself with its own prompt and tools. A talk request is not a decision. Test sentence: "I just want to speak to the Financial Analyst" → "Sure, here's the Financial Analyst."
4. Natural speech (F37). No routine confirmations: remove "Did you say … Say yes to look into it". If speech was not understood: "Sorry, I missed that. Could you say it again?". Confirm only costly or irreversible actions, naturally ("Just to check: shall I stop the team?"). Spoken answers: short sentences, rounded figures aloud ("about 32 thousand dollars a month"), exact figures on screen; no "$0.00 up front"; ask back only about something the founder can decide. "Nothing is running" becomes "The team has already finished, so there's nothing to stop."
5. One voice at a time (F48). A second Play stops the first; pressing the same Play again stops it; "Meet the team" while an intro plays never starts a second copy. Nothing ever plays two voices at once.
6. Ask the name once (F44). With no name stored, "What should I call you?" → "Did I say it right?" → "How do you say it?" works; while she waits for the name, an answer never counts as Join in.
7. reset_demo keeps profile.json and ai_model.json, like ui_settings.json (F42).
8. Join in returns to the mic mode the founder had before (founder answer, 2 Dec).

## M7g-2b: the meeting (Major)
1. Agents report their own findings, 1–2 sentences each in their own voice; the Advisor no longer narrates everyone's work.
2. The Advisor moderates: calls on people; one speaker at a time; after about 4 one-to-one turns or an off-topic turn: "Let's stay focused on <topic>. Anything else you'd like to ask <agent> before we move on?"; the founder's interruptions go to her first, she answers or hands over ("That's one for the Financial Analyst").
3. One challenge round per decision: Devil's Advocate challenges a finding, the owning agent replies once, the Advisor sums up.
4. Closing the meeting (F50): "Let's end the discussion", "Let's conclude this", "Wrap up" or a Close meeting button. If work is running: "Market Scout is still working. Shall I stop and close with what we have?". Then a 2–3 sentence summary (findings, leading option, what is open), "Shall I write the memo, or keep this open for later?", she thanks the team and the agents leave the table. Nothing found is lost; an unfinished decision can be continued.
5. Resume: after Skip intro the button becomes "Continue the intros" (a smaller "From the beginning"); by voice "introduce the rest of the team" / "introduce the whole team again" (F47). After answering a Join in she resumes "As I was saying, …"; if the subject changed: "Shall I finish the summary, or move on?" (F49).
6. Fixes: F38 option-card figures never split inside a number; F39 double-click a panel edge resets its size; F41 remove an entry from the Prioritisation Matrix and unscored bubbles never hide each other; F43 after a backend restart an open tab reloads the meeting instead of showing the old one.

## Founder additions (6 Dec 2026; PRD §12 entries 12.11 and 12.12)
These reached the brief after it was locked; the founder marked 12.12 a priority.
- **Sounds like a person, not a script (12.12) → M7g-2b (proposed).** Every quoted line in this brief and in PRD §1–11 is an example of what she means, not fixed wording. Only a few fixed lines stay word for word ("Thank you, everyone.", the cost check-in, safety lines). Everything else is generated in the moment from the situation: short spoken turns, contractions, varied acknowledgements ("Got it", "Fair enough", "Hmm, good question"), reacting to what was just said, never the same phrasing twice in a meeting, the name used sparingly, light warmth and humour, graceful handling of interruptions and mishearing ("Sorry, I think I misheard. Did you mean the Dubai office?"). Persona and style live in one short style guide (`backend/app/agents/prompts/`) used by the generation step, not in hard-coded sentences. Speech streams sentence by sentence. Tests: no line repeated across a scripted meeting; no spoken line matches a §1–11 example word for word unless it is a fixed line. Numbers still come only from the engine; a fake generator keeps tests offline.
- **Router clarify (12.11 example) → M7g-2b (proposed).** "Can I have somebody else talk to me?" → a clarify turn ("Sure. Who would you like to hear from?"), never a decision question.
- **Federated brains (12.11) → M7g-2c (proposed; place and tier for the founder).** One brain per agent in `vault/<ws>/agents/<agent>/` (role card, past findings with sources and dates, gaps, working notes); retrieval order own brain → shared vault → new research only for gaps; the Advisor's brain is the whole vault plus a summary of every agent's brain; one retrieval interface with a fake, so another engine (e.g. WeKnora) can be swapped in later; adopting one is a separate decision.

## Parked (M7g-3, may move after the beta)
Richer multi-turn agent-to-agent debate; short interjections; Quick/Thorough with a time estimate; Geopolitical Analyst.

## Scope rule
Once a brief is locked, new founder ideas go to "Parking lot" in HANDOVER.md unless they block the gate.
