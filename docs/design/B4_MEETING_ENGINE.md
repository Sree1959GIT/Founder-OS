# B4: the meeting engine on local models (design)

Status: DECISIONS ANSWERED by the founder, 24 Dec 2026 (section 12). Design only; no app code changed. Code read at `main` 8f03ad3.

**In one paragraph.** One local model (Qwen4 on Strata) is fast enough to do all the talking and all the analysis, so B4 uses one model with two ways of working, *live* and *deep*, instead of two models. Routing stops being a long list of phrases: when Meera has just asked something, the app asks a narrow question ("did they accept, decline, or say something else?"), and when it is unsure she asks. Agents work in the background through one GPU queue where the owner's live turn always goes first. The conductor, one state machine in code, decides who speaks. Five sessions, B4a to B4e.

**How to read the evidence.** *Run* means I ran today's function on the founder's phrase and saw the failure. *Read* means the cause comes from reading the code. *E6* means measured on the founder's PC. *Estimate* and *not measured* mean what they say. Nothing here has been tested against Strata by me.

## 1. Today, and where each B3 failure comes from

### 1.1 One owner turn today
```
mic -> 1.2 s of silence ends the turn -> Whisper -> echo check
    -> turn_step.py: RULES in order (regex). A match acts at once, no model.
    -> otherwise manager._route: ONE understanding call, which returns one JSON object
         (action from a list of 18, confidence the model gives itself, decision text, reply)
    -> check(): below 0.5 she clarifies -> _carry_out: the action is turned back into
         canonical words and goes through the rules -> output gate -> Kokoro
team:   the owner agrees -> graph.py runs the agents in stages -> findings are spoken in the round
```
Four facts about this path shape B4:

- **The reply is a field inside the JSON**, so nothing can be spoken until the whole object is written.
- **The prompt cannot reuse the cache.** `intent.py` puts the changing state straight after the system prompt and before the meeting record. Everything after the first change is read again every turn.
- **The confidence is the model's own opinion.** `MIN_CONFIDENCE = 0.5` has never been checked against how often the model is right.
- **Strata would count as a cloud service.** `OpenAICompatibleProvider` has `is_cloud = True`. Pointed at Strata it would trigger the privacy filter, cost check, monthly cap and cloud badge, and local-only agents would never use it. It also does not stream and cannot send `enable_thinking: false`.

### 1.2 The B3 carry-overs
| # | What happened | Cause in today's code | Evidence |
|---|---|---|---|
| C1 | "Bring the entire team" | The add rule finds one named agent (or a pair). "Bring the entire team" is not seen as an add at all; "…team in" gives the name "entire team", which is no agent. No rule means "everyone". | Run |
| C2 | "Talk to Market Scout with others present" | The whole phrase is taken as the name, and `agent_named` returns nothing for it. There is also no way to say "one agent speaks, the others stay". | Run |
| C3 | "Let's start over there" | The accept pattern takes "start there" but not "start over there", and no continue rule matches. | Run |
| C4 | "Sounds like the real question is local customers are asking…" | After "What's the decision you're weighing?", `counsel.py` takes any answer as the decision. `restate()` returns text it cannot read unchanged, and `Counsel.confirm_line` reads it out. | Run: the same sentence came out |
| C5 | Topic "Go ahead with it's a local…" | `agree._as_action` ends with `go ahead with {the words}`. That wrapper also hides the fault: `broken_decision` rejects "it's a local office…" but accepts "go ahead with it's a local office…". "New office" is the same family: a title with nothing to tell it apart. | Run ("New office": read) |
| C6 | "Shall we pick it up?" "Yeah, let's move ahead" started a new interview | No yes pattern knows "move ahead" (nor "yes, let's go ahead"). The pending question is then cleared and the turn falls to the Home interview. | Run (patterns), read (the fall) |
| C7 | Meera loops in rules mode | The interview has four fixed questions. Each new one starts again at "What's prompting this now?" with no memory of what was already asked. | Read |
| C8 | Two agents remember "Should we go ahead with sorry, I didn't follow that" | `brains.remember_result` stores the raw run message as the question. It checks the finding (3 words or more) but never the question. The B3-fix5 repair fixed thread titles, not agent files. | Run |
| C9 | The opening is lost if the browser blocks sound before the first tap | `_greet` marks her as "greeted" before the line is spoken, and the browser never reports whether it played. | Read |
| C10 | The thread's date changes on reopen | Opening saves without a new date, but `_thread_note` and `_thread_end` then save with one even if nothing new was said. | Read |

