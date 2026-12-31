# Voice sidecar experiment (throwaway)

Can CPU-only voice parts answer you faster while Qwen4 keeps the whole GPU? This folder measures it. The brief is
`SPEC.md`. The branch `claude/exp-voice-sidecar` is never merged. Nothing outside this folder is changed, and `.env` is
never read.

## Run it on your PC (Windows 11)

You need Git, Python 3.12 (3.11 and 3.13 also work), about 8 GB of free disk and an internet connection. In PowerShell:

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
about 1.5 GB of GPU packages), asks whether to record your voice, measures for about 30 minutes and opens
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
- **The verdict needs every audio set to pass** for the end-of-turn rule (synthetic and your recordings), and your
  recordings for the speech-to-text rule, as the brief says.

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
