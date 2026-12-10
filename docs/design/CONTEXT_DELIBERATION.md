# Context & deliberation: design (10 Dec 2026)

This is a design, with no code yet. It covers M7g-2b's carried items a–i. Once the founder agrees it, it wins over MEETING_SPEC §1–12, and part 5 becomes MEETING_SPEC §13.

**Why the same bugs came back.** "Where we are" is spread over about 40 session flags (`manager.py:631-678`), the floor, the voice session and the screen's own seat logic (`Boardroom.tsx:48-80`). Two turn paths each have their own rules (`voice/session.py:1185-1260`, `manager.py:1435-1580`), and output is checked in six places. Each fix patched one place and missed the others.

## 1. Situation record
One small record per session. Everything reads it; only the turn step writes it. It is saved to `data/<ws>/situation.json`, and each change is logged in one line, so a bug report shows what the app believed at that minute.
- **Place, seats and floor:** Home, a boardroom meeting or a boardroom one-to-one; who is seated (the screen draws exactly this); who has the floor.
- **Meeting and thread:** whether a meeting is open, closing or closed; the agenda step; the topic and decision line; who has been introduced.
- **Waiting for:** her one open question or offer, and what yes or no does. It lapses after one turn.
- **Intent, model and cost:** the owner's what, why and limits; cloud or local, with which provider and model; the last 20 lines; the cost so far.

App events, such as an agent finishing, the time box, a silence or a model switch, also go through the turn step, one at a time. This ends the timing races of rounds 10 and 11.

## 2. One turn step
Every owner turn, typed or spoken, goes through `turn(situation, input)`. It returns the lines to say and the changes to the record.
1. **Rules first, with no model:** stop; close, memo or keep open; "thank you" or "that's all"; talk to X (by role, first name, "X, …" or a tap); add X; continue; next steps; switch to local; repeat; a yes or no to the open question (`agree.py`). Each rule is checked against the record.
2. **Otherwise, one model call** understands the turn and words her reply. It writes a header line first (the action from the §12.1 list and a topic), then the reply, spoken from its first sentence.
3. **The record picks the next speaker, never the model.** A topic ("runway") maps to its agent through the role cards. A one-to-one keeps its agent until a rule moves the floor. If an action does not fit the record, she asks one short question. An agent's answer comes from that agent's own call, with the record and the thread in its prompt.

This replaces the voice session's rules, the manager's chain, `Asked`, `Pending` and the screen's seat logic.

## 3. One output gate
Everything said or shown passes `gate.emit(kind, speaker, text, situation)`: speech, cards, findings, the memo, Home and status. It grows out of `gate.py` and takes over the checks in `guards.py`, `dedupe.py`, `handoff.py` and the voice session. Its checks, in order:
1. **Speaker:** only the floor holder speaks, or the Advisor for her own lines.
2. **State:** the line fits the record. Nobody says "go to the boardroom" when we are there, or "isn't at the table" after the seat is shown. No second introduction on a thread, and nothing after "Thank you, everyone."
3. **Repeats:** a line already said becomes "I covered that earlier: …".
4. **Content:** today's checks (caveat once, no tables, citations, switch talk, "Got it" or unsourced figures), plus no echo or re-confirm.

Lines leave on one queue to the speakers and the screen, so a line's seat, card and voice arrive together.

## 4. Memory and continuity (§8, 11.47, 11.48)
- **A thread** is one topic over days (`data/<ws>/threads/<id>.json`). It holds the status (open, kept, decided or dropped), the decision line, the intent, the team, the meetings and memos, the open items, who was introduced, and where it stands.
- **Home** offers "Continue a discussion" (newest first) or "Start something new". Continue re-seats the team with no introductions and starts from the open items.
- **She knows the thread.** Before she proposes a team, the topic is matched against the threads: "We've been discussing Dubai and you kept it open. Pick that up, or is this new?" A one-to-one carries its thread anywhere, replacing `last_record` (F179).

## 5. Intent conversation (proposed §13)
She reacts briefly, adds one useful fact from the workspace, and asks the one question that fills the next gap in what, why or limits. After at most 3 turns, she sums it up and offers in the same line: "Sounds like the real question is a Dubai pilot before March, under ₹40 lakh. Want the team to dig in?" Plain facts get a direct answer. "So the question is … Is that right?" (`manager.py:1910`) goes.

