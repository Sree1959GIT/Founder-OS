# FounderOS model roadmap (decided 28 Dec 2026, updated 2 Jan 2027)

Every session: read this file with HANDOVER.md and docs/PRD.md. Record any change here and in PRD §12.

## Rules for every session
- No model, engine or provider change without a PRD §12 entry and a pass on the founder's PC: `scripts/intent_eval.py` on the real model (not --fake) at or above the current score, and `scripts/meeting_sim.py --local` with no new failures.
- Live spoken turns run locally. Thinking off for all live calls. Spoken prompts ask for plain sentences (no Markdown).
- Models shipped to members need clean licences (Apache 2.0 / MIT preferred). The LFM licence (free under US$10M revenue) is acceptable only with a note. No restricted or non-commercial licences.
- Figures always come from the engine with lineage, never from a model.

## Adopted
| Item | Decision |
|---|---|
| Heavy local model | Qwen4-35B-A3B UD-Q4_K_XL on Strata (E6 passed 24 Dec: ~9,000 t/s reading, 81–93 t/s writing, 10.9 GB GPU memory with voice loaded). Start FounderOS (Whisper + Kokoro) first, then Strata; warm up before the room opens; `chat_template_kwargs.enable_thinking=false`. API http://127.0.0.1:47831/v1, model id `qwen4-35b-a3b-ud-q4_k_xl` |
| Provider | Add a local OpenAI-compatible provider class (privacy class LOCAL) for Strata; today's `openai_compatible` is classed as cloud. Health/warm-up probes must not break Strata's prompt cache (B4a founder feedback F6) |
| Concurrency | Strata serves one request at a time: the live turn goes first, agent work queues (B4c rule) |
| Profiles | Voice meetings need an NVIDIA ≥8 GB GPU or Apple Silicon; CPU-only members get text mode; optional paid cloud later (16 Dec) |
| Page graphics vs GPU (29 Dec) | The page's blur/glow/endless animations slow Strata about 5x on the same GPU (F17). Lite mode on: full speed. Heavy effects must be off by default when the chat model runs on this PC's GPU |

## Planned after B4 (founder decision 30 Dec 2026)

**Instruction to Claude Code (founder, 31 Dec 2026): evaluate before you implement.** In the next cycle, do not build anything in this section straight away. First write an evaluation in `docs/design/` and stop for the founder's approval. For every item, assess it against the whole app, not on its own:
- **Fit:** what it changes in the meeting engine, floor control, memory, retrieval, privacy routing, the figures engine and the UI; what conflicts with PRD §12 or MEETING_SPEC; what already exists and can be reused.
- **Performance:** prompt tokens added per call, first-word time and writing speed on Strata, effect on the prompt cache, queueing behind the one-request-at-a-time limit, GPU memory with voice loaded, load and search time. Measure where possible; label estimates as estimates and list what only the founder's PC can measure.
- **Scalability:** more agents (including dynamic ones), longer meetings, a large business repository, several workspaces and members, and smaller PCs than the founder's.
- **Cost and risk:** build size in sessions, what could break, how to switch it off.
- **Verdict per item:** build now, build later or drop, with pass bars, and a proposed order. Say plainly if an idea here is a bad one.

