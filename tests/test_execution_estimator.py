import tempfile
import unittest
from pathlib import Path

from schedulers.execution_estimator import estimate_execution_time


class ExecutionEstimatorTests(unittest.TestCase):
    def test_estimator_matches_documented_size_weight_load_and_core_formula(self):
        one_mb = 1024 * 1024
        two_core_node = {"cpu_cores": 2, "cpu_usage": 0}
        four_core_node = {"cpu_cores": 4, "cpu_usage": 0}

        self.assertEqual(estimate_execution_time("qr_generator", None, two_core_node, one_mb), 0.25)
        self.assertEqual(estimate_execution_time("image_optimizer", None, two_core_node, one_mb), 1.25)
        self.assertEqual(estimate_execution_time("file_integrity", None, two_core_node, one_mb), 0.3)
        self.assertEqual(estimate_execution_time("qr_generator", None, four_core_node, one_mb), 0.125)

    def test_estimator_defaults_missing_input_to_one_mb_and_applies_minimum_time(self):
        node = {"cpu_cores": 2, "cpu_usage": 0}
        self.assertEqual(estimate_execution_time("qr_generator", "missing.csv", node), 0.25)
        self.assertEqual(estimate_execution_time("qr_generator", None, {"cpu_cores": 8}, 1), 0.1)

    def test_estimator_uses_cpu_load_in_the_documented_multiplier(self):
        self.assertEqual(
            estimate_execution_time("qr_generator", None, {"cpu_cores": 2, "cpu_usage": 50}, 1024 * 1024),
            0.375,
        )

    def test_existing_empty_file_uses_its_actual_size(self):
        with tempfile.TemporaryDirectory() as directory:
            empty_file = Path(directory) / "empty.bin"
            empty_file.touch()
            self.assertEqual(estimate_execution_time("qr_generator", str(empty_file), {"cpu_cores": 2}), 0.1)


if __name__ == "__main__":
    unittest.main()