**The pattern.** C1, C2, C3 and C6 are one fault: fixed phrases standing in for understanding. C4, C5 and C8 are another: raw words reach a decision through several doors, each with its own check. B4 fixes the two faults, not ten phrases.

## 2. Target architecture
```
 OWNER  voice / typed / button
   |
   v
 TURN STEP     1 safety rules (stop, close, voice off)         code, instant
               2 narrow read of the pending question           code, then a small choice
               3 open understanding                            the live call
               low confidence -> one clarifying question
   |
   v
 CONDUCTOR = the agent harness (code)
   floor · speech queue · raised hands · clarification queue · bridge talk · barge-in
   |                                             |
   | a line to speak now                         | jobs once the team is agreed
   v                                             v
 HARNESS ROUTER: picks one harness per turn or per job, never changed part-way
   |                                             |
   +--> LOCAL HARNESS                            +--> CLOUD HARNESS (simple)
   |    profile: live | deep                          rate caps, cost check, privacy
   |    GPU queue: the live turn goes first           filter; no load wait, no warm-up
   |    warm-up state, budgets, cache-friendly prompts
   v
 Strata (Qwen4)  or  Ollama (qwen3:8b)      no chat model at all -> RULES-ONLY MODE

 Around all of it, unchanged: DuckDB figures with lineage, meeting record, output gate, privacy rule
```
**Two harnesses (requirement 1).** The *agent harness* is the conductor: it decides who speaks and when, and never calls a model. The *model harness* gets a job ("Leo, one live line, 60 tokens") and decides how to run it.

| | Local harness | Cloud harness |
|---|---|---|
| Worries about | Load, warm-up, cache, one GPU, live before background | Requests and tokens per minute, cost, privacy filter |
| Built from | `ollama.py`, `LocalGate`, the agent slots, plus the new Strata provider | Today's `chain()`, model pool, cost check and cap, moved and not rewritten |
| Badge | "Local · Qwen4" (or "Local · warming up") | "Cloud · Groq" |

**Never mixed mid-turn.** Today `router.complete` can move from cloud to local inside one call. In B4 the choice is fixed when the turn starts. If that harness fails *before* anything is spoken, the whole turn may start again once on the local harness, and the badge changes first. If it fails *after* speech began, the turn ends with a plain line and the next turn uses the other one. Local never moves to cloud without the owner's permission. A background job is fixed the same way for its whole life, and `privacy` rules still win.

## 3. One model or several? (requirement 2)

| Option | For | Against | Verdict |
|---|---|---|---|
| **A. One Strata model for everything spoken** | 0.57 s cold and 0.13–0.18 s cached first word; a Meera line in 0.52 s (E6). One voice, one prompt style, one thing to load. | One GPU to share, so a queue is needed. | **Recommended** |
| B. A light model beside the heavy one | A live line would not wait for a deep job. | About 0.8 GB is free. A 4B model needs roughly 2.5–3 GB (estimate), so Strata would have to shrink. Little to win: Strata writes at 81–93 tok/s against 55–58 for qwen3:8b. | No |
| C. qwen3:8b for talk, Qwen4 only for deep work | Known behaviour | Both do not fit; swapping means a reload and a new calibration each time. | No |

So "light" and "heavy" become **profiles** of one model:

| Profile | Used for | Thinking | Budget (first setting) |
|---|---|---|---|
| Live | Meera's lines, one-to-one answers, bridge talk, understanding | Off | 40–120 tokens |
| Deep | Agent research and analysis, options, memo | Off in B4; on only if the B4d test shows it is worth the time | 600 tokens a step |

The profile names a model in config, so a separate light model can be added later without a redesign.

### 3.1 Where the decision layer runs
It is fast, makes narrow choices and never speaks.

| Place | Assessment |
|---|---|
| GPU, own model | No. tev1:4b does not fit in 0.8 GB with a safe margin. d1 might; its GPU size is not recorded in the repo, and it got only 61/99. |
| **Strata, fixed choices** | **First choice.** Nothing extra to load. A choice is under 10 tokens, so about 0.2–0.3 s cached and 0.7 s cold (estimate from E6). B4a must confirm that Strata honours a JSON schema; if not, a one-word answer checked by code. |
| CPU: tev1 or d1 | Second choice, useful while Strata is busy or warming up. The 265 ms and 79 ms are earlier results; CPU speed beside a meeting is not measured. Needs a local System-One client: `JevProvider` already speaks `/v1/systemone`, but setup never passes a URL, it demands a key, and it strips the text for privacy, which a local server does not need. Later, unless B4b shows a need. |