## 6. Agent first names (founder decision, 10 Dec)
Each agent has a fixed first name that matches its voice: George (Financial Analyst), Leo (Market Scout), Emma (Librarian), Priya (People & Ops), Ravi (Revenue & Customer), Arjun (Regulatory & Tax), Sarah (Prioritiser), Isabel (Perspective Lens), Victor (Devil's Advocate), Alice (Memo Writer). The Advisor is Meera; her seat still reads "Advisor". Names are kept in `voices.json`, show on seats and cards ("George · Financial Analyst") and work for talk-to and in the Whisper prompt. Meera still chairs.

## 7. Speed budget
| Per turn | Groq | Local qwen3:8b |
|---|---|---|
| Rule turn: first words | ≤ 1 s | ≤ 1 s |
| Advisor: first words / full answer | ≤ 1.5 s / 3 s | ≤ 2.5 s / 6 s |
| Agent in a meeting: first words / full answer | ≤ 2 s / 6 s | ≤ 4 s / 15 s |

There is never more than 3 s of silence without a short acknowledgement. Rule turns need no model. Every other turn makes one call; today a line can be reworded by a second call (`speech.py:193`). The prompt is the record summary, about 1,200 tokens. A token meter per provider moves the call on, to the next provider or to local, before Groq's free limit is reached. The local model runs with thinking off and stays warm.

## 8. Carried items
| Item | Fix (today's cause) |
|---|---|
| a. "Thank you" does not end a one-to-one | A rule. Today `_held_by` has no exit (`manager.py:2702`) and a filter can drop it (`voice/session.py:178`). |
| b. 11 seats in a one-to-one after a close | Seats come from the record. Today none are sent, so the screen shows every agent (`floor.py:148`). |
| c. "Can I get People & Ops in the boardroom?" | "Add X" works everywhere, not only in an open meeting (`manager.py:2516`). |
| d. "isn't at the table yet" after the seat shows | One queue. The seat is sent before the line today (`manager.py:2527`). |

The rest are covered elsewhere. Parts 5 and 6 cover e (the re-confirm is too wordy) and i (first names). Part 7 and the `--local` run cover f (slow real models) and g (Groq limits). For h (Gemini tool calls), the fake test stays and the founder checks the real API in B2.

## 9. Acceptance
- **Runs:** `meeting_sim --fake --strict --script all`, `meeting_sim --local --script all` (real Ollama, no keys, founder's PC), all fake suites. New scripts: "thank you" in a one-to-one, seats after a close, add from the boardroom, an absent agent, Home intent, talk by first name, continue a thread the next day (G11), a one-to-one that carries its thread.
- **Counts that must be 0 on both runs:** turn errors, loops, misroutes, filler, new runs in a meeting, speech after close, contradicts the state, seats beyond the agreed team, repeated hand-over line, agent turn answered by the Advisor, thread lost on a switch, owner turn with no answer, timeouts.
- **New counts, also 0:** seats not as in the record, line not gated, speaker without the floor, re-introduction, echo or re-confirm, more than one Advisor call in a turn. On `--local`, p90 within part 7.

## 10. Build plan (3 sessions)
| Session (tier) | Scope; what it removes | Risk | Windows check |
|---|---|---|---|
| B1 Record, turn step (**Major**: it replaces the whole turn path) | Parts 1–2 and a–d. Removes the voice rules, the chain and the flags | Old fixes lost: every fix test and sim script moves over | a–d by voice; round 11 checks; `--fake` at 0 |
| B2 Gate, names, speed (Medium) | Parts 3, 6, 7 and f–i. Removes the scattered checks and the rewording | Weak header from the local model: she asks | First names; a Groq and a Gemini meeting; `--local` |
| B3 Threads, intent (**Major**, milestone gate) | Parts 4–5, e and G11. Removes `last_record` and the re-confirm | Wrong thread matched: she asks first | Continue Dubai next day; Home chat; `--local` at 0 |

## Founder decisions (10 Dec, on PR #23)
All 5 answered yes: (1) the names in part 6; (2) the Advisor is Meera, seat still "Advisor"; (3) "Thank you" / "that's all" ends a one-to-one and hands back to Meera; (4) on Home she confirms and offers in one line; (5) the old turn paths are replaced with no fallback; rollback is a git revert, not an in-app switch. Because B1 replaces the whole turn path, it is a **Major** gate.
