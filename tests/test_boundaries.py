"""边界、关联、重复、并发与错误结构测试。"""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

from manctimemcp.errors import ServiceError

from synth import (
    SynthBuilder,
    fixed_sample_builder,
)


def _codes(result: dict) -> set[str]:
    return {warning["code"] for warning in result["warnings"]}


def test_exact_boundaries_excluded(tmp_path: Path, service_factory) -> None:
    builder = SynthBuilder(tmp_path / "boundary.db")
    builder.add_all_timelines()
    builder.add_app_group(1, "Inside")
    builder.add_app_group(2, "Before")
    builder.add_app_group(3, "After")
    builder.add_active("2026-05-01 08:55:00", "2026-05-01 09:00:00")
    builder.add_active("2026-05-01 09:00:00", "2026-05-01 09:10:00")
    builder.add_active("2026-05-01 09:50:00", "2026-05-01 10:00:00")
    builder.add_active("2026-05-01 10:00:00", "2026-05-01 10:05:00")
    builder.add_activity(
        "applications", "2026-05-01 08:00:00", "2026-05-01 09:00:00", group_id=2
    )
    builder.add_activity(
        "applications", "2026-05-01 09:00:00", "2026-05-01 09:10:00", group_id=1
    )
    builder.add_activity(
        "applications", "2026-05-01 09:50:00", "2026-05-01 10:00:00", group_id=1
    )
    builder.add_activity(
        "applications", "2026-05-01 10:00:00", "2026-05-01 11:00:00", group_id=3
    )
    db_path = builder.build()
    service = service_factory(db_path)

    summary = service.get_time_summary(
        "2026-05-01T09:00:00", "2026-05-01T10:00:00", "total"
    )
    assert summary["total"] == {
        "active_seconds": 1200,
        "away_seconds": 0,
        "uncovered_seconds": 2400,
    }
    usage = service.get_application_usage(
        "2026-05-01T09:00:00", "2026-05-01T10:00:00"
    )
    assert usage["items"] == [
        {"application": "Inside", "active_seconds": 1200, "share_of_active": 1.0}
    ]
    timeline = service.get_activity_timeline(
        "2026-05-01T09:00:00", "2026-05-01T10:00:00"
    )
    assert [item["start"] for item in timeline["items"]] == [
        "2026-05-01 09:00:00",
        "2026-05-01 09:50:00",
    ]
    assert all(item["application"] == "Inside" for item in timeline["items"])


def test_cross_midnight_split_by_day(cross_midnight_db: Path, service_factory) -> None:
    service = service_factory(cross_midnight_db)
    result = service.get_time_summary("2026-01-01", "2026-01-03", "day")
    assert result["bucket"] == "day"
    assert [(item["start"], item["end"]) for item in result["items"]] == [
        ("2026-01-01 00:00:00", "2026-01-02 00:00:00"),
        ("2026-01-02 00:00:00", "2026-01-03 00:00:00"),
    ]
    assert [item["active_seconds"] for item in result["items"]] == [300, 300]
    assert [item["uncovered_seconds"] for item in result["items"]] == [86100, 86100]
    assert result["total"] == {
        "active_seconds": 600,
        "away_seconds": 0,
        "uncovered_seconds": 172200,
    }

    month = service.get_time_summary("2026-01-01", "2026-02-01", "month")
    assert len(month["items"]) == 1
    assert month["items"][0]["active_seconds"] == 600
    assert month["total"]["active_seconds"] == 600
    assert month["items"][0]["uncovered_seconds"] == 2677800


