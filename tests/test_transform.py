"""Unit tests for src/transform.py — the self-healing core: alias resolution,
unexpected-column drops, and cleaning of validated rows."""

import pandas as pd
import pytest

from transform import apply_aliases, clean, drop_unexpected

ALIASES = {"temperature_c": "temp_c"}


def test_alias_renames_column_and_logs_event(clean_df):
    df = clean_df.rename(columns={"temp_c": "temperature_c"})
    renamed, events = apply_aliases(df, ALIASES)
    assert "temp_c" in renamed.columns
    assert "temperature_c" not in renamed.columns
    assert renamed["temp_c"].tolist() == [21.5, 19.0]
    assert events == [
        {
            "type": "column_renamed",
            "detected": "temperature_c",
            "canonical": "temp_c",
            "action": "alias_applied",
        }
    ]


def test_alias_missing_is_a_noop(clean_df):
    renamed, events = apply_aliases(clean_df, ALIASES)
    assert events == []
    pd.testing.assert_frame_equal(renamed, clean_df)


def test_alias_and_canonical_both_present_keeps_canonical(clean_df):
    df = clean_df.copy()
    df["temperature_c"] = [99.0, 99.0]  # stale drifted values, must not win
    renamed, events = apply_aliases(df, ALIASES)
    assert renamed["temp_c"].tolist() == [21.5, 19.0]
    assert events[0]["action"] == "both_present_kept_canonical"
    assert events[0]["detected"] == "temperature_c"


def test_apply_aliases_does_not_mutate_input(clean_df):
    df = clean_df.rename(columns={"temp_c": "temperature_c"})
    original = df.copy()
    apply_aliases(df, ALIASES)
    pd.testing.assert_frame_equal(df, original)


def test_drop_unexpected_logs_and_drops(clean_df, schema):
    df = clean_df.copy()
    df["firmware_v"] = ["1.2.3", "1.2.3"]
    df["extra_col"] = [1, 2]
    kept, events = drop_unexpected(df, schema)
    assert "firmware_v" not in kept.columns
    assert "extra_col" not in kept.columns
    assert kept.shape == clean_df.shape
    assert events == [
        {"type": "unexpected_column", "column": "firmware_v", "action": "dropped"},
        {"type": "unexpected_column", "column": "extra_col", "action": "dropped"},
    ]


def test_drop_unexpected_noop_when_clean(clean_df, schema):
    kept, events = drop_unexpected(clean_df, schema)
    assert events == []
    pd.testing.assert_frame_equal(kept, clean_df)


def test_clean_coerces_types_and_adds_temp_f(clean_df, schema):
    df = clean_df.copy()
    df["temp_c"] = ["21.5", "19.0"]  # strings, as they arrive from CSV
    df["humidity"] = ["45.0", "52.5"]
    out = clean(df, schema)
    assert out["temp_c"].tolist() == [21.5, 19.0]
    assert out["temp_f"].tolist() == [70.7, 66.2]
    assert pd.api.types.is_datetime64_any_dtype(out["timestamp"])


def test_clean_dedupes_exact_duplicates(clean_df, schema):
    df = pd.concat([clean_df, clean_df.iloc[[0]]], ignore_index=True)
    out = clean(df, schema)
    assert len(out) == 2
    assert out["device_id"].tolist() == ["SH-001", "SH-002"]


def test_clean_sorts_by_timestamp(clean_df, schema):
    df = clean_df.iloc[::-1].reset_index(drop=True)
    out = clean(df, schema)
    assert out["timestamp"].iloc[0] < out["timestamp"].iloc[1]
    assert out["device_id"].tolist() == ["SH-001", "SH-002"]


def test_clean_bad_numeric_becomes_nan(clean_df, schema):
    df = clean_df.copy()
    df.loc[0, "temp_c"] = "not-a-number"
    out = clean(df, schema)
    assert pd.isna(out.loc[0, "temp_c"])
    assert pd.isna(out.loc[0, "temp_f"])
    assert out.loc[1, "temp_f"] == 66.2


def test_clean_output_column_order(clean_df, schema):
    out = clean(clean_df, schema)
    assert list(out.columns) == list(schema["columns"]) + ["temp_f"]


def test_clean_tolerates_missing_optional_column(clean_df, schema):
    df = clean_df.drop(columns=["battery_v"])
    out = clean(df, schema)
    assert "battery_v" not in out.columns
    assert out["temp_f"].tolist() == [70.7, 66.2]


def test_drifted_day2_style_frame_heals_end_to_end(clean_df, schema):
    """Rename + unknown column, as in the day2 demo batch, heals cleanly."""
    df = clean_df.rename(columns={"temp_c": "temperature_c"})
    df["firmware_v"] = ["1.2.3", "1.2.3"]
    healed, alias_events = apply_aliases(df, ALIASES)
    healed, drop_events = drop_unexpected(healed, schema)
    out = clean(healed, schema)
    assert len(alias_events) == 1
    assert len(drop_events) == 1
    assert list(out.columns) == list(schema["columns"]) + ["temp_f"]
    assert out["temp_c"].tolist() == [21.5, 19.0]
    assert out["temp_f"].tolist() == [70.7, 66.2]