79/99 and 61/99 are below today's 86/99, so **neither small model ever decides open intent**. They may only choose from a short list the app gives them.

## 4. Strata as a local provider

### 4.1 The provider
A new `LocalOpenAIProvider` (`LLM_PROVIDER=strata`, `LOCAL_LLM_URL`, `LOCAL_LLM_MODEL`), separate from the cloud class.

| Point | Design |
|---|---|
| Class | `is_cloud = False`: no key, cost, cap or cloud badge. |
| Address | **Only this computer** (loopback) is accepted. Any other address is refused at start-up with a clear message; otherwise a wrong setting would send company data out under a "Local" badge. |
| Streaming | Real streaming, sentence by sentence into speech. Closing the stream cancels the request; B4a checks that Strata really stops working. |
| Thinking | `chat_template_kwargs.enable_thinking = false` on every live call. Any `<think>` text that leaks is removed and counted. |
| Always sent | `max_tokens`. Tools and JSON schema only after B4a proves they work on Strata. |
| Model id | From config, checked against `/v1/models`. If missing, the message lists what is loaded. |

### 4.2 Health and the "warming up" state
Strata calibrates after each load and is slow until it finishes (E6: 2.2–2.6 s first word, no cache benefit). A plain "is it up?" check would call that ready.
```
OFF --/v1/models answers--> LOADING --model listed--> WARMING UP --two good probes--> READY
 ^                                                        |                            |
 |                                                        +--3 min, still slow--> SLOW |
 +---------------- no answer ------------------- any state <--two slow live turns------+
```
- **Probe:** a fixed prompt of about 2,000 tokens, 1 token out, sent repeatedly. *Good* means the repeat's first word is at most 400 ms **and** at most half of the first cold one. The second test makes it work on other PCs. Both numbers are config, reset from B4a's recordings.
- **READY can be lost.** Two live turns in a row over 2 s to first word mean Strata probably reloaded; the state returns to WARMING UP. Probes run only when no owner turn is waiting.
- **While warming up:** the badge says "Local · warming up", Meera says it once ("My full model is still warming up; I can start with the basics"), rule turns work, live calls are allowed and slow, and deep jobs wait.
- **SLOW** is usable, with an honest badge. It never blocks a meeting.

### 4.3 Start order and the launcher
Strata takes the GPU memory that is free when it loads, and FounderOS picks Whisper `medium.en` only if 2.5 GB is free. If Strata starts first, both go wrong. `run.bat` will:

1. Start Qdrant and run preflight as today. **Ollama becomes optional**: "chat: Strata; embeddings: Ollama (optional)" instead of `[MISSING] Ollama`.
2. Start FounderOS and wait until **the voice models are loaded**, not only until `/api/health` answers.
3. If Strata is not running, start it from `STRATA_START_COMMAND` if set; else show "Now start Strata". The app opens either way.
4. If Strata was **already** running, say so and advise restarting it. FounderOS never stops a program it did not start.

Two traps to close: the qwen3:8b warm-up in `main.py` must not run when chat is on Strata (it would take the GPU memory Strata needs), and `setup.bat` should pull qwen3:8b only for members on Ollama chat. The founder's Ollama is a container shared with other work, so preflight also warns if it is already holding GPU memory.

### 4.4 Embeddings
They stay on Ollama (`nomic-embed-text`), so the search index does not have to be rebuilt. With Strata as chat, the embed call sends `num_gpu: 0`, which keeps them on the CPU and out of the 0.8 GB. Without Ollama, document search falls back to keywords (BM25) and the health page says so. An in-process embedder that removes the need for Ollama is **later**.

### 4.5 Who can run this
E6 is one PC: 12 GB GPU and 96 GB RAM. The model file is about 20 GB at this quantisation (estimate), so it spills into normal memory. **An 8 GB card, or a PC with 16–32 GB RAM, is not tested and may not run it.** Strata on Apple Silicon is not checked either. Until measured, those members keep qwen3:8b on Ollama. After B4a the founder tests a second PC: Intel i9, RTX 4070 (8 GB if it is the laptop card, 12 GB if desktop; to confirm), 80 GB RAM, Windows. If Qwen4-35B is slow there, a smaller Qwen on Strata is tried. The 16 Dec voice rule is unchanged; this is only about which chat model they get. Licences of Strata and the model must be checked before selling.

## 5. The conductor (requirement 8)
It extends `floor.py`. The floor states (ADVISOR, AGENT, ROUND, CLOSING, CLOSED) stay and still say **who holds the floor**. B4 adds a second, small machine for **what is happening with sound**:

