"""End-to-end tests for src/pipeline.py.

These run the real orchestrator (ingest -> drift handling -> validate ->
quarantine -> transform -> Parquet/SQLite load -> alerts) against small
hand-built batches in a temp directory, so the reconciliation invariant
rows_in == rows_out + rows_quarantined is checked on the actual outputs.
"""

import json
import sqlite3
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import pipeline  # noqa: E402


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    output_dir = tmp_path / "output"
    data_dir.mkdir()
    monkeypatch.setattr(pipeline, "DATA_DIR", data_dir)
    monkeypatch.setattr(pipeline, "OUTPUT_DIR", output_dir)
    monkeypatch.setattr(pipeline, "ALERTS_PATH", output_dir / "alerts.json")
    return data_dir, output_dir


def write_clean_batch(data_dir, day="day1"):
    pd.DataFrame(
        {
            "device_id": ["SH-001", "SH-002", "SH-003"],
            "timestamp": [
                "2026-09-24T08:00:00",
                "2026-09-24T08:05:00",
                "2026-09-24T08:10:00",
            ],
            "temp_c": [21.5, 19.0, 25.0],
            "humidity": [45.0, 52.5, 40.0],
            "battery_v": [3.9, 4.1, 3.7],
            "status": ["online", "idle", "offline"],
        }
    ).to_csv(data_dir / f"{day}.csv", index=False)


def write_drifted_batch(data_dir, day="day2"):
    # temperature_c alias + firmware_v drift, plus one duplicate, one null
    # device, one out-of-range temp and one invalid status: 6 in, 2 out.
    pd.DataFrame(
        {
            "device_id": ["SH-001", "SH-002", "SH-001", None, "SH-004", "SH-005"],
            "timestamp": [
                "2026-09-25T08:00:00",
                "2026-09-25T08:05:00",
                "2026-09-25T08:00:00",
                "2026-09-25T08:10:00",
                "2026-09-25T08:15:00",
                "2026-09-25T08:20:00",
            ],
            "temperature_c": [21.5, 19.0, 21.5, 22.0, 85.0, 20.0],
            "humidity": [45.0, 52.5, 45.0, 44.0, 41.0, 43.0],
            "battery_v": [3.9, 4.1, 3.9, 3.8, 3.7, 3.6],
            "status": ["online", "idle", "online", "online", "online", "ERROR"],
            "firmware_v": ["v2.3.1"] * 6,
        }
    ).to_csv(data_dir / f"{day}.csv", index=False)


def test_clean_run_summary_and_reconciliation(dirs):
    data_dir, _ = dirs
    write_clean_batch(data_dir)
    summary = pipeline.run("day1")
    assert summary["rows_in"] == 3
    assert summary["rows_out"] == 3
    assert summary["rows_quarantined"] == 0
    assert summary["drift_event_count"] == 0
    assert summary["rows_in"] == summary["rows_out"] + summary["rows_quarantined"]
    assert summary["quarantine_file"] == "output/quarantine_day1.csv"
    assert summary["outputs"] == [
        "output/clean_day1.parquet",
        "output/telemetry.db:telemetry_day1",
    ]


def test_clean_run_writes_parquet_sqlite_and_quarantine(dirs):
    data_dir, output_dir = dirs
    write_clean_batch(data_dir)
    pipeline.run("day1")

    clean = pd.read_parquet(output_dir / "clean_day1.parquet")
    assert len(clean) == 3
    assert list(clean["device_id"]) == ["SH-001", "SH-002", "SH-003"]
    # temp_f is derived in the transform stage: 21.5 C == 70.7 F
    assert clean.loc[0, "temp_f"] == pytest.approx(70.7)

    with sqlite3.connect(output_dir / "telemetry.db") as conn:
        rows = conn.execute(
            "SELECT device_id, temp_f FROM telemetry_day1 ORDER BY timestamp"
        ).fetchall()
    assert [r[0] for r in rows] == ["SH-001", "SH-002", "SH-003"]

    quarantine = pd.read_csv(output_dir / "quarantine_day1.csv")
    assert len(quarantine) == 0
    assert "failure_reason" in quarantine.columns


def test_drifted_run_heals_alias_and_quarantines_bad_rows(dirs):
    data_dir, output_dir = dirs
    write_drifted_batch(data_dir)
    summary = pipeline.run("day2")

    assert summary["rows_in"] == 6
    assert summary["rows_out"] == 2
    assert summary["rows_quarantined"] == 4
    assert summary["rows_in"] == summary["rows_out"] + summary["rows_quarantined"]
    assert summary["drift_event_count"] == 2
    drift_types = {e["type"] for e in summary["drift_events"]}
    assert drift_types == {"column_renamed", "unexpected_column"}

    reasons = summary["quarantine_reasons"]
    assert reasons["duplicate_row"] == 1
    assert reasons["null:device_id"] == 1
    assert reasons["out_of_range:temp_c"] == 1
    assert reasons["invalid_value:status"] == 1

    quarantine = pd.read_csv(output_dir / "quarantine_day2.csv")
    assert len(quarantine) == 4
    assert quarantine["failure_reason"].notna().all()

    clean = pd.read_parquet(output_dir / "clean_day2.parquet")
    assert list(clean["device_id"]) == ["SH-001", "SH-002"]
    assert "firmware_v" not in clean.columns
    assert "temp_c" in clean.columns


def test_alerts_merge_preserves_other_days(dirs):
    data_dir, output_dir = dirs
    output_dir.mkdir(parents=True)
    (output_dir / "alerts.json").write_text(
        json.dumps({"day0": {"rows_in": 10, "rows_out": 9, "rows_quarantined": 1}})
    )
    write_clean_batch(data_dir)
    pipeline.run("day1")

    alerts = json.loads((output_dir / "alerts.json").read_text())
    assert set(alerts) == {"day0", "day1"}
    assert alerts["day0"]["rows_in"] == 10
    assert alerts["day1"]["rows_out"] == 3
    assert "run_at" in alerts["day1"]


def test_rerun_replaces_same_day_outputs(dirs):
    data_dir, output_dir = dirs
    write_clean_batch(data_dir)
    pipeline.run("day1")
    summary = pipeline.run("day1")

    alerts = json.loads((output_dir / "alerts.json").read_text())
    assert list(alerts) == ["day1"]
    with sqlite3.connect(output_dir / "telemetry.db") as conn:
        count = conn.execute("SELECT COUNT(*) FROM telemetry_day1").fetchone()[0]
    assert count == summary["rows_out"] == 3


def test_missing_input_file_raises(dirs):
    with pytest.raises(FileNotFoundError):
        pipeline.run("day9")


def test_log_drift_prints_known_event_types(capsys):
    pipeline._log_drift(
        [
            {
                "type": "column_renamed",
                "detected": "temperature_c",
                "canonical": "temp_c",
                "action": "alias_applied",
            },
            {
                "type": "unexpected_column",
                "column": "firmware_v",
                "action": "dropped",
            },
            {"type": "something_else"},
        ]
    )
    out = capsys.readouterr().out
    assert "column renamed: temperature_c -> temp_c (alias_applied)" in out
    assert "unexpected column: firmware_v (dropped)" in out
    assert "something_else" not in out
