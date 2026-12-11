"""Shared helpers for the isolated image tools (run with cache/imgtools-venv python)."""

import json
import subprocess
import sys
import threading
import time

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class GpuMemoryPoller:
    """Sample total GPU memory in use (MiB) with nvidia-smi; best effort, never fatal.

    The figure is device-wide, so it includes other processes; the baseline is
    reported too so callers can subtract it.
    """

    def __init__(self, interval: float = 0.25):
        self.interval = interval
        self.baseline: int | None = None
        self.peak: int | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    @staticmethod
    def sample() -> int | None:
        try:
            completed = subprocess.run(
                ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=5, check=False, creationflags=CREATE_NO_WINDOW,
            )
            return int(completed.stdout.split()[0]) if completed.returncode == 0 else None
        except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
            return None

    def _run(self) -> None:
        while not self._stop.is_set():
            value = self.sample()
            if value is not None:
                self.peak = value if self.peak is None else max(self.peak, value)
            self._stop.wait(self.interval)

    def __enter__(self):
        self.baseline = self.sample()
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._stop.set()
        self._thread.join(timeout=10)

    def report(self) -> dict:
        delta = (self.peak - self.baseline) if self.peak is not None and self.baseline is not None else None
        return {"vram_baseline_mib": self.baseline, "vram_peak_mib": self.peak, "vram_delta_mib": delta}


class Timer:
    def __enter__(self):
        self.start = time.perf_counter()
        return self

    def __exit__(self, *exc) -> None:
        self.seconds = round(time.perf_counter() - self.start, 3)


def emit(payload: dict) -> None:
    """Print the single JSON result line the caller parses (last stdout line)."""
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def fail(message: str, code: int = 2) -> "None":
    sys.stderr.write(message.rstrip() + "\n")
    sys.stderr.flush()
    raise SystemExit(code)
