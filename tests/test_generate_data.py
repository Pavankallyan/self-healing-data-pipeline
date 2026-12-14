"""Unit tests for src/generate_data.py.

The demo numbers in the README (1,000 clean day1 rows; 1,010 day2 rows with
49 quarantined) only hold if the generator stays deterministic and injects
exactly the problems it logs, so these tests pin both.
"""

import sys

import pandas as pd
import pytest

import generate_data as gen


def test_constants():
    assert gen.N_ROWS == 1000
    assert gen.SEED_DAY1 == 42
    assert gen.SEED_DAY2 == 123
    assert gen.DEVICES == [f"SH-{i:03d}" for i in range(1, 11)]
    assert gen.STATUSES == ["online", "idle", "offline"]
    assert gen.INVALID_STATUSES == ["ERROR", "maintenance"]
    assert gen.FIRMWARE_VERSIONS == ["v2.3.1", "v2.4.0"]


def test_make_clean_shape_and_columns():
    df = gen.make_clean(50, seed=1, day="24")
    assert df.shape == (50, 6)
    assert list(df.columns) == [
        "device_id",
        "timestamp",
        "temp_c",
        "humidity",
        "battery_v",
        "status",
    ]


def test_make_clean_is_deterministic():
    first = gen.make_clean(100, seed=gen.SEED_DAY1, day="24")
    second = gen.make_clean(100, seed=gen.SEED_DAY1, day="24")
    pd.testing.assert_frame_equal(first, second)


def test_make_clean_seed_changes_output():
    first = gen.make_clean(100, seed=1, day="24")
    second = gen.make_clean(100, seed=2, day="24")
    assert not first.equals(second)


def test_make_clean_has_no_nulls_and_valid_categories():
    df = gen.make_clean(gen.N_ROWS, seed=gen.SEED_DAY1, day="24")
    assert df.isna().sum().sum() == 0
    assert set(df["device_id"]) <= set(gen.DEVICES)
    assert set(df["status"]) <= set(gen.STATUSES)


def test_make_clean_values_stay_in_schema_ranges():
    df = gen.make_clean(gen.N_ROWS, seed=gen.SEED_DAY1, day="24")
    # config/schema.json ranges: temp_c -40..60, humidity 0..100, battery 2.5..4.2
    assert df["temp_c"].between(-40.0, 60.0).all()
    assert df["humidity"].between(0.0, 100.0).all()
    assert df["battery_v"].between(2.5, 4.2).all()


def test_make_clean_timestamps_fall_on_requested_day():
    df = gen.make_clean(200, seed=7, day="25")
    assert df["timestamp"].str.startswith("2026-09-25T").all()
    parsed = pd.to_datetime(df["timestamp"])
    assert parsed.dt.hour.between(0, 23).all()


@pytest.fixture
def day2():
    clean = gen.make_clean(gen.N_ROWS, seed=gen.SEED_DAY2, day="25")
    return gen.inject_problems(clean, seed=gen.SEED_DAY2 + 999)


def test_inject_problems_schema_drift(day2):
    df, log = day2
    assert "temperature_c" in df.columns
    assert "temp_c" not in df.columns
    assert set(df["firmware_v"]) <= set(gen.FIRMWARE_VERSIONS)
    assert log["column_renamed_temp_c_to_temperature_c"] == 1
    assert log["new_column_firmware_v"] == 1


def test_inject_problems_row_count_and_duplicates(day2):
    df, log = day2
    assert len(df) == gen.N_ROWS + 10
    assert log["duplicate_rows"] == 10
    assert int(df.duplicated().sum()) == 10


def test_inject_problems_null_counts(day2):
    df, log = day2
    assert int(df["device_id"].isna().sum()) == log["null_device_id"] == 6
    assert int(df["temperature_c"].isna().sum()) == log["null_temperature_c"] == 5
    assert int(df["timestamp"].isna().sum()) == log["null_timestamp"] == 4


def test_inject_problems_out_of_range_counts(day2):
    df, log = day2
    temps = pd.to_numeric(df["temperature_c"], errors="coerce")
    assert int((temps == 85.0).sum()) == log["out_of_range_temperature_c"] == 4
    assert int((df["humidity"] == 150.0).sum()) == log["out_of_range_humidity"] == 3
    battery = pd.to_numeric(df["battery_v"], errors="coerce")
    assert int((battery == -1.0).sum()) == log["out_of_range_battery_v"] == 3


def test_inject_problems_wrong_type_counts(day2):
    df, log = day2
    assert int((df["temperature_c"] == "twenty-two").sum()) == 4
    assert int((df["battery_v"] == "low").sum()) == 4
    assert log["wrong_type_temperature_c"] == 4
    assert log["wrong_type_battery_v"] == 4


def test_inject_problems_invalid_statuses(day2):
    df, log = day2
    invalid = df["status"].isin(gen.INVALID_STATUSES)
    assert int(invalid.sum()) == log["invalid_status"] == 6


def test_inject_problems_is_deterministic():
    clean = gen.make_clean(gen.N_ROWS, seed=gen.SEED_DAY2, day="25")
    first, first_log = gen.inject_problems(clean.copy(), seed=gen.SEED_DAY2 + 999)
    second, second_log = gen.inject_problems(clean.copy(), seed=gen.SEED_DAY2 + 999)
    pd.testing.assert_frame_equal(first, second)
    assert first_log == second_log


def test_main_writes_both_batches(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(gen, "DATA_DIR", tmp_path)
    monkeypatch.setattr(sys, "argv", ["generate_data.py"])
    gen.main()
    day1 = pd.read_csv(tmp_path / "day1.csv")
    day2 = pd.read_csv(tmp_path / "day2.csv")
    assert len(day1) == 1000
    assert len(day2) == 1010
    assert "temp_c" in day1.columns
    assert "temperature_c" in day2.columns
    out = capsys.readouterr().out
    assert "day1: wrote 1000 clean rows" in out
    assert "day2: wrote 1010 rows" in out


def test_main_single_day(tmp_path, monkeypatch):
    monkeypatch.setattr(gen, "DATA_DIR", tmp_path)
    monkeypatch.setattr(sys, "argv", ["generate_data.py", "--day", "day1"])
    gen.main()
    assert (tmp_path / "day1.csv").exists()
    assert not (tmp_path / "day2.csv").exists()
