"""从同一只读快照生成日报和按活动维度的统计。"""

from __future__ import annotations

import re
from collections import Counter
from datetime import timedelta
from heapq import merge

from .db import inspect_schema, readonly_database, require_timeline_report_id, timeline_status
from .errors import INVALID_ARGUMENT, ServiceError
from .partition import partition
from .sanitize import (
    MASKED_APPLICATION_LABEL, UNKNOWN_APPLICATION_LABEL, is_sensitive_app,
    normalize_domain, sanitize_application, sanitize_filename, sanitize_tag,
    sanitize_window_title,
)
from .service import (
    ManicTimeService, _load_tag_lists, _paginate, _validate_pagination, _warn,
)
from .timeutil import parse_db_time, parse_input_datetime

BROWSERS = {
    "google chrome", "chrome", "microsoft edge", "msedge", "firefox", "mozilla firefox",
    "brave", "opera", "vivaldi", "arc", "chromium", "360安全浏览器", "qq浏览器",
}
PLATFORMS = {
    "Bilibili": ("bilibili.com", "哔哩哔哩|bilibili"),
    "YouTube": ("youtube.com", "youtube"),
    "芒果TV": ("mgtv.com", "芒果tv"),
    "GitHub": ("github.com", "github"),
    "知乎": ("zhihu.com", "知乎"),
    "中国知网": ("cnki.net", "中国知网"),
}
CATEGORIES = {
    "work": "work_study", "study": "work_study",
    "entertainment": "entertainment_game", "game": "entertainment_game",
}
DIMENSIONS = ("application", "tags", "window_title", "filename", "website", "platform", "hour")


def platform_for(domain, title):
    if domain:
        for platform, (host, _) in PLATFORMS.items():
            if domain == host or domain.endswith("." + host):
                return platform
        return domain
    # 只匹配站点后缀，避免把标题正文中提到的其他网站当作来源。
    if title:
        page = re.sub(r"\s+[-–—]\s+(Google Chrome|Microsoft Edge|Mozilla Firefox)$", "", title, flags=re.I)
        for platform, (_, marker) in PLATFORMS.items():
            if re.search(rf"(?:^|[\s_·|—-])(?:{marker})(?:-天生青春.*)?$", page, re.I):
                return platform
    return None


def _rank(counter, fields, limit=None):
    rows = sorted(counter.items(), key=lambda pair: (-pair[1], repr(pair[0])))
    return [dict(zip(fields, key), active_seconds=seconds) for key, seconds in rows[:limit]]


def _category(labels):
    categories = {CATEGORIES.get(tag.casefold(), "other") for tag in labels}
    if not categories:
        return "untagged"
    return next(iter(categories)) if len(categories) == 1 else "mixed"


