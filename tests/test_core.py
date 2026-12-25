"""阶段 A 基础单元测试：配置、时间、区间、脱敏、只读连接。"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

from manctimemcp import sanitize
from manctimemcp.config import load_settings
from manctimemcp.db import (
    inspect_schema,
    readonly_database,
    require_timeline_report_id,
    timeline_status,
)
from manctimemcp.errors import INVALID_ARGUMENT, ConfigError, ServiceError
from manctimemcp.intervals import (
    MergedIndex,
    clip_merged,
    intersect_merged,
    merge_intervals,
    subtract_merged,
    union_length,
)
from manctimemcp.timeutil import (
    build_buckets,
    detect_dst_transition,
    format_local,
    local_timezone_label,
    parse_db_time,
    parse_input_datetime,
    resolve_bucket_kind,
    to_seconds,
)

from synth import SynthBuilder


def test_config_defaults_without_file(tmp_path: Path) -> None:
    settings = load_settings(tmp_path / "missing.toml")
    assert settings.include_window_titles is False
    assert settings.db_path.name == "ManicTimeReports.db"


def test_config_reads_custom_path_with_spaces_and_chinese(tmp_path: Path) -> None:
    db_dir = tmp_path / "含 空格 目录"
    db_file = db_dir / "ManicTimeReports.db"
    config = tmp_path / "config.toml"
    config.write_text(
        "[database]\n"
        f"path = '{db_file.as_posix()}'\n"
        "[privacy]\n"
        "include_window_titles = true\n",
        encoding="utf-8",
    )
    settings = load_settings(config)
    assert settings.db_path == db_file.resolve()
    assert settings.include_window_titles is True


def test_config_rejects_invalid_types(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text('[privacy]\ninclude_window_titles = "yes"\n', encoding="utf-8")
    with pytest.raises(ConfigError):
        load_settings(config)


def test_parse_input_datetime_formats() -> None:
    assert parse_input_datetime("2026-12-24", "start") == datetime(2026, 12, 24)
    assert parse_input_datetime("2026-12-24T09:00:00", "start") == datetime(
        2026, 12, 24, 9, 0, 0
    )
    for bad in ("", "2026/12/24", "2026-02-30", "2026-12-24T09:00:00+08:00", "2026-12-24T09:00:00Z"):
        with pytest.raises(ServiceError) as excinfo:
            parse_input_datetime(bad, "start")
        assert excinfo.value.code == INVALID_ARGUMENT


def test_parse_db_time_and_format() -> None:
    assert parse_db_time("1970-01-01 00:00:00") == 0
    assert parse_db_time("2026-12-24 09:00:00") == to_seconds(datetime(2026, 12, 24, 9))
    assert parse_db_time("2026-12-24T09:00:00") is None
    assert parse_db_time("not-a-time") is None
    assert format_local(datetime(2026, 1, 2, 3, 4, 5)) == "2026-01-02 03:04:05"
    assert local_timezone_label(datetime(2026, 1, 1)).startswith("UTC")


def test_bucket_resolution_and_boundaries() -> None:
    start = parse_input_datetime("2026-12-24", "start")
    end = parse_input_datetime("2026-12-25", "end")
    assert resolve_bucket_kind("auto", start, end) == "day"
    assert resolve_bucket_kind("auto", start, parse_input_datetime("2027-01-25", "end")) == "month"

    week_buckets = build_buckets(
        "week",
        parse_input_datetime("2026-12-23", "start"),
        parse_input_datetime("2027-01-05", "end"),
        parse_input_datetime("2027-01-05", "end"),
    )
    assert week_buckets[0][0] == datetime(2026, 12, 23)  # clipped to range start
    assert week_buckets[0][1] == datetime(2026, 12, 28)  # next Monday
    assert week_buckets[1][0] == datetime(2026, 12, 28)
    assert week_buckets[-1][0] == datetime(2027, 1, 4)
    assert week_buckets[-1][1] == datetime(2027, 1, 5)

    month_buckets = build_buckets(
        "month",
        parse_input_datetime("2026-01-15", "start"),
        parse_input_datetime("2026-04-02", "end"),
        parse_input_datetime("2026-04-02", "end"),
    )
    assert [b[0] for b in month_buckets] == [
        datetime(2026, 1, 15),
        datetime(2026, 2, 1),
        datetime(2026, 3, 1),
        datetime(2026, 4, 1),
    ]
    assert month_buckets[-1][1] == datetime(2026, 4, 2)

    year_buckets = build_buckets(
        "year",
        parse_input_datetime("2025-06-01", "start"),
        parse_input_datetime("2027-02-01", "end"),
        parse_input_datetime("2027-02-01", "end"),
    )
    assert [b[0].year for b in year_buckets] == [2025, 2026, 2027]


def test_too_many_buckets_rejected() -> None:
    start = parse_input_datetime("2024-01-01", "start")
    end = parse_input_datetime("2026-01-01", "end")
    with pytest.raises(ServiceError) as excinfo:
        build_buckets("day", start, end, end)
    assert excinfo.value.code == INVALID_ARGUMENT


def test_future_buckets_excluded() -> None:
    start = parse_input_datetime("2026-12-24", "start")
    end = parse_input_datetime("2026-12-27", "end")
    effective = parse_input_datetime("2026-12-25T10:00:00", "effective")
    buckets = build_buckets("day", start, end, effective)
    assert [(b[0].day, b[1].day) for b in buckets] == [(24, 25), (25, 26)]


def test_dst_detection(monkeypatch: pytest.MonkeyPatch) -> None:
    states = {0: 0, 1: 0, 2: 1, 3: 1}

    def fake_isdst(value: datetime) -> int:
        return states.get(value.day, 1)

    monkeypatch.setattr("manctimemcp.timeutil._isdst_at", fake_isdst)
    assert detect_dst_transition(datetime(2026, 1, 1), datetime(2026, 1, 3)) is True
    assert detect_dst_transition(datetime(2026, 1, 3), datetime(2026, 1, 5)) is False


def test_interval_operations() -> None:
    merged = merge_intervals([(0, 10), (5, 15), (20, 30), (30, 40), (50, 50)])
    assert merged == [(0, 15), (20, 40)]
    assert union_length([(0, 10), (5, 15), (20, 30)]) == 25
    assert intersect_merged([(0, 10), (20, 30)], [(5, 25)]) == [(5, 10), (20, 25)]
    assert subtract_merged([(0, 100)], [(10, 20), (30, 40)]) == [(0, 10), (20, 30), (40, 100)]
    assert subtract_merged([(0, 100)], [(0, 100)]) == []
    assert clip_merged([(0, 15), (20, 40)], 10, 25) == [(10, 15), (20, 25)]
    index = MergedIndex(merged)
    assert index.intersection_length(5, 25) == 15
    assert index.intersections(5, 25) == [(5, 15), (20, 25)]
    assert index.intersection_length(15, 20) == 0


def test_sanitize_domain() -> None:
    assert sanitize.normalize_domain("https://alice:secret@www.Example.com:8443/a?token=SECRET#x") == "example.com"
    assert sanitize.normalize_domain("Example.COM/path?token=1") == "example.com"
    assert sanitize.normalize_domain("alice:secret@example.com") == "example.com"
    assert sanitize.normalize_domain("sub.example.com.") == "sub.example.com"
    assert sanitize.normalize_domain("http://[::1]:8080/") == "::1"
    assert sanitize.normalize_domain("0.0.0.0") == "0.0.0.0"
    assert sanitize.normalize_domain("中文.example") == "xn--fiq228c.example"
    for bad in ("", "   ", "not a domain", "https://", "a..b", "bad_host/?x=1\nmore"):
        assert sanitize.normalize_domain(bad) is None


def test_sanitize_filename() -> None:
    assert sanitize.sanitize_filename(r"C:\Users\Alice\secret\report.docx") == "report.docx"
    assert sanitize.sanitize_filename("/home/alice/notes.txt") == "notes.txt"
    assert sanitize.sanitize_filename("plain %20_ file.txt") == "plain %20_ file.txt"
    assert sanitize.sanitize_filename("  ") is None
    assert sanitize.sanitize_filename(None) is None
    long_name = sanitize.sanitize_filename("a" * 300 + ".txt")
    assert long_name is not None and len(long_name) <= sanitize.MAX_NAME_LENGTH


def test_sanitize_window_title_and_sensitive_app() -> None:
    raw = (
        r"C:\Users\Alice\secret\report.docx - Word "
        "https://x.com/a?token=SECRET alice@example.com "
        "Bearer abcdef123456 token=ABCDEF"
    )
    sanitized = sanitize.sanitize_window_title(raw)
    assert sanitized is not None
    assert "Alice" not in sanitized
    assert "SECRET" not in sanitized
    assert "ABCDEF" not in sanitized
    assert "alice@example.com" not in sanitized
    assert "abcdef123456" not in sanitized
    assert "report.docx" in sanitized
    assert sanitize.sanitize_window_title("Vault - 1Password", sensitive_app=True) is None
    assert sanitize.is_sensitive_app("KeePassXC") is True
    assert sanitize.is_sensitive_app("Visual Studio Code") is False


def test_readonly_connection_and_schema(tmp_path: Path) -> None:
    db_path = tmp_path / "synth.db"
    builder = SynthBuilder(db_path)
    builder.add_all_timelines()
    builder.add_active("2026-01-01 09:00:00", "2026-01-01 10:00:00")
    builder.build()

    with readonly_database(db_path) as connection:
        info = inspect_schema(connection)
        assert require_timeline_report_id(info, "computer_usage") == 2
        assert timeline_status(info, "applications") == (True, None)
        with pytest.raises(sqlite3.OperationalError):
            connection.execute("INSERT INTO Ar_Timeline (ReportId, SchemaName) VALUES (99, 'x')")
        with pytest.raises(sqlite3.OperationalError):
            connection.execute("CREATE TABLE extra (id INTEGER)")

    with pytest.raises(ServiceError) as excinfo:
        with readonly_database(tmp_path / "missing.db"):
            pass
    assert excinfo.value.code == "database_unavailable"
    assert not (tmp_path / "missing.db").exists()


def test_ambiguous_timeline_reported(tmp_path: Path) -> None:
    db_path = tmp_path / "dupe.db"
    builder = SynthBuilder(db_path)
    builder.add_timeline("applications", 3)
    builder.add_timeline("applications", 33)
    builder.build()
    with readonly_database(db_path) as connection:
        info = inspect_schema(connection)
        assert timeline_status(info, "applications") == (False, "ambiguous_multiple_timelines")
        with pytest.raises(ServiceError) as excinfo:
            require_timeline_report_id(info, "applications")
        assert excinfo.value.code == "data_source_unavailable"