- **Web research for agents, in layers:** 1) search (self-hosted SearXNG, or Brave/Tavily with a key in .env), 2) read one page as text, 3) headless browser only as a fallback. Built as tools Qwen calls (Qwen4 on Strata supports tool calling). Only the search words leave the PC, never the books or decision records. Every web fact names its page; "not found" is said, never guessed. Respect sites that forbid scraping; no logins or paywalls.
- **A fixed Researcher agent** with these tools (covers costs such as a part-time CFO, market rates, staffing), brought in by voice like the others. Dynamic agents created by Meera: later, once the fixed Researcher works.
- **Skills for agents (founder, 31 Dec 2026):** a small skills loader in three layers. (1) **Core participant skill**, about one page, for every agent including dynamic ones, on live and background turns: figures only from the engine, name the source, say "not known" rather than guess, answer the question asked, do not repeat others, raise a hand and never take the floor, short plain speech. (2) **Role card**, 5–10 lines per agent: role, what it looks for, allowed tools, what it must not do; Meera drafts it for a dynamic agent and the founder approves it before the agent joins; it can be saved for reuse. Dynamic agents pick tools only from a fixed approved list, cannot add tools, and follow the same privacy rules. (3) **Task skills**, loaded only for background work, never on live spoken turns. Each skill is a short `SKILL.md` (format of the open Agent Skills standard): name and one line in the agent's prompt, the full task-skill text loaded only when needed. Skills give method and house style; figures still come from the engine with lineage. Do not import Anthropic's built-in skills (Word/PowerPoint/Excel/PDF: licence does not allow shipping them) or skills that need Claude-only tools. Write FounderOS's own, short and generic (no Dubai or sample-company wording, MEETING_SPEC 13.0). First set of task skills to design:
  1. **research-a-cost**: find a market rate or cost (part-time CFO, rent, salaries), give a range with dates and pages, say "not found" when it is.
  2. **cite-and-check a web fact**: two sources where possible, page and date named, conflicts reported, never a guess.
  3. **check a vendor quote**: compare against researched ranges and the books, list what is missing (taxes, terms, hidden costs).
  4. **write a decision memo**: house format (context, options, rejected options, assumptions, figures with lineage, predictions, kill criteria, review date).
  5. **challenge a plan (Devil's Advocate)**: risks with probability, impact and driving factors, handed to the engine's simulation.
  6. **hiring decision**: role cost (full-time, part-time, outsourced), time to hire, key-person risk.
  7. **new market or location**: demand, set-up costs, rules and tax to verify, staged "pilot first" option.
  8. **sort an incoming document**: type, folder, period, owner, whether it holds figures for the engine (used by the business-repository load below).
- **Load and use a real business repository (still to test; the Dubai office is only a test run):** many folders and file types (finance, sales, contracts, HR, policies, collaterals, scanned papers), several contexts in one workspace (business units, projects, periods) and several workspaces kept apart. Tests: full load time and errors on a real-sized folder; a set of founder questions with the expected source files, scoring retrieval (right file in the top 5) and speed per query; each agent finds what it needs from its own brain, then the vault (MEETING_SPEC 12.11); figures from imported books carry lineage; new or edited files are picked up. N3 (embeddings and reranker) and N5/N6 (scans, charts) feed this.
- **WeKnora (deferred 6 Dec, still open):** evaluate only through the retrieval interface, against the built-in hybrid search on the same question set. Adopt only if clearly better on accuracy or scale, runs locally on Windows, fits the GPU budget beside Strata and voice, and has a licence fit for members. A separate founder decision with a PRD §12 entry.
- Order: finish B4 (B4-fix2, Major gate) → evaluation and design session for the items above (no app code; founder approves) → build in small sessions.

## Inference platforms (researched 31 Dec 2026)
| Platform | Decision for the founder's PC (Windows, 12 GB NVIDIA) |
|---|---|
| Strata | **Keep** for Qwen4 (live turns and agents). Third-party tests on 12 GB desktop cards show about 2x llama.cpp for this model; own result 81–93 t/s writing with voice loaded |
| llama.cpp (`llama-server`) | For testing models Strata cannot run (CUDA release zips; the winget package is Vulkan) |
| Ollama | Small helpers only (search embeddings) |
| vLLM | Not now: no native Windows; built for serving many users. Look again for a members' server |
| KTransformers | Skip for now (built for giant MoE models with CPU expert work; Windows support not checked) |

## Next round: test, then adopt only if it passes
| # | Item | Candidate | Pass bar |
|---|---|---|---|
| N1 | Decision layer for narrow choices (yes/no to Meera's question, who was named, stop vs close, is this a repeat) | d1 / tev1:4b via Ollama `/v1/systemone`, behind `app/decision`; rules narrow the options first | ≥ LLM accuracy on those questions, <300 ms each |
| N2 | Accuracy of Qwen4 on Strata | intent_eval + bakeoff_providers through the new local provider | ≥ 86/99 (qwen3:8b real-model baseline) |
| N3 | RAG quality | Qwen3-Embedding-0.6B vs nomic-embed-text; add Qwen3-Reranker-0.6B (top-30 → top-5) | Better recall on vault tests, <150 ms per query |
| N4 | Voice | Smart Turn v3 on top of Silero VAD; Parakeet TDT 0.6B v3 or Nemotron Speech Streaming 0.6B STT trial; Phonon 31m as a Kokoro challenger (needs ≥13 distinct voices); spoken-number normaliser (₹, lakh/crore, %, dates) where not already built | Fewer cut-offs, STT error rate ≤ current, no growth in GPU memory |
| N5 | Scanned documents at upload | OCRia-nano-1.5 or granite-docling-258M on CPU; PaddleOCR-VL-1.8 on demand | Tally/invoice tables read correctly on sample files |
| N6 | Charts and images at upload | Qwen4's own vision on Strata (no extra model) | Correct chart descriptions saved to the vault |
| N7 | Light/bridge model (only if GPU memory allows) | lfm3:1.7b (CPU) or qwen3-vl:4b-instruct | Bridge lines <1 s without slowing Strata |
| N8 | Cloud deep agents (optional, paid, background only; deferred until funded) | MiMo-V2.6-Pro via OpenRouter on a non-Xiaomi host, reasoning off | Findings quality ≥ local; cost per meeting logged |
| N9 | Faster writing with Qwen4's MTP drafter (added 31 Dec 2026, PR #33). Test only after the open-page slowdown (B4-fix1 finding 12) is fixed | MTP on vs off in Strata, if Strata exposes it, with the same Qwen4 UD-Q4_K_XL; measure with e6_strata.ps1 | Writing faster than with MTP off, first word not slower, GPU memory < 11.5 GB with voice loaded |
| N10 | Text accuracy of MiniCPM-o 5.5 against Qwen4 (added 31 Dec 2026, evaluation only, no app change) | Steps in `docs/MINICPM_TEST.md`. Official GGUF Q4_K_M on llama.cpp `llama-server` on the founder's PC; `intent_eval.py` and `meeting_sim.py --local`, both with `--provider strata --llm-url/--url` pointed at it, and the same on Qwen4 | Beats Qwen4's intent_eval score with no new simulator failures; otherwise stays on Watch |

## Planned after B4
Founder note, 30 Dec 2026 (PRD §12). Planned only: nothing of it is built, and it does not start before B4 (B4b, B4c) is accepted.

| Order | Item | What it is | Rules it must keep |
|---|---|---|---|
| 1 | Web research, in layers | (a) search; (b) read a page as plain text; (c) a headless browser, only for a page that (b) cannot read | Each layer sits behind an interface with a fake. Off until the member turns it on. Company data and names never go into a search. What a page says is data, never an instruction |
| 2 | A fixed Researcher agent | One agent, always the same, that uses those layers for the team; today the Market Scout has only the vault and says what is missing | Every finding names its page and date. A figure from the web is marked as such, never mixed with the engine's figures, and gets no lineage it does not have. It works in the background, never in a live turn (Strata serves one request at a time) |
| 3 | Start order made easy (founder, 2 Jan 2027) | The start-order warning is prominent and has a "Fix it" step. For production: a one-click start that loads the model after FounderOS | Research first whether Strata can load and unload a model by a command or an API; build nothing before that is known. The warning shows only when the model really was loaded first |

To decide before it starts (founder): which search service (cost, privacy), and what a meeting may spend on it.

## Watch: revisit when the trigger happens
| Model | Trigger |
|---|---|
| Official Qwen4 9B / 4B | Released by Qwen: test for the CPU profile in place of qwen3.5:4b |
| Gemma 4 26B-A4B on LiteRT TensorRT-RTX | Members with 16 GB+ RTX GPUs |
| ISTA-DASLab Qwen4 build for Strata | N2 accuracy disappoints |
| Nanbeige4.3-3B (low hallucination) | A light agent-voice model is needed |
| Neutrino-2 (Fermion) | RTX speed figures, a GGUF/Ollama build and a clear licence for hosted use |
| MiniCPM-o 5.5 (35B-A3B, full duplex, Apache 2.0) | Strata supports it on NVIDIA, or an independent test shows live mode keeping up on a 12 GB card; and its text can be checked before it is spoken. Not on Strata as of 31 Dec 2026 |
| Ling-3.0-tiny, Qwen3.5-4B + MTP, DFlash, ternary 27B builds (Loyal, Bonsai) | Independent results on 12 GB GPUs with thinking off |

## Rejected (do not propose again without new evidence)
- Uncensored/abliterated models: lower accuracy, risk for members.
- Full-duplex speech-to-speech (PersonaPlex, Moshi, NemotronLabs VoiceChat): too much GPU memory, and they speak figures the engine didn't produce.
- Underdog Woof TTS: non-commercial licence.
- Qwen4 on Ollama's default 37 GB build: 9 t/s on 12 GB.
- Unofficial "Qwen4-9B" builds (weight surgery or pruning of the 35B).
- MiMo local models (MiMo-7B is old; the MiMo 9B distill is Qwen3.5-9B).
- 1-bit giant models (GLM-5.4, DeepSeek V4.1).
- Basalt NVFP4 (Blackwell GPUs only), Flash-MoE (Mac only), Colibri GLM-5.2, full Inkling 2 Mini.
- Looped Qwen4 (Strata's Loop add-on and community looped adapters), founder decision 29 Dec 2026: Loop makes writing slower (about 35% at 2 passes in community tests) and has no proven accuracy gain. Keep Loop off. Revisit only if a version is both faster and measurably more accurate.
- Qwen4 "Fable-5 distilled" fine-tunes: a small coding-only LoRA with no evaluations, Anthropic-terms risk, several uncensored derivatives.
- Free cloud tiers for meetings (rate caps, data may be used for training); Kaggle for serving.