| State | Meaning | Leaves when |
|---|---|---|
| LISTENING | Nobody speaks; the mic is open | The owner's turn ends → THINKING. The queue has a line and 0.7 s of quiet has passed → SPEAKING |
| THINKING | The live call is running | First sentence ready → SPEAKING. 2.5 s without one → one short hold line. Hard limit (today 25 s) → an honest failure line |
| SPEAKING | One speaker plays | Line ends → LISTENING. The owner speaks → YIELDED |
| YIELDED | The owner cut in | Real words → THINKING. Only "mm-hm", a cough or an echo → the line resumes |
| QUIET | Chosen silence while the team works | The owner speaks, a hand is ready, or a status line is due |

**The speech queue.** Every spoken line enters one queue. Order: (1) safety and close, (2) the answer to the owner, (3) an answer from an agent the owner is waiting for, (4) a raised hand, (5) bridge talk. An owner turn empties 4 and 5; hands go back up, bridge lines are dropped.

**Raised hands.** Today there is one hand at a time, and one line: "X has a point. X?".

| Rule | Design |
|---|---|
| Several hands | A queue of up to 3, shown on the seats with their order. Corrections of a figure first, then risks, then additions. |
| Stale hands | Each hand stores the thread, the decision version and what it answers. Before it gets the floor it is checked: subject moved on, point already made, or figure changed → it comes down silently and stays on screen as a note. After two owner turns it is re-checked in any case. |
| No repeated "X has a point" | The hand-over depends on the reason: "Victor, you see a risk here." / "George, you have a different figure." / "Leo's back with the market numbers." The same form is never used twice in a row, nor more than twice a meeting. If the owner calls the agent by name, there is no hand-over line. |

**Barge-in.** The owner always wins. Sound stops, the live call is cancelled, and the record keeps only the sentences actually played, so nobody claims to have said something the owner never heard. "Go on" continues from the next sentence.

**End of turn.** Today it is a fixed 1.2 s of silence. In B4: 0.7 s if the words read as finished, 1.2 s normally, 2.0 s if they end on "and", "because", "so" or a half number. It is code on the transcript, no model. If the owner carries on within 1 s of the cut, the two parts are joined and the first call is cancelled. A trained end-of-turn model is **later**.

## 6. Routing and confidence

### 6.1 Three steps, cheapest first
1. **Safety and commands, by rule.** Stop, close, voice off, and an agent called by first name. This list stays short.
2. **Narrow read, when a question is pending.** Every question she asks declares its possible answers. "Shall we pick it up?" has *accept, decline, a different thread, a new subject*. Clear words go by rule; anything else is a choice from that list. This fixes "let's move ahead" and "let's start over there" without a pattern for each. The pending question is cleared only when it is answered or replaced; an unclear answer never starts an interview.
3. **Open understanding**, on the live profile. The model writes a small header first (action, target, decision), then the reply last. Code checks the header, then the reply is spoken as it streams. Still one call.

### 6.2 Confidence we can trust
The model's own number is no longer used alone. Confidence comes from things code can check: did a rule match; does the action fit the current state; does the named agent or thread exist; does the decision text pass section 6.4; and, if Strata returns token probabilities (B4a checks), how sure the choice was. The number is then fitted to `intent_eval` results, so 0.75 means right about three times in four.

| Kind of action | Act | Ask | 
|---|---|---|
| Talk or answer (harmless) | ≥ 0.50 | below: one short question |
| Changes the meeting: floor, seats, topic, thread | ≥ 0.75 | below: name the best reading |
| Costs time or is hard to undo: start the team, go deep, record a decision, close, drop a thread | ≥ 0.90, **and** a clear yes from the owner | always below |

These are starting values. B4b sets the final ones so that at most 2% of actions taken are wrong.

### 6.3 Clarify when unsure
- **Offer the likely readings**, never "Sorry, I didn't catch that": "Shall I pick Dubai back up, or is this something new?"
- **Once per subject.** If the answer is still unclear, she takes the harmless reading and says so: "I'll leave Dubai open. What would you like to look at?"
- **Never the same question twice in a row**, in any mode.
- Until the owner answers, nothing changes: no thread, no team, no memory.

### 6.4 One door for decision text
All decision text (charter, thread title, sum-up, run message, agent memory) goes through one function that returns a clean decision or nothing.

- **Clean** means: "Should we" + a plain verb + an object, not starting from a reference ("it's", "that"), an apology, or a sentence with its own subject ("customers are asking…").
- The `go ahead with …` fallback goes, and `restate()` no longer returns raw text.
- **Nothing** means she asks: "Put it as a choice for me: should we do what?" The founder's words are kept as *context* ("Local customers are asking for a place to visit"), shown as their own words, never as the decision.
- A title needs a place, a name or a clear object. "New office" alone gets "Which office?".

