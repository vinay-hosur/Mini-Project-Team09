import unittest
import tempfile
from unittest.mock import patch
from pathlib import Path

from controller.scheduling_policy import SMALL_INPUT_LIMIT_BYTES, select_local_policy
from controller.scheduler_service import SchedulerService
from schedulers.capabilities import get_schedulable_nodes


class InputDrivenSchedulingTests(unittest.TestCase):
    def test_e2_uses_task_type_and_input_size_for_automatic_algorithm(self):
        with tempfile.TemporaryDirectory() as directory:
            small = Path(directory) / "small.csv"
            medium = Path(directory) / "medium.png"
            large_pdf = Path(directory) / "large.pdf"
            small.write_bytes(b"x" * (100 * 1024))
            medium.write_bytes(b"x" * (512 * 1024))
            large_pdf.write_bytes(b"x" * (512 * 1024))

            self.assertEqual(SchedulerService._algorithm_for("csv_json_converter", str(small)), "first_fit")
            self.assertEqual(SchedulerService._algorithm_for("image_optimizer", str(medium)), "min_min")
            self.assertEqual(SchedulerService._algorithm_for("pdf_brief", str(large_pdf)), "max_min")

    def test_small_jobs_use_fcfs_without_requiring_checkpoint_support(self):
        self.assertEqual(select_local_policy("image_optimizer", None, SMALL_INPUT_LIMIT_BYTES - 1), "FCFS")

    def test_larger_checkpointable_jobs_use_round_robin(self):
        with patch("nodes.task_runner.supports_round_robin", return_value=True):
            self.assertEqual(select_local_policy("data_preprocessing", "large.csv", SMALL_INPUT_LIMIT_BYTES), "RR")

    def test_larger_non_checkpointable_jobs_use_sjf(self):
        with patch("nodes.task_runner.supports_round_robin", return_value=False):
            self.assertEqual(select_local_policy("image_optimizer", "large.png", SMALL_INPUT_LIMIT_BYTES), "SJF")

    def test_busy_worker_is_only_eligible_for_its_active_queue_policy(self):
        nodes = {
            "node1": {"status": "Online", "queue_length": 1, "scheduling_policy": "FCFS"},
            "node2": {"status": "Online", "queue_length": 0, "scheduling_policy": "FCFS"},
        }

        self.assertEqual(get_schedulable_nodes("file_integrity", nodes, local_policy="SJF"), ["node2"])

    def test_batch_assignment_keeps_selected_policy_and_rejects_conflicting_worker(self):
        nodes = {
            "node1": {"status": "Online", "queue_length": 1, "scheduling_policy": "FCFS", "cpu_cores": 4, "total_ram_gb": 8},
            "node2": {"status": "Online", "queue_length": 0, "scheduling_policy": "FCFS", "cpu_cores": 4, "total_ram_gb": 8},
        }
        assignment = SchedulerService.schedule_batch(
            [{
                "task_id": "input-job",
                "task_type": "file_integrity",
                "input_file": "large.bin",
                "local_policy": "SJF",
                "allocation_algorithm": "auto",
            }],
            nodes,
        )["input-job"]

        self.assertEqual(assignment["assigned_node"], "node2")
        self.assertEqual(assignment["local_policy"], "SJF")
        self.assertEqual(assignment["time_quantum"], 2.0)


if __name__ == "__main__":
    unittest.main()
