import importlib
import os
from pathlib import Path


def _processor(task_type: str):
    return importlib.import_module(f"tasks.{task_type}.processor")


def supports_round_robin(task_type: str, input_file: str | None) -> bool:
    processor = _processor(task_type)
    supported = getattr(processor, "supports_round_robin", None)
    return callable(getattr(processor, "iter_run", None)) and bool(supported and supported(input_file))


def run_task(task_type: str, input_file: str | None, task_id: str):
    return _processor(task_type).run(input_file, task_id)


def run_task_in_slices(task_type: str, input_file: str | None, task_id: str):
    if not supports_round_robin(task_type, input_file):
        raise ValueError(f"{task_type} has no safe Round Robin checkpoint for this input")
    return _processor(task_type).iter_run(input_file, task_id)


def estimated_burst(task_type: str, input_file: str | None, requested_estimate: float = 0.0) -> float:
    if requested_estimate > 0:
        return requested_estimate
    from schedulers.execution_estimator import estimate_execution_time
    return estimate_execution_time(task_type, input_file, {
        "cpu_cores": max(1, os.cpu_count() or 1),
        "cpu_usage": 0.0,
    })


def input_size(input_file: str | None) -> int:
    try:
        return Path(input_file).stat().st_size if input_file else 0
    except OSError:
        return 0
