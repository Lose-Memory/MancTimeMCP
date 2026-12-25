"""执行书第 7 节固定样例。"""

from __future__ import annotations

from pathlib import Path

from manctimemcp.service import ManicTimeService

DAY_START = "2026-12-24T09:00:00"
DAY_END = "2026-12-24T10:00:00"


def test_fixed_sample_summary(service_factory, fixed_db: Path) -> None:
    service: ManicTimeService = service_factory(fixed_db)
    result = service.get_time_summary(DAY_START, DAY_END, "total")
    assert result["ok"] is True
    assert result["total"] == {
        "active_seconds": 3000,
        "away_seconds": 600,
        "uncovered_seconds": 0,
    }
    assert result["items"] == [
        {
            "start": "2026-12-24 09:00:00",
            "end": "2026-12-24 10:00:00",
            "active_seconds": 3000,
            "away_seconds": 600,
            "uncovered_seconds": 0,
        }
    ]
    assert result["bucket"] == "total"
    assert result["range"] == {
        "start": "2026-12-24 09:00:00",
        "end": "2026-12-24 10:00:00",
        "effective_end": "2026-12-24 10:00:00",
    }
    codes = {warning["code"] for warning in result["warnings"]}
    assert "active_away_conflict" not in codes
    assert "no_records" not in codes


def test_fixed_sample_application_usage(service_factory, fixed_db: Path) -> None:
    service: ManicTimeService = service_factory(fixed_db)
    result = service.get_application_usage(DAY_START, DAY_END)
    assert result["items"] == [
        {"application": "A", "active_seconds": 1500, "share_of_active": 0.5}
    ]
    assert result["active_seconds_total"] == 3000
    assert result["pagination"] == {
        "limit": 20,
        "offset": 0,
        "total": 1,
        "has_more": False,
        "next_offset": None,
    }


def test_fixed_sample_document_and_tag(service_factory, fixed_db: Path) -> None:
    service: ManicTimeService = service_factory(fixed_db)
    documents = service.get_document_usage(DAY_START, DAY_END)
    assert documents["items"] == [
        {
            "filename": "D.docx",
            "application": "A",
            "active_seconds": 1500,
            "uncertain": False,
        }
    ]
    tags = service.get_tag_summary(DAY_START, DAY_END)
    assert tags["items"] == [
        {"tags": ["T"], "active_seconds": 1500, "uncertain": False}
    ]
    websites = service.get_website_usage(DAY_START, DAY_END)
    assert websites["items"] == []
    assert "no_matches" in {warning["code"] for warning in websites["warnings"]}


def test_fixed_sample_timeline(service_factory, fixed_db: Path) -> None:
    service: ManicTimeService = service_factory(fixed_db)
    result = service.get_activity_timeline(DAY_START, DAY_END)
    assert result["pagination"] == {
        "limit": 20,
        "offset": 0,
        "total": 1,
        "has_more": False,
        "next_offset": None,
    }
    assert len(result["items"]) == 1
    item = result["items"][0]
    assert item["start"] == "2026-12-24 09:10:00"
    assert item["end"] == "2026-12-24 09:45:00"
    assert item["application"] == "A"
    assert item["active_seconds"] == 1500
    assert item["documents"] == ["D.docx"]
    assert item["websites"] == []
    assert item["tags"] == ["T"]
    assert item["source"] == {
        "timeline": "applications",
        "report_id": 3,
        "activity_id": 1,
    }
    assert "window_title" not in item


def test_fixed_sample_search(service_factory, fixed_db: Path) -> None:
    service: ManicTimeService = service_factory(fixed_db)

    by_app = service.search_activities(DAY_START, DAY_END, "a")
    assert [item["matched_fields"] for item in by_app["items"]] == [["application"]]
    app_item = by_app["items"][0]
    assert app_item["application"] == "A"
    assert app_item["active_seconds"] == 1500
    assert app_item["source"] == {
        "timeline": "applications",
        "report_id": 3,
        "activity_id": 1,
    }

    by_doc = service.search_activities(DAY_START, DAY_END, "docx")
    assert [item["matched_fields"] for item in by_doc["items"]] == [["document"]]
    doc_item = by_doc["items"][0]
    assert doc_item["document"] == "D.docx"
    assert doc_item["application"] == "A"
    assert doc_item["active_seconds"] == 1500
    assert doc_item["source"]["timeline"] == "documents"

    by_tag = service.search_activities(DAY_START, DAY_END, "T")
    assert [item["matched_fields"] for item in by_tag["items"]] == [["tag"]]
    assert by_tag["items"][0]["tags"] == ["T"]

    hidden_title = service.search_activities(DAY_START, DAY_END, "window")
    assert hidden_title["items"] == []
    assert "no_matches" in {w["code"] for w in hidden_title["warnings"]}


def test_window_title_requires_opt_in(service_factory, fixed_db: Path) -> None:
    service: ManicTimeService = service_factory(fixed_db, include_window_titles=True)
    timeline = service.get_activity_timeline(DAY_START, DAY_END)
    assert timeline["items"][0]["window_title"] == "A - Window"
    found = service.search_activities(DAY_START, DAY_END, "window")
    assert found["items"][0]["matched_fields"] == ["window_title"]
    assert found["items"][0]["window_title"] == "A - Window"
    assert found["items"][0]["application"] == "A"
