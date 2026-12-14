import json
import os
from queue import Empty
import socketserver
import threading
import time

from pydantic import ValidationError

from nodes.local_scheduler import SCHEDULER
from nodes.worker_runtime import TaskExecutionRequest, enqueue_task, worker_metrics


MAX_FRAME_BYTES = 1024 * 1024
_SERVER = None


def _send(handler, value: dict) -> None:
    handler.wfile.write((json.dumps(value, separators=(",", ":")) + "\n").encode("utf-8"))
    handler.wfile.flush()


class WorkerTCPHandler(socketserver.StreamRequestHandler):
    def handle(self):
        raw = self.rfile.readline(MAX_FRAME_BYTES + 1)
        if not raw or len(raw) > MAX_FRAME_BYTES:
            _send(self, {"type": "REJECTED", "error": "The TCP message is empty or too large."})
            return
        try:
            message = json.loads(raw)
            if not isinstance(message, dict):
                raise ValueError("A JSON object is required")
            command = message.get("type")
            if command == "HEALTH":
                _send(self, {"type": "HEALTH", **worker_metrics()})
                return
            if command == "CONFIGURE":
                SCHEDULER.configure(message.get("policy", "FCFS"), float(message.get("time_quantum", 2.0)))
                _send(self, {"type": "CONFIGURED", **worker_metrics()})
                return
            if command != "EXECUTE":
                raise ValueError("Expected CONFIGURE or EXECUTE")
            payload = TaskExecutionRequest.model_validate(message.get("task", {}))
            item, position = enqueue_task(payload)
            _send(self, {
                "type": "ACK",
                "task_id": payload.task_id,
                "queue_position": position,
                "queue_length": worker_metrics()["queue_length"],
                "accepted_at": time.time(),
            })
            self._stream_events(item)
        except (ValueError, RuntimeError, ValidationError, TypeError) as error:
            _send(self, {"type": "REJECTED", "error": str(error)})

    def _stream_events(self, item):
        while True:
            try:
                event = item.events.get(timeout=0.75)
                _send(self, event)
                if event.get("status") in {"COMPLETED", "FAILED"}:
                    return
            except Empty:
                if item.done.is_set():
                    _send(self, {"type": "RESULT", "task_id": item.payload["task_id"], "result": item.result, "error": item.error})
                    return
                _send(self, {"type": "RESOURCE", "task_id": item.payload["task_id"], **worker_metrics()})


class WorkerTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def start_tcp_server() -> None:
    global _SERVER
    if _SERVER:
        return
    port = int(os.getenv("WORKER_TCP_PORT", "9001"))
    _SERVER = WorkerTCPServer(("0.0.0.0", port), WorkerTCPHandler)
    thread = threading.Thread(target=_SERVER.serve_forever, name="worker-tcp-listener", daemon=True)
    thread.start()