class ReportService(ManicTimeService):
    def _events(self, db, info, rc, active, warnings):
        spans = ((b, e, ("active",)) for b, e in active.active)
        streams = [spans]
        for kind in ("applications", "tags", "documents"):
            if timeline_status(info, kind)[0]:
                streams.append(self._timeline(db, info, rc, kind, warnings))
            else:
                _warn(warnings, kind + "_unavailable", f"{kind} 时间线不可用，结果可能不完整。")
        yield from merge(*streams, key=lambda row: row[0])

    def _timeline(self, db, info, rc, kind, warnings):
        rid = require_timeline_report_id(info, kind)
        is_tag = kind == "tags"
        mapping = _load_tag_lists(db, rid) if is_tag else {}
        name = "a.Name" if info.has_column("Ar_Activity", "Name") and (
            is_tag or (kind == "applications" and self._settings.include_window_titles)
        ) else "NULL"
        group = "NULL" if is_tag else "g.Name"
        group_type = "g.GroupType" if kind == "documents" else "NULL"
        join = "" if is_tag else "LEFT JOIN Ar_Group g ON g.ReportId=a.ReportId AND g.GroupId=a.GroupId"
        rows = db.execute(
            f"SELECT a.StartLocalTime, a.EndLocalTime, a.ActivityId, a.GroupListId, "
            f"a.RelatedActivityId, {name}, {group}, {group_type} FROM Ar_Activity a {join} "
            "WHERE a.ReportId=? AND a.StartLocalTime < ? AND a.EndLocalTime > ? ORDER BY a.StartLocalTime",
            (rid, rc.effective_end_text, rc.start_text),
        )
        for start, end, aid, list_id, related, raw, group_name, dtype in rows:
            b, e = parse_db_time(start), parse_db_time(end)
            if b is None or e is None or b >= e:
                _warn(warnings, "malformed_time_rows", "已忽略异常时间记录。")
                continue
            if is_tag:
                labels = mapping.get(list_id)
                if not labels:
                    _warn(warnings, "unmapped_tag_lists", "有标签缺少映射，使用可用的标签名称。")
                    fallback = sanitize_tag(raw)
                    if not fallback:
                        continue
                    labels = (fallback,)
                key = ("tags", labels)
            elif kind == "applications":
                app = sanitize_application(group_name) or UNKNOWN_APPLICATION_LABEL
                if is_sensitive_app(app):
                    app = MASKED_APPLICATION_LABEL
                title = None
                if app not in (MASKED_APPLICATION_LABEL, UNKNOWN_APPLICATION_LABEL):
                    title = sanitize_window_title(raw)
                    if title:
                        title = re.sub(r"^[✳◐◑◒◓]\s+", "", title)
                key = ("app", aid, app, title)
            elif dtype == "ManicTime/WebSites":
                key = ("site", related, normalize_domain(group_name))
            elif dtype == "ManicTime/Files":
                key = ("file", related, sanitize_filename(group_name))
            else:
                continue
            yield b, e, key

    def _report(self, start, end, *, mode, limit, offset=0, fields=(), application=None,
                tag=None, min_seconds=1):
        limit, offset = _validate_pagination(limit, offset)
        if not fields or len(set(fields)) != len(fields) or any(k not in DIMENSIONS for k in fields):
            raise ServiceError(INVALID_ARGUMENT, "分组维度不能为空、重复或超出支持范围。")
        if min_seconds < 1:
            raise ServiceError(INVALID_ARGUMENT, "min_seconds 必须为正数。")
        rc = self._prepare_range(start, end)
        warnings = []
        counts, apps, titles, docs, tags = (Counter() for _ in range(5))
        platforms, pages, sources, categories, hours = (Counter() for _ in range(5))
        title_seconds = app_seconds = 0
        with readonly_database(self._settings.db_path) as db:
            info = inspect_schema(db)
            active = self._load_active_context(db, info, rc, warnings)
            slices = partition(self._events(db, info, rc, active, warnings))
            for b, e, keys in slices:
                if ("active",) not in keys:
                    continue
                seconds = e - b
                labels = tuple(sorted({t for k in keys if k[0] == "tags" for t in k[1]}))
                categories[_category(labels)] += seconds
                tags[(labels,)] += seconds
                matches = [k for k in keys if k[0] == "app"]
                app, title, aid = None, None, None
                if len(matches) == 1:
                    _, aid, app, title = matches[0]
                    app_seconds += seconds
                    apps[(app,)] += seconds
                elif matches:
                    _warn(warnings, "overlapping_apps", "前台应用冲突时段未归给任何应用。")
                files, sites = set(), set()
                if aid is not None and app not in (MASKED_APPLICATION_LABEL, UNKNOWN_APPLICATION_LABEL):
                    for k in keys:
                        if k[0] in ("file", "site") and k[1] == aid and k[2]:
                            (files if k[0] == "file" else sites).add(k[2])
                if title:
                    titles[(app, title)] += seconds
                    title_seconds += seconds
                if app not in ("Windows 资源管理器", "Windows Explorer", "File Explorer"):
                    for filename in files:
                        docs[(filename, app)] += seconds
                domain = next(iter(sites)) if len(sites) == 1 else None
                platform = None
                if app and (app.casefold() in BROWSERS or sites):
                    if len(sites) > 1:
                        _warn(warnings, "ambiguous_domains", "同时出现多个域名，平台计为未知。")
                    else:
                        platform = platform_for(domain, title)
                    source = "domain" if domain else "window_title" if platform else "unknown"
                    sources[source] += seconds
                    platforms[(platform, domain, source)] += seconds
                    if title:
                        pages[(app, title, platform)] += seconds

                row = dict(application=app, tags=labels, window_title=title, website=domain,
                           platform=platform, filename=next(iter(files)) if len(files) == 1 else None)
                accepted = (not application or (app or "").casefold() == application.casefold()) and (
                    not tag or tag.casefold() in {t.casefold() for t in labels}
                )
                if mode == "titles" and not title:
                    accepted = False
                while b < e:
                    stop = min(e, (b // 3600 + 1) * 3600)
                    row["hour"] = b // 3600 % 24
                    hours[row["hour"]] += stop - b
                    if accepted:
                        counts[tuple(row[k] for k in fields)] += stop - b
                    b = stop

        if not self._settings.include_window_titles:
            _warn(warnings, "titles_disabled", "本地配置已隐藏标题，平台仅根据域名识别。")
        if sources["window_title"]:
            _warn(warnings, "inferred_platforms", "部分平台来自标题后缀推断，前台时长不代表观看时长。")
        if sources["unknown"]:
            _warn(warnings, "unknown_platform", "部分浏览器时间无法识别平台。")
        result = self._base_result(rc, [], warnings)
        result["coverage"] = dict(active_seconds=active.active_seconds, application_seconds=app_seconds,
                                  title_seconds=title_seconds, tag_source="tags")
        if mode in ("browser", "daily"):
            result["browser"] = {
                "active_seconds": sum(sources.values()),
                "source_seconds": {k: sources[k] for k in ("domain", "window_title", "unknown")},
                "platforms": _rank(platforms, ("platform", "domain", "source"), limit),
                "pages": _rank(pages, ("application", "window_title", "platform"), limit),
            }
        if mode == "daily":
            result.update(
                away_seconds=active.away_seconds,
                uncovered_seconds=max(0, rc.effective_end_s - rc.start_s - active.active_seconds - active.away_seconds),
                category_seconds={k: categories[k] for k in (
                    "work_study", "entertainment_game", "other", "mixed", "untagged"
                )},
                applications=_rank(apps, ("application",), limit),
                titles=_rank(titles, ("application", "window_title"), limit),
                documents=_rank(docs, ("filename", "application"), limit),
                tag_sets=_rank(tags, ("tags",), limit),
                hourly_seconds=[hours[h] for h in range(24)],
            )
        elif mode != "browser":
            ranked = _rank({k: v for k, v in counts.items() if v >= min_seconds}, fields)
            result["items"], result["pagination"] = _paginate(ranked, limit, offset)
        return result

    def get_daily_overview(self, date, limit=10):
        day = parse_input_datetime(date, "date")
        if len(date) != 10 or day.year == 9999 and day.month == 12 and day.day == 31:
            raise ServiceError(INVALID_ARGUMENT, "date 需要有效的 YYYY-MM-DD。")
        return self._report(date, (day + timedelta(days=1)).date().isoformat(),
                            mode="daily", fields=("application",), limit=limit)

    def get_browser_summary(self, start, end, limit=20):
        return self._report(start, end, mode="browser", fields=("platform",), limit=limit)

    def get_window_title_usage(self, start, end, application=None, tag=None,
                               min_seconds=1, limit=20, offset=0):
        return self._report(start, end, mode="titles", fields=("application", "window_title"),
                            application=application, tag=tag, min_seconds=min_seconds,
                            limit=limit, offset=offset)

    def get_activity_breakdown(self, start, end, group_by, limit=20, offset=0):
        return self._report(start, end, mode="breakdown", fields=group_by, limit=limit, offset=offset)
