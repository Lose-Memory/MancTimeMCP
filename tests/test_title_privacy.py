import json
from datetime import datetime

import pytest

from manctimemcp.config import load_settings
from manctimemcp.errors import ConfigError
from manctimemcp.reports import ReportService
from synth import SynthBuilder

DAY = "2026-12-24"
END = "2026-12-25"


def test_exclusions_across_tools(tmp_path):
    db = SynthBuilder(tmp_path / "sample.db")
    db.add_all_timelines()
    db.add_active(DAY + " 09:00:00", DAY + " 10:00:00")
    db.add_app_group(1, "Weixin")
    db.add_app_group(2, "Google Chrome")
    db.add_app_group(3, "Weixin Helper")
    cases = [
        (1, "SECRETchat", None),
        (2, "SECRETmail", "mail.Example.com"),
        (2, "SECRETmovie - YouTube - Google Chrome", None),
        (2, "SECREThost - www.example.com - Google Chrome", None),
        (2, "PUBLICsimilar", "notexample.com"),
        (2, "PUBLICnews - YouTube - Google Chrome", "news.org"),
        (2, "PUBLICother - GitHub - Google Chrome", None),
        (3, "PUBLIChelper", None),
        (2, "SECRET link to tElEgRaM web", "news.org"),
        (3, "SECRET" + "x" * 130 + "私人聊天", None),
        (2, "SECRETTelegram - Google Chrome", None),
    ]
    for index, (group, title, site) in enumerate(cases):
        start = f"{DAY} 09:{index:02}:00"
        end = f"{DAY} 09:{index + 1:02}:00"
        aid = db.add_activity("applications", start, end, group_id=group, name=title)
        if site:
            db.add_website_group(index, site)
            db.add_activity("documents", start, end, group_id=index, related_activity_id=aid)
    db.build()
    config = tmp_path / "config.toml"
    config.write_text("""[database]
path = 'sample.db'
[privacy]
include_window_titles = true
exclude_window_title_apps = [" WEIXIN "]
exclude_window_title_domains = ["Example.com", "youtube.com"]
exclude_window_title_keywords = [" Telegram ", "私人聊天"]
""", encoding="utf-8")
    api = ReportService(load_settings(config), clock=lambda: datetime(2026, 12, 26))
    timeline = api.get_activity_timeline(DAY, END)
    assert ["window_title" in row for row in timeline["items"]] == [False] * 4 + [True] * 4 + [False] * 3
    assert timeline["items"][0]["application"] == "Weixin"
    assert timeline["items"][1]["websites"] == ["mail.example.com"]
    assert not api.search_activities(DAY, END, "SECRET")["items"]
    assert len(api.search_activities(DAY, END, "PUBLIC")["items"]) == 4
    daily = api.get_daily_overview(DAY)
    assert daily["coverage"]["title_seconds"] == 240
    assert daily["browser"]["active_seconds"] == 480
    for data in (daily, api.get_browser_summary(DAY, END), api.get_window_title_usage(DAY, END),
                 api.get_activity_breakdown(DAY, END, ["window_title"])):
        text = json.dumps(data)
        assert "SECRET" not in text
        assert "PUBLIC" in text


def test_keyword_only_without_site_rules(tmp_path):
    db = SynthBuilder(tmp_path / "keyword.db")
    db.add_all_timelines()
    db.add_app_group(1, "Editor")
    start, end = DAY + " 09:00:00", DAY + " 09:01:00"
    db.add_active(start, end)
    db.add_activity("applications", start, end, group_id=1, name="private.chat - Editor")
    config = tmp_path / "config.toml"
    db.build()
    config.write_text("""[database]
path = 'keyword.db'
[privacy]
include_window_titles = true
exclude_window_title_keywords = ["PRIVATE.chat"]
""", encoding="utf-8")
    api = ReportService(load_settings(config), clock=lambda: datetime(2026, 12, 26))
    item = api.get_activity_timeline(DAY, END)["items"][0]
    assert "window_title" not in item
    assert item["active_seconds"] == 60


@pytest.mark.parametrize("setting", [
    'exclude_window_title_keywords = ["  "]',
    'exclude_window_title_keywords = "Telegram"',
    'exclude_window_title_apps = "Chrome"',
    'exclude_window_title_apps = [""]',
    'exclude_window_title_domains = [false]',
    'exclude_window_title_domains = ["https://example.com/path"]',
])
def test_invalid_exclusions_fail_closed(tmp_path, setting):
    path = tmp_path / "config.toml"
    path.write_text("[privacy]\n" + setting, encoding="utf-8")
    with pytest.raises(ConfigError):
        load_settings(path)