### 6.5 Team by voice
One request with four parts: *who* (names, "everyone", "the entire team", "the others"), *what* (add, drop, only, bring back), *who speaks*, *who stays*.

| Said | Result |
|---|---|
| "Bring the entire team" | The thread's agreed team is seated; with none, she proposes one. |
| "Talk to Market Scout with others present" | Leo has the floor, the others stay seated and may raise hands. |
| "Just Market Scout" | One-to-one, as today. |
| "Drop Victor" / "bring the others back" | Seats change; the work already done is kept. |

Seating is free and immediate. **Starting work still needs the owner's yes.**

## 7. The model harness and the background team

### 7.1 Prompt layout for cache reuse (requirement 7)
The cache works only up to the first changed word. Every prompt has this order:

| # | Block | Changes |
|---|---|---|
| 1 | Meeting rules and speaking style, the same for all speakers | Never |
| 2 | Company context, frozen at the start of the meeting | Per meeting |
| 3 | Meeting record, **only ever added to**, oldest first | Grows |
| 4 | Who is speaking: role card and own findings | Per speaker |
| 5 | State now: phase, floor, seats, hands | Per turn |
| 6 | The owner's words | Per turn |

This means `record.prompt_block` must become an append-only log. Today it is rebuilt with fixed sections, so a new finding changes the middle. Role cards move after the record so that all speakers share the long part. When the log passes 12,000 tokens, it is summarised once, in a quiet moment, and the prefix restarts. A test checks that two turns in a row share the same text up to block 4.

**Plain speech.** Block 1 says: "You are speaking aloud. Plain sentences only. No lists, headings, bold or symbols." The output gate also strips Markdown before speech and counts it; the count should be 0.

**Budgets per line:**

| Line | Tokens | | Line | Tokens |
|---|---|---|---|---|
| Bridge, hand-over | 25 | | One-to-one answer | 120 |
| Meera, normal | 40 | | Finding in the round | 70 |
| Meera, sum-up | 90 | | Deep step (on screen) | 600 |

A line that hits its budget is cut at the last whole sentence. Figures still come only from DuckDB routines with lineage.

### 7.2 Deep-analysis mode (requirement 3)
1. **Offer:** "Want a deeper look?" (exists today). Never offered for small talk or a plain fact.
2. **Yes**, and the team is agreed.
3. **Meera:** "Give me a moment, I'll bring in the deeper analysis." Once.
4. **Screen:** the badge changes to "Local · deep analysis" and the seats show the jobs.
5. **End:** when the last job is done or the owner says "that's enough for now". Finished work is kept.

She keeps talking on the live profile meanwhile. The mode is a state in the conductor, not a guess by the model, so casual talk cannot switch it on.

### 7.3 Background work and what the owner sees (requirement 4)
The team already runs in the background after the owner agrees. B4 gives each agent a visible job state:

| State | Seat shows | If the owner asks this agent now |
|---|---|---|
| Queued | "Next" or its place | "I'm still working through that, give me a minute." |
| Thinking | "Thinking" | The same line once, then the one thing it has finished, if any |
| Needs an answer | "Has a question" | It asks its question |
| Done | "Done", hand up | It answers from its finding |
| Failed | "Couldn't finish" | It says what is missing |

Asking an agent moves its job to the front. When a job is done, its hand goes to the conductor; the agent never speaks by itself. Agents that depend on others (Victor, the memo) keep today's stage order.

### 7.4 The GPU queue (requirement 5)
- **One queue** for every Strata call: *live*, then *asked for by the owner*, then *background*, then *probes*.
- **Slots** come from the parallel test (section 8): 2 only if a live first word stays within 1 s and total memory within 11.8 GB while a deep job runs. **Until then: 1.**
- **Live goes first, really.** Today `LocalGate` stops new agent calls from starting but lets a running one finish. A 600-token step takes about 7 s, far too long to wait. With 1 slot, a live turn **cancels** the background step, runs, and the step starts again.
- **No starvation.** A step cancelled twice is split into steps of about 200 tokens (2–3 s) that finish and are kept.
- **The honest cost.** With one slot, a background step may push the live prompt out of the cache. Budgets below therefore assume the cold 0.57 s, not the cached 0.15 s.

### 7.5 Bridge talk (requirement 6)
While the team works, the conductor chooses one of these. The words come from facts it holds, never from a guess.