def test_year_buckets_sum_to_total(tmp_path: Path, service_factory) -> None:
    builder = SynthBuilder(tmp_path / "year.db")
    builder.add_all_timelines()
    builder.add_active("2025-12-31 23:50:00", "2026-01-01 00:10:00")
    builder.add_active("2026-06-01 10:00:00", "2026-06-01 11:00:00")
    builder.add_away("2026-12-31 23:00:00", "2026-12-31 23:30:00")
    db_path = builder.build()
    service = service_factory(db_path, now=datetime(2027, 1, 2, 0, 0, 0))
    result = service.get_time_summary("2025-01-01", "2027-01-01", "year")
    assert [(item["start"][:4], item["end"][:4]) for item in result["items"]] == [
        ("2025", "2026"),
        ("2026", "2027"),
    ]
    assert [item["active_seconds"] for item in result["items"]] == [600, 4200]
    assert [item["away_seconds"] for item in result["items"]] == [0, 1800]
    assert result["total"] == {
        "active_seconds": 4800,
        "away_seconds": 1800,
        "uncovered_seconds": 63065400,
    }
    assert sum(item["active_seconds"] for item in result["items"]) == result["total"]["active_seconds"]
    assert sum(item["away_seconds"] for item in result["items"]) == result["total"]["away_seconds"]
    assert (
        sum(item["uncovered_seconds"] for item in result["items"])
        == result["total"]["uncovered_seconds"]
    )

    monthly = service.get_time_summary("2025-01-01", "2027-01-01", "month")
    assert len(monthly["items"]) == 24
    assert sum(item["active_seconds"] for item in monthly["items"]) == 4800
    assert sum(item["uncovered_seconds"] for item in monthly["items"]) == 63065400


def test_changed_report_ids(tmp_path: Path, service_factory) -> None:
    custom = {
        "tags": 11,
        "computer_usage": 12,
        "applications": 13,
        "documents": 14,
        "auto_tags": 15,
    }
    db_path = fixed_sample_builder(tmp_path / "custom.db", custom).build()
    service = service_factory(db_path)
    start, end = "2026-12-24T09:00:00", "2026-12-24T10:00:00"
    summary = service.get_time_summary(start, end, "total")
    assert summary["total"]["active_seconds"] == 3000
    assert summary["total"]["away_seconds"] == 600
    apps = service.get_application_usage(start, end)
    assert apps["items"] == [
        {"application": "A", "active_seconds": 1500, "share_of_active": 0.5}
    ]
    docs = service.get_document_usage(start, end)
    assert docs["items"][0] == {
        "filename": "D.docx",
        "application": "A",
        "active_seconds": 1500,
        "uncertain": False,
    }
    tags = service.get_tag_summary(start, end)
    assert tags["items"] == [
        {"tags": ["T"], "active_seconds": 1500, "uncertain": False}
    ]
    timeline = service.get_activity_timeline(start, end)
    assert timeline["items"][0]["source"]["report_id"] == 13
    search = service.search_activities(start, end, "docx")
    assert search["items"][0]["source"]["report_id"] == 14

    data_range = service.get_data_range()
    usage_entry = next(
        entry for entry in data_range["items"] if entry["timeline"] == "computer_usage"
    )
    assert usage_entry["available"] is True


def test_duplicate_activity_id_across_timelines_not_confused(
    tmp_path: Path, service_factory
) -> None:
    builder = SynthBuilder(tmp_path / "dupids.db")
    builder.add_all_timelines()
    builder.add_app_group(1, "Writer")
    builder.add_file_group(2, "doc.txt")
    builder.add_active("2026-03-01 09:00:00", "2026-03-01 10:00:00")
    app_id = builder.add_activity(
        "applications",
        "2026-03-01 09:00:00",
        "2026-03-01 09:30:00",
        activity_id=7,
        group_id=1,
    )
    # 文档活动使用相同的 ActivityId=7，但属于不同 ReportId。
    builder.add_activity(
        "documents",
        "2026-03-01 09:00:00",
        "2026-03-01 09:30:00",
        activity_id=7,
        group_id=2,
        related_activity_id=app_id,
    )
    db_path = builder.build()
    service = service_factory(db_path)
    docs = service.get_document_usage("2026-03-01T09:00:00", "2026-03-01T10:00:00")
    assert docs["items"] == [
        {
            "filename": "doc.txt",
            "application": "Writer",
            "active_seconds": 1800,
            "uncertain": False,
        }
    ]


