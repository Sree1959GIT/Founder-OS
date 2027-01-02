"""B4-fix3 F29: the graphics memory that speech takes stays the same over a long meeting.

Why it grew: both speech libraries keep freed GPU memory for the *thread* that used it. CTranslate2 (Whisper) has one
cache per thread on Windows, up to 200 MB each; onnxruntime (Kokoro) has a cuDNN work area per thread, and its memory
arena only ever grew, in doubling steps, with every new sentence length. The app called them from asyncio's worker
threads, up to 32 of them, so a long talk left cached memory behind on one thread after the other.

What holds it flat now:
- each engine runs on one thread of its own (`OneThread`), for loading and for every call;
- CTranslate2's cache is capped (`cap_whisper_cache`, before the model loads);
- Kokoro's arena takes what it needs, has a limit, and gives everything back after each line (`arena_options`,
  `Shrinking`), and a line is synthesised in pieces of a limited length (voice/tts.py).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, TypeVar

T = TypeVar("T")

WHISPER_CACHE_ENV = "CT2_CUDA_CACHING_ALLOCATOR_CONFIG"
WHISPER_CACHE_BYTES = 64 * 2**20  # CTranslate2's own default is 200 MB
SHRINK_KEY = "memory.enable_memory_arena_shrinkage"


class OneThread:
    """Runs every call of one engine on the same thread, one after the other. The caller waits for the result."""

    def __init__(self, name: str) -> None:
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix=name)
        self._here = threading.local()

    def __call__(self, work: Callable[..., T], *args: Any) -> T:
        if getattr(self._here, "on", False):
            return work(*args)  # already on it (a test line while the engine loads)

        def run() -> T:
            self._here.on = True
            return work(*args)

        return self._pool.submit(run).result()

    def close(self) -> None:
        self._pool.shutdown(wait=False)


def cap_whisper_cache(size: int = WHISPER_CACHE_BYTES) -> None:
    """CTranslate2 reads this when it makes its cache, so it is set before the model loads: "bin growth, smallest bin,
    largest bin, most bytes kept". A value of the owner's own stays."""
    os.environ.setdefault(WHISPER_CACHE_ENV, f"4,3,12,{size}")


def arena_options(limit_mb: int) -> dict[str, str]:
    """Kokoro's CUDA provider: HEURISTIC as before (M6b), and memory asked for by need, never in doubling steps."""
    return {
        "cudnn_conv_algo_search": "HEURISTIC",
        "arena_extend_strategy": "kSameAsRequested",
        "gpu_mem_limit": str(limit_mb * 2**20),
        "cudnn_conv_use_max_workspace": "0",
    }


class Shrinking:
    """An onnxruntime session whose every run gives the arena's free memory back to the card. The rest is the
    session's own (kokoro-onnx reads its inputs, outputs and path)."""

    def __init__(self, session: Any, run_options: Callable[[], Any]) -> None:
        self._session = session
        self._options = run_options()
        self._options.add_run_config_entry(SHRINK_KEY, "gpu:0")

    def run(self, outputs: Any, inputs: Any, options: Any = None) -> Any:
        return self._session.run(outputs, inputs, options or self._options)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._session, name)


def is_out_of_memory(exc: BaseException) -> bool:
    text = str(exc).lower()
    return any(sign in text for sign in ("out of memory", "failed to allocate", "available memory", "bad_alloc"))


# --- what this process holds on the card ----------------------------------------------------------------------------
def _by_nvml(pid: int) -> float | None:
    """NVML knows it per process on Linux. On Windows (WDDM) the driver does not say, and this is None."""
    try:
        import importlib

        nvml = importlib.import_module("pynvml")
        nvml.nvmlInit()
        try:
            handle = nvml.nvmlDeviceGetHandleByIndex(0)
            for process in nvml.nvmlDeviceGetComputeRunningProcesses(handle):
                if process.pid == pid and process.usedGpuMemory:
                    return float(process.usedGpuMemory)
        finally:
            nvml.nvmlShutdown()
    except Exception:  # NVML raises its own types; any failure means "ask Windows"
        return None
    return None


def windows_query(pid: int) -> str:
    """What Task Manager shows as "Dedicated GPU memory". By its class, whose name is the same in every language of
    Windows (a counter's name is translated)."""
    return (
        "(Get-CimInstance Win32_PerfRawData_GPUPerformanceCounters_GPUProcessMemory "
        f"-Filter \"Name LIKE 'pid[_]{pid}[_]%'\" | Measure-Object DedicatedUsage -Sum).Sum"
    )


def _by_windows(pid: int) -> float | None:
    shell = shutil.which("powershell") or shutil.which("pwsh")
    if os.name != "nt" or shell is None:
        return None
    try:
        done = subprocess.run(
            [shell, "-NoProfile", "-NonInteractive", "-Command", windows_query(pid)],
            capture_output=True, text=True, timeout=20, check=True,
        )  # fmt: skip
        return float(done.stdout.strip()) or None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def process_gpu_gb(pid: int | None = None) -> float | None:
    """The graphics memory of one process (this one by default) in GB. None: this PC does not say."""
    pid = os.getpid() if pid is None else pid
    used = _by_nvml(pid) or _by_windows(pid)
    return None if used is None else round(used / 2**30, 3)


class GpuWatch:
    """B4-fix6 F49 (1 Jan: "restart FounderOS" while FounderOS stayed at 0.96 GB): whose graphics memory grew. What
    this process holds is read every two minutes, in the background, because Windows takes a second to say it. What it
    held once its speech models were loaded is what it needs; only well above that is it to blame."""

    EVERY_S, SETTLED_S = 120.0, 180.0
    LOADED_GB, GREW_GB = 0.3, 0.75

    def __init__(self, read: Callable[[], float | None] | None = None) -> None:
        self._read = read
        self._busy = threading.Lock()
        self._read_at: float | None = None
        self._loaded_at: float | None = None
        self.lowest: float | None = None  # once settled
        self.now: float | None = None

    def refresh(self, at: float | None = None) -> None:
        """One reading, unless the last one is fresh or another is being taken."""
        at = time.monotonic() if at is None else at
        if (self._read_at is not None and at - self._read_at < self.EVERY_S) or not self._busy.acquire(blocking=False):
            return
        try:
            self._read_at, self.now = at, (self._read or process_gpu_gb)()
            if self.now is None or self.now < self.LOADED_GB:
                return
            self._loaded_at = at if self._loaded_at is None else self._loaded_at
            if at - self._loaded_at >= self.SETTLED_S:
                self.lowest = self.now if self.lowest is None else min(self.lowest, self.now)
        finally:
            self._busy.release()

    @property
    def grew(self) -> bool:
        return self.now is not None and self.lowest is not None and self.now - self.lowest >= self.GREW_GB


class Timed:
    """How long a step took, in ms."""

    def __enter__(self) -> Timed:
        self._from, self.ms = time.perf_counter(), 0.0
        return self

    def __exit__(self, *_: object) -> None:
        self.ms = round((time.perf_counter() - self._from) * 1000, 1)
