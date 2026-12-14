import csv
import json
import os
import tempfile
import unittest
from pathlib import Path

from tasks.csv_json_converter.processor import run as convert_csv_json


class TextAndDataProcessorTests(unittest.TestCase):
    def test_csv_json_converter_converts_csv_and_json_records(self):
        with tempfile.NamedTemporaryFile(
            mode="w", newline="", encoding="utf-8", suffix=".csv", delete=False
        ) as source:
            writer = csv.DictWriter(source, fieldnames=["name", "score"])
            writer.writeheader()
            writer.writerow({"name": "Ada", "score": "10"})
            input_file = source.name

        csv_output = None
        json_input = None
        json_output = None
        try:
            csv_output = convert_csv_json(input_file, "csv-json-convert-test")
            with open(csv_output, encoding="utf-8") as result:
                self.assertEqual(json.load(result), [{"name": "Ada", "score": "10"}])

            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", suffix=".json", delete=False
            ) as source:
                json.dump([{"name": "Ada", "score": 10}, {"name": "Lin", "city": "Oslo"}], source)
                json_input = source.name

            json_output = convert_csv_json(json_input, "json-csv-convert-test")
            with open(json_output, newline="", encoding="utf-8") as result:
                rows = list(csv.DictReader(result))
            self.assertEqual(rows, [
                {"name": "Ada", "score": "10", "city": ""},
                {"name": "Lin", "score": "", "city": "Oslo"},
            ])
        finally:
            os.unlink(input_file)
            if json_input:
                os.unlink(json_input)
            if csv_output:
                Path(csv_output).unlink(missing_ok=True)
            if json_output:
                Path(json_output).unlink(missing_ok=True)

    def test_processors_require_existing_input_files(self):
        with self.assertRaises(FileNotFoundError):
            convert_csv_json("missing.csv", "missing-converter")


if __name__ == "__main__":
    unittest.main()