def test_ambiguous_multiple_timelines(tmp_path: Path, service_factory) -> None:
    builder = SynthBuilder(tmp_path / "ambiguous.db")
    builder.add_all_timelines()
    builder.add_timeline("applications", report_id=33)
    builder.add_app_group(1, "A")
    builder.add_group("applications", 1, "A2", report_id=33)
    builder.add_active("2026-03-01 09:00:00", "2026-03-01 10:00:00")
    builder.add_activity(
        "applications",
        "2026-03-01 09:00:00",
        "2026-03-01 09:30:00",
        group_id=1,
    )
    builder.add_activity(
        "applications",
        "2026-03-01 09:00:00",
        "2026-03-01 09:30:00",
        report_id=33,
        group_id=1,
    )
    db_path = builder.build()
    service = service_factory(db_path)

    data_range = service.get_data_range()
    entry = next(item for item in data_range["items"] if item["timeline"] == "applications")
    assert entry["available"] is False
    assert entry["reason"] == "ambiguous_multiple_timelines"

    for call in (
        lambda: service.get_application_usage("2026-03-01T09:00:00", "2026-03-01T10:00:00"),
        lambda: service.get_activity_timeline("2026-03-01T09:00:00", "2026-03-01T10:00:00"),
        lambda: service.search_activities("2026-03-01T09:00:00", "2026-03-01T10:00:00", "A"),
    ):
        with pytest.raises(ServiceError) as excinfo:
            call()
        assert excinfo.value.code == "data_source_unavailable"

    summary = service.get_time_summary(
        "2026-03-01T09:00:00", "2026-03-01T10:00:00", "total"
    )
    assert summary["total"]["active_seconds"] == 3600


def test_empty_group_multi_tags_and_duplicate_rows(
    tmp_path: Path, service_factory
) -> None:
    builder = SynthBuilder(tmp_path / "multi.db")
    builder.add_all_timelines()
    builder.add_app_group(1, "Work")
    builder.add_tag_group(1, "Urgent")
    builder.add_tag_group(2, "Work")
    builder.add_tag_group(3, "Study")
    builder.set_tag_list(10, [(1, 2), (2, 1)])  # Work, Urgent
    builder.set_tag_list(20, [(2, 1)])  # Work
    builder.set_tag_list(30, [(3, 1)])  # Study

    builder.add_active("2026-06-01 09:00:00", "2026-06-01 10:00:00")
    builder.add_activity(
        "applications", "2026-06-01 09:00:00", "2026-06-01 09:20:00", group_id=1
    )
    builder.add_activity(
        "applications", "2026-06-01 09:10:00", "2026-06-01 09:30:00", group_id=1
    )
    builder.add_activity(
        "applications", "2026-06-01 09:50:00", "2026-06-01 10:00:00", group_id=999
    )
    builder.add_activity(
        "tags", "2026-06-01 09:00:00", "2026-06-01 09:20:00", group_list_id=10
    )
    builder.add_activity(
        "tags", "2026-06-01 09:10:00", "2026-06-01 09:30:00", group_list_id=10
    )
    builder.add_activity(
        "tags", "2026-06-01 09:30:00", "2026-06-01 09:40:00", group_list_id=20
    )
    builder.add_activity(
        "tags", "2026-06-01 09:40:00", "2026-06-01 10:00:00", group_list_id=30
    )
    db_path = builder.build()
    service = service_factory(db_path)
    start, end = "2026-06-01T09:00:00", "2026-06-01T10:00:00"

    apps = service.get_application_usage(start, end)
    assert apps["items"] == [
        {"application": "Work", "active_seconds": 1800, "share_of_active": 0.5},
        {
            "application": "(unknown application)",
            "active_seconds": 600,
            "share_of_active": 0.166667,
        },
    ]
    assert "unresolved_group" in _codes(apps)

    tags = service.get_tag_summary(start, end)
    assert tags["items"] == [
        {"tags": ["Work", "Urgent"], "active_seconds": 1800, "uncertain": False},
        {"tags": ["Study"], "active_seconds": 1200, "uncertain": False},
        {"tags": ["Work"], "active_seconds": 600, "uncertain": False},
    ]
    assert "tag_combinations_may_overlap" in _codes(tags)


