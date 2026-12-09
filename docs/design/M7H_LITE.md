# M7h-lite: Settings → AI model (AGREED, founder 8 Dec 2026)

Built on PR #22 before the M7g-2b gate closes (founder, 8 Dec).

1. **"Add a model" row:** Provider ▾ (Groq, Gemini, OpenRouter, OpenAI, Anthropic, Other OpenAI-compatible + base URL) · Model ▾ · API key (masked) · [Add]. F143 (9 Dec): no model name is written in the app: on Add the provider comes from the key, its models endpoint is asked with the key, and a current general chat model is picked by rule (embedding, audio, guard and preview models skipped); the row shows it with a dropdown of the live list. A stored row whose model the provider no longer has ("model not found") is re-picked from the live list with a quiet note, never "Key failed". F144: a key already in the table (compared by a keyed hash) gives "This key is already in your list (row N)" and adds nothing. Add tests the key; only a valid key is added (else a plain reason). Keep adding one at a time; the same provider is allowed several times.
2. **Below it:** a table of validated models, top = tried first: drag handle · Provider · Model · Key (last 3 chars) · Status (Ready / Cooling until hh:mm / Key failed: reason / Off) · on/off · delete. Reorder by drag and by up/down buttons. F154 (fix round 8): each row has a "Test" button that checks its key now and shows the result in the row; a 429 shows "Rate limited · back at hh:mm", never "provider busy".
3. **Local** (Qwen on our server) is always the last row: no key, cannot be moved or deleted. No keys → Local only (the default). A "Local only" switch turns every cloud row off. Mode: "In order (fallback)" (default) or "Share the load" (rotate rows of the same provider+model, then fall back in order).
4. **On a rate limit, quota, timeout or provider error:** the next row at once; that row cools down until its reset (or ~60 s). Local is the last resort. An existing single key migrates to row 1. F156 (fix round 8): a cloud call well past its usual time also moves to the next row on its own, with the switch badge; with a list there is no "taking longer than usual… Your choice." card or line, and nothing interrupts the agenda.
5. **Every LLM call uses the list** (understanding, agents, speech, memo). Understanding never drops to keywords while any model (Local included) works; keywords only if no model at all.
6. **The same context** (Advisor brain, agent brains, thread, meeting state) goes to whichever model answers.
7. **A switch is shown, not spoken** (F146, founder 9 Dec, fix round 7): every switch, cloud to cloud or cloud to local, flashes a small badge next to the Advisor's face for about 4 s, "Switching to <row label>" ("Switching to Gemini · gemini-3.8-flash", "Switching to Local · qwen3:8b"). Cloud-to-cloud is never spoken. A switch to local is also said once per meeting, after her answer and never instead of it: "I'm switching to local mode for now." No other switch line (a model's own "Got it, I'll switch over to local mode" is removed). The line never replaces or drops what she was doing: her open question, pending action, agenda point and thread live in app state and go to whichever model answers next (F150). At the greeting she still names the model in use. The cost line shows the model used.
8. **Privacy** can skip cloud rows; each cloud row needs a known price; keys are Fernet-encrypted, masked, never logged or shown again.
9. **While agents run on Local, the owner's turn is understood first.**

## Founder fixes in the same round (founder test on fca2db2, 8 Dec)
- F135: the held agenda always resumes after her answer, after "go on / carry on / continue with the team", or after 8 s of silence.
- F136: keyword mode understands resume phrases ("Yep", "continue our discussion with the team" …) and "what were we discussing".
- F137: one greeting; the owner's name rarely.
- F138 (= items 5, 6, 9): when the cloud is limited, understanding uses Local with the same context, never keywords.

## How it is built (implementation notes)
- `backend/app/llm/model_list.py`: `ModelList` (rows, mode, local only) stored per workspace in `<data>/<ws>/ai_models.json`; the old `ai_model.json` key becomes row 1 the first time it is read. `RowState` keeps each row's cooling or failure in memory.
- `LLMRouter.chain()` walks the list: ready cloud rows in order (rotated within a provider+model group in "Share the load"), then Local. Privacy `local`, "Local only", the monthly cap and the meeting's cost check-in skip the cloud rows.
- The local model sits behind `LocalGate`: an owner-turn call (understanding) starts at once, and agent calls wait while one is pending (item 9).
- API: `/api/settings/ai-models` (GET, `POST /add`, `PATCH /rows/{id}`, `DELETE /rows/{id}`, `POST /order`, `POST /options`).
- Tests use fake providers only: simulated 429s, quotas and timeouts walk the list in order.