| Kind | Source | Example |
|---|---|---|
| Status | Job states | "George has the costs. Leo is still on the market." |
| Clarifying question | Clarification queue | "Leo asks: is this for walk-in customers, or only for meetings?" |
| Recap | Meeting record | "So far: you want it before March, under forty lakh." |
| Quiet | Nothing useful to add | Silence, with the state on screen |

- **Never invented findings.** Only finished findings may be mentioned, and every figure must be in the record. Otherwise the gate drops the line, and quiet is the default.
- **Rhythm:** at most one bridge line every 20 s, no kind twice in a row, and quiet for the rest of the wait if the owner says "take your time".
- **The clarification queue.** An agent that is missing a fact files a question with its job and carries on with a stated assumption. Meera asks one at a time, the most blocking first, and drops duplicates. The answer goes back to that agent, enters the record for all, and restarts only the step that needed it. Unanswered after two tries, it becomes an open item.
- **Background music: later**, off by default. It needs licensed audio, and the echo check must be re-tested with it.

### 7.6 Rules-only mode (requirement 9)
When no chat model answers, she says once: "My full model isn't available right now, so I can show your numbers, past decisions and open threads, but I can't discuss them properly." The badge reads "Basic mode · no chat model".

- **Still works:** stop, close, metrics from DuckDB, opening and continuing threads, repeating what an agent said, seating, "keep it open", writing down a note.
- **Does not pretend:** no interview, no team run, no sum-up in her words. For a decision she asks for one line in the form "Should we …?", saves it as an open thread, and offers to pick it up when the model is back.
- **No loops:** questions already asked are stored on the thread. A second unclear answer gets a short list of what does work, then quiet.
- **Coming back:** when the state becomes READY she says so once and offers the saved thread. A meeting is never restarted by itself.

### 7.7 Agent memory: guard and clean-up (C8)
**Guard.** `remember_result` takes the thread's clean decision and thread id, not the raw message. It writes only if the decision passes section 6.4, the turn was not an echo or an apology, and the finding passed the Verifier. Entries are saved when the job ends, with a turn id, so an entry can be withdrawn if its turn is later dropped. A refused write is logged.

**Clean-up.** A script lists the bad entries in every `agents/*/found.md` (dry run first). With `--apply` it backs up each file, then moves the entries to a quarantine folder **outside the vault**, so search no longer finds them. An entry with a good finding but a bad question gets its thread's decision as the question if the thread is known. The founder's own working notes are never touched. It runs once on the founder's PC, after the founder has seen the list.

### 7.8 Two small fixes
- **Opening on the first tap (C9).** "Greeted" is set when the browser reports that the line *started to play*. If sound is blocked, the line shows as text and plays on the first tap, once. If the owner has already spoken or left Home, it is not played.
- **Thread date (C10).** The date moves only when the thread's content changes: a decision, an open item, a finding, the team or the status. Opening, closing or answering from memory does not move it.

## 8. Speed and measurement

### 8.1 Targets on the founder's PC
From the owner's last word to her first sound. The parts marked * are estimates.

| Step | Rule turn | Live turn |
|---|---|---|
| End of turn | 0.7–1.2 s | 0.7–1.2 s |
| Whisper* | 0.3 s | 0.3 s |
| First word, cold (E6) | – | 0.6 s |
| Header and first sentence, about 40 tokens* | – | 0.5 s |
| Kokoro, first sound* | 0.2 s | 0.2 s |
| **Total** | **about 1.2–1.7 s** | **about 2.3–2.8 s** |

Acceptance: median live turn ≤ 2.5 s, 9 in 10 within 3.5 s, no silence over 3 s without a hold line (chosen quiet excepted). This does not reach the PRD's F5 target (first sound within 900 ms), which the end-of-turn wait alone nearly uses up. Founder decision, 24 Dec: 900 ms stays the long-term goal, and the figures here are the B4 acceptance targets.

### 8.2 Tests to run
The founder runs these on the PC; nothing cloud and no key is involved.

