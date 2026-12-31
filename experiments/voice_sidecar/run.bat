@echo off
rem Voice sidecar experiment, Windows 11: from a fresh clone to the results in one go. Safe to run again.
rem Everything it makes stays inside this folder. Any arguments go to bench.py, for example: run.bat --quick
setlocal EnableExtensions
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PIP_DISABLE_PIP_VERSION_CHECK=1"

echo == Voice sidecar experiment ==

rem --- Python: 3.12, then 3.11 or 3.13, then whatever "python" is ---------------------------------------------------
set "PY="
where py >nul 2>nul
if errorlevel 1 goto :plain_python
py -3.12 --version >nul 2>nul && set "PY=py -3.12"
if not defined PY py -3.11 --version >nul 2>nul && set "PY=py -3.11"
if not defined PY py -3.13 --version >nul 2>nul && set "PY=py -3.13"
:plain_python
if not defined PY set "PY=python"
%PY% -c "import sys; sys.exit(0 if (3, 11) <= sys.version_info < (3, 14) else 1)" >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Python 3.11, 3.12 or 3.13 is needed. Install 3.12 from https://www.python.org/downloads/ and run this again.
  goto :failed
)

rem --- The CPU environment ------------------------------------------------------------------------------------------
if not exist ".venv\Scripts\python.exe" (
  echo Making the Python environment ...
  %PY% -m venv .venv
  if errorlevel 1 goto :failed
)
echo Installing the CPU packages ^(quick when already there^) ...
".venv\Scripts\python.exe" -m pip install -q -r requirements.txt
if errorlevel 1 (
  echo [ERROR] The install failed. Read the lines above, then run this again.
  goto :failed
)

rem --- The GPU environment, for the comparison with today. A problem here never stops the run. ----------------------
set "GPU_ARG="
nvidia-smi -L >nul 2>nul
if errorlevel 1 (
  echo [INFO] No NVIDIA GPU found: the GPU rows will be listed as not run.
  goto :models
)
set "GPU_ARG=--gpu"
if exist ".venv-gpu\ready.txt" goto :models
echo Installing the GPU packages for the comparison ^(about 1.5 GB, once^) ...
if exist ".venv-gpu" rmdir /s /q ".venv-gpu"
%PY% -m venv .venv-gpu
if errorlevel 1 goto :gpu_failed
".venv-gpu\Scripts\python.exe" -m pip install -q -r requirements-gpu.txt
if errorlevel 1 goto :gpu_failed
rem onnxruntime and onnxruntime-gpu share one folder, so the CPU package goes first (as scripts\enable_tts_gpu.py does).
".venv-gpu\Scripts\python.exe" -m pip uninstall -q -y onnxruntime
if errorlevel 1 goto :gpu_failed
".venv-gpu\Scripts\python.exe" -m pip install -q --no-deps onnxruntime-gpu==1.23.2
if errorlevel 1 goto :gpu_failed
echo ready> ".venv-gpu\ready.txt"
goto :models
:gpu_failed
echo [WARN] The GPU packages did not install: the GPU rows will be listed as not run. The rest goes on.
if exist ".venv-gpu" rmdir /s /q ".venv-gpu"

:models
echo Downloading the models ^(about 1.8 GB, once^) ...
".venv\Scripts\python.exe" models.py %GPU_ARG%
if errorlevel 1 goto :failed

rem --- Your voice ---------------------------------------------------------------------------------------------------
echo.
echo Your own voice decides the verdict. Recording 12 short lines takes about 3 minutes.
choice /c YN /m "Record now (lines you already recorded are kept)"
if errorlevel 2 goto :bench
".venv\Scripts\python.exe" record.py
if errorlevel 1 echo [WARN] Recording did not work. The test goes on with what is there.

:bench
echo.
echo Measuring in real time: about 30 minutes, or half that with run.bat --quick. Leave the PC alone meanwhile.
".venv\Scripts\python.exe" bench.py %*
if errorlevel 1 goto :failed
start "" notepad "results\RESULTS.md"
echo Done. The results are open in Notepad: %~dp0results\RESULTS.md
pause
exit /b 0

:failed
echo.
echo The experiment did not finish.
pause
exit /b 1
