import datetime
import json
import logging
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

from controller.database import SessionLocal
from controller.task_manager import TaskManager
from controller.telemetry import record_resource_feedback


logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 3
CONNECT_TIMEOUT = 1.0
ACK_TIMEOUT = 5.0
RESULT_IDLE_TIMEOUT = 30.0
MAX_EXECUTION_SECONDS = 900.0
_BATCH_EXECUTOR = ThreadPoolExecutor(max_workers=50, thread_name_prefix="cloudcluster-tcp")


class WorkerRejected(Exception):
    pass


class DispatchFailure(Exception):
    pass


def _address(endpoint: str) -> tuple[str, int]:
    parsed = urlparse(endpoint if "://" in endpoint else f"tcp://{endpoint}")
    if parsed.scheme != "tcp" or not parsed.hostname or not parsed.port:
        raise ValueError(f"Invalid worker TCP endpoint: {endpoint}")
    return parsed.hostname, parsed.port


def _send(sock: socket.socket, value: dict) -> None:
    sock.sendall((json.dumps(value, separators=(",", ":")) + "\n").encode("utf-8"))


def _receive(reader, sock: socket.socket, timeout: float) -> dict:
    sock.settimeout(timeout)
    raw = reader.readline(1024 * 1024 + 1)
    if not raw or len(raw) > 1024 * 1024:
        raise DispatchFailure("The worker closed the TCP channel before returning a result")
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise DispatchFailure("The worker returned an invalid TCP message") from error
    if not isinstance(value, dict):
        raise DispatchFailure("The worker returned an invalid TCP message")
    return value


def _configure_worker(endpoint: str, policy: str, quantum: float) -> None:
    host, port = _address(endpoint)
    with socket.create_connection((host, port), timeout=CONNECT_TIMEOUT) as sock:
        reader = sock.makefile("rb")
        _send(sock, {"type": "CONFIGURE", "policy": policy, "time_quantum": quantum})
        response = _receive(reader, sock, ACK_TIMEOUT)
        if response.get("type") == "REJECTED":
            raise WorkerRejected(response.get("error", "The worker rejected its scheduling policy"))
        if response.get("type") != "CONFIGURED":
            raise DispatchFailure("The worker did not confirm its scheduling policy")


def _dispatch_tcp(endpoint: str, payload: dict, on_ack, on_event):
    host, port = _address(endpoint)
    acknowledged = False
    last_error = "The worker could not be reached"
    for attempt in range(MAX_ATTEMPTS):
        try:
            _configure_worker(endpoint, payload["local_policy"], payload["time_quantum"])
            with socket.create_connection((host, port), timeout=CONNECT_TIMEOUT) as sock:
                reader = sock.makefile("rb")
                _send(sock, {"type": "EXECUTE", "task": payload})
                first = _receive(reader, sock, ACK_TIMEOUT)
                if first.get("type") == "REJECTED":
                    raise WorkerRejected(first.get("error", "The worker rejected this task"))
                if first.get("type") != "ACK" or first.get("task_id") != payload["task_id"]:
                    raise DispatchFailure("The worker did not acknowledge this task")
                acknowledged = True
                on_ack(first)
                deadline = time.monotonic() + MAX_EXECUTION_SECONDS
                while time.monotonic() < deadline:
                    frame = _receive(reader, sock, RESULT_IDLE_TIMEOUT)
                    if frame.get("type") == "RESOURCE":
                        on_event(frame)
                        continue
                    if frame.get("type") == "RESULT":
                        if frame.get("error"):
                            raise DispatchFailure(frame["error"])
                        return frame.get("result") or {}
                    if frame.get("type") == "EVENT":
                        on_event(frame)
                        if frame.get("status") == "COMPLETED":
                            return frame.get("result") or {}
                        if frame.get("status") == "FAILED":
                            raise DispatchFailure(frame.get("error_message", "The worker failed this task"))
                        continue
                    if frame.get("type") == "REJECTED":
                        raise WorkerRejected(frame.get("error", "The worker rejected this task"))
                    raise DispatchFailure("The worker returned an unexpected TCP message")
                raise DispatchFailure("The worker exceeded the 15 minute execution limit")
        except WorkerRejected:
            raise
        except (OSError, TimeoutError, DispatchFailure) as error:
            last_error = str(error) or last_error
            if acknowledged:
                raise DispatchFailure(last_error) from error
            if attempt + 1 < MAX_ATTEMPTS:
                time.sleep(0.2 * (2 ** attempt))
    raise DispatchFailure(f"No acknowledgement after {MAX_ATTEMPTS} attempts: {last_error}")


def _parse_time(value: str | None, fallback: datetime.datetime) -> datetime.datetime:
    if not value:
        return fallback
    try:
        parsed = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo:
            parsed = parsed.astimezone(datetime.timezone.utc).replace(tzinfo=None)
        return parsed
    except ValueError:
        return fallback


