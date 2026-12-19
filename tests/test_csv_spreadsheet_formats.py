import csv
import json
from pathlib import Path

import pytest

from tasks.csv_json_converter.processor import run as convert
from tasks.data_preprocessing.processor import run as preprocess


@pytest.mark.parametrize("delimiter", [",", ";", "\t"])
def test_spreadsheet_csv_workloads_keep_quoted_commas(tmp_path, monkeypatch, delimiter):
    monkeypatch.chdir(tmp_path)
    source = tmp_path / "spreadsheet.csv"
    with source.open("w", newline="", encoding="utf-8-sig") as stream:
        csv.writer(stream, delimiter=delimiter).writerows(
            [("Full Name", "City"), ("Ada", "Denver, CO"), ("Ada", "Denver, CO")]
        )

    converted = Path(convert(str(source), "convert"))
    assert json.loads(converted.read_text(encoding="utf-8")) == [
        {"Full Name": "Ada", "City": "Denver, CO"},
        {"Full Name": "Ada", "City": "Denver, CO"},
    ]

    cleaned = Path(preprocess(str(source), "clean"))
    with cleaned.open(newline="", encoding="utf-8") as stream:
        assert list(csv.reader(stream)) == [["full_name", "city"], ["Ada", "Denver, CO"]]
