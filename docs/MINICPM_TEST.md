# MiniCPM-o 5.5 text test on llama.cpp (roadmap N10)

Founder's PC, Windows 11, RTX 4080 Laptop 12 GB. Evaluation only: no app or `.env` change. **Not yet tried on this PC; report anything that differs.**

Scope: text accuracy against Qwen4. Not voice, video, full duplex or speed (two different engines, so speed is not comparable).

Run the Qwen4 baseline first, from the branch that has `--provider strata` (PR #31, or `main` once merged).

## 1. Baseline: Qwen4 on Strata
With Strata running:
```powershell
cd D:\Founder-OS
.\.venv\Scripts\python.exe scripts\intent_eval.py --provider strata 2>&1 | Tee-Object qwen4_intent.txt
.\.venv\Scripts\python.exe scripts\meeting_sim.py --local --provider strata --script b1 --out data\sim_qwen4
```

## 2. Install llama.cpp with CUDA
Do not use `winget install llama.cpp` for this: that package is the Vulkan build, not CUDA.

1. Open https://github.com/ggml-org/llama.cpp/releases (latest release).
2. Download both zips from the same release: `llama-b<build>-bin-win-cuda-<version>-x64.zip` and `cudart-llama-bin-win-cuda-<version>-x64.zip`. Use the CUDA 13 pair with a recent NVIDIA driver, else the CUDA 12.4 pair.
3. Extract both into `D:\llama.cpp`.
4. Check that the GPU is seen:
```powershell
D:\llama.cpp\llama-server.exe --list-devices
```

## 3. Download the model (about 21 GB, to D:)
```powershell
New-Item -ItemType Directory -Force D:\models\minicpm
curl.exe -L -C - -o D:\models\minicpm\MiniCPM-o-5_5-Q4_K_M.gguf https://huggingface.co/openbmb/MiniCPM-o-5_5-gguf/resolve/main/MiniCPM-o-5_5-Q4_K_M.gguf
```
If the file is not found, check its name on the repository's Files tab. Run the same command again to resume a broken download.

## 4. Start the server (close Strata first)
```powershell
D:\llama.cpp\llama-server.exe -m D:\models\minicpm\MiniCPM-o-5_5-Q4_K_M.gguf --alias minicpm-o --host 127.0.0.1 --port 8089 -c 32768 -np 1 --reasoning off
```
Leave that window open. In a second window, this should list `minicpm-o`:
```powershell
curl.exe http://127.0.0.1:8089/v1/models
```

## 5. Same tests on MiniCPM
```powershell
cd D:\Founder-OS
.\.venv\Scripts\python.exe scripts\intent_eval.py --provider strata --url http://127.0.0.1:8089/v1 --model minicpm-o --timeout 60 2>&1 | Tee-Object minicpm_intent.txt
.\.venv\Scripts\python.exe scripts\meeting_sim.py --local --provider strata --llm-url http://127.0.0.1:8089/v1 --model minicpm-o --script b1 --out data\sim_minicpm
```
`--provider strata` here only means "a local OpenAI-style server on this PC".

The app's own turn time limits still apply in the simulator. If llama.cpp is slow, silences or time-outs are speed failures, not accuracy failures: note them separately.

## 6. Compare
| | Qwen4 | MiniCPM |
|---|---|---|
| intent_eval score | | |
| Simulator (b1): loops / misroutes / filler / new runs | | |

If MiniCPM wins or ties on `b1`, repeat both with `--script all`.

**Pass bar:** beats Qwen4's intent_eval score with no new simulator failures. Otherwise it stays on the Watch list.

## 7. Clean up
Stop llama-server (Ctrl+C) before starting Strata again. To free disk space, delete `D:\models\minicpm`.