| Test | How | Pass |
|---|---|---|
| **Understanding** | `intent_eval` on Strata, same phrases as qwen3:8b, both prompt layouts | At least 86/99 on the old set. Aim ≥ 93%, and ≤ 2% wrong actions above the threshold |
| **Agents** | `bakeoff_providers` with Strata beside qwen3:8b: tool calls, JSON, refusing to invent figures | No worse on any count |
| **Two at once** | One 600-token deep job running; 20 live lines at random moments; 1 and 2 slots; voice loaded, then speaking | Live first word ≤ 1 s for 9 in 10, memory ≤ 11.8 GB, no error → 2 slots; else 1 |
| **30 minutes** | A scripted meeting with speech and background jobs; log speed, memory and errors each minute | No crash or reload. Last 5 minutes within 20% of the first 5. Memory flat within 0.3 GB |
| **Calibration** | Load Strata 5 times and record first word until steady | Sets the numbers in 4.2 |
| **Cancel** | Close a stream part-way, then send a live line | Live first word ≤ 1 s, so the work really stopped |
| **Second PC** (i9, RTX 4070, 80 GB RAM) | After B4a: confirm the GPU memory, then calibration, live speed and the 30-minute test with Qwen4-35B; if slow, the same with a smaller Qwen on Strata, plus `intent_eval` | The 8.1 targets, and understanding as in the first row. Decides which model such PCs get |
| **CPU-only voice** | After B4: the decision of 16 Dec | Reported only |

The "86/99" set has grown to 109 phrases since; results are given for both.

### 8.3 New simulator scripts
`meeting_sim` gets `--provider strata` for `--local` (today it forces Ollama and qwen3:8b). Each script also runs with fakes in CI.

| Script | Covers |
|---|---|
| `b4_team_all`, `b4_talk_others_stay`, `b4_drop_restore` | C1, C2 |
| `b4_start_over_there`, `b4_pickup_move_ahead` | C3, C6, and 10 more wordings each |
| `b4_raw_words` | C4, C5 |
| `b4_no_model`, `b4_model_returns` | C7, requirement 9 |
| `b4_memory_echo` | C8 |
| `b4_reopen_date` | C10 (C9 is a browser test) |
| `b4_deep`, `b4_ask_early`, `b4_clarify_queue`, `b4_hands`, `b4_barge` | Requirements 3, 4, 6, 8 |
| `b4_warming_up`, `b4_harness_fail` | Section 4.2, never mixed mid-turn |

New strict counts, all 0: decision text not clean, question asked twice, hand-over form repeated, stale hand spoken, bridge line with an unknown figure, Markdown in speech, two harnesses in one turn, deep job without a yes, refused memory written, thread date moved without a change.

## 9. Acceptance: B3 carry-overs
All go in as failing tests first.

| Test | Say or do | Must happen | Session |
|---|---|---|---|
| A1 | "Bring the entire team" | The whole agreed team is seated; no run starts without a yes | B4b |
| A2 | "Talk to Market Scout with others present" | Leo answers; the other seats stay | B4b |
| A3 | "Let's start over there" after "Shall we start there?" | The open item's owner speaks | B4b |
| A4 | "Local customers are asking for a place to visit" at the decision question | Never read back as the decision; she asks for the choice | B4b |
| A5 | "It's a local office for customers" | No title or topic with "Go ahead with it's…"; no bare "New office" | B4b |
| A6 | Home: "Shall we pick it up?" → "Yeah, let's move ahead" | That thread continues; no interview | B4b |
| A7 | 10 turns with no chat model | No question twice; she says the full model is unavailable, once | B4b |
| A8 | The 17 Dec echo, then a team run | Nothing new in `found.md`; the clean-up lists the two old entries | B4b |
| A9 | Sound blocked at start, then a tap | The opening plays once | B4b |
| A10 | Reopen a thread, look, close it | Same date | B4b |

## 10. What is in B4 and what is later

| Requirement | In B4 | Later |
|---|---|---|
| 1 Two harnesses | Local and cloud harness, router, badge | More local servers |
| 2 Layers | One model, two profiles; narrow choices on Strata | A decision model on the CPU; a separate light model |
| 3 Deep mode | All of 7.2 | Thinking on by default, if measured worth it |
| 4 Background thinking | Job states, early-ask line, hands, screen | Agents starting before the owner agrees (not planned) |
| 5 GPU queue | Queue, cancel, slots from the test | More than 2 slots |
| 6 Bridge talk | Status, questions, recap, quiet | Background music |
| 7 Prompts | All of 7.1 | – |
| 8 Conductor | All of section 5 | Trained end-of-turn model |
| 9 Rules-only | All of 7.6 | – |

## 11. Build plan
One session each, in this order. Each ends with a PR, green CI on fakes, and the founder's check on Windows. A Major gate must be accepted before the next session starts.

