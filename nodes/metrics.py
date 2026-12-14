import os
from pathlib import Path
import threading
import time

import psutil


_cpu_lock = threading.Lock()
_cpu_sample: tuple[float, int] | None = None


def cpu_usage_percent() -> float:
    """Measure this worker's cgroup CPU share, with a process-level fallback."""
    global _cpu_sample
    try:
        stat_file = Path("/sys/fs/cgroup/cpu.stat")
        values = dict(line.split() for line in stat_file.read_text().splitlines())
        usage_usec = int(values["usage_usec"])
        now = time.monotonic()
        with _cpu_lock:
            previous = _cpu_sample
            _cpu_sample = (now, usage_usec)
        if previous:
            elapsed = max(0.001, now - previous[0])
            cores = max(1, int(os.getenv("WORKER_CPU_CORES", os.cpu_count() or 1)))
            return round(max(0.0, min(100.0, (usage_usec - previous[1]) / 1_000_000 / elapsed / cores * 100)), 1)
    except (OSError, KeyError, ValueError):
        pass

    cores = max(1, int(os.getenv("WORKER_CPU_CORES", os.cpu_count() or 1)))
    try:
        process = psutil.Process()
        return round(max(0.0, min(100.0, process.cpu_percent(interval=None) / cores)), 1)
    except psutil.Error:
        return 0.0
