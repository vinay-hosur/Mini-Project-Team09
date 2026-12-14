from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
import queue
import threading
import time
from typing import Any

import psutil

from nodes.metrics import cpu_usage_percent
from nodes.task_runner import estimated_burst, run_task, run_task_in_slices, supports_round_robin


POLICIES = {"FCFS", "SJF", "RR"}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class WorkItem:
    payload: dict[str, Any]
    sequence: int
    burst_seconds: float
    events: queue.Queue = field(default_factory=queue.Queue)
    done: threading.Event = field(default_factory=threading.Event)
    runner: Any = None
    result: dict | None = None
    error: str | None = None
    state: str = "QUEUED"
    started_at: str | None = None
    first_started: float | None = None
    intervals: list[dict] = field(default_factory=list)
    current_slice_started: float | None = None
    active_seconds: float = 0.0
    cpu_samples: list[float] = field(default_factory=list)
    ram_samples: list[float] = field(default_factory=list)
    sampler_stop: threading.Event | None = None
    sampler_thread: threading.Thread | None = None


class LocalScheduler:
    """One ready queue per worker; policy changes are allowed only while it is idle."""

    def __init__(self, policy: str = "FCFS", quantum_seconds: float = 2.0):
        policy = policy.upper()
        if policy not in POLICIES or quantum_seconds <= 0:
            raise ValueError("Use FCFS, SJF, or RR and a positive time quantum")
        self._policy = policy
        self._quantum = float(quantum_seconds)
        self._condition = threading.Condition()
        self._ready: deque[WorkItem] = deque()
        self._by_id: dict[str, WorkItem] = {}
        self._sequence = 0
        self._running: WorkItem | None = None
        self._thread: threading.Thread | None = None
        self._process = psutil.Process()

    @property
    def policy(self) -> str:
        with self._condition:
            return self._policy

    def start(self) -> None:
        with self._condition:
            if self._thread and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._run, name="worker-ready-queue", daemon=True)
            self._thread.start()

    def configure(self, policy: str, quantum_seconds: float) -> None:
        policy = policy.upper()
        if policy not in POLICIES or not 0.1 <= quantum_seconds <= 60:
            raise ValueError("Choose FCFS, SJF, or RR and a time quantum from 0.1 to 60 seconds")
        with self._condition:
            if policy == self._policy and float(quantum_seconds) == self._quantum:
                return
            if self._running or self._ready:
                raise RuntimeError("The worker policy can change only when its ready queue is empty")
            self._policy = policy
            self._quantum = float(quantum_seconds)

    def enqueue(self, payload: dict) -> tuple[WorkItem, int]:
        self.start()
        task_id = str(payload.get("task_id", ""))
        if not task_id:
            raise ValueError("A task ID is required")
        with self._condition:
            prior = self._by_id.get(task_id)
            if prior:
                return prior, self._position(prior)
            if payload.get("local_policy", self._policy).upper() != self._policy:
                raise RuntimeError(f"This worker is configured for {self._policy}; change it while the queue is idle")
            if self._policy == "RR" and not supports_round_robin(payload.get("task_type", ""), payload.get("input_file")):
                raise ValueError(f"{payload.get('task_type', 'This workload')} has no safe Round Robin checkpoint for this input")

            self._sequence += 1
            item = WorkItem(
                payload=payload,
                sequence=self._sequence,
                burst_seconds=estimated_burst(
                    payload.get("task_type", ""), payload.get("input_file"),
                    float(payload.get("estimated_execution_time", 0.0)),
                ),
            )
            self._ready.append(item)
            self._by_id[task_id] = item
            position = len(self._ready) + (1 if self._running else 0)
            item.events.put(self._event(item, "QUEUED", queue_position=position))
            self._condition.notify()
            return item, position

    def _position(self, item: WorkItem) -> int:
        if item is self._running:
            return 0
        try:
            return list(self._ready).index(item) + 1
        except ValueError:
            return 0

    def _select_next(self) -> WorkItem:
        if self._policy == "SJF":
            return min(self._ready, key=lambda item: (item.burst_seconds, item.sequence))
        return self._ready[0]

    def _metrics(self) -> dict:
        vm = psutil.virtual_memory()
        try:
            rss_mb = self._process.memory_info().rss / (1024 * 1024)
        except psutil.Error:
            rss_mb = 0.0
        return {
            "cpu_usage": cpu_usage_percent(),
            "ram_usage": round(vm.percent, 1),
            "available_ram_mb": int(vm.available / (1024 * 1024)),
            "worker_rss_mb": round(rss_mb, 2),
            "queue_length": len(self._ready),
            "active_jobs": 1 if self._running else 0,
        }

    def _event(self, item: WorkItem, status: str, **fields) -> dict:
        return {
            "type": "EVENT",
            "task_id": item.payload["task_id"],
            "status": status,
            "at": _utc_now(),
            "metrics": self._metrics(),
            **fields,
        }

    def _run(self) -> None:
        while True:
            with self._condition:
                while not self._ready:
                    self._condition.wait()
                item = self._select_next()
                self._ready.remove(item)
                self._running = item

            if item.first_started is None:
                item.first_started = time.monotonic()
                item.started_at = _utc_now()
            item.state = "RUNNING"
            item.current_slice_started = time.monotonic()
            self._start_sampling(item)
            item.events.put(self._event(item, "RUNNING", started_at=item.started_at, burst_estimate=item.burst_seconds))

            try:
                if self._policy == "RR":
                    complete = self._run_slice(item)
                else:
                    result = run_task(
                        item.payload["task_type"], item.payload.get("input_file"), item.payload["task_id"]
                    )
                    item.result = {"output_file": result}
                    complete = True
                if complete:
                    self._finish(item)
                else:
                    self._pause(item)
            except Exception as error:
                item.error = str(error)
                self._stop_sampling(item)
                self._close_interval(item)
                item.state = "FAILED"
                item.events.put(self._event(item, "FAILED", error_message=item.error))
                item.done.set()
            finally:
                with self._condition:
                    self._running = None
                    if not self._ready:
                        self._condition.notify_all()

    def _run_slice(self, item: WorkItem) -> bool:
        if item.runner is None:
            item.runner = run_task_in_slices(
                item.payload["task_type"], item.payload.get("input_file"), item.payload["task_id"]
            )
        deadline = time.monotonic() + self._quantum
        while time.monotonic() < deadline:
            try:
                next(item.runner)
            except StopIteration as completed:
                item.result = {"output_file": completed.value}
                return True
        return False

    def _start_sampling(self, item: WorkItem) -> None:
        item.sampler_stop = threading.Event()

        def sample_while_running():
            while item.sampler_stop and not item.sampler_stop.wait(0.25):
                metrics = self._metrics()
                item.cpu_samples.append(metrics["cpu_usage"])
                item.ram_samples.append(metrics["worker_rss_mb"])

        item.sampler_thread = threading.Thread(
            target=sample_while_running,
            name=f"worker-metrics-{item.payload['task_id']}",
            daemon=True,
        )
        item.sampler_thread.start()

    @staticmethod
    def _stop_sampling(item: WorkItem) -> None:
        if item.sampler_stop:
            item.sampler_stop.set()
        if item.sampler_thread and item.sampler_thread is not threading.current_thread():
            item.sampler_thread.join(timeout=0.5)
        item.sampler_stop = None
        item.sampler_thread = None

    def _close_interval(self, item: WorkItem) -> None:
        if item.current_slice_started is None:
            return
        ended = time.monotonic()
        start_at = item.started_at if not item.intervals else item.intervals[-1]["resume_at"]
        item.intervals.append({"start": start_at, "end": _utc_now()})
        item.active_seconds += max(0.0, ended - item.current_slice_started)
        item.current_slice_started = None

    def _finish(self, item: WorkItem) -> None:
        self._stop_sampling(item)
        self._close_interval(item)
        item.state = "COMPLETED"
        metrics = self._metrics()
        cpu_samples = item.cpu_samples or [metrics["cpu_usage"]]
        ram_samples = item.ram_samples or [metrics["worker_rss_mb"]]
        item.result.update({
            "status": "COMPLETED",
            "execution_time": round(item.active_seconds, 3),
            "avg_cpu": round(sum(cpu_samples) / len(cpu_samples), 1),
            "peak_cpu": round(max(cpu_samples), 1),
            "avg_ram": round(sum(ram_samples) / len(ram_samples), 2),
            "peak_ram": round(max(ram_samples), 2),
            "gantt_intervals": item.intervals,
            "completed_at": _utc_now(),
        })
        item.events.put(self._event(item, "COMPLETED", result=item.result))
        item.done.set()

    def _pause(self, item: WorkItem) -> None:
        item.state = "PAUSED"
        self._stop_sampling(item)
        self._close_interval(item)
        item.intervals[-1]["resume_at"] = _utc_now()
        item.events.put(self._event(
            item,
            "PAUSED",
            queue_length=len(self._ready) + 1,
            gantt_intervals=item.intervals.copy(),
        ))
        with self._condition:
            self._ready.append(item)
            self._condition.notify()

    def wait(self, item: WorkItem, timeout: float | None = None) -> dict:
        if not item.done.wait(timeout):
            raise TimeoutError("The worker did not finish before the execution timeout")
        if item.error:
            raise RuntimeError(item.error)
        return item.result or {}

    def status(self) -> dict:
        with self._condition:
            return {
                **self._metrics(),
                "scheduling_policy": self._policy,
                "time_quantum": self._quantum,
                "ready_queue": [
                    {"task_id": item.payload["task_id"], "task_type": item.payload["task_type"], "state": item.state}
                    for item in self._ready
                ],
                "running_task": self._running.payload["task_id"] if self._running else None,
            }


SCHEDULER = LocalScheduler()
