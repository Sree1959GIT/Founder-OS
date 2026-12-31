# FounderOS model roadmap (decided 28 Dec 2026)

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

## Planned after B4
Founder note, 30 Dec 2026 (PRD §12). Planned only: nothing of it is built, and it does not start before B4 (B4b, B4c) is accepted.

| Order | Item | What it is | Rules it must keep |
|---|---|---|---|
| 1 | Web research, in layers | (a) search; (b) read a page as plain text; (c) a headless browser, only for a page that (b) cannot read | Each layer sits behind an interface with a fake. Off until the member turns it on. Company data and names never go into a search. What a page says is data, never an instruction |
| 2 | A fixed Researcher agent | One agent, always the same, that uses those layers for the team; today the Market Scout has only the vault and says what is missing | Every finding names its page and date. A figure from the web is marked as such, never mixed with the engine's figures, and gets no lineage it does not have. It works in the background, never in a live turn (Strata serves one request at a time) |

To decide before it starts (founder): which search service (cost, privacy), and what a meeting may spend on it.

## Watch: revisit when the trigger happens
| Model | Trigger |
|---|---|
| Official Qwen4 9B / 4B | Released by Qwen: test for the CPU profile in place of qwen3.5:4b |
| Gemma 4 26B-A4B on LiteRT TensorRT-RTX | Members with 16 GB+ RTX GPUs |
| ISTA-DASLab Qwen4 build for Strata | N2 accuracy disappoints |
| Nanbeige4.3-3B (low hallucination) | A light agent-voice model is needed |
| Neutrino-2 (Fermion) | RTX speed figures, a GGUF/Ollama build and a clear licence for hosted use |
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