def test_duplicate_computer_usage_rows(tmp_path: Path, service_factory) -> None:
    builder = SynthBuilder(tmp_path / "dupe_active.db")
    builder.add_all_timelines()
    builder.add_active("2026-06-01 09:00:00", "2026-06-01 09:30:00")
    builder.add_active("2026-06-01 09:15:00", "2026-06-01 09:45:00")
    builder.add_away("2026-06-01 09:50:00", "2026-06-01 10:00:00")
    builder.add_away("2026-06-01 09:55:00", "2026-06-01 10:00:00")
    db_path = builder.build()
    service = service_factory(db_path)
    result = service.get_time_summary(
        "2026-06-01T09:00:00", "2026-06-01T10:00:00", "total"
    )
    assert result["total"] == {
        "active_seconds": 2700,
        "away_seconds": 600,
        "uncovered_seconds": 300,
    }


def test_active_away_conflict_prefers_active(tmp_path: Path, service_factory) -> None:
    builder = SynthBuilder(tmp_path / "conflict.db")
    builder.add_all_timelines()
    builder.add_active("2026-06-01 09:00:00", "2026-06-01 09:30:00")
    builder.add_away("2026-06-01 09:20:00", "2026-06-01 09:40:00")
    db_path = builder.build()
    service = service_factory(db_path)
    result = service.get_time_summary(
        "2026-06-01T09:00:00", "2026-06-01T10:00:00", "total"
    )
    assert result["total"] == {
        "active_seconds": 1800,
        "away_seconds": 600,
        "uncovered_seconds": 1200,
    }
    assert "active_away_conflict" in _codes(result)


def test_document_relation_uncertain(tmp_path: Path, service_factory) -> None:
    builder = SynthBuilder(tmp_path / "relations.db")
    builder.add_all_timelines()
    builder.add_app_group(1, "AppA")
    builder.add_app_group(2, "AppB")
    builder.add_file_group(10, "report.docx")
    builder.add_file_group(11, "mixed.docx")
    builder.add_file_group(12, "orphan.docx")
    builder.add_active("2026-06-02 09:00:00", "2026-06-02 12:00:00")

    app_a_1 = builder.add_activity(
        "applications", "2026-06-02 09:00:00", "2026-06-02 09:30:00", group_id=1
    )
    app_b = builder.add_activity(
        "applications", "2026-06-02 10:00:00", "2026-06-02 10:30:00", group_id=2
    )
    app_a_2 = builder.add_activity(
        "applications", "2026-06-02 10:20:00", "2026-06-02 10:30:00", group_id=1
    )
    builder.add_activity(
        "documents",
        "2026-06-02 09:00:00",
        "2026-06-02 09:30:00",
        group_id=10,
        related_activity_id=app_a_1,
    )
    builder.add_activity(
        "documents",
        "2026-06-02 09:30:00",
        "2026-06-02 10:00:00",
        group_id=10,
        related_activity_id=None,
    )
    builder.add_activity(
        "documents",
        "2026-06-02 10:00:00",
        "2026-06-02 10:25:00",
        group_id=11,
        related_activity_id=app_b,
    )
    builder.add_activity(
        "documents",
        "2026-06-02 10:25:00",
        "2026-06-02 10:40:00",
        group_id=11,
        related_activity_id=app_a_2,
    )
    builder.add_activity(
        "documents",
        "2026-06-02 11:00:00",
        "2026-06-02 11:10:00",
        group_id=12,
        related_activity_id=9999,
    )
    db_path = builder.build()
    service = service_factory(db_path)
    result = service.get_document_usage("2026-06-02T09:00:00", "2026-06-02T12:00:00")
    assert result["items"] == [
        {
            "filename": "report.docx",
            "application": "AppA",
            "active_seconds": 3600,
            "uncertain": True,
        },
        {
            "filename": "mixed.docx",
            "application": "AppB",
            "active_seconds": 2400,
            "uncertain": True,
        },
        {
            "filename": "orphan.docx",
            "application": None,
            "active_seconds": 600,
            "uncertain": True,
        },
    ]
    assert "document_relation_uncertain" in _codes(result)