class ExecutionService:
    @staticmethod
    def configure_worker(endpoint: str, policy: str, quantum: float) -> None:
        _configure_worker(endpoint, policy, quantum)

    @staticmethod
    def dispatch_batch(jobs: list[dict], max_workers: int = 50):
        """Open one E3 TCP stream per task; E1 owns queue order and execution."""
        if not jobs:
            return
        by_worker = {}
        for job in jobs:
            by_worker.setdefault(job["node_url"], []).append(job)

        futures = []
        for worker_jobs in by_worker.values():
            worker_jobs.sort(key=lambda job: (job.get("queue_position") or 0, job["task_id"]))
            previous_ack = None
            for job in worker_jobs:
                acknowledged = threading.Event()
                futures.append(_BATCH_EXECUTOR.submit(
                    ExecutionService.dispatch_to_node,
                    **job,
                    _previous_ack=previous_ack,
                    _next_ack=acknowledged,
                ))
                previous_ack = acknowledged
        for future in futures:
            future.result()

    @staticmethod
    def dispatch_to_node(node_url: str, task_id: str, task_type: str, input_file: str | None,
                         local_policy: str = "FCFS", time_quantum: float = 2.0,
                         estimated_execution_time: float = 0.0, queue_position: int | None = None,
                         _previous_ack=None, _next_ack=None):
        """Send task, wait for worker ACK, then route status, metrics, and result to E4."""
        db = SessionLocal()
        output_file = None
        try:
            if _previous_ack is not None:
                _previous_ack.wait(timeout=MAX_ATTEMPTS * (ACK_TIMEOUT + 1))
            task = TaskManager.get_task(db, task_id)
            if not task:
                return
            TaskManager.begin_execution(db, task_id)
            payload = {
                "task_id": task_id,
                "task_type": task_type,
                "input_file": input_file,
                "local_policy": local_policy,
                "estimated_execution_time": estimated_execution_time,
                "time_quantum": time_quantum,
                "queue_position": queue_position,
            }

            def on_ack(frame):
                TaskManager.update_status(db, task_id, "READY")
                if _next_ack is not None:
                    _next_ack.set()

            def on_event(frame):
                if frame.get("type") == "RESOURCE":
                    node_id = task.assigned_node
                    if node_id:
                        record_resource_feedback(node_id, frame)
                    return
                state = frame.get("status")
                now = datetime.datetime.utcnow()
                if state == "RUNNING":
                    TaskManager.update_status(db, task_id, "RUNNING", {
                        "start_time": task.start_time or _parse_time(frame.get("started_at"), now),
                    })
                elif state == "PAUSED":
                    TaskManager.update_status(db, task_id, "PAUSED", {
                        "gantt_intervals": json.dumps(frame.get("gantt_intervals", [])),
                    })
                elif state == "FAILED":
                    TaskManager.update_status(db, task_id, "FAILED", {
                        "completion_time": now,
                        "error_message": frame.get("error_message", "The worker could not execute this task"),
                    })
                elif state == "COMPLETED":
                    result = frame.get("result") or {}
                    output_file = result.get("output_file")
                    completed_at = _parse_time(result.get("completed_at"), now)
                    current = TaskManager.get_task(db, task_id)
                    submitted_at = current.submission_time if current else None
                    turnaround = max(0.0, (completed_at - submitted_at).total_seconds()) if submitted_at else 0.0
                    execution_time = float(result.get("execution_time", 0.0))
                    waiting = max(0.0, turnaround - execution_time)
                    TaskManager.update_status(db, task_id, "COMPLETED", {
                        "output_file": output_file,
                        "completion_time": completed_at,
                        "waiting_time": round(waiting, 3),
                        "turnaround_time": round(turnaround, 3),
                        "execution_time": execution_time,
                        "avg_cpu": float(result.get("avg_cpu", 0.0)),
                        "peak_cpu": float(result.get("peak_cpu", 0.0)),
                        "avg_ram": float(result.get("avg_ram", 0.0)),
                        "peak_ram": float(result.get("peak_ram", 0.0)),
                        "gantt_intervals": json.dumps(result.get("gantt_intervals", [])),
                    })

            try:
                result = _dispatch_tcp(node_url, payload, on_ack, on_event)
                output_file = result.get("output_file") if isinstance(result, dict) else None
                if result and result.get("status") == "COMPLETED":
                    if TaskManager.get_task(db, task_id).status != "COMPLETED":
                        on_event({"type": "EVENT", "status": "COMPLETED", "result": result})
            except WorkerRejected as error:
                TaskManager.update_status(db, task_id, "FAILED", {
                    "completion_time": datetime.datetime.utcnow(),
                    "error_message": str(error),
                })
            except DispatchFailure as error:
                state = "DISPATCH_FAILED" if "acknowledgement" in str(error).lower() or "could not be reached" in str(error).lower() else "FAILED"
                TaskManager.update_status(db, task_id, state, {
                    "completion_time": datetime.datetime.utcnow(),
                    "error_message": str(error),
                })
        except Exception as error:
            logger.exception("Execution feedback handling failed for task %s", task_id)
            try:
                TaskManager.update_status(db, task_id, "FAILED", {
                    "completion_time": datetime.datetime.utcnow(),
                    "error_message": str(error),
                })
            except Exception:
                db.rollback()
        finally:
            if _next_ack is not None:
                _next_ack.set()
            if not TaskManager.get_task(db, task_id):
                TaskManager.cleanup_artifact(input_file)
                TaskManager.cleanup_artifact(output_file)
            db.close()
