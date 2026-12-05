# HANDOVER: FounderOS

> **Full history up to 29 Nov: [docs/history/HANDOVER_ARCHIVE_2026-11-29.md](docs/history/HANDOVER_ARCHIVE_2026-11-29.md)** (grep it; never read it in full).

> **Every session reads this file first.** Update it as you work, not just at the end.
> Spec: `docs/PRD.md` · Session protocol: `docs/GOAL_PROMPT.md` · Repo rules: `CLAUDE.md`

## Quick status
- **Branching:** `main` is stable. Each session works on its own assigned branch, created from `main`, and ends by opening a PR into `main`. The founder reviews and merges that PR before starting the next session.
- **Next milestone:** **M7g-2b "the meeting"** (Major gate), rebuilt on 4 Dec to `docs/design/MEETING_SPEC.md` §1–7 and §9 on `claude/sweet-bell-2u1i4m`, PR [Sree1959GIT/Founder-OS#21](https://github.com/Sree1959GIT/Founder-OS/pull/21) open, AWAITING the founder's Major gate (checklist "Windows verification checklist (M7g-2b rebuild)" below: G1–G10). Next session: MEETING_SPEC §8 (memory across days) and G11. Then M7c. M7g-2a PASSED (2026-12-03). M7b ACCEPTED. v1 (M0–M6) ACCEPTED, tagged `v1.0-local`.
- **Review:** every PR must pass the 4 gates in "Review gates" below
- **Last updated:** 2026-12-04 (M7g-2b rebuilt to MEETING_SPEC; PR #21 updated)

## Current session (MEETING_SPEC §11, founder re-test 5 Dec; started 2026-12-05 08:05 UTC, branch `claude/sweet-bell-2u1i4m`)
Scope: `docs/design/MEETING_SPEC.md` §11 (F64–F77), keeping §1–7 and §9. §8 and G11 stay the next session. The floor state machine stays the only owner of who speaks (raised hands, owner tap priority, concurrence, silence are floor state).
- [ ] 1. 11.1 instant acknowledgement (floor holder, ~1 s) and the once-per-session model notice
- [ ] 2. 11.2 proposal names members only; 11.3 talk from Home goes to the boardroom, the table stays seated in a meeting
- [ ] 3. 11.4 highlight follows playback (client schedules say/hand events at their audio time; no highlight while preparing)
- [ ] 4. 11.5 follow-up question, raised hands (floor queue), owner tap wins; 11.6 concurrence before options
- [ ] 5. 11.8 no "on screen" filler, one silence prompt; 11.9 exact talk-to routing; 11.10 time-aware moderation
- [ ] 6. 11.11 closing order and total silence; 11.12 cost estimate and check-in with Continue; 11.13 continue a kept-open meeting
- [ ] 7. 11.7 charter card from the boardroom's opening; frontend hands, Continue buttons
- [ ] 8. Goldens G1–G10, G12 updated, G13–G21 new (approval ON, both policies); full checks; self-review; HANDOVER; PR; CI

### Progress log
- 08:05 Oriented (HANDOVER, GOAL_PROMPT, spec §11, floor, boardroom, voice session); plan written.
- 08:40 Backend §11 built behind `VOICE_SPEC11` (default on; older suites keep §1-7): floor hands / waiting / moderation / hush, agenda with follow-up, raised hands and concurrence, closing order and silence, cost gate in the router, continue a kept-open meeting; acknowledgement and model notice in the voice. Goldens G1-G10, G12 moved to §11; G13-G21 in `tests/test_meeting_golden11.py` (all pass, both policies). Frontend: playback-timed say events, ✋ on faces, seats stay in a meeting, charter from the boardroom's opening, Continue buttons; vitest 164.

## Previous session (M7g-2b rebuild to MEETING_SPEC, started 2026-12-04 14:27 UTC, branch `claude/sweet-bell-2u1i4m`)
Scope: `docs/design/MEETING_SPEC.md` §1–7 and §9 (founder, 4 Dec), F59–F63. §8 (memory across days) and G11 are the NEXT session (a seam is left). Golden conversations G1–G10, G12 with team approval ON.
- [x] 1. Role cards as data (`app/agents/role_cards.json`), read into every agent turn (§3)
- [x] 2. ONE floor state machine (`app/conversation/floor.py`: ADVISOR, AGENT(x), ROUND, CLOSING, CLOSED) owns who speaks; the ad-hoc session flags it replaces are removed (§5)
- [x] 3. Charter (objective, decision type, done when, time box, constraints) on screen and the one time-box offer (§2)
- [x] 4. Agenda phases: open, findings (Librarian, Financial Analyst, Market Scout, others), challenge, options incl. wait, pre-mortem (Thorough), recommendation with confidence, decide (§4)
- [x] 5. Close: "finish or stop now", one summary, up to 3 next actions, one reminder; no loops; no filler (§5, §7; F59, F60, F62)
- [x] 6. Models and privacy: one-to-one and explore follow the member's setting; at most one approval per meeting (§9; F63)
- [ ] 7. Golden tests G1–G10, G12; frontend charter; full checks; self-review; HANDOVER; PR; CI

### Progress log
- 14:27 Oriented (HANDOVER, GOAL_PROMPT, spec, meeting code); plan written.
- 14:40 Backend: role cards (`app/agents/role_cards.json`, read into every agent prompt); the floor state machine (`app/conversation/floor.py`) replaces the session's loose flags (talking_to, handed_to, paused, meeting_open, meeting_closed, one_to_one); agenda phases and charter (`app/voice/boardroom.py`); quiet close with next actions; one-to-one and explore follow the privacy setting (no forced local, never an approval wait). Old tests moved to the spec.
- 14:55 "Want a deeper look?" before the team (§1.2); a plain question during a proposal is answered now, then "Anyway, shall I bring in the team?" (§5); the time-box offer (§2); close asks "finish the point, or stop now?" about the line being heard; no filler; the anti-loop guard; charter card and Quick/Thorough sent from Welcome. `tests/test_meeting_golden.py` G1–G10 + G12 (16 tests, approval `always` and `cloud_only`), `tests/test_floor.py` (12), `frontend/src/components/meetingSpec.test.tsx` (3).
- 15:20 Self-review (/code-review): 5 findings; 4 fixed (time offer only after a one-to-one answer; "covered earlier" per meeting and only for one-to-one answers; return line after the aside's answer; "stop now" only as a short reply), 1 left to the founder (cloud lookups without approval, Open questions). Older f58 voice tests answer "stop now" when she asks; the Playwright turns test now checks §5 (answered at once, then "Anyway, shall I bring in the team?") instead of RW6 queueing.
- 15:45 §5 last rule: while the team works, a one-to-one question is answered at once by that agent beside the team (the team's run stays the session's), or, if that agent is busy in the team's work, it says "I'm in the middle of the numbers; give me a moment." in its own voice. Test in `test_meeting_golden.py`.
- 16:05 Self-review of the §5 change: Close now also silences a one-to-one answer running beside the team (test extended). Goldens: 23 tests (G1–G10 each under `always` and `cloud_only`; the G12 check `no_loops` runs inside each) plus the §5 test. Full suite 1822 passed. Then /code-review (low) on the final change set 757c9d7..HEAD: no findings.

## Previous session (M7g-2b, started 2026-12-04 03:04 UTC, branch `claude/sweet-bell-2u1i4m`)
Scope: brief `docs/design/M7G2_BRIEF.md` §M7g-2b items 1–6, plus F54. Tested with team approval ON (`cloud_only` with a key, as on the founder's PC) as well as `never`.
- [x] 1. Agents speak their own findings (1–2 sentences, own voice, numbers only from the engine); the Advisor chairs (R5: after "No", the Financial Analyst answers, not the Advisor)
- [x] 2. Moderation: one speaker at a time, interruptions to the Advisor first ("That's one for the Financial Analyst"), stay on topic after ~4 one-to-one turns or an off-topic turn
- [x] 3. One challenge round per decision (Devil's Advocate challenges, the owner replies once, the Advisor sums up)
- [x] 4. Closing the meeting (F50): phrases + Close meeting button, "still working" check, 2–3 sentence summary, memo or keep open, the team leaves
- [x] 5. Resume (F47 Continue the intros / From the beginning / by voice; F49 "As I was saying" or "Shall I finish the summary, or move on?")
- [x] 6. Fixes F38, F39, F41, F43
- [x] F54 `scripts/voice_scenarios.py` creates its log subfolder; scenarios for items 1–4
- [x] Wrap-up: full checks, self-review, HANDOVER, PR, CI
- [x] Fix round (founder re-test 4 Dec): F55, F56, F57, F58, each with a test of the founder's sequence (approval ON) and a rapid repeated-input test

### Progress log
- 03:04 Oriented; M7g-2a gate recorded; plan written.
- 03:15 Backend: meeting script (`app/voice/boardroom.py`), moderation, hand-over, focus, closing, resume; 40 tests in `tests/test_m7g2b.py` (policies `always` and `never`).
- 03:22 Frontend: Close meeting and the empty table, Continue the intros, F38, F39, F41, F43; 9 tests in `src/components/m7g2b.test.tsx`.
- 03:27 F54 and scenarios B1–B5 (team approval on).
- 03:35 Full checks green (backend 1751 passed, 1 skipped; vitest 149; Playwright 17; lint, tsc, build). Self-review: 3 findings (finish-or-move-on asked after closing; "no memo" read as memo; closed meeting not kept over F5), all fixed with tests.
- 03:50 PR #21 open. Windows CI: Continue the intros pressed right after Skip intro was ignored while the cut line wound down; it now waits up to 2 s for it.
- 09:20 Founder re-test (4 Dec): F55–F58 blocking. Fix round started on the same branch.
- 09:50 Fixed, with `backend/tests/test_m7g2b_retest.py` (29 tests, `always` and `cloud_only`) and 2 frontend tests: F55 a decision to agree is always planned as a decision (the intent model called "Can we open dubai office?" a finance question, which skipped the agreement); lower-case "dubai office" names its place; a talk request (said or a face tapped) pauses a pending proposal, which is proposed again when you are back with the Advisor; a new decision replaces a pending one; a paused proposal never runs. F56 while talking to one agent, that agent answers every question (its own earlier answer still going is replaced); "Advisor, …" goes to her. F57 memo, close and "keep it open" go to the Advisor, whoever you talk to. F58 one closing summary; more presses or close words are ignored; one reminder after 20 s of silence, then silence; the Close meeting button ignores presses for 15 s; Voice off pressed while the voice is starting no longer lets it start.

## Previous session (M7g-2a fix round, 2026-12-03 06:50 UTC, same branch; M7g-2b NOT started)
Founder re-test of 3 Dec: A3, A6, A7 pass; Meet the team no longer starts twice. Fixed, each with tests:
- [x] **F51** Home greeting not spoken: the greeting was sent while the browser was still asking for the mic (no socket yet) and was dropped. `VoiceClient.control` now queues it until the socket is ready (`lib/voice.ts`; `lib/voiceGreet.test.ts`).
- [x] **F52** Explore announced a team: the explore run's "Team: …" line set off the intros (and, with an approval policy, "This needs your approval"). An exploring lookup now says only "Let me check the numbers.", then the short answer and one question back (`manager._narrate`, kind `check`).
- [x] **F53** "Just the Financial Analyst" did not work: on the PC (`TEAM_APPROVAL=cloud_only` with a key, or `always`) the explore lookup itself waited for approval, so the session stayed busy and the decision was queued instead of proposed. Explore now runs on the local model and never waits for approval (`RunContext.lookup`); a decision said while a lookup still runs takes over (the lookup ends silently); a decision that waited in the queue is agreed like any other. Tests cover typed and spoken input with the approval policy on.
- [x] **F48** Play buttons all at once: there was no shared player. `lib/player.ts` is now the one player: a new Play stops what plays and cancels a sample still loading; the same Play again stops it (the button shows Stop); meeting speech and samples stop each other (`lib/player.test.ts`).
- [x] **Answer 1:** a decision asked while talking to one agent goes to the Advisor; that agent stays and is in her proposal: "Let's make this a proper discussion. The Financial Analyst stays; shall I add Market Scout?" ("No." keeps just that agent; `RunContext.include`).
- [x] **Answer 2:** a place adds Market Scout: to the explore lookup (behind the scenes) and to the proposed team; the founder can still drop it.
- Tests: backend 1710 passed, 1 skipped; ruff clean; vitest 139; lint, tsc, build clean; Playwright 17/17.

## Previous session (M7g-2a, started 2026-12-02 16:16 UTC, branch `claude/fervent-hawking-1y6uwi`)
Plan (brief `docs/design/M7G2_BRIEF.md` §M7g-2a only; M7g-2b not started):
- [x] Lane classifier: intent step (fact / explore / decision / talk_to) with labelled test sentences
- [x] Manager: explore = short answer + ONE question back; decision = restate in one line, propose the team with a few words each, "Anyone else, or fewer?", edits by voice or panel (the founder's choice wins), only then the team starts; "Let's take this to the boardroom"
- [x] Talk to one agent (F46): by name or tapping a face; only that agent, hello in its own voice, answers with its own prompt and tools
- [x] Natural speech (F37): no "Did you say …"; "Sorry, I missed that. Could you say it again?"; "Just to check: shall I stop the team?"; "The team has already finished, so there's nothing to stop."; rounded figures aloud
- [x] One voice at a time (F48); ask the name once (F44); reset_demo keeps profile.json and ai_model.json (F42); Join in restores the mic mode
- [x] Frontend: Home first (F45: the Advisor's face, Talk/typing talk to her on Home, move to Workspace when agreed); boardroom welcome line; team proposal panel
- [x] `scripts/voice_scenarios.py` for items 2, 3, 5, 6; tests with fakes
- [x] Wrap-up: full checks, self-review, HANDOVER, PR

### Progress log
- 16:16 Oriented; plan written.
- 16:20–16:45 Backend: intent step, `app/conversation/agree.py`, manager flows (explore, agree, talk to one), natural speech, F42, F44, F48, boardroom welcome; frontend Home (F45), proposal on Home, talk_to, Join in mode; voice scenarios A2, A3, A5, A6.
- 16:45–16:58 Full checks; GATE 2 self-review (`/code-review`): 5 findings, all fixed (see the PR). Backend 1700 passed, 1 skipped; vitest 133; Playwright 17/17; ruff, lint, tsc, build clean.

## Milestones
| # | Milestone | Status | Notes |
|---|---|---|---|
| M0 | Scaffold & foundations | DONE (merged, PR #2) | Backend `/api/health`, Northwind data, frontend shell, scripts, CI |
| M1 | Financial spine (DuckDB) | DONE (merged, PRs #3 + #4; Major gate ACCEPTED 2026-11-03) | |
| M2 | Vault & hybrid RAG | DONE (merged, PR #5; Light gate ACCEPTED 2026-11-03) | |
| M3a | LLM layer, agent framework & core agents | DONE (merged, PR #6; Medium gate ACCEPTED 2026-11-04) | |
| M3b | Specialist agents | DONE (merged, PR #7; Medium gate ACCEPTED 2026-11-05) | Plus the cloud layer and the conversation lane backend |
| M3c | Decision models (Laya / Jev) | DONE (merged, PR #8; Light gate ACCEPTED 2026-11-06) | Laya and Jev built against their documented APIs and tested with fakes, not measured; measuring them is deferred until after M5 |
| M4 | Canvas UI (first demoable build) | DONE (merged, PR #9; Major gate ACCEPTED 2026-11-08) | |
| M5 | Voice pipeline | DONE, awaiting Major gate (live check RM1–RM6) | All of PRD §8 for M5, measured on the founder's PC (see Current state). Fix rounds 2026-11-13: V7 and how the Advisor speaks; then R1–R8 (a filler never stops a team, one opening turn and silence, re-run of one agent, transcription). Round 3, 2026-11-14: S1–S5 (a stopped run is never spoken, each offer once, it waits after an offer, a change said mid-run, one telling per goal and memo). Round 4, 2026-11-15: T1–T5 ("Yes?" answers the offer, one change gets one offer and one card, no verification line when no team ran, code's trade-off). Round 5, 2026-11-15: U0–U5 (only a clear request starts a team, fillers do nothing, fuzzy re-run, greetings, one chip per metric) and the spoken reminder. Round 6, 2026-11-15: the scripted runner. Round 7, 2026-11-16: a change is always said aloud (it cuts off speech), the reminder after a finished run, the stage line, `FOUNDEROS_STAGE_DELAY_S`. Round 8, 2026-11-16: W1–W5 (a repeated change, the badge after a change, one offer after every decision answer, "leave it", re-run from the last decision team). Founder's numbers: first words p50 890 ms, metric answer p50 1738 ms |
| M6 | Windows packaging, polish & demo | DONE (merged, PR #12; Major gate ACCEPTED 2026-11-19; tagged `v1.0-local`) | **M6a** (merged, PR #11; PK1–PK8 pass): `run.bat`/`setup.bat` from a fresh clone, `scripts/download_models.py`, README fresh install, `docs/DEMO_SCRIPT.md`, `reset_demo.bat`, M5 carry-overs X1–X5 and Y1–Y3. **M6b** (2026-11-18): F resizable and foldable panels (remembered per viewer), G movable agent window, Kokoro on the GPU (metric answer p50 2.38 s → 1.66 s on this PC), a re-run with a change already in the answer re-runs only that agent |
| M7a | AI model settings | DONE (merged, PR #13; Medium gate 2026-11-26: AM1–AM7 pass, AM8 partly). Fix round 2 (F4–F8, F12) merged (PR #14). Fix round 3 (F4b, F7b, F8b, F12b, F13) merged (PR #15). Fix round 4 (F7c, F8c, F13b, F14–F17) on `claude/bold-tesla-cibyyq`, awaiting re-test AM-S1–AM-S8 | Settings → AI model card (8 presets, Test key with a 15 s limit, green chip, plain-English errors), Fernet keys per workspace, deep-work routing with Qwen fallback, `scripts/ensure_secret.py`, arm64 CI job, `docs/ARM64.md` |
| M7b | Decision Room UI redesign: Welcome screen and Glass Boardroom, desktop and phone | DONE (merged, PR #17; Major gate ACCEPTED 2026-12-02) | Brief `docs/design/M7B_DESIGN_BRIEF.md`. F8d, F19, F9, F18 fixed; Welcome (cream), Boardroom (navy glass, table, faces, options, live caption), phone layout at 390 px, Lite mode, model card polish |
| M7g-1 | The meeting comes alive: name and pronunciation, opening greeting, one-by-one intros, a voice per agent, Join in, face strip in the LIVE bar, F35, F40 | DONE (merged, PR #19; Medium gate PASSED 2026-12-02) | Brief `docs/design/M7G_BRIEF.md`. G3 partly (F44 → M7g-2a), G7 partly (F49 → M7g-2b) |
| M7g-2a | The conversation: start from Home (F45), explore → intent → agree the team, talk to one agent (F46), natural speech (F37), one voice at a time (F48), ask the name once (F44), reset_demo keeps profile and AI model (F42), Join in restores the mic mode | DONE (merged, PR #20; Medium gate PASSED 2026-12-03) | Brief `docs/design/M7G2_BRIEF.md` §M7g-2a. Medium gate. Checklist A1–A10 below |
| M7g-2b | The meeting: agents report their own findings, the Advisor moderates, one challenge round, closing the meeting (F50), resume (F47, F49), F38, F39, F41, F43, F54 | DONE (PR #21 open, AWAITING the Major gate) | Brief `docs/design/M7G2_BRIEF.md` §M7g-2b. Major gate; the Members Beta sign-off moves to after M7f |
| M7g-3 | Parked: richer agent-to-agent debate, short interjections, Quick/Thorough with time estimate, Geopolitical Analyst | PARKED (may move after the beta) | See "Parking lot" |
| M7c | Invite login and per-member encrypted workspaces | NOT STARTED | |
| M7d | Oracle Cloud Always Free Arm VM deploy behind Cloudflare HTTPS | NOT STARTED | |
| M7e | Data lifecycle: 30-day auto-delete, reminders day 23 and 29, Download/Delete, Decision Pack export and revive, India DPDP privacy and consent | NOT STARTED | |
| M7f | Onboarding: quick figures, Excel/CSV templates, Tally import, currency auto-detect and confirm | NOT STARTED | |
| M7h | Key ring & smart routing (after M7d): several keys with failover and Qwen last (F10), cost/quality routing within the privacy choice from a server model catalogue (F11), a weekly job proposing catalogue updates for the founder to approve (F11b) | NOT STARTED | Recorded 2026-11-26; gate tier to confirm (Medium proposed) |

## Review gates (every PR passes all four)
| # | Gate | Who | Pass condition |
|---|---|---|---|
| 1 | **CI** | GitHub Actions (from M0) | Backend tests, ruff, frontend lint/tsc/build, and the Windows backend job are all green |
| 2 | **Self-review** | The session | Own diff reviewed; no open high-severity findings; scope = this milestone only |
| 3 | **PR checklist** | The session, checked by the founder | Every section of the PR template is filled: DoD items, tests added, HANDOVER updated, no secrets |
| 4 | **Founder review** | Founder | Depends on the tier below. Merge the PR to pass |

**Tiers for gate 4:**
- **Light** (about 5 min): read the summary, run the short Windows checklist, merge.
- **Medium** (about 15 min): run the checklist and try the new feature by hand.
- **Major** (about 30 min): a full checklist and acceptance test on the Windows PC. Then write `ACCEPTED` (or the issues found) in the Gate log. **The next milestone cannot start until a Major gate is ACCEPTED.**

| Milestone | Tier |
|---|---|
| M0 Scaffold | Light |
| M1 Financial engine | **Major** (are the numbers right?) |
| M2 Vault & search | Light |
| M3a Agent framework | Medium (first run with real Ollama) |
| M3b Specialist agents | Medium |
| M3c Laya / Jev | Light |
| M4 Canvas UI | **Major** (first full demo) |
| M5 Voice | **Major** (latency and barge-in on the GPU) |
| M6 Packaging | **Major** (fresh install with `run.bat`) |
| M7a AI model settings | Medium |
| M7b Decision Room UI | **Major** |
| M7c Invite login, encrypted workspaces | Medium |
| M7d Oracle Arm deploy | Medium |
| M7e Data lifecycle, DPDP | Medium |
| M7f Onboarding | Medium |
| M7g-1 The meeting comes alive | Medium |
| M7g-2a The conversation | Medium |
| M7g-2b The meeting | **Major** |
| M7g-3 (parked) | to be set when scheduled |
| M7h Key ring & smart routing | Medium (proposed, founder to confirm) |
| Partial-milestone PRs and bug-fix PRs | Light |

## Current state (2026-12-04)
- **M7g-2b rebuilt to `docs/design/MEETING_SPEC.md` (branch `claude/sweet-bell-2u1i4m`, PR #21, awaiting the Major gate):**
  - **Floor control (§5)** is ONE state machine, `app/conversation/floor.py` (`Floor`, states ADVISOR, AGENT(x), ROUND, CLOSING, CLOSED), one per conversation session (`session.floor`). It owns who holds the floor, the pending proposal (paused or not, offer accepted or not), the meeting at the table, the drift count, the time box, the meeting's one approval and the no-loop memory. The old flags on `Session` are gone; `session.talking_to` is a read-only view of the floor. The voice asks `floor.guard` before every line: never the same line twice in a row, a word-for-word repeat of an earlier answer becomes "I covered that earlier: <recap>", no agent speaks once CLOSED.
  - **Role cards (§3)** in `app/agents/role_cards.json` (purpose, may / must not speak about, sources, how it reports, when it says "I don't know" and what it needs, `topics`, `order`), read at every agent turn into its system prompt (`role_cards.prompt_block`), and used for "whose question is it" (hand-over) and the findings order.
  - **Journey (§1):** a decision is restated with "Want a deeper look? I can have the team work on it."; only a clear yes proposes the team ("Anyone else, or fewer?"); agreed, the boardroom opens (ROUND). A talk request pauses it; a plain question is answered at once, then "Anyway, shall I bring in the team?"; a new decision replaces it.
  - **Charter (§2)** on screen (`CharterCard` in the boardroom; objective, one-way / two-way door, done when, time box as a guide, goals). Quick (~5 min) / Thorough (~15 min) from the Welcome toggle (sent over the voice socket as `depth`). Near 80% of the box, after a one-to-one answer, she offers once: "We're near our time. Shall we move to options, or keep deliberating?"; "keep going" means no limit and no second ask.
  - **Agenda (§4)**, code's words, each agent's lines its own: the charter in two sentences + "Sreedhar has this question. Let's hear from each of you."; findings in seat order (Librarian "what do we know?", Financial Analyst, Market Scout, others); "Now the challenge. Devil's Advocate?", the owning agent replies once, "Noted. That risk goes on the open points."; "The options." 2–4 with cost and runway effect, always "Wait, or do nothing"; pre-mortem (Thorough only, two agents' own risk sentences); "My recommendation is X, with low/medium/high confidence. Assumptions to confirm: …"; "Would you like to decide, ask more, or park it?" ("park it" keeps it open).
  - **Close (§5, §7):** while an agent is mid-point, "Close the meeting" pauses the speech and asks "Shall I let <agent> finish the point, or stop now?". Finish: that one line, then CLOSING; stop now: silence at once (a team still researching finishes quietly; nothing of it is said). CLOSING: one summary (found, leading option, still open), "Next: confirm the …: you; review in 30 days: me.", "Shall I write the memo, or keep this open for later?", one reminder after 20 s, then silence. Repeated presses are ignored. CLOSED: the agents leave the table.
  - **While the team works (§5):** a one-to-one question is answered at once by that agent, beside the team; an agent busy in the team's work says "I'm in the middle of the numbers; give me a moment.".
  - **No filler (F59):** no "On it." before a one-to-one answer or a decision's offer, no "Want me to go on?" after a one-to-one answer, no "Want me to go through the risks?" after the agenda's own question.
  - **Models and privacy (§9, F63):** one-to-one answers and explore lookups are no longer forced onto the local model; they follow the member's privacy setting like every agent turn, and never wait for an approval (the owner asked). The meeting's one approval is the agreement of its team.
  - **Seam for §8 (next session):** `Floor.snapshot()` (state, objective, depth, pending), `boardroom.Charter.as_dict()`, and the role cards' per-agent sections are what the decision record will store; nothing is written to the vault yet.
  - Tests: backend goldens `tests/test_meeting_golden.py` (G1–G10, G12; approval `always` and `cloud_only`), `tests/test_floor.py`; older suites moved to the spec (`test_m7g2b*.py`, `test_m7g2a.py`; they set `offer_deeper=False` to test the proposal step itself).
- **M7g-2b (branch `claude/sweet-bell-2u1i4m`, PR #21 open, awaiting the Major gate):**
  - **The meeting** (`app/voice/boardroom.py`, words and order in code): once an agreed team finishes, the Advisor says "Let's hear what the team found. Financial Analyst, you first." and each agent says 1–2 of its own sentences in its own voice (a sentence with a figure only if every figure is the engine's). Then one challenge round per topic: "Devil's Advocate, what would you challenge?", the challenge, "<owner>, your reply?", one reply; then she sums up ("To sum up: …"). `VOICE_MEETING=true` (VoiceConfig default false keeps the older voice tests on the old path).
  - **R5:** a single-metric question to an agent's area during a meeting is said by that agent (the Financial Analyst answers runway, not the Advisor).
  - **Moderation** (`ConversationManager._hand_over`, `_count_one_to_one`, `_on_topic`): a question clearly one agent's goes to her first: "That's one for the Financial Analyst." and that agent answers; after 4 one-to-one turns, or an off-topic turn, she says "Let's stay focused on the Dubai office. Anything else you'd like to ask the Financial Analyst before we move on?".
  - **Closing (F50):** "Let's end the discussion" / "Wrap up" / "Close the meeting" / the Close meeting button. Agents still working: "Market Scout is still working. Shall I stop and close with what we have?". Then a 2–3 sentence code summary and "Shall I write the memo, or keep this open for later?"; either way "Thank you, everyone." and the agents leave the table (`meetingClosed`); the decision stays open.
  - **Resume:** F47 Continue the intros (and a smaller From the beginning; by voice "introduce the rest of the team"); F49 after a Join in that changed the subject: "Shall I finish the summary, or move on?"; a plain question resumes "As I was saying, …".
  - **Fixes:** F38 figures never split (`figureClass`, auto-fit grid); F39 double-click a panel edge resets it even when the browser sends no dblclick; F41 Remove (with Undo) on the Matrix ranking, `DELETE /api/priorities/options/{name}`, coincident bubbles spread on a ring; F43 `/api/health` has `boot`, a tab reloads after a backend restart; F54 voice_scenarios creates its folders; scenarios B1–B5.
- **M7g-2a (branch `claude/fervent-hawking-1y6uwi`, PR open, awaiting the Medium gate):**
  - **Home first (F45):** Home shows the Advisor's face, her opening ("Good afternoon, Sreedhar. Would you like to meet the team, or shall we get started on a decision?") and her last words; typing (button **Ask**) or tapping her face talks to her on Home. Nothing jumps to Workspace on a question any more (the old auto-move in `App.tsx` is gone).
  - **Intent step** (`app/conversation/classifier.py` `intent_of`, rules only, so it answers at once): talk_to → decision → explore → None (a fact, as before). Labelled sentences in `tests/test_m7g2a.py`.
  - **Explore** ("What's the situation in Dubai?"): Financial Analyst and Librarian only (knowledge plan, no team), a short answer, then ONE question back ("Is there something you're weighing up in Dubai, or are you keeping an eye on it for now?").
  - **Decide and agree** (`app/conversation/agree.py`): "I'm thinking of a small office" is restated in one line ("So the question is whether to open a small office in Dubai. That's worth a proper discussion."), the team is proposed with a few words each, "Anyone else, or fewer?". The founder answers by voice or text ("go ahead", "just the Financial Analyst", "add the Prioritiser", "drop Market Scout", "hold it") or on the panel; their choice wins, even a team of one. Then "Let's take this to the boardroom." and the boardroom opens. Built on the orchestrator's approval wait (`RunContext.agree`), behind `CONVERSATION_AGREE_TEAM` (default true).
  - **Talk to one agent (F46):** "I just want to speak to the Financial Analyst" or tapping its face: "Sure, here's the Financial Analyst.", then the agent says hello in its own role and voice (`voices.json` `open`), and answers what is asked next with its own prompt and tools (a solo run; the Advisor does not rewrite it; the Verifier still checks it). "Talk to the Advisor" or her face brings her back; a decision question also goes back to the team.
  - **Natural speech (F37):** no "Did you say …? Say yes" read-back (`VOICE_READ_BACK=false`); "Sorry, I missed that. Could you say it again?"; "Just to check: shall I stop the team?"; "The team has already finished, so there's nothing to stop."; costs with no zero part ("US$40 a month", not "US$0 up front and US$40 a month").
  - **F48** Meet the team never starts a second intro over one that plays. **F44** while she waits for the name, speech or Join in counts as the name. **F42** `reset_demo` keeps `profile.json` and `ai_model.json`. **Join in** returns to the mic mode the founder had (push-to-talk stays push-to-talk). Boardroom welcome: "Welcome to the boardroom, Sreedhar. What shall we look at?".
  - Tests (2026-12-02): backend `pytest -q` 1700 passed, 1 skipped (`tests/test_m7g2a.py` 52, all fakes); ruff clean; frontend lint, tsc, build clean; vitest 133 (`m7g2a.test.tsx`); Playwright 17/17. `scripts/voice_scenarios.py` A6, A2, A3, A5 added (need Ollama: run them on Windows).
- **M7g-1 (merged, PR #19, Medium gate PASSED):**
  - **You** (Settings, top): first name, optional "Say it as", Play (the Advisor says "Hello, <say it as>."), Save name. Stored in `data/<workspace>/profile.json` (`app/profile.py`, `/api/profile`), not a secret. Speech uses "say it as", text the spelling; a line uses the name at most once.
  - **Opening:** an empty Boardroom shows only the Advisor and her greeting ("Good afternoon, Sreedhar. Would you like to meet the team, or shall we get started on a decision?", the browser's local hour, `/api/profile/opening`); with voice on she says it, once per conversation. No name stored: she asks once ("What should I call you?", then "Did I say it right, …?"; "no" → "How do you say it?") and saves it (`app/voice/meeting.py`).
  - **Intros:** when the planner picks a team, faces join one by one; the Advisor says one line per agent and the agent says its own line in its own voice; after the first time in a workspace an agent says only "<Name> here." (`profile.json` `introduced`). Skip intro and Meet the team again in the LIVE bar; "meet the team" also by voice. Intros are narration: the work never waits, and a ready answer drops what is left. `VOICE_INTROS=false` restores the single R4 opening line.
  - **A voice per agent:** `backend/app/voice/voices.json` (data, not agent logic; Advisor af_heart; US/UK, female/male, all different), `cast.py`; every line carries its speaker, the TTS gets that voice, the caption names the speaker. Settings → Look & voice lists each advisor with Play (`/api/voices`, `/api/voice/sample`).
  - **Join in:** ✋ Join in in the LIVE bar, Space while someone speaks (Boardroom only), or "Excuse me" / "I have a point" / "Can I add something?" / "One moment". The line stops, the Advisor says "Yes, Sreedhar, go ahead.", the mic opens (hands-free), the member is answered (by the lane, as before), then "As I was saying, …" with the cut line and the rest. With nothing said for 8 s it carries on by itself. Never stops research or numbers.
  - **Skip and stop:** the stop under the speaking face, or Esc, skips that line only (`skip`). A bare spoken "stop"/"quiet" stops the speech only (note on screen: "Say “stop the team” to stop the work."). Spoken "stop the team" or "cancel" stops the work at once. Typed "stop" in the box still stops at once (unchanged).
  - **LIVE bar:** now also on the phone; the team's faces as a small strip, the speaker highlighted. **F35** workspace chip removed. **F40** Space never touches the mic outside the Boardroom.
  - Tests (2026-12-02): backend `pytest -q` 1648 passed, 1 skipped (`tests/test_m7g1.py` 48, all fakes); ruff clean; frontend lint, tsc, build clean, vitest 128 (`m7g1.test.tsx`, `lib/voiceKeys.test.tsx`); Playwright 17/17. Screenshots `docs/design/screens/m7g1/`. Real-voice scenarios on the PC: `python scripts/voice_scenarios.py --only G1 J1 J2 K1 H1 --spoken`.
  - Not yet (M7g-2): talking to an agent by name (agents other than the Advisor answer), Quick/Thorough, Geopolitical Analyst, conversational tone (F37).
- **v1 (M0–M6)** is ACCEPTED and tagged `v1.0-local`: native Windows 11 app (`setup.bat`, `run.bat`, `reset_demo.bat`), FastAPI backend, Vite/React frontend, Ollama (qwen3:8b) local LLM, Qdrant vault search, Whisper/Kokoro voice.
- **Financial spine (M1):** DuckDB routines compute every figure with a `Lineage` (no LLM arithmetic); runway, burn, MRR, margin, scenarios and Monte Carlo.
- **Vault and search (M2):** Markdown vault per workspace, hybrid RAG with citations; decision memos live in `vault/decisions/`.
- **Agents (M3a–M3c):** planner picks a team of 2–8 agents per question (Financial Analyst, Market Scout, Librarian, People & Ops, Revenue & Customer, Regulatory & Tax, Prioritiser, Perspective Lens, Devil's Advocate, Memo Writer), Verifier checks claims against sources, decision frame and cost model in code, Laya/Jev decision models behind fakes.
- **Canvas and voice (M4–M5):** conversation lane (changes, queued questions, stop), full-duplex or push-to-talk voice with barge-in, latency metrics.
- **M6:** packaging, demo script, resizable/foldable panels, movable agent window, Kokoro on the GPU.
- **M7a (merged):** Settings → AI model card (8 presets, Test key, Fernet-encrypted keys per workspace), deep-work routing with Qwen fallback, cost cap and spend report, slow-agent offer, arm64 CI job.
- **M7b (PR #17, open, Major gate in progress):**
  - Look: tokens in `frontend/src/index.css`; two themes on `<html data-theme>`: Light (cream) and Dark (navy), toggle in the top bar, per viewer, first visit follows the system (`lib/theme.ts`). Fonts self-hosted (Instrument Serif, Inter, JetBrains Mono). Design system: `docs/design/DESIGN.md` (read before any UI change).
  - Routes: Home `#/` = Welcome (also the logo); Workspace `#/boardroom` = Boardroom; Activity, Decisions (memo + Prioritisation Matrix), Data, Vault, Settings.
  - Welcome: headline, question box, Quick/Thorough toggle (visual until M7g), How it works, Meet your team, today's numbers; an open decision is offered in one line ("Continue it?").
  - Boardroom: oval table with the topic (only real decision questions set it, F28), one seat per chosen agent with its colour and name tag, Options so far (resizable, foldable), LIVE bar; centre minimum 560 px with a phone-style stage when narrow; "Focus on the team".
  - Voice: lives in `VoiceProvider` (pages never reset it, F9); tap a face to talk; Stop/Esc/speaking over only stop the speech (`hush`), never the team; Space hold to talk, M mute; voice status docked in the top bar on other pages.
  - Answers: 3 sentences on screen, the rest under "Full answer" and in the memo (F23). Figures never truncated (F20). One plain system status in the top bar; details in Settings → System (F21).
  - Memos: one per open decision with earlier versions in `data/<workspace>/memo_versions/` (F18). Slow-agent offer and 429 fallback shown (F8d, F19).
- **Tests:** backend `pytest -q` 1600 passed, 1 skipped; frontend vitest 119; Playwright 17 specs (`e2e/`), incl. `m7b-gate.spec.ts`, `m7b-themes.spec.ts`. `PW_CHROMIUM_PATH` points Playwright at a sandbox's own Chromium.
- **Screenshots:** `docs/design/screens/m7b/`, `m7b-gate/`, `m7b-themes/` (Light and Dark, 1440 and 390 px).
- **Known limits:** Quick/Thorough does nothing yet (M7g); tapping a face does not route the question to that agent yet (M7g); Reject is on screen only; a spoken or typed "stop" still stops the team (accepted in M5/M6); phones need HTTPS for the mic (M7d).

## Founder feedback (open items only; resolved history in the archive)
### [M7b] Verified
- **F22** verified (MC1 passed 2026-11-28; M7b Major gate ACCEPTED 2026-12-02).

### New (2026-12-02), with target milestone
- **F35.** Remove the "Workspace default" chip from the top bar. → **M7g-1**
- **F36.** The header fits on one row at 390 px, also with large phone fonts. → **M7c**
- **F37.** Conversational tone: the short answer sounds like a person talking (no "$0.00 up front", no run-on sentences, rounded figures when spoken, exact on screen); ask back only about something the founder can decide; reword "Did you say … Say yes to look into it". → **M7g-2a**
- **F38.** Option-card figures never split inside a number (step down a size or wrap the whole figure). → **M7g-2b**
- **F39.** Double-click a panel edge resets its size. → **M7g-2b**
- **F40.** Space never touches the mic outside the Boardroom; on memo pages it scrolls. → **M7g-1**
- **F41.** Remove an entry from the Prioritisation Matrix; unscored bubbles never hide each other. → **M7g-2b**

### New from the founder (4 Dec, afternoon): covered by MEETING_SPEC, built in the rebuild
- **F59** filler lines ("On it", "Want me to go on?") → removed (§5). Checklist G5.
- **F60** wrong voice → every line through the one player in its speaker's voice; G12 checks it. Checklist G3, G5.
- **F61** wrong agent after a switch → the floor switches at once. Checklist G6.
- **F62** Close not stopping → "finish or stop now?", silence at once, one summary. Checklist G10.
- **F63** one-to-one locked to local → follows the privacy setting (§9). Checklist G5.

### New from the M7g-2b re-test (2026-12-04): fixed in the fix round, to re-test (R1–R4 below)
- **F55.** Overlapping requests: a talk request during the proposal; later the team ran without agreement. → fixed, re-test R1
- **F56.** The Advisor barged into a one-to-one ("You're asking for the Market Scout, but there are no findings…"). → fixed, re-test R2
- **F57.** Memo, close, stop and "keep it open" went to the agent being talked to. → fixed, re-test R3
- **F58.** Closing looped: the summary repeated on every Close press. → fixed, re-test R4

### New from the M7g-2a gate (2026-12-03), with target milestone
- **F54.** `scripts/voice_scenarios.py` fails when its log subfolder does not exist; it must create it. → **M7g-2b**
- **A8 re-check.** The name asked once (second half of A8) was not confirmed; re-check in the M7g-2b checklist. → **M7g-2b**

### New from the M7g-1 gate (2026-12-02), with target milestone
- **F42.** reset_demo keeps profile.json and ai_model.json, like ui_settings.json. → **M7g-2a**
- **F43.** After a backend restart an open tab reloads the meeting instead of showing the old one. → **M7g-2b**
- **F44.** Ask the name once: "What should I call you?" → "Did I say it right?" → "How do you say it?" works; while she waits for the name, an answer never counts as Join in (G3 partly). → **M7g-2a**
- **F45.** Start from Home: the Advisor's face is on Home and "Talk" or typing talks to her there; an agreed discussion moves to Workspace with her seated. → **M7g-2a**
- **F46.** Talk to one agent: by name or tapping a face, only that agent joins, in its own voice and role. → **M7g-2a**
- **F47.** After Skip intro: "Continue the intros" (a smaller "From the beginning"); by voice "introduce the rest of the team" / "introduce the whole team again". → **M7g-2b**
- **F48.** One voice at a time: a second Play stops the first, the same Play again stops it, "Meet the team" never starts a second copy. → **M7g-2a**
- **F49.** After a Join in she resumes "As I was saying, …"; if the subject changed: "Shall I finish the summary, or move on?" (G7 partly). → **M7g-2b**
- **F50.** Closing the meeting: "Let's end the discussion" / "Wrap up" / Close meeting; a 2–3 sentence summary, memo or keep open, the agents leave. → **M7g-2b**

## Parking lot
Once a brief is locked, new founder ideas go here unless they block the gate.
- (M7g-3) Richer multi-turn agent-to-agent debate.
- (M7g-3) Short interjections.
- (M7g-3) Quick/Thorough with a time estimate.
- (M7g-3) Geopolitical Analyst.

## Decisions made in the rebuild (MEETING_SPEC, 2026-12-04 afternoon)
- **The spec wins** over the earlier M7g-2b rules where they differ: the "still working, shall I stop?" close question is gone (research finishes quietly); "To sum up" is replaced by the options, the recommendation and the decide question; a plain question during a proposal is answered now (was queued, RW6); one-to-one is no longer forced local.
- **Drift (§6)** counts one-to-one turns *off the charter* (no shared word with the objective); the fourth brings one focus line (G7). Turns on the objective never count. An off-topic *exploring* question to the Advisor still brings the focus line at once, as before.
- **"Finish or stop now?"** is asked about the line the owner is *hearing* (audio plays behind the lines being made). If that line is the Advisor's own, she simply stops and closes. A turn that is not an answer puts the paused lines back.
- **The offer step** keeps the planner's work: the run is planned at once and waits; only the narration differs ("Want a deeper look?" first). Nothing is spawned before the team is agreed.
- **Confidence** is code's: unverified figures → low; open assumptions → medium; else high.
- **Next actions** (§7) are code's: confirm the first assumption (you), check unverified figures (you), review in 30 days (me); at most three.
- **Explore** still uses the Financial Analyst and the Librarian (and Market Scout for a place), now on the member's privacy setting.
- **Self-review fixes:** "I covered that earlier" applies only to a question asked again of one agent (one-to-one answers), within one meeting; a restarted summary or a new meeting reports in full. The time-box offer comes only after a one-to-one answer, never when the meeting's own research finishes. "Anyway, shall I bring in the team?" is said after the aside's answer. "Stop now" must be a short reply ("What do we know now?" is a question).
- **Privacy (§9, settled by the spec):** a one-to-one question or exploring lookup follows the privacy setting (cloud where allowed) with no approval card of its own; the meeting's one approval is the agreement of its team ("at most one approval per meeting").

## Decisions made this session (M7g-2b, 2026-12-04)
- **F55 scope:** while a team waits for your yes, a new decision replaces it, and a talk request (said, or a face tapped) pauses it ("I'll hold the decision until you're back with me."). Back with the Advisor ("Back to the Advisor", or a decision), it is proposed again and waits for a yes. A plain question asked during the proposal is still queued as before (founder rule RW6, kept by the e2e test); it never agrees the team.
- **F56:** while you talk to one agent, it answers everything except a decision, a stop, a meeting command, or a turn that starts with "Advisor". A question over its unfinished answer replaces that answer. While a whole team is still working, a question still goes to the Advisor (left as it was; see Open questions).
- **F58:** after the closing question, any turn that is not memo or keep leaves it open, and close words or presses are ignored until the next meeting. One reminder after `close_remind_s` (20 s) of silence; none after you speak.
- **One-to-one questions run locally** (talk to one, hand-over): like the exploring lookup (F53) they are not a team, so they run on the local model and never wait for an approval. With `TEAM_APPROVAL=always` (or `cloud_only` and a cloud model) each one waited before.
- **The meeting is only for a team agreed at the table** (`RunContext.agree`): hand-over and focus apply then, never to an old-style run.
- **One challenge round per decision topic per voice session**; a reused or solo run has no meeting.
- **The meeting is code, not the LLM:** sentences come from the agents' own outputs; a sentence with a figure is dropped unless the verifier finds every figure in the engine's facts.
- **The Close meeting button sends the words "Close the meeting."** (aloud when voice is on, typed otherwise), so button and voice take the same path.
- **F43:** the backend's boot id changes on each start; a tab that sees a new one drops the saved conversation and reloads (the vault, memos and the Matrix are on disk and stay).
- **"No memo" / "Don't write it"** at closing means keep it open.

## Decisions made in the fix round (M7g-2a, 2026-12-03)
- **Founder answer 1:** while talking to one agent, a decision goes to the Advisor (she chairs a decision); that agent stays at the table and is in her proposed team.
- **Founder answer 2:** a place brings Market Scout too, in explore and in the proposal; the founder can remove anyone.
- **Explore is a local lookup:** its agents run on the local model, so it never needs an approval and nothing leaves the PC (F53).
- **One player:** a sample started while the meeting speaks hushes the meeting's speech (like Stop), never the team's work (F48).

## Decisions made this session (M7g-2a, 2026-12-02)
- **Agree the team = the approval wait.** A decision's team is proposed and waits, whatever `TEAM_APPROVAL` says, until the founder agrees by voice, text or the panel (`RunContext.agree`). Off with `CONVERSATION_AGREE_TEAM=false` (the old behaviour: the team starts at once unless the policy asks).
- **Explore** uses the Financial Analyst and the Librarian on a knowledge plan (data and vault, no full team), then one question back.
- **Talk to one** is a solo run: that agent alone, its own prompt and tools, its answer said as itself (the Verifier still checks figures). If its answer fails, the Advisor answers in her own voice.
- **Read-back off** (`VOICE_READ_BACK=false` in the app; the M5 voice tests keep it on through `VoiceConfig.read_back`). `VOICE_CONFIRM_BELOW` stays 0.45.
- **Costs aloud and in the frame** leave out a zero part (`cost_phrase`); the option card line on screen keeps "up front" (the eval reads it).
- **Moving to the boardroom** happens only when the team is agreed on Home; approving from the Activity panel keeps the founder there.
- "I'm thinking of …" is a decision only when it names something one decides on (an office, hiring, a price, …), so "I'm looking at the dashboard" is not.

## Decisions made earlier (M7g-1, 2026-12-02)
- **Join in on the phone** (was an open question from M7g-1): answered by brief M7g-2a item 8 (founder, 2 Dec). After the answer, Join in returns to the mic mode the founder had before (push-to-talk stays push-to-talk).
- **A bare "stop" while the voice is speaking** (was an open question since M7b): answered by brief item 5. A bare spoken "stop" or "quiet" stops the speech only; only "stop the team" or "cancel" stops the work (spoken: at once, no "Stop the team?" question). Other spoken stop words ("stop it", "hold on") still ask "Stop the team? Say yes to stop." first, and a typed "stop" still stops at once, as decided in M5/M6.
- The stop under the speaking face and Esc **skip the current line** (brief item 5); "hush" (all speech) stays for a bare "stop" and quiet mode.
- Intros sit behind `VOICE_INTROS` (default true). The M5–M7b voice tests run with it off, so they keep testing the R4 summary path; `tests/test_m7g1.py` covers the intros.
- The voices: Advisor af_heart; Financial Analyst bm_george, Market Scout am_fenrir, Librarian bf_emma, People & Ops af_bella, Revenue & Customer am_puck, Regulatory & Tax bm_lewis, Prioritiser af_nicole, Perspective Lens bf_isabella, Devil's Advocate am_onyx, Memo Writer bf_alice (`voices.json`; change there).
- Join in resumes the whole cut line (prefixed "As I was saying, "), not the exact word it stopped on.

## Open questions for founder
- **(§8 seam)** The decision record will live in the vault per workspace; confirm the folder name (`vault/<workspace>/decisions/<topic>/record.md` proposed).
- **(F8) Answering the slow-agent offer by voice.** The offer is spoken, but the answer is by button only ("Continue on Qwen on our server" / "Keep waiting"). Saying "continue on Qwen" would need a new turn type in the lane's classifier; worth it in M7b with the Boardroom, or now?
- **(F12) "Cost nothing" aloud.** An all-Qwen decision shows "This decision cost nothing…" but does not say it, so the spoken flow stays short. Say if you want it spoken too.
- **(M7h) Gate tier.** Recorded as Medium (proposed). Confirm.
- **(M7a) Approval after a verified key.** With the default `TEAM_APPROVAL=cloud_only`, verifying a key makes every decision team with a cloud agent wait for approval. For members in M7c: keep asking (safer, one click) or default to Never (smoother)? Recommendation: keep `cloud_only` and show the approval inline in the M7b Boardroom.
- **(M7a) Prices for members' models.** A model with no known price is counted at $15/$75 per million tokens so the cap still protects the member, which overstates cheap models (Groq, OpenRouter). Should M7f/M7c let members type the price, or should we keep a fuller price table?

## Next steps (2026-12-04)
1. **M7g-2b** (Major gate): founder runs "Windows verification checklist (M7g-2b rebuild)" below (G1–G10), then merges PR #21 or sends findings.
2. **Next session: MEETING_SPEC §8 and G11** (memory across days): one decision record per decision in the vault (charter from `Charter.as_dict()`, agenda state from `Floor.snapshot()`, findings, challenge and reply, options, decision, open points, actions, transcript summary); each agent's own section (found with sources and date, still missing), read before it works so it does only the new part; cross-day recap ("Last time we leaned towards …"). Seams: `session.floor`, `boardroom.charter`, `role_cards`.
3. **M7c** (invite login, per-member workspaces), then M7d, M7e, M7f; F36 goes with M7c.

## Windows verification checklist (M7g-2b rebuild, Major gate, about 35 minutes)
Team approval stays ON as on your PC (`TEAM_APPROVAL=cloud_only` with your key). One voice at a time throughout; every line in its speaker's own voice (G12: no line twice in a row, no wrong voice, all through).
**Clean start**
1. Close every FounderOS tab. Stop `run.bat` (Ctrl+C). Then `git pull`, `python scripts/reset_demo.py`, start `run.bat` again, and open Edge **InPrivate** at the app. Expected: **Home** with the Advisor's face and her opening. On Welcome, the toggle reads **Quick · ~5 min** / **Thorough · ~15 min**; leave **Quick**.
**The golden conversations**
- **G1 Explore.** Say "What's the situation in Dubai?". Expected: a short answer, then ONE question back ("Is there something you're weighing up in Dubai, …?"). No team is mentioned, no approval appears.
- **G2 Intent → offer.** Say "I'm thinking of a small office". Expected: "So the question is whether to open a small office in Dubai. That's worth a proper discussion. Want a deeper look? I can have the team work on it." (no "On it." before it). Nothing runs. Say "yes". Expected: the team with a few words each, "Anyone else, or fewer?". Say "That's fine". Expected: "Let's take this to the boardroom.", the boardroom opens and the members are introduced one by one.
- **G3 Full agenda.** Let it run. Expected, in order: the **Meeting charter** card on screen (objective, one-way door, done when, Quick about 5 minutes, a guide never a limit); "Our objective: … Sreedhar has this question. Let's hear from each of you."; "Librarian, what do we know?" and each agent 1–2 sentences **in its own voice**; "Now the challenge. Devil's Advocate?", the challenge, "<agent>, your reply?", one reply, "Noted. That risk goes on the open points."; "The options. … Wait, or do nothing: no new cost, runway unchanged." (each with cost and runway); "My recommendation is …, with medium confidence. Assumptions to confirm: …"; "Would you like to decide, ask more, or park it?" and nothing after it. Say "Let's park it". Expected: "Okay, I'll keep it open. … Thank you, everyone." and the agents leave. (Optional: switch Welcome to **Thorough** and repeat: a "Pre-mortem: imagine it failed in a year. Why?" with two agents' lines comes before the recommendation.)
- **G4 Your bug of 3 Dec.** Type "Can we open dubai office?" and, while she is still saying the offer, say "Can I speak to Market Scout?". Expected: "Sure, here's Market Scout. I'll hold the decision until you're back with me." and Market Scout greets you. Ask "What's the situation in Dubai?": **Market Scout** answers, not the Advisor; no team works (Activity panel). Say "Back to the Advisor". Expected: "Sure, I'm back." then "Anyway, shall I bring in the team?"; nothing runs until you say yes.
- **G5 One-to-one.** Tap Market Scout's face. Ask three questions in a row ("What's the situation in Dubai?", "Who are our rivals there?", "Are rents going up there?"). Expected: all three answered by Market Scout in her voice; no Advisor line, no "On it", no "Want me to go on?"; no approval card. With your key and `cloud_only`, she may use the cloud (F63; Settings → AI model decides).
- **G5b While the team works (§5).** Agree a new decision and, while the Activity panel shows the team working, tap Market Scout and ask "Who are our rivals there?". Expected: Market Scout answers at once while the team carries on. Tap the Financial Analyst while he is still working and ask "What are you finding?": "I'm in the middle of the numbers; give me a moment." in his voice.
- **G6 Switch (F61).** While talking to Market Scout say "Can I speak to the Financial Analyst?", then ask "How does our cash look this quarter?". Expected: the **Financial Analyst** greets you and answers.
- **G7 Drift.** In an open meeting (after G3 or a new one, before closing), tap Market Scout and ask four off-topic questions ("What's the weather like?", "Who won the football?", "Where should I go on holiday?", "Any good films?"). Expected after the fourth: ONE line from the Advisor: "Let's stay focused on … Anything else you'd like to ask the Market Scout before we move on?".
- **G8 Join in during findings.** Start a new agreed meeting; while an agent reports its findings press **✋ Join in**, wait for "Yes, Sreedhar, go ahead.", and ask "What is our runway?". Expected: "That's one for the Financial Analyst." and he answers in his voice, then "As I was saying, …" and the agenda carries on to "Would you like to decide, ask more, or park it?" (never "Shall I finish the summary, or move on?").
- **G9 Commands (F57).** After a meeting, tap the Devil's Advocate, ask "What worries you most?", then say "Create the memo". Expected: the **Advisor**: "Writing the memo…"; the Devil's Advocate does not answer.
- **G10 Close mid-speech (F58, F62).** In a new agreed meeting, while an agent is speaking press **Close meeting** (or say "Close the meeting"). Expected: the speech pauses and she asks "Shall I let the <agent> finish the point, or stop now?". Say "stop now". Expected: silence at once (no more agenda lines), then ONE summary ("The team found that …", "The leading option is …", what is still open, "Next: …: you; review in 30 days: me.") and "Shall I write the memo, or keep this open for later?". Press Close meeting five more times: nothing new is said. Stay silent: after about 20 s one "Memo, or keep it open for later?", then silence. (Also try "Let them finish" instead: that one point ends, then the summary.)
**Fixes (carried from the first M7g-2b checklist)**
11. F38: on a narrow window the option-card figures never break inside a number (they shrink or move to a new row whole).
12. F39: double-click a panel edge (left and right): it snaps back to its default width.
13. F41: Matrix: add two entries without scores: both bubbles are visible apart. Press **Remove** on one: "Removed X. Undo"; Undo brings it back. Remove the last entry: it goes.
14. F43: with the boardroom open, stop and restart `run.bat`. Expected: within a few seconds the tab reloads and starts fresh (no old meeting).
**A8 name flow re-check**
15. Stop `run.bat`, delete `data\default\profile.json`, start again, open Home InPrivate. Expected: "What should I call you?" once. Press ✋ Join in, say your name. Expected: she greets you by it; reload: she does not ask again.
**Scenarios (optional, about 5 minutes)**
16. `python scripts/voice_scenarios.py --only B1 B2 B3 B4 B5`. Expected: the log folder is created and all five pass.

## Re-test after the fix round (M7g-2a, 3 Dec, about 15 minutes)
Clean start as below (close every tab, stop `run.bat`, `git pull`, `.\reset_demo.bat`, `.\run.bat`, new InPrivate window), start from **Home**.
- **R1 (F51).** Tap the Advisor's face on Home and allow the mic. **Expect** she says once, aloud: "Good morning, Shreedhar. Would you like to meet the team, or shall we get started on a decision?" (afternoon/evening by your clock).
- **R2 (F52).** Type "What's the situation in Dubai?" and press **Ask**. **Expect** at most "Let me check the numbers.", then a short answer and ONE question back ("Is there something you're weighing up in Dubai, …?"); no mention of a team, no introductions; you stay on Home.
- **R3 (F53).** Then say "I'm thinking of a small office" (also try it while she is still answering R2). **Expect** the proposal ("… Anyone else, or fewer?", Market Scout among them) and the box "The proposed team: anyone else, or fewer?". Say "Just the Financial Analyst". **Expect** "Just the Financial Analyst, then. Let's take this to the boardroom." and the Boardroom opens by itself with only the Financial Analyst at work. Repeat R2–R3 **typing** "Just the Financial Analyst" in the box.
- **R4 (F48).** Settings → Look & voice: click several **Play** buttons quickly. **Expect** only the last one speaks; the playing button reads **Stop**, and pressing it stops it. Start a meeting line (e.g. tap her face on Home), then press a Play: the meeting voice stops and only the sample is heard.
- **R5 (answer 1).** Say "I just want to speak to the Financial Analyst", then "Should we open an office in Dubai?". **Expect** "Let's make this a proper discussion. The Financial Analyst stays; shall I add Market Scout?" (maybe more names). "Yes" keeps everyone; "No" keeps just the Financial Analyst.
- **R6 (answer 2).** In R3 the proposal includes Market Scout; say "drop Market Scout": **expect** the team without it.
- Still untested from the first run: **A5** (boardroom welcome), **A8** (the name asked once: the second half of A8), **A9** (Join in keeps push-to-talk), **A10** (scenarios script) below.

## Windows verification checklist (M7g-2a, Medium gate, about 20 minutes)
**Clean start (do this first):** close every FounderOS tab; stop `run.bat` (Ctrl+C in its window); `git pull`; run `.\reset_demo.bat` (it now keeps your name and AI model, F42); start `.\run.bat`; open a **new InPrivate window** in Edge at the app's address. Sample data, a headset if you have one. **Start from Home** (the logo), not Workspace.
- **A1. Home first (F45).** **Expect** Home to show the Advisor's face and her line "Good <morning/afternoon/evening>, Sreedhar. Would you like to meet the team, or shall we get started on a decision?". Tap her face: the mic turns on and she says it aloud. Nothing moves to Workspace by itself.
- **A2. Explore.** Say (or type in the box and press **Ask**) "What's the situation in Dubai?". **Expect** a short answer from the numbers and notes (no team of five), on Home, then ONE question back: "Is there something you're weighing up in Dubai, or are you keeping an eye on it for now?".
- **A3. Decide and agree.** Say "I'm thinking of a small office". **Expect** "So the question is whether to open a small office in Dubai. That's worth a proper discussion.", then the team with a few words each ("I'd bring in the Financial Analyst for the numbers, …") and "Anyone else, or fewer?". The panel on Home reads "The proposed team: anyone else, or fewer?". Nothing runs yet.
- **A4. Your choice wins.** Say "Just the Financial Analyst". **Expect** "Just the Financial Analyst, then. Let's take this to the boardroom." and the Boardroom opens with only the Financial Analyst at work. (Repeat A3 and instead take an agent off on the panel and press **Approve and run**: the Boardroom opens with that team. Say "hold it": "Okay, I'll hold the team back…".)
- **A5. Boardroom welcome.** Fresh start again (clean start above), open **Workspace** directly: **expect** "Welcome to the boardroom, Sreedhar. What shall we look at?".
- **A6. Talk to one (F46).** Say "I just want to speak to the Financial Analyst". **Expect** the Advisor: "Sure, here's the Financial Analyst.", then the Financial Analyst in **his own voice**: "Financial Analyst here. Which numbers shall we look at?". Ask "What is our runway?": he answers, in his voice. Say "I want to speak to Devil's Advocate": "Devil's Advocate here. What would you like me to challenge?". Tap a face in the Boardroom: the same, for that agent. Say "I want to talk to the Advisor": "Sure, I'm back. What shall we look at?".
- **A7. Natural speech (F37).** Mumble something short: **expect** "Sorry, I missed that. Could you say it again?" (never "Did you say …? Say yes"). During a run say "stop the team": "Just to check: shall I stop the team?". Type "stop" when nothing runs: "The team has already finished, so there's nothing to stop.". A cost is said without a zero part ("US$40 a month").
- **A8. One voice, the name once (F48, F44).** Press **Meet the team again** twice quickly: **expect** one introduction, never two voices at once. Delete `data\default\profile.json`, clean start, tap her face: "What should I call you?"; press ✋ **Join in** while she asks, then say "Sreedhar": **expect** it is taken as your name (asked once only).
- **A9. Join in keeps your mic mode.** Switch to push-to-talk, press ✋ **Join in** during a summary, ask a question: after her answer **expect** the mic back on push-to-talk.
- **A10. Scenarios script (Ollama running).** From the repo folder: `.venv\Scripts\python scripts\voice_scenarios.py --only A6 A2 A3 A5`. **Expect** each PASS in the report it prints the path of.

## Windows verification checklist (M7g-1, PASSED 2026-12-02; kept for reference)
Edge on the PC, `git pull`, `.\run.bat`, sample data, a headset if you have one. Screenshots: `docs/design/screens/m7g1/`.
- **G1. Your name (Settings).** Click the gear (Settings) at the top right. In the first card, **You**: in **First name** type `Sreedhar`; in **Say it as (optional)** type `Shreedhar`; press **Save name** (expect "Saved."); press **Play**: **expect** the Advisor's voice saying "Hello, Shreedhar." (F5 keeps both fields.)
- **G2. The opening.** Open **Workspace** with no decision open (fresh start: `.\reset_demo.bat`, or a new InPrivate window after reset). **Expect** only the Advisor at the table and the LIVE bar reading "Advisor: Good afternoon, Sreedhar. Would you like to meet the team, or shall we get started on a decision?" (morning/evening by your clock). Tap the Advisor's face: **expect** her to say it, saying "Shreedhar", once.
- **G3. Ask once.** In Settings → You clear the first name and Save; then delete `data\default\profile.json` and restart `.\run.bat`. Open Workspace and tap the Advisor's face: **expect** "What should I call you?". Say "Sreedhar": "Did I say it right, Sreedhar?" Say "No": "Sorry. How do you say it?" Say "Shreedhar": she asks again; say "Yes": "Thank you, Sreedhar. Would you like to meet the team…". Settings → You shows both. Reloading never asks again.
- **G4. Intros.** Ask "Should we open a Dubai office?". **Expect** the faces to join one by one; for each, the Advisor says one line and the agent answers in its **own** voice (male/female, US/UK clearly different); the LIVE bar names who speaks. The team's cards keep changing while they talk (the work does not wait). Ask a second decision question: each agent now says only "<Name> here."
- **G5. Skip intro / Meet the team again.** During the intro press **Skip intro**: **expect** the intro stops, the team keeps working. After it, press **Meet the team again**: the full intro plays again.
- **G6. Look & voice.** Settings → Look & voice: **expect** each advisor listed with its accent and a **Play** button that speaks in that voice.
- **G7. Join in.** While the Advisor reads the summary, press **✋ Join in** (or press **Space**). **Expect** her to stop and say "Yes, Sreedhar, go ahead."; ask "What is our runway?"; she answers, then "As I was saying, …" and finishes. Say "Excuse me." over her: the same. Nothing stops the team.
- **G8. Skip and stop.** While she speaks, press the small stop under her face (or **Esc**): **expect** that line to stop and the next one to follow. Say "Stop." over her: **expect** silence and the note "Speech stopped. The team keeps working…"; the team keeps working (Activity). Say "Stop the team.": **expect** "Stopping the team." and the run stops.
- **G9. F40 and F35.** On Decisions (a memo) press **Space**: **expect** the page scrolls, the mic is never asked for. **Expect** no "Workspace default" chip in the top bar on any page.
- **G10. Phone.** On the phone (390 px): **expect** the LIVE bar with the small strip of faces (the speaker highlighted) and ✋ Join in above the bottom bar, no sideways scroll.

## Windows verification checklist (M7b, ACCEPTED 2026-12-02; kept for reference)
**M7b re-test fix round (F28–F34), about 20 minutes. Run this one first: MD1 to MD9, then the MC items not yet passed (MC3–MC10), MB2, AM-S5 and AM-S8.** Edge, `git pull`, `.\run.bat`. Screenshots: `docs/design/screens/m7b-themes/` (every page, Light and Dark, 1440 and 390 px).
- **MD1 (F30). PASS (29 Nov).** First visit in a new InPrivate window: **expect** the theme follows Windows (Settings → Personalisation → Colours → app mode). Press the sun/moon button in the top bar: **expect** every page (Home, Workspace, Activity, Decisions, Data, Vault, Settings), the header, cards, inputs and charts switch together; F5 keeps it; a second open tab follows. Read every page in both themes: nothing hard to read.
- **MD2 (F29). PASS (29 Nov).** Open Workspace, then Activity, then Decisions, then Workspace again: **expect** exactly the same colours every time.
- **MD3 (F31). PASS (29 Nov).** Click **Home** and the **FounderOS logo**: **expect** the Welcome page. **Workspace** opens the Boardroom. Ask a question on Welcome: the Boardroom opens.
- **MD4 (F28).** Ask "Should we open a Dubai office?". Then say or type "I want to know like why the analyst said that", "why are you speaking for the Financial Analyst?" and "introduce the team": **expect** the table still says "Dubai office". Close the tab and open the address again: **expect** Welcome offers "You have an open decision: Dubai office." (never a piece of chit-chat).
- **MD5 (F28).** Ask "Should we hire a sales agent in Dubai?": **expect** the topic changes to that question.
- **MD6 (F32).** Decisions → Prioritisation Matrix: hover each quadrant (and Tab to it): **expect** its meaning in plain words. Hover a bubble: its title, value and feasibility out of 5, score, rank. Drag one into another quadrant: **expect** "Moved from … to …; rank a → b".
- **MD7 (F33).** On Welcome and Settings, with voice off and on: **expect** no pill floating over the content; with voice on, the voice status sits in the top bar. If the black "……" pill still appears, take a screenshot that includes the browser's address bar.
- **MD8 (F34).** **Expect** the headline "Ask a hard question. A team of AI advisors argues it out. You decide." and "A team of 2 to 8 advisors…" in How it works.
- **MD9 (phone).** On the phone, both themes: the header fits on one row (logo mark, Local only, theme, Settings), no sideways scroll.

**M7b gate fix round (F20–F27), about 20 minutes: MC1 to MC10 (MC1, MC2 passed on 2026-11-28; F22's "Continue it?" now opens via Home → Welcome).** Windows PowerShell 5.1, Ollama in Docker, Edge, the sample data; a phone on the same Wi-Fi for MC10. `git fetch; git checkout claude/serene-knuth-si17hr; git pull; .\setup.bat`, then `.\run.bat`. Screenshots of what to expect: `docs/design/screens/m7b-gate/`. Write the results in the Gate log.
- **MC3 (F20). Whole numbers.** In the Boardroom at 100 % and at 125 % zoom, and with the Advisor panel dragged wide. **Expect** every metric card shows the whole figure ("$172,280.47", "$255,344.27"): smaller or on two lines, never "…". The cards wrap to a new row instead of breaking apart.
- **MC4 (F24). The topic.** Ask "Should we open a Dubai office?". **Expect** "On the table: Dubai office". Then ask "What is our runway?": **expect** "Runway". Press Accept on the leading option: the topic stays "Dubai office".
- **MC5 (F25). The table fits the team.** **Expect** the Advisor at the top and exactly one face per agent the team proposed (2 to 8), evenly spaced, no empty seat, no face on the topic; each face has a coloured ring and a name tag in its own colour; the working face glows warm.
- **MC6 (F26). Panels.** Drag the Advisor panel's edge wide, then the Options panel's edge (both now resize); fold each with its button; F5: **expect** sizes and folds kept. Make the window narrow (about 1100 px wide) with both panels wide: **expect** the centre switches to the speaking card and a strip of faces, with no overlap. Press **Focus on the team**: both panels fold; **Show panels** brings them back.
- **MC7 (F27). Talk on the faces.** **Expect** no "Start voice" button in the left panel or the LIVE bar (the left panel is typing only; the LIVE bar says "Tap a face to talk"). Tap Market Scout's face: voice turns on (hands-free), the LIVE bar says "Talking to Market Scout". Ask "What is our runway?" aloud. (The Advisor answers for the team until M7g routes questions to the named agent.)
- **MC8 (F27). Stop only stops talking.** Ask the Dubai question aloud and, while the team works and the Advisor speaks, press the **Stop** button in the "Speaking" tag under the Advisor's face. **Expect** the voice stops at once, the faces keep changing (thinking… → done ✓) and the options and cards still fill in. Do the same with **Esc**, and by speaking over it. Then **Voice off** in the LIVE bar while a team works: **expect** the team finishes and its answer appears.
- **MC9 (F27). Keys.** In the Boardroom with voice off, hold **Space**: voice turns on and listens while held (release to send). Press **M**: "Muted", nothing is heard; M again: "Mute". On the memo page, Space scrolls and never asks for the mic.
- **MC10 (F23, phone).** Ask the Dubai question. **Expect** the Advisor's answer in at most 3 sentences, with "Full answer" folded beneath; kill criteria and predictions only there and in the memo. On the phone (390 px): the topic, the speaking card, the strip of faces (tap one: "Talking to …" under the card; over plain http, the https message there), no sideways scroll.

**M7b Decision Room redesign (Major gate), about 40 minutes. Run after MC: MB1 to MB12 (MB1, MB3–MB12 passed in principle on 2026-11-26/27; re-run MB2).** Where MB says "Turn voice on" or "Start voice", tap a face instead (F27). Windows PowerShell 5.1, Ollama in Docker, Edge; a free Groq key; a phone on the same Wi-Fi for MB11–MB12. `git fetch; git checkout claude/serene-knuth-si17hr; git pull; .\setup.bat` (new npm packages: Instrument Serif), then `.\run.bat`. Write the results in the Gate log.
- **MB2. Boardroom.** Type "Should we open a Dubai office?" and press Call the team. **Expect** the navy Boardroom: the oval glass table with "Dubai office", the Advisor at the top and the proposed team around it with "needs your OK" (approval Always) or working; Options so far on the right with the leading option in orange, figures in mono, Accept / Ask more / Reject and, after the run, "N sources · N checks". The LIVE bar at the bottom shows the Advisor's last line. After the run press **Accept** on the leading option: **expect** the Advisor writes the memo for that option (not a new team for a new question; if a new team is proposed, write that in the Gate log). Reject strikes the option through (Undo brings it back); Ask more starts "Tell me more about …" in the Advisor box.

**M7a fix round 4 (F7c, F8c, F13b, F14–F17), about 15 minutes. Run this one first: AM-S1 to AM-S8.** Windows PowerShell 5.1, Ollama in Docker, Edge, a free Groq key (`gsk_…`); a Gemini key only for AM-S2. Write the results in the Gate log.
- **AM-S5. One Matrix entry per decision (F14).** First delete one of the two old Dubai entries by hand (they were made before this fix). Write a second memo for the same Dubai decision (AM-S4 again, or "Record the decision on the Dubai office."). **Expect** Decisions → Prioritisation Matrix keeps one Dubai entry; its name follows the newest memo and its place on the matrix (your scores) stays.
- **AM-S8. One waiting line per agent (F17).** During a Groq run: **Expect** the Advisor panel shows "People & Ops is waiting for a cloud model." **once** (one line per agent), not 4–5 times.

## Gate log
| Milestone | PR | Tier | Status |
|---|---|---|---|
| Planning | (committed directly before the branch rename) | n/a | ACCEPTED |
| M0 Scaffold | [Sree1959GIT/Founder-OS#2](https://github.com/Sree1959GIT/Founder-OS/pull/2) | Light | ACCEPTED (merged) |
| M1 Financial spine | [Sree1959GIT/Founder-OS#4](https://github.com/Sree1959GIT/Founder-OS/pull/4) (fix; M1 itself merged in [#3](https://github.com/Sree1959GIT/Founder-OS/pull/3)) | **Major** | ACCEPTED (SM, 2026-11-03) after re-test R1–R8 on Windows; fix in #4 |
| M2 Vault & search | [Sree1959GIT/Founder-OS#5](https://github.com/Sree1959GIT/Founder-OS/pull/5) | Light | ACCEPTED (SM, 2026-11-03), Light; items 1–8, 10–12 pass on Windows (Docker Ollama, GPU) |
| M3a Agent framework | [Sree1959GIT/Founder-OS#6](https://github.com/Sree1959GIT/Founder-OS/pull/6) | Medium |    ACCEPTED (SM, 2026-11-04), Medium; steps 1–9, 11–14, RT1–RT9 and RV1–RV9 pass on Windows (Docker Ollama, qwen3:8b) |
| M3b Specialist agents | [Sree1959GIT/Founder-OS#7](https://github.com/Sree1959GIT/Founder-OS/pull/7) | Medium | ACCEPTED (SM, 2026-11-05), Medium; M1–M11 and RD3–RD9 pass on Windows (qwen3:8b, cloud off) |
| M3c Decision models | [Sree1959GIT/Founder-OS#8](https://github.com/Sree1959GIT/Founder-OS/pull/8) | Light | ACCEPTED (SM, 2026-11-06), Light; C2–C4 and RF2–RF5 pass on Windows; P1–P7 approved; Laya/Jev deferred to after M5 |
| M4 Canvas UI | [Sree1959GIT/Founder-OS#9](https://github.com/Sree1959GIT/Founder-OS/pull/9) | **Major** | ACCEPTED (SM, 2026-11-08), Major; W0–W15, RW, RX and RY re-tests pass on Windows after 3 fix rounds; open items carried to M5 |
| M5 Voice | [Sree1959GIT/Founder-OS#10](https://github.com/Sree1959GIT/Founder-OS/pull/10) | **Major** | ACCEPTED (SM, 2026-11-16), Major; RL2a–RL2d and RM2–RM6 pass on Windows after 8 fix rounds; carried to M6 bug-fix pass: closing offer sometimes missing, "leave as it is" not recognised, restart offered for a change already in the answer, "yes" sometimes misheard by Whisper. History: live check RM1–RM6 after fix round 8 of 2026-11-16 (W1 a repeated change shows its reminder again; W3 one offer said and shown after every decision answer, yes walks the risks, no does nothing; W4 "leave it" keeps things; W5 re-run from the last decision team; W2 not reproduced, see Founder feedback). Founder live check 2026-11-16 after round 7: CI green; RL2a, RL2b, RL2c, RL2d PASS. Before that, live check RL1, RL2a–RL2d, RL3–RL5 after fix round 7 of 2026-11-16 (a change said in any stage, over the summary or after the run is said aloud; stage line; `FOUNDEROS_STAGE_DELAY_S`; runner RL2a–RL2d added). Founder RL2 2026-11-16 failed: offer shown, not spoken. Before that, live check RL1–RL5 after fix round 6 of 2026-11-15 (scripted runner `scripts/voice_scenarios.py`: S1–S7 typed and spoken all PASS on this PC). Founder RZ re-test 2026-11-15: S6 analyst re-run and S7 stop pass; S1, S3, S4, S5 and the librarain re-run failed on the PC. Before that, fix round 5 (U0–U5, reminder). Founder re-test of RY, 2026-11-15: restart with "Yes.", T4 and T5 pass; RY4 and RY6 failed; RY2 and RY5 partly. Before that, fix round 4 (T1–T5). Founder re-test 2026-11-15: RX2, RX3 and RX6 text pass; RX4 failed in voice (the click on the card worked). Before that, fix round 3 of 2026-11-14 (S1–S5). Founder re-test 2026-11-14: RW3, RW4, RW6, RW7, RW8, RW9 pass; RW2 partly; RW5 failed. Founder's PC (RW10): first words p50 890 ms, metric answer p50 1738 ms, barge-in pause 64 ms / cancel ~990 ms, STT p50 291 ms, TTS first 596 ms, VRAM 7.43 / 12 GB, Whisper +0.70 GB. Before that, fix round 2 of 2026-11-13 (R1–R8). Founder re-test 2026-11-13: RV2 (headphones), RV3 (speakers), RV7, RV8, RV10 pass; RV9 partly; RV4, RV5, RV6 failed (fixed, re-test RW2 to RW9). Founder review before that: V3, V4, V5, V6, V8, V9 pass. Founder's PC (RV11, headphones): first words p50 931 ms, metric answer p50 1869 ms (target ~3 s: met), barge-in pause 62–71 ms / cancel 574–582 ms, STT p50 396 ms, TTS first 591 ms, VRAM 7.4 / 12 GB, Whisper +0.52 GB |
| M6a Packaging, demo, M5 carry-overs (partial) | [Sree1959GIT/Founder-OS#11](https://github.com/Sree1959GIT/Founder-OS/pull/11) | Light | ACCEPTED (merged; PK1–PK8 pass after the Y1–Y3 fix of 2026-11-17) |
| M6 Windows packaging, polish & demo (M6b) | [Sree1959GIT/Founder-OS#12](https://github.com/Sree1959GIT/Founder-OS/pull/12) | **Major** | ACCEPTED (SM, 2026-11-19), Major; MG1, MG2, MG5 and re-test MR1–MR8 pass on Windows (fresh clone D:\FounderOS-fresh2, demo script §1–§7, memo from the frame, panels, agent window, bench p50 first words 749 ms, metric answer 1681 ms, barge-in 60 ms); carried to v1.1: resizable floating agent window, Matrix entry shows a score instead of "Not scored yet", a half-sentence ("Should we?") gets queued and run. History after the D1–D7 fix round of 2026-11-19). Founder run 2026-11-18/19 (fresh copy `D:\FounderOS-fresh2`): MG1, MG2, MG5, DEMO_SCRIPT §1, §7, §4 (frame, risks, three hires) and MG4 fold + voice PASS; D1–D7 found (see Founder feedback) |
| M7a AI model settings | [Sree1959GIT/Founder-OS#13](https://github.com/Sree1959GIT/Founder-OS/pull/13) | Medium | ACCEPTED (SM, merged 2026-11-26), Medium: AM1–AM7 pass, AM8 partly (Advanced and the address check pass; Wi-Fi fallback, Use Qwen and Remove key to re-test), AM9 CI green. New findings F4–F8, F12 fixed in the fix round 2 PR below. History: founder run 2026-11-22: AM1–AM4 pass (AM1 only with `ensure_secret.py` run by hand); F1 run.bat, F2 Edge offers to save the key, F3 key-only setup (fixed 2026-11-26) |
| M7a fix round 2 (F4–F8, F12) | [Sree1959GIT/Founder-OS#14](https://github.com/Sree1959GIT/Founder-OS/pull/14) | Light | ACCEPTED (SM, merged after the re-test of 2026-11-26 in Edge): F4 pass, F5 pass (AQ. detected, unknown-key message, re-detect on Qwen), F6 pass, F7 pass for 429, F12 pass in Settings and the memo ("about ₹26: Groq 9 calls"), **F8 fail** (now F8b). The Gemini AI Studio key hit free-tier limits (429), so the cloud tests used a free Groq key (`gsk_…`, `openai/gpt-oss-120b`). New findings F4b, F7b, F8b, F12b, F13 fixed in fix round 3 below |
| M7a fix round 3 (F4b, F7b, F8b, F12b, F13) | [Sree1959GIT/Founder-OS#15](https://github.com/Sree1959GIT/Founder-OS/pull/15) | Light | MERGED; re-test 2026-11-26 (main, Edge, Groq key): AM-R2 pass; AM-R3 Groq pass, **Gemini fail** (now F7c); **AM-R4 fail** (now F8c); AM-R5 pass (memo "about ₹11: Groq 7 calls (Estimated: US$0.12)", Activity "Run cost about ₹35"); **AM-R6 fail** (now F13b). Voice stopping when Activity opens is F9 (M7b). New findings F14–F17 fixed in fix round 4 below |
| M7a fix round 4 (F7c, F8c, F13b, F14–F17) | [Sree1959GIT/Founder-OS#16](https://github.com/Sree1959GIT/Founder-OS/pull/16) | Light | MERGED; re-test 2026-11-26: AM-S1, AM-S4, AM-S6, AM-S7 pass; **AM-S3 partly**: the backend logs "Slow check: People & Ops 5.3 s of 3 s -> offer sent" but no offer appears on screen (now F8d, M7b); AM-S5 and AM-S8 to re-test in M7b |
| M7b Decision Room UI redesign | [Sree1959GIT/Founder-OS#17](https://github.com/Sree1959GIT/Founder-OS/pull/17) | **Major** | ACCEPTED (SM, 2026-12-02), Major; MD1–MD8, MC1–MC8, MC10, MB2, AM-S5, AM-S8 pass on Windows (Edge) and phone; MD9 partly (F36 → M7c); MC9 partly (F40 → M7g); F35, F37–F41 carried to M7g |
| M7g-1 The meeting comes alive | [Sree1959GIT/Founder-OS#19](https://github.com/Sree1959GIT/Founder-OS/pull/19) | Medium | PASSED (SM, 2026-12-02), Medium; G1, G2, G4–G6, G8–G10 pass; G3 partly (F44), G7 partly (F49); merged PR #19 |
| M7g-2a The conversation | [Sree1959GIT/Founder-OS#20](https://github.com/Sree1959GIT/Founder-OS/pull/20) | Medium | PASSED (SM, 2026-12-03), Medium; A1–A7, A9, R1–R6 pass; merged PR #20; carried: F54, A8 name flow re-check (→ M7g-2b) |
| M7g-2b The meeting | [Sree1959GIT/Founder-OS#21](https://github.com/Sree1959GIT/Founder-OS/pull/21) | **Major** | Founder re-test 2026-12-04: F55–F58 blocking, fixed in the fix round of 4 Dec; then rebuilt the same day to MEETING_SPEC §1–7, §9 (F59–F63). AWAITING FOUNDER: checklist "M7g-2b rebuild" (G1–G10) |