def test_relation_time_mismatch_rejected(tmp_path: Path, service_factory) -> None:
    builder = SynthBuilder(tmp_path / "mismatch.db")
    builder.add_all_timelines()
    builder.add_app_group(1, "AppA")
    builder.add_file_group(10, "file.txt")
    builder.add_active("2026-06-02 09:00:00", "2026-06-02 12:00:00")
    app_id = builder.add_activity(
        "applications", "2026-06-02 10:00:00", "2026-06-02 10:10:00", group_id=1
    )
    builder.add_activity(
        "applications", "2026-06-02 10:20:00", "2026-06-02 10:30:00", group_id=1
    )
    builder.add_activity(
        "documents",
        "2026-06-02 10:20:00",
        "2026-06-02 10:30:00",
        group_id=10,
        related_activity_id=app_id,
    )
    db_path = builder.build()
    service = service_factory(db_path)
    result = service.get_document_usage("2026-06-02T09:00:00", "2026-06-02T12:00:00")
    assert result["items"] == [
        {
            "filename": "file.txt",
            "application": None,
            "active_seconds": 600,
            "uncertain": True,
        }
    ]
    assert "document_relation_uncertain" in _codes(result)
    timeline = service.get_activity_timeline("2026-06-02T09:00:00", "2026-06-02T12:00:00")
    assert timeline["items"][0]["documents"] == []
    assert "invalid_document_links" in _codes(timeline)


def test_unknown_document_type_excluded(tmp_path: Path, service_factory) -> None:
    builder = SynthBuilder(tmp_path / "types.db")
    builder.add_all_timelines()
    builder.add_group("documents", 10, "Other", "ManicTime/Custom")
    builder.add_file_group(11, "real.txt")
    builder.add_website_group(12, "example.com")
    builder.add_active("2026-06-02 09:00:00", "2026-06-02 10:00:00")
    builder.add_activity(
        "documents", "2026-06-02 09:00:00", "2026-06-02 09:10:00", group_id=10
    )
    builder.add_activity(
        "documents", "2026-06-02 09:10:00", "2026-06-02 09:20:00", group_id=11
    )
    builder.add_activity(
        "documents", "2026-06-02 09:20:00", "2026-06-02 09:30:00", group_id=12
    )
    db_path = builder.build()
    service = service_factory(db_path)
    start, end = "2026-06-02T09:00:00", "2026-06-02T10:00:00"

    docs = service.get_document_usage(start, end)
    assert docs["items"] == [
        {
            "filename": "real.txt",
            "application": None,
            "active_seconds": 600,
            "uncertain": True,
        }
    ]
    assert "unknown_document_type" in _codes(docs)
    websites = service.get_website_usage(start, end)
    assert websites["items"] == [{"website": "example.com", "active_seconds": 600}]
    assert "unknown_document_type" in _codes(websites)


def test_future_partial_empty_and_invalid_ranges(tmp_path: Path, service_factory) -> None:
    builder = SynthBuilder(tmp_path / "ranges.db")
    builder.add_all_timelines()
    builder.add_app_group(1, "A")
    builder.add_active("2026-12-25 08:00:00", "2026-12-25 09:00:00")
    builder.add_active("2026-12-25 13:00:00", "2026-12-25 14:00:00")
    builder.add_activity(
        "applications", "2026-12-25 08:00:00", "2026-12-25 09:00:00", group_id=1
    )
    builder.add_activity(
        "applications", "2026-12-25 13:00:00", "2026-12-25 14:00:00", group_id=1
    )
    db_path = builder.build()
    now = datetime(2026, 12, 25, 12, 0, 0)
    service = service_factory(db_path, now=now)

    partial = service.get_time_summary("2026-12-25", "2026-12-26", "day")
    assert partial["range"]["effective_end"] == "2026-12-25 12:00:00"
    assert partial["total"] == {
        "active_seconds": 3600,
        "away_seconds": 0,
        "uncovered_seconds": 39600,
    }
    assert partial["items"][0]["end"] == "2026-12-26 00:00:00"
    assert "future_range" in _codes(partial)

    future = service.get_time_summary("2026-12-26", "2026-12-28", "day")
    assert future["items"] == []
    assert future["total"] == {
        "active_seconds": 0,
        "away_seconds": 0,
        "uncovered_seconds": 0,
    }
    assert {"future_range", "range_not_started"} <= _codes(future)
    future_apps = service.get_application_usage("2026-12-26", "2026-12-28")
    assert future_apps["items"] == []
    assert future_apps["active_seconds_total"] == 0

    empty = service.get_time_summary("2026-12-20", "2026-12-21", "day")
    assert empty["total"] == {
        "active_seconds": 0,
        "away_seconds": 0,
        "uncovered_seconds": 86400,
    }
    assert "no_records" in _codes(empty)
    empty_apps = service.get_application_usage("2026-12-20", "2026-12-21")
    assert empty_apps["items"] == []
    assert "no_matches" in _codes(empty_apps)

    for bad_start, bad_end in (
        ("2026-12-21", "2026-12-20"),
        ("2026-12-20T10:00:00", "2026-12-20T10:00:00"),
        ("2026-12-20T10:00:00+08:00", "2026-12-21"),
    ):
        with pytest.raises(ServiceError) as excinfo:
            service.get_time_summary(bad_start, bad_end)
        assert excinfo.value.code == "invalid_argument"


