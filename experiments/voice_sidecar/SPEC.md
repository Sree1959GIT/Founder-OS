# Voice sidecar experiment (throwaway)

Founder request, 31 Dec 2026. This file is the whole brief. **Branch `claude/exp-voice-sidecar` is never merged and no pull request is opened.** Deleting the branch ends the experiment.

## Why
Replies feel slow. The founder wants to know whether CPU/RAM-only voice parts can respond faster on his PC while Qwen4 keeps the whole GPU. Measure first; do not assume.

## Facts in the code today (check them)
- `voice_end_silence_ms = 1200` (`backend/app/config.py`): the app waits 1.2 s of quiet before transcription starts. It was raised because the founder was cut off mid-sentence. `first_audio_ms` includes this wait (the end event points at the last voiced frame).
- Speech to text is faster-whisper, run after the utterance ends. VAD is Silero. TTS is Kokoro, sentence by sentence (`app/voice/`).
- Older figure "first words p50 890 ms" (M5, Nov) predates the 1200 ms wait. Do not quote it as current.

## PC
Windows 11, i9, 96 GB DDR5, RTX 4080 Laptop 12 GB. Qwen4 runs on Strata on that GPU.

## Questions to answer, biggest first
1. **End of turn.** Can a semantic end-of-turn model (Smart Turn v3, ONNX, CPU) on top of Silero end complete sentences well before 1200 ms, without cutting off sentences that pause in the middle? Compare: fixed 1200 ms, fixed 400 ms, and Smart Turn with 1200 ms as the ceiling. Report added wait (p50, p95) and cut-offs.
2. **Speech to text.** CPU streaming (sherpa-onnx: a streaming Zipformer English INT8 model and Nemotron Speech Streaming 0.6B INT8) against the current faster-whisper `small.en` on GPU and `base.en` on CPU. Report time from end of speech to final text, word error rate, errors on domain words (names in `app/voice/domain.py`, lakh, crore, figures), CPU % and RAM.
3. **Kokoro on CPU vs GPU.** Time to first audio for a whole first sentence and for its first clause.

## Source document, and what not to take from it
The founder's document (with Gemini) proposes a separate CPU voice "sidecar". Its figures are unverified claims: check model names, versions and licences on official release pages (including its claim that Nemotron needs sherpa-onnx >= 1.13.4). Out of scope here: WebSocket server, orchestrator or prompt changes, JSON output contract, filler audio, barge-in changes, CPU core pinning, diarization, Piper (GPL).

## Rules
- Everything lives in `experiments/voice_sidecar/`. Change nothing outside it: no app code, `HANDOVER.md`, `docs/`, `CLAUDE.md`, root requirements, `.env`, CI.
- Own `requirements.txt`, own virtual environment, own `models/`, `recordings/`, `results/` (git-ignore these three with a local `.gitignore`). App code may be imported read-only for the baseline.
- CPU candidates use the CPU `onnxruntime` only. Never read `.env` or need a key.
- Model licences: record each; only Apache 2.0, MIT or CC-BY 4.0 are candidates.

## Build
- `bench.py`: runs tests 1–3 from WAV files and writes `results/RESULTS.md` (tables, the machine it ran on, what was skipped and why) and `results/results.json`. Stream audio in real time (32 ms frames) so timings are honest.
- Test audio: generate with Kokoro in several voices with room noise (reuse the phrases in `scripts/stt_bakeoff.py`), plus at least 10 lines with a 0.5–1.0 s pause mid-sentence. Also use any WAV files in `recordings/`.
- `record.py`: records the founder reading 12 prompted lines (some with a pause in the middle) into `recordings/`.
- `run.bat`: from a fresh clone on Windows, makes the venv, installs, downloads models, asks whether to record, runs `bench.py`, opens the results. One double-click or one command; safe to run again. It must cope with the GPU baseline being unavailable.
- `README.md`: how to run it, and how to delete it all.
- Small tests for the pure logic (end-of-turn decision, word error rate, report writing), with fakes.

## Testing in the cloud session
Run the tests and then `bench.py` for real on the cloud machine's CPU with whatever models it can download. No GPU, microphone or Windows there: say so, and label cloud timings "not the founder's PC". If a download is refused, do not work around it: record it as not run and leave it for the PC. Check `run.bat` by careful reading and label it untested on Windows.

## Verdict rules (written into RESULTS.md by the founder's PC run)
- Worth taking into the app later: the end-of-turn change saves at least 400 ms at p50 with no more cut-offs than the fixed 1200 ms; or a CPU STT is at least 200 ms faster to final text than `small.en` on GPU with no worse error rate on the founder's own recordings.
- Otherwise: drop it and delete the branch.
