import threading
import time
import unittest
from unittest.mock import patch

from nodes.local_scheduler import LocalScheduler


class WorkerLocalPolicyTests(unittest.TestCase):
    def _payload(self, task_id, policy="FCFS", estimate=1.0):
        return {
            "task_id": task_id,
            "task_type": "data_preprocessing",
            "input_file": "records.csv",
            "local_policy": policy,
            "estimated_execution_time": estimate,
        }

    def test_fcfs_runs_ready_tasks_in_acceptance_order(self):
        scheduler = LocalScheduler("FCFS")
        started = threading.Event()
        release = threading.Event()
        order = []

        def execute(_task_type, _input_file, task_id):
            order.append(task_id)
            if task_id == "first":
                started.set()
                release.wait(2)
            return f"{task_id}.out"

        with patch("nodes.local_scheduler.run_task", side_effect=execute):
            first, _ = scheduler.enqueue(self._payload("first"))
            self.assertTrue(started.wait(1))
            second, _ = scheduler.enqueue(self._payload("second"))
            third, _ = scheduler.enqueue(self._payload("third"))
            release.set()
            for item in (first, second, third):
                scheduler.wait(item, timeout=2)

        self.assertEqual(order, ["first", "second", "third"])

    def test_sjf_selects_shortest_estimated_ready_burst(self):
        scheduler = LocalScheduler("SJF")
        started = threading.Event()
        release = threading.Event()
        order = []

        def execute(_task_type, _input_file, task_id):
            order.append(task_id)
            if task_id == "blocker":
                started.set()
                release.wait(2)
            return f"{task_id}.out"

        with patch("nodes.local_scheduler.run_task", side_effect=execute):
            blocker, _ = scheduler.enqueue(self._payload("blocker", "SJF", 1.0))
            self.assertTrue(started.wait(1))
            long, _ = scheduler.enqueue(self._payload("long", "SJF", 9.0))
            short, _ = scheduler.enqueue(self._payload("short", "SJF", 2.0))
            release.set()
            for item in (blocker, long, short):
                scheduler.wait(item, timeout=2)

        self.assertEqual(order, ["blocker", "short", "long"])

    def test_round_robin_yields_between_safe_processor_checkpoints(self):
        scheduler = LocalScheduler("RR", quantum_seconds=0.1)
        order = []

        def sliced(_task_type, _input_file, task_id):
            count = 3 if task_id == "long" else 1
            for _ in range(count):
                order.append(task_id)
                time.sleep(0.06)
                yield
            return f"{task_id}.out"

        with patch("nodes.local_scheduler.supports_round_robin", return_value=True), patch(
            "nodes.local_scheduler.run_task_in_slices", side_effect=sliced
        ):
            long, _ = scheduler.enqueue(self._payload("long", "RR", 3.0))
            short, _ = scheduler.enqueue(self._payload("short", "RR", 1.0))
            scheduler.wait(long, timeout=3)
            scheduler.wait(short, timeout=3)

        self.assertEqual(order[0], "long")
        self.assertIn("short", order[1:-1])
        self.assertEqual(order[-1], "long")
        self.assertEqual(len(long.intervals), 2)

    def test_policy_cannot_change_while_a_worker_is_busy(self):
        scheduler = LocalScheduler("FCFS")
        started = threading.Event()
        release = threading.Event()

        def execute(_task_type, _input_file, _task_id):
            started.set()
            release.wait(2)
            return "done.out"

        with patch("nodes.local_scheduler.run_task", side_effect=execute):
            task, _ = scheduler.enqueue(self._payload("active"))
            self.assertTrue(started.wait(1))
            with self.assertRaisesRegex(RuntimeError, "queue is empty"):
                scheduler.configure("SJF", 2.0)
            release.set()
            scheduler.wait(task, timeout=2)


if __name__ == "__main__":
    unittest.main()