def test_parameter_validation(tmp_path: Path, service_factory) -> None:
    db_path = fixed_sample_builder(tmp_path / "params.db").build()
    service = service_factory(db_path)
    start, end = "2026-12-24T09:00:00", "2026-12-24T10:00:00"

    invalid_calls = [
        lambda: service.get_time_summary(start, end, "hour"),
        lambda: service.get_time_summary("2024-01-01", "2026-01-01", "day"),
        lambda: service.get_application_usage(start, end, limit=0),
        lambda: service.get_application_usage(start, end, limit=101),
        lambda: service.get_application_usage(start, end, limit="10"),
        lambda: service.get_application_usage(start, end, offset=-1),
        lambda: service.search_activities(start, end, ""),
        lambda: service.search_activities(start, end, "   "),
        lambda: service.search_activities(start, end, "x" * 201),
        lambda: service.search_activities(start, end, 123),
    ]
    for call in invalid_calls:
        with pytest.raises(ServiceError) as excinfo:
            call()
        assert excinfo.value.code == "invalid_argument"


def test_pagination_no_duplicates_or_omissions(tmp_path: Path, service_factory) -> None:
    builder = SynthBuilder(tmp_path / "pages.db")
    builder.add_all_timelines()
    builder.add_active("2026-06-03 00:00:00", "2026-06-03 02:00:00")
    cursor = 0
    total_seconds = 0
    for index in range(30):
        duration = 100 - index
        builder.add_app_group(index + 1, "App%02d" % (index + 1))
        start_s = cursor
        end_s = cursor + duration
        cursor = end_s
        total_seconds += duration
        h1, rem = divmod(start_s, 3600)
        m1, s1 = divmod(rem, 60)
        e = start_s + duration
        h2, rem2 = divmod(e, 3600)
        m2, s2 = divmod(rem2, 60)
        builder.add_activity(
            "applications",
            f"2026-06-03 {h1:02d}:{m1:02d}:{s1:02d}",
            f"2026-06-03 {h2:02d}:{m2:02d}:{s2:02d}",
            group_id=index + 1,
        )
    db_path = builder.build()
    service = service_factory(db_path)
    start, end = "2026-06-03T00:00:00", "2026-06-03T02:00:00"
    assert total_seconds == 2565

    seen: list[str] = []
    offset = 0
    while True:
        page = service.get_application_usage(start, end, limit=10, offset=offset)
        pagination = page["pagination"]
        assert pagination["total"] == 30
        seen.extend(item["application"] for item in page["items"])
        if not pagination["has_more"]:
            assert pagination["next_offset"] is None
            break
        assert pagination["next_offset"] == offset + 10
        offset = pagination["next_offset"]
    assert seen == ["App%02d" % (index + 1) for index in range(30)]
    assert len(set(seen)) == 30

    beyond = service.get_application_usage(start, end, limit=10, offset=30)
    assert beyond["items"] == []
    assert beyond["pagination"]["has_more"] is False
    assert beyond["pagination"]["total"] == 30

    timeline_seen: list[int] = []
    offset = 0
    while True:
        page = service.get_activity_timeline(start, end, limit=10, offset=offset)
        timeline_seen.extend(item["source"]["activity_id"] for item in page["items"])
        if not page["pagination"]["has_more"]:
            break
        offset = page["pagination"]["next_offset"]
    assert len(timeline_seen) == 30
    assert len(set(timeline_seen)) == 30

    # 搜索分页
    builder_name = SynthBuilder(tmp_path / "search_pages.db")
    builder_name.add_all_timelines()
    builder_name.add_app_group(1, "Terminal")
    builder_name.add_active("2026-06-04 00:00:00", "2026-06-04 02:00:00")
    for index in range(25):
        builder_name.add_activity(
            "applications",
            f"2026-06-04 00:{index:02d}:00",
            f"2026-06-04 00:{index:02d}:30",
            group_id=1,
        )
    db_path2 = builder_name.build()
    service2 = service_factory(db_path2)
    search_seen: list[int] = []
    offset = 0
    while True:
        page = service2.search_activities(
            "2026-06-04T00:00:00", "2026-06-04T02:00:00", "Terminal", limit=10, offset=offset
        )
        search_seen.extend(item["source"]["activity_id"] for item in page["items"])
        if not page["pagination"]["has_more"]:
            break
        offset = page["pagination"]["next_offset"]
    assert len(search_seen) == 25
    assert len(set(search_seen)) == 25


