"""Input-driven selection for each worker's local scheduling policy."""

from pathlib import Path


SMALL_INPUT_LIMIT_BYTES = 256 * 1024
DEFAULT_TIME_QUANTUM_SECONDS = 2.0


def select_local_policy(task_type: str, input_file: str | None, input_size_bytes: int | None = None) -> str:
    """Choose an E1 policy from input size and whether the processor is checkpointable.

    Small jobs avoid preemption overhead and use FCFS. Larger jobs with safe
    processor checkpoints use Round Robin. Larger non-checkpointable jobs use
    SJF, with their estimated execution time as the burst estimate.
    """
    size = input_size_bytes
    if size is None:
        try:
            size = Path(input_file).stat().st_size if input_file else 0
        except OSError:
            size = 0
    size = max(0, int(size or 0))

    if size < SMALL_INPUT_LIMIT_BYTES:
        return "FCFS"

    from nodes.task_runner import supports_round_robin

    if supports_round_robin(task_type, input_file):
        return "RR"
    return "SJF"
