import json
from datetime import datetime

import pytest

from manctimemcp.config import Settings
from manctimemcp.errors import ServiceError
from manctimemcp.reports import ReportService
from synth import SynthBuilder

DAY = "2026-12-24"
END = "2026-12-25"


@pytest.fixture
def report_db(tmp_path):
    builder = SynthBuilder(tmp_path / "reports.db")
    builder.add_all_timelines()
    builder.add_app_group(1, "Google Chrome")
    builder.add_app_group(2, "KeePass")
    builder.add_website_group(1, "https://github.com/user?token=abc")
    builder.add_file_group(2, r"C:\private\notes.md")
    builder.add_file_group(3, r"C:\private\hidden.md")

    def add(kind, start, end, **fields):
        return builder.add_activity(kind, DAY + " " + start + ":00", DAY + " " + end + ":00", **fields)

    add("computer_usage", "09:00", "10:10", is_active=1)
    add("computer_usage", "10:10", "10:30", is_active=0)
    for idx, label in enumerate(["Work", "Game", "Study"], 1):
        builder.add_tag_group(idx, label)
        builder.set_tag_list(idx, [(idx, 1)])
    add("tags", "09:00", "09:20", group_list_id=1)
    add("tags", "09:10", "09:30", group_list_id=3)
    add("tags", "09:25", "09:50", group_list_id=2)
    add("auto_tags", "09:50", "10:10", name="Game")
    for idx, (start, end) in enumerate([("09:00", "09:10"), ("09:10", "10:00")]):
        aid = add("applications", start, end, group_id=1,
                  name=["◐ ", "✳ "][idx] + "研究 - YouTube - Google Chrome")
        if not idx:
            add("documents", start, end, group_id=1, related_activity_id=aid)
        else:
            add("documents", start, end, group_id=2, related_activity_id=aid)
    aid = add("applications", "10:00", "10:30", group_id=2, name="hidden password")
    add("documents", "10:00", "10:30", related_activity_id=aid, group_id=3)
    return builder.build()


def service(path, titles=True):
    return ReportService(Settings(db_path=path, include_window_titles=titles),
                         clock=lambda: datetime(2026, 12, 26))


def test_daily_conservation_and_privacy(report_db):
    result = service(report_db).get_daily_overview(DAY)
    assert result["category_seconds"] == {
        "work_study": 1500, "mixed": 300, "entertainment_game": 1200,
        "other": 0, "untagged": 1200,
    }
    assert result["coverage"]["active_seconds"] == sum(result["hourly_seconds"]) == 4200
    assert result["hourly_seconds"][9:11] == [3600, 600]
    assert result["away_seconds"] == 1200
    assert result["documents"][0]["filename"] == "notes.md"
    for token in ("private", "hidden", "token=abc"):
        assert token not in json.dumps(result)


def test_real_domain_precedes_title_and_hidden_titles(report_db):
    browser = service(report_db).get_browser_summary(DAY, END)["browser"]
    assert browser["source_seconds"] == {"domain": 600, "window_title": 3000, "unknown": 0}
    assert [row["platform"] for row in browser["platforms"]] == ["YouTube", "GitHub"]
    hidden = service(report_db, False).get_daily_overview(DAY)
    assert hidden["browser"]["source_seconds"]["unknown"] == 3000
    assert not hidden["titles"] and "YouTube" not in json.dumps(hidden)


def test_title_filter_and_breakdown(report_db):
    api = service(report_db)
    assert api.get_window_title_usage(DAY, END)["items"][0]["active_seconds"] == 3600
    args = dict(tag="work", application="Google Chrome")
    assert api.get_window_title_usage(DAY, END, **args)["items"][0]["active_seconds"] == 1200
    assert not api.get_window_title_usage(DAY, END, min_seconds=1201, **args)["items"]
    rows = api.get_activity_breakdown(DAY, END, ["tags", "application"])["items"]
    assert sum(row["active_seconds"] for row in rows) == 4200
    assert next(row for row in rows if row["tags"] == ("Game", "Study"))["active_seconds"] == 300
    with pytest.raises(ServiceError):
        api.get_activity_breakdown(DAY, END, ["secret"])
    with pytest.raises(ServiceError):
        api.get_daily_overview(DAY + "T09:00:00")