def test_missing_database_does_not_create_file(tmp_path: Path, service_factory) -> None:
    missing = tmp_path / "含 空格" / "missing.db"
    service = service_factory(missing)
    with pytest.raises(ServiceError) as excinfo:
        service.get_data_range()
    assert excinfo.value.code == "database_unavailable"
    assert "含 空格" not in excinfo.value.message
    assert not missing.exists()


def test_wrong_structure(tmp_path: Path, service_factory) -> None:
    bad_db = tmp_path / "bad.db"
    connection = sqlite3.connect(str(bad_db))
    connection.execute("CREATE TABLE Other (id INTEGER)")
    connection.commit()
    connection.close()
    service = service_factory(bad_db)
    with pytest.raises(ServiceError) as excinfo:
        service.get_data_range()
    assert excinfo.value.code == "database_unavailable"


def test_database_locked(fixed_db: Path, service_factory) -> None:
    service = service_factory(fixed_db)
    locker = sqlite3.connect(str(fixed_db))
    try:
        locker.execute("BEGIN EXCLUSIVE")
        with pytest.raises(ServiceError) as excinfo:
            service.get_data_range()
        assert excinfo.value.code == "database_locked"
    finally:
        locker.rollback()
        locker.close()
    # 释放锁后可正常查询
    assert service.get_data_range()["ok"] is True


def test_optional_timelines_and_tables(tmp_path: Path, service_factory) -> None:
    db_path = tmp_path / "only_usage.db"
    builder = SynthBuilder(db_path)
    builder.add_timeline("computer_usage")
    builder.add_active("2026-06-05 09:00:00", "2026-06-05 10:00:00")
    builder.build()
    service = service_factory(db_path)

    data_range = service.get_data_range()
    statuses = {item["timeline"]: item["available"] for item in data_range["items"]}
    assert statuses == {
        "computer_usage": True,
        "applications": False,
        "documents": False,
        "tags": False,
        "auto_tags": False,
    }
    summary = service.get_time_summary(
        "2026-06-05T09:00:00", "2026-06-05T10:00:00", "total"
    )
    assert summary["total"]["active_seconds"] == 3600
    for call in (
        lambda: service.get_application_usage("2026-06-05", "2026-06-06"),
        lambda: service.get_website_usage("2026-06-05", "2026-06-06"),
        lambda: service.get_document_usage("2026-06-05", "2026-06-06"),
        lambda: service.get_tag_summary("2026-06-05", "2026-06-06"),
        lambda: service.get_activity_timeline("2026-06-05", "2026-06-06"),
    ):
        with pytest.raises(ServiceError) as excinfo:
            call()
        assert excinfo.value.code == "data_source_unavailable"


