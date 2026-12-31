# Voice sidecar experiment (throwaway)

Can CPU-only voice parts answer you faster while Qwen4 keeps the whole GPU? This folder measures it. The brief is
`SPEC.md`. The branch `claude/exp-voice-sidecar` is never merged. Nothing outside this folder is changed, and `.env` is
never read.

## Run it on your PC (Windows 11)

You need Git, Python 3.12 (3.11 and 3.13 also work), about 12 GB of free disk and an internet connection. In PowerShell:

```powershell
git clone --branch claude/exp-voice-sidecar --single-branch https://github.com/Sree1959GIT/Founder-OS.git founder-os-voice-test
```

```powershell
cd founder-os-voice-test\experiments\voice_sidecar
```

```powershell
.\run.bat
```

Double-clicking `run.bat` does the same. It makes its own Python environments, downloads the models (about 1.8 GB, plus
about 2 GB of GPU packages), asks whether to record your voice, measures for about 30 minutes and opens
`results\RESULTS.md`. Running it again skips what is already there.

- **Say Y to the recording.** 12 short lines, about 3 minutes. The verdict needs your own voice. Where a line shows
  `...`, stop and think for up to a second, then go on.
- Close FounderOS and leave the PC alone while it measures. Keep it plugged in.
- `.\run.bat --quick` takes about half the time (each line in one voice instead of two).
- Wrong microphone: `.venv\Scripts\python.exe record.py --list`, then `record.py --mic NUMBER`.
- Your own WAV files can go into `recordings\` too. Put what was said in a `.txt` file with the same name; without it
  the file is used for the end-of-turn test only.
- To see how much a busy GPU slows today's GPU parts, run it once more with Qwen4 loaded. `RESULTS.md` shows the video
  memory in use at the start. Copy the first `RESULTS.md` elsewhere before that: each run replaces it.

`run.bat` was written and checked on Linux. **It has not been run on Windows yet.**

## Delete it all

Delete the `founder-os-voice-test` folder. Models, recordings, results and Python environments are all inside it.
To remove the branch from GitHub as well (from any clone of the repository):

```powershell
git push origin --delete claude/exp-voice-sidecar
```

pip keeps its own download cache outside the folder; `python -m pip cache purge` empties it.

## Results so far (cloud machine, 31 Dec 2026: not the founder's PC)

4 threads of a 2.1 GHz Xeon, no GPU, no microphone; 72 Kokoro lines, 24 of them with a pause in the middle. Compare the
rows with each other; the milliseconds do not predict your PC.

| End of turn | Wait p50 | Wait p95 | Lines cut off |
|---|---|---|---|
| Fixed 1200 ms (the app today) | 1217 ms | 1217 ms | 0 of 72 |
| Fixed 400 ms | 385 ms | 385 ms | 26 of 72 |
| Smart Turn asked at 200 ms | 240 ms | 1216 ms | 27 of 72 |
| Smart Turn asked at 400 ms | 432 ms | 445 ms | 22 of 72 |

| Speech to text on the CPU | Final text after the turn is called over, p50 | p95 | Word errors | Names, terms, figures missed | CPU | RAM |
|---|---|---|---|---|---|---|
| Streaming Zipformer | 60 ms | 116 ms | 10.9 % | 28 of 118 | 0.8 of a core | 131 MB |
| Nemotron 0.6B | 168 ms | 302 ms | 1.5 % | 3 of 118 | 1.1 cores | 913 MB |

Kokoro on the CPU: first audio after 1083 ms for a whole sentence and 511 ms for its first clause (p50). The app already
speaks long sentences clause by clause.

- **Smart Turn is fast but fails the cut-off rule on these voices**: it called 28 of 36 mid-sentence pauses finished,
  usually with high confidence. On 30 of the clips its answers equal those of pipecat's own code exactly, so this is the model, not a
  wrapper bug. Kokoro lets its voice settle before a pause and people often do not, so your recordings decide.
- **Zipformer has the right licence but mishears the business words** (Dubai, churn). **Nemotron is accurate but its
  licence is not on the brief's list.**
- Not run: `base.en` on the CPU (Hugging Face refused), `small.en` and Kokoro on the GPU (no GPU), your own voice.

## What is measured

1. **End of turn.** The app's own Silero detector and `Endpointer` with 1200 ms, the same with 400 ms, and Smart Turn
   v3.2 on top with 1200 ms as the ceiling. Smart Turn is asked once per pause, after 200 ms of quiet (its makers'
   default); a second row asks at 400 ms. A cut-off is a turn called over while there were still words to come.
2. **Speech to text.** Time from "the turn is over" to the final text, word errors, errors on names, terms and figures,
   CPU and RAM. Each engine runs alone in its own process.
3. **Kokoro.** Time until the first audio exists, for a whole first sentence and for its first clause, on CPU and GPU.

Audio is played to the engines in real time, 32 ms at a time. The test lines are the bake-off's 16 phrases, 12 lines
with a pause in the middle and 8 lines with names and money, each in two of four Kokoro voices with room noise.

## Choices made without asking

- **Smart Turn comes from its makers' GitHub** (`pipecat-ai/pipecat`, tag v1.19.0), not Hugging Face, so that one
  address works everywhere. Hugging Face was refused in the cloud session.
- **Whisper `small.en` and `base.en` exist only on Hugging Face** for faster-whisper, so they were not run in the cloud.
  They were left for your PC, as the brief says.
- **Two Python environments.** `.venv` has the CPU `onnxruntime` only. Kokoro on the GPU needs `onnxruntime-gpu`, which
  cannot share an environment with it, so the GPU comparison has `.venv-gpu`.
- **Nemotron: the English 0.6B model with 560 ms chunks**, the variant sherpa-onnx's own examples use most.
- **The pause at a join is trimmed** to the length asked for, because Kokoro adds quiet around every piece it speaks.
- **Your recordings decide the verdict**, for both rules. The Kokoro result is shown beside it. Twelve lines are few: a
  pass means "worth a closer look", not proof.

## Claims in the founder's document, checked (31 Dec 2026)

- "Nemotron needs sherpa-onnx >= 1.13.4": **wrong.** sherpa-onnx's changelog lists support for
  `nemotron-speech-streaming-en-0.6b` in 1.12.22 (updated in 1.13.0), and for the multilingual Nemotron 3.5 in 1.13.3. 1.13.4 added a
  Qualcomm-chip version. This test uses 2.0.4, the current release.
- Smart Turn v3 is real; the current version is v3.2 (8.7 MB for the CPU file).

## Licences

Only Apache-2.0, MIT and CC-BY-4.0 count as candidates in the brief.

| Model | Licence | Candidate? |
|---|---|---|
| Streaming Zipformer English 2023-06-26 | Apache-2.0 (README in its download) | yes |
| Nemotron Speech Streaming en 0.6B | NVIDIA Open Model License (NVIDIA's model card, seen through a web search only) | **no**, measured for information |
| Smart Turn v3.2 | BSD-2-Clause (its GitHub repository) | **not on the list.** It is a permissive licence much like MIT; allowing it is your decision |
| faster-whisper small.en, base.en | MIT (the app's own record) | already in the app |
| Kokoro-82M | Apache-2.0 (the app's own record); its phonemizer and espeak-ng are GPL-3.0 | already in the app |

## Files

`bench.py` runs everything, `measure.py` holds the three tests, `engines.py` the models, `clips.py` and `lines.py` the
test audio, `logic.py` the decisions and scoring, `report.py` the results page, `models.py` the downloads, `record.py`
the recorder. Tests need no model, microphone or network:

```powershell
.venv\Scripts\python.exe -m pytest -q
```
