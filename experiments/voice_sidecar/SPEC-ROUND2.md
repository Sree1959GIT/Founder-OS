# Voice experiment, round 2 (throwaway)

Founder request, 2 Jan 2027. Extends round 1 (`SPEC.md`, `README.md`) in this same folder. **Branch `claude/exp-voice-round2` is never merged; no pull request.** All rules in `SPEC.md` apply. One `run.bat` on the founder's PC must cover round 1 and round 2, with one recording session.

Source: the founder's "Audio and local model evaluations" page (1 Jan 2027). Its figures are mostly from other machines and unverified: check names, versions and licences at the official source, and say where it is wrong.

## Goal
Find a CPU-only voice chain that answers sooner than today's, without cutting the founder off and without losing accuracy. Target from the founder: under 1 s from end of speech to first voice, Qwen4 included.

## Tests, in this order
1. **End of turn (most important).** Round 1: Smart Turn alone cut off 22–27 of 72 synthetic lines. Try to make it safe: sweep its threshold; add a text rule from the streaming transcript (wait longer if the words so far end in "and", "but", "so", "because", "the", "um" or a comma); try shorter fixed waits (600, 800, 1000 ms); keep 1200 ms as the ceiling. Report, per setting, cut-offs and the share of turns ended early. Recommend a setting only if it cuts off no more than fixed 1200 ms. Tune on one half of the lines, report on the other half and on `recordings/`.
2. **Listening.** Add Moonshine v2 streaming, Small and Medium (MIT, package `moonshine-voice`), with the same clips and measures as Zipformer, Nemotron and Whisper. Pass bar: final text within 300 ms of end of turn.
3. **Speaking.** Add Phonon 31m English (`ptts`, Apache 2.0; not the non-commercial 40m or Small) and Kyutai Pocket TTS (check the weights' and each voice's licence first) against Kokoro on CPU and GPU. Measure time to first audio (bar: 200 ms). Write sample WAVs to `results/voices/`: 13 distinct voices where the model has them, each saying a line with money, lakh/crore, a percentage and a date, so the founder can judge by ear.
4. **Whole turn.** For today's chain and the best new one: end-of-turn wait + final text + first audio. If Strata answers at `http://127.0.0.1:47831/v1`, also time Qwen4 (`qwen4-35b-a3b-ud-q4_k_xl`, `chat_template_kwargs.enable_thinking=false`) to its first clause with a short prompt, and label it "short prompt: the app's real prompt is much longer". Otherwise mark it not run.

## Not in this round
tinyasr (no Python or Windows package), Granite TurboCTC (not streaming), Earlybird, filler audio, speech-to-speech models, Magnitude or other engines, any app change.

## RESULTS.md must end with
A table: today's chain against the best new chain (delay, cut-offs, word errors, licence), and one line: adopt, test further, or drop.
