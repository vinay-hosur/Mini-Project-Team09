import os
from pathlib import Path
from typing import Optional

import psutil
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from nodes.local_scheduler import SCHEDULER
from nodes.metrics import cpu_usage_percent


SUPPORTED_TASK_TYPES = [
    "data_preprocessing",
    "qr_generator",
    "csv_json_converter",
    "image_optimizer",
    "pdf_brief",
    "file_integrity",
]

app = FastAPI(title="CloudCluster Worker")


class TaskExecutionRequest(BaseModel):
    task_id: str
    task_type: str
    input_file: Optional[str] = None
    local_policy: str = "FCFS"
    estimated_execution_time: float = 0.0
    queue_position: int | None = Field(default=None, ge=1)
    time_quantum: float = Field(default=2.0, gt=0, le=60)


def _memory_limits() -> tuple[int, int]:
    """Return container memory limit and free memory in MB when cgroups expose them."""
    for root, limit_name, current_name in (
        (Path("/sys/fs/cgroup"), "memory.max", "memory.current"),
        (Path("/sys/fs/cgroup/memory"), "memory.limit_in_bytes", "memory.usage_in_bytes"),
    ):
        try:
            limit = int((root / limit_name).read_text().strip())
            used = int((root / current_name).read_text().strip())
            if limit < 2**60:
                return max(1, limit // (1024 * 1024)), max(0, (limit - used) // (1024 * 1024))
        except (OSError, ValueError):
            continue
    configured_limit = int(os.getenv("WORKER_RAM_MB", "0"))
    if configured_limit > 0:
        used = int(psutil.Process().memory_info().rss / (1024 * 1024))
        return configured_limit, max(0, configured_limit - used)
    vm = psutil.virtual_memory()
    return int(vm.total / (1024 * 1024)), int(vm.available / (1024 * 1024))


def worker_metrics() -> dict:
    scheduler = SCHEDULER.status()
    total_ram_mb, available_ram_mb = _memory_limits()
    return {
        "status": "Online",
        "cpu_usage": cpu_usage_percent(),
        "ram_usage": round(max(0.0, 100.0 * (total_ram_mb - available_ram_mb) / max(total_ram_mb, 1)), 1),
        "available_ram_mb": available_ram_mb,
        "total_ram_mb": total_ram_mb,
        "total_cores": int(os.getenv("WORKER_CPU_CORES", psutil.cpu_count() or 2)),
        "supported_tasks": SUPPORTED_TASK_TYPES,
        "scheduling_policy": scheduler["scheduling_policy"],
        "time_quantum": scheduler["time_quantum"],
        "queue_length": scheduler["queue_length"],
        "active_jobs": scheduler["active_jobs"],
        "ready_queue": scheduler["ready_queue"],
        "running_task": scheduler["running_task"],
    }


def enqueue_task(payload: TaskExecutionRequest):
    if payload.task_type not in SUPPORTED_TASK_TYPES:
        raise ValueError(f"Unsupported workload: {payload.task_type}")
    request = payload.model_dump()
    return SCHEDULER.enqueue(request)


@app.on_event("startup")
def start_worker_transport():
    SCHEDULER.start()
    from nodes.tcp_server import start_tcp_server
    start_tcp_server()


@app.get("/health")
def health_check():
    return worker_metrics()


@app.get("/capabilities")
def capabilities():
    return {"supported_tasks": SUPPORTED_TASK_TYPES}


@app.post("/execute")
def execute_task(payload: TaskExecutionRequest):
    """Compatibility endpoint; cluster dispatch uses the E3 TCP manager."""
    try:
        item, _ = enqueue_task(payload)
        result = SCHEDULER.wait(item, timeout=300)
        return result
    except TimeoutError as error:
        raise HTTPException(status_code=504, detail=str(error)) from error
    except RuntimeError as error:
        code = 409 if "configured for" in str(error) or "policy can change" in str(error) else 422
        raise HTTPException(status_code=code, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