def test_missing_active_timeline_blocks_usage(tmp_path: Path, service_factory) -> None:
    db_path = tmp_path / "no_active.db"
    builder = SynthBuilder(db_path)
    builder.add_timeline("applications")
    builder.add_app_group(1, "A")
    builder.add_activity(
        "applications", "2026-06-05 09:00:00", "2026-06-05 10:00:00", group_id=1
    )
    builder.build()
    service = service_factory(db_path)
    for call in (
        lambda: service.get_time_summary("2026-06-05", "2026-06-06"),
        lambda: service.get_application_usage("2026-06-05", "2026-06-06"),
        lambda: service.get_activity_timeline("2026-06-05", "2026-06-06"),
        lambda: service.search_activities("2026-06-05", "2026-06-06", "A"),
    ):
        with pytest.raises(ServiceError) as excinfo:
            call()
        assert excinfo.value.code == "data_source_unavailable"


def test_missing_optional_group_table_isolated(tmp_path: Path, service_factory) -> None:
    db_path = fixed_sample_builder(tmp_path / "drop_group.db").build()
    connection = sqlite3.connect(str(db_path))
    connection.execute("DROP TABLE Ar_Group")
    connection.commit()
    connection.close()
    service = service_factory(db_path)
    data_range = service.get_data_range()
    entries = {item["timeline"]: item for item in data_range["items"]}
    assert entries["computer_usage"]["available"] is True
    assert entries["applications"]["available"] is False
    assert entries["applications"]["reason"] == "missing_group_data"
    assert entries["tags"]["available"] is False
    summary = service.get_time_summary(
        "2026-12-24T09:00:00", "2026-12-24T10:00:00", "total"
    )
    assert summary["total"]["active_seconds"] == 3000
    with pytest.raises(ServiceError) as excinfo:
        service.get_application_usage("2026-12-24", "2026-12-25")
    assert excinfo.value.code == "data_source_unavailable"


def test_readonly_database_file_not_modified(fixed_db: Path, service_factory) -> None:
    before = hashlib.sha256(fixed_db.read_bytes()).hexdigest()
    service = service_factory(fixed_db)
    start, end = "2026-12-24T09:00:00", "2026-12-24T10:00:00"
    service.get_data_range()
    service.get_time_summary(start, end)
    service.get_application_usage(start, end)
    service.get_website_usage(start, end)
    service.get_document_usage(start, end)
    service.get_tag_summary(start, end)
    service.get_activity_timeline(start, end)
    service.search_activities(start, end, "a")
    after = hashlib.sha256(fixed_db.read_bytes()).hexdigest()
    assert before == after


def test_path_with_spaces_and_chinese(tmp_path: Path, service_factory) -> None:
    db_path = fixed_sample_builder(tmp_path / "含 空格 目录" / "ManicTime Reports.db").build()
    service = service_factory(db_path)
    result = service.get_time_summary(
        "2026-12-24T09:00:00", "2026-12-24T10:00:00", "total"
    )
    assert result["total"]["active_seconds"] == 3000


def test_data_range_fixed(cross_midnight_db: Path, service_factory) -> None:
    service = service_factory(cross_midnight_db)
    result = service.get_data_range()
    assert result["ok"] is True
    assert result["database_available"] is True
    assert result["as_of"] == result["local_now"] == "2026-12-25 12:00:00"
    assert result["timezone"].startswith("UTC")
    by_name = {item["timeline"]: item for item in result["items"]}
    assert by_name["computer_usage"]["earliest_start"] == "2026-01-01 23:55:00"
    assert by_name["computer_usage"]["latest_end"] == "2026-01-02 00:05:00"
    assert by_name["computer_usage"]["available"] is True
    assert by_name["auto_tags"]["available"] is True
    assert by_name["auto_tags"]["earliest_start"] is None
    assert by_name["auto_tags"]["latest_end"] is None