| Session (tier) | Scope | Failing tests first | Windows checklist outline |
|---|---|---|---|
| **B4a Strata provider and measurements** (Medium) | Section 4: provider, states, launcher, embeddings on CPU, badge text. `--provider strata` in the scripts. The parallel, 30-minute, calibration and cancel tests | Strata is not cloud (no filter, cost or key); a non-local address is refused; streams; thinking off is sent; slow then fast probes → WARMING UP then READY; no qwen3 warm-up on Strata; preflight passes without Ollama | 1 Start with `run.bat`, then Strata; watch the badge. 2 One Dubai meeting. 3 Stop Ollama: chat still works. 4 Strata first: the warning shows. 5 Run the measurements, paste the results |
| **B4b Understanding and memory** (**Major**) | Section 6, 7.6, 7.7, 7.8: narrow read, confidence, one door for decision text, team by voice, rules-only mode, memory guard and clean-up | A1–A10; `messy_6dec` repeats a question now and then on Windows CI (seen on `main`, 23 Dec): find the cause, then 10 clean runs | 1 A1–A6 by voice. 2 Stop Strata and Ollama: ten turns. 3 Clean-up as a dry run, then apply. 4 First-tap opening. 5 Reopen date |
| **B4c Harnesses and prompts** (**Major**) | Section 2 and 7.1: harness router, never mixed, append-only record, speaking style, budgets, reply streamed after the header | Two turns share the prefix; one harness per turn; Markdown stripped; first sentence spoken before the reply ends; local never moves to cloud | 1 Ten live turns, check the speed log. 2 No Markdown heard. 3 Badge right on local. 4 Stop Strata mid-answer: a plain line, then basic mode |
| **B4d Conductor and queue** (**Major**) | Section 5, 7.3, 7.4: sound states, speech queue, hands, barge-in, end of turn, job states, GPU queue | Live cancels background; cancelled twice still finishes; stale hand comes down; hand-over form not repeated; only played words are recorded; early ask gives the "still working" line | 1 Ask Leo early. 2 Interrupt George, then "go on". 3 Pause mid-sentence. 4 Several hands. 5 Watch the seats and GPU memory |
| **B4e Deep mode and bridge talk** (**Major**, milestone gate) | 7.2, 7.5: deep mode, clarification queue, bridge talk; thinking on/off test; the 30-minute test again on the whole app | No deep job without a yes; one switch line; bridge line with an unknown figure dropped; an answer reaches the right agent; quiet after "take your time" | 1 Full 30-minute Dubai meeting by voice. 2 Answer a clarifying question. 3 Casual talk never goes deep. 4 `--local --script all` at 0. 5 CPU-only voice re-test |

**Main risks**

| Risk | What we do |
|---|---|
| Strata lacks something we rely on (schema, tools, cancel) | B4a finds out first; section 3.1 has the fallback, and Ollama stays a working provider |
| Qwen4 understands worse than qwen3:8b | B4a measures it before B4b builds on it. Below 86/99, the prompt is fixed first, and qwen3:8b stays the default |
| 0.8 GB of headroom is too tight | One slot, embeddings on CPU, a warning at 11.8 GB. A smaller Whisper is the next step |
| Old fixes are lost, as feared in B1 | Every existing test and script must still pass; new behaviour replaces a rule only when its test moves over |

## 12. Founder decisions (answered 24 Dec 2026, on PR #29)

| # | Question | Answer |
|---|---|---|
| 1 | One Strata model for everything spoken, with a live and a deep way of working, and no separate light model? | **Yes** |
| 2 | Decision layer on Strata as short fixed choices, with tev1 on the CPU only if B4b shows a need? | **Yes** |
| 3 | If a cloud call fails before anything is spoken, start the turn again on local, with the badge changing first? Local to cloud always asks. | **Yes** |
| 4 | A live turn cancels background work when there is only one GPU slot, so the team finishes a little later? | **Yes** |
| 5 | When Meera is unsure, she asks once, offering two readings, then takes the harmless one? | **Yes** |
| 6 | Rules-only mode does not interview or run the team; it saves the decision for later? | **Yes** |
| 7 | Members below the tested PC keep qwen3:8b on Ollama until Strata is measured on smaller machines? | **Yes.** Test machine: Intel i9, RTX 4070 (8 GB laptop or 12 GB desktop, to confirm), 80 GB RAM, Windows; tested after B4a. If Qwen4-35B is slow there, try a smaller Qwen on Strata |
| 8 | `run.bat` starts Strata, after the voice models are loaded, if given the start command? | **Yes** |
| 9 | Memory clean-up moves bad entries to a quarantine folder outside the vault, after the founder has seen the list? | **Yes** |
| 10 | Background music in B4 or later? | **Later** |
| 11 | Five sessions, B4a first? | **Yes** |

**Speed targets (same day):** the PRD's 900 ms to first sound stays the long-term goal; the section 8.1 figures are the B4 acceptance targets.
