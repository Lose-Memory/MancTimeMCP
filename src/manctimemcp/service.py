"""ManicTime 只读查询服务：8 个工具的核心统计逻辑。"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .config import Settings
from .partition import tag_coverage
from .title_privacy import title_expression
from .db import (
    TIMELINE_LABELS,
    TIMELINE_SPECS,
    SchemaInfo,
    inspect_schema,
    readonly_database,
    require_timeline_report_id,
    timeline_status,
)
from .errors import INVALID_ARGUMENT, ServiceError
from .intervals import (
    Interval,
    MergedIndex,
    clip_merged,
    intersect_merged,
    merge_intervals,
    merged_length,
    subtract_merged,
)
from .sanitize import (
    MASKED_APPLICATION_LABEL,
    UNKNOWN_APPLICATION_LABEL,
    is_sensitive_app,
    normalize_domain,
    sanitize_application,
    sanitize_filename,
    sanitize_tag,
    sanitize_window_title,
)
from .timeutil import (
    build_buckets,
    detect_dst_transition,
    format_local,
    from_seconds,
    local_timezone_label,
    now_local,
    parse_db_time,
    parse_input_datetime,
    resolve_bucket_kind,
    to_seconds,
)

DEFAULT_LIMIT = 20
MAX_LIMIT = 100
MAX_KEYWORD_LENGTH = 200
UNMAPPED_TAG_LABEL = "(untagged)"
TAG_ORDER = {"applications": 0, "documents": 1, "tags": 2}


def _warn(warnings: list[dict[str, str]], code: str, message: str) -> None:
    if not any(item["code"] == code for item in warnings):
        warnings.append({"code": code, "message": message})


def _validate_pagination(limit: object, offset: object) -> tuple[int, int]:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT:
        raise ServiceError(INVALID_ARGUMENT, f"limit 必须是 1 到 {MAX_LIMIT} 之间的整数。")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ServiceError(INVALID_ARGUMENT, "offset 必须是不小于 0 的整数。")
    return limit, offset


def _paginate(items: list[Any], limit: int, offset: int) -> tuple[list[Any], dict[str, Any]]:
    total = len(items)
    if offset >= total:
        page: list[Any] = []
    else:
        page = items[offset : offset + limit]
    has_more = offset + limit < total
    pagination = {
        "limit": limit,
        "offset": offset,
        "total": total,
        "has_more": has_more,
        "next_offset": offset + limit if has_more else None,
    }
    return page, pagination


def _overlaps(a: Interval, b: Interval) -> bool:
    return min(a[1], b[1]) > max(a[0], b[0])


def _load_groups(
    connection: sqlite3.Connection, info: SchemaInfo, report_id: int
) -> dict[int, tuple[str, str | None]]:
    group_type_expr = "GroupType" if info.has_column("Ar_Group", "GroupType") else "NULL"
    rows = connection.execute(
        f"SELECT GroupId, Name, {group_type_expr} FROM Ar_Group WHERE ReportId = ?",
        (report_id,),
    ).fetchall()
    result: dict[int, tuple[str, str | None]] = {}
    for group_id, name, group_type in rows:
        if not isinstance(group_id, int):
            continue
        result[group_id] = (
            name if isinstance(name, str) else "",
            group_type if isinstance(group_type, str) else None,
        )
    return result


def _load_tag_lists(
    connection: sqlite3.Connection, report_id: int
) -> dict[int, tuple[str, ...]]:
    rows = connection.execute(
        "SELECT li.GroupListId, li.DisplayOrder, li.GroupId, g.Name "
        "FROM Ar_GroupListItem li "
        "JOIN Ar_Group g ON g.ReportId = li.ReportId AND g.GroupId = li.GroupId "
        "WHERE li.ReportId = ? "
        "ORDER BY li.GroupListId, li.DisplayOrder, li.GroupId",
        (report_id,),
    ).fetchall()
    collected: dict[int, list[tuple[int, int, str]]] = defaultdict(list)
    for group_list_id, display_order, group_id, name in rows:
        if not isinstance(group_list_id, int):
            continue
        cleaned = sanitize_tag(name)
        if cleaned is None:
            continue
        collected[group_list_id].append(
            (
                display_order if isinstance(display_order, int) else 0,
                group_id if isinstance(group_id, int) else 0,
                cleaned,
            )
        )
    return {
        group_list_id: tuple(
            name for _, _, name in sorted(items, key=lambda entry: (entry[0], entry[1]))
        )
        for group_list_id, items in collected.items()
    }


def _contains(haystack: str | None, folded_needle: str) -> bool:
    if not haystack:
        return False
    return folded_needle in haystack.casefold()


@dataclass(frozen=True)
class _RangeContext:
    start_dt: datetime
    end_dt: datetime
    effective_end_dt: datetime
    start_s: int
    end_s: int
    effective_end_s: int
    now: datetime
    start_text: str
    end_text: str
    effective_end_text: str
    warnings: tuple[dict[str, str], ...]


@dataclass
class _ActiveContext:
    active: list[Interval]
    active_index: MergedIndex
    active_seconds: int
    away: list[Interval]
    away_seconds: int


@dataclass
class _Segment:
    activity_id: int
    raw_name: str
    start_s: int
    end_s: int
    orig_start_s: int
    orig_end_s: int
    application: str
    sensitive: bool


@dataclass
class _Evidence:
    start_s: int
    end_s: int
    order: int
    report_id: int
    activity_id: int
    timeline: str
    matched_fields: list[str]
    display: dict[str, Any]


@dataclass
class _SearchCollector:
    evidence: list[_Evidence] = field(default_factory=list)
    malformed: int = 0
    unknown_document_type: int = 0


class ManicTimeService:
    def __init__(
        self,
        settings: Settings,
        clock: Callable[[], datetime] = now_local,
    ) -> None:
        self._settings = settings
        self._clock = clock

    # ------------------------------------------------------------------ 通用

    def _prepare_range(self, start: object, end: object) -> _RangeContext:
        start_dt = parse_input_datetime(start, "start")
        end_dt = parse_input_datetime(end, "end")
        if start_dt >= end_dt:
            raise ServiceError(INVALID_ARGUMENT, "start 必须早于 end。")

        now = self._clock().replace(microsecond=0)
        effective_end_dt = min(end_dt, now)
        warnings: list[dict[str, str]] = []
        if effective_end_dt < end_dt:
            warnings.append(
                {
                    "code": "future_range",
                    "message": "查询区间包含当前或未来时段，统计截止到当前时刻，不推断尚未发生的时间。",
                }
            )
            if effective_end_dt <= start_dt:
                warnings.append(
                    {
                        "code": "range_not_started",
                        "message": "查询区间尚未开始，没有可统计的记录。",
                    }
                )
        if effective_end_dt > start_dt and detect_dst_transition(start_dt, effective_end_dt):
            warnings.append(
                {
                    "code": "dst_transition",
                    "message": "区间跨越夏令时或本地时钟调整，数据库按本地时间记录，统计按本地时钟差值计算。",
                }
            )

        return _RangeContext(
            start_dt=start_dt,
            end_dt=end_dt,
            effective_end_dt=effective_end_dt,
            start_s=to_seconds(start_dt),
            end_s=to_seconds(end_dt),
            effective_end_s=to_seconds(effective_end_dt),
            now=now,
            start_text=format_local(start_dt),
            end_text=format_local(end_dt),
            effective_end_text=format_local(effective_end_dt),
            warnings=tuple(warnings),
        )

    def _base_result(
        self,
        rc: _RangeContext,
        items: list[Any],
        warnings: list[dict[str, str]],
    ) -> dict[str, Any]:
        return {
            "ok": True,
            "range": {
                "start": rc.start_text,
                "end": rc.end_text,
                "effective_end": rc.effective_end_text,
            },
            "as_of": format_local(rc.now),
            "timezone": local_timezone_label(rc.now),
            "items": items,
            "warnings": [*rc.warnings, *warnings],
        }

    def _load_active_context(
        self,
        connection: sqlite3.Connection,
        info: SchemaInfo,
        rc: _RangeContext,
        warnings: list[dict[str, str]],
    ) -> _ActiveContext:
        report_id = require_timeline_report_id(info, "computer_usage")
        active_parts: list[Interval] = []
        away_parts: list[Interval] = []
        malformed = 0
        unknown_state = 0

        if rc.effective_end_s > rc.start_s:
            rows = connection.execute(
                "SELECT IsActive, StartLocalTime, EndLocalTime FROM Ar_Activity "
                "WHERE ReportId = ? AND StartLocalTime < ? AND EndLocalTime > ? "
                "ORDER BY StartLocalTime, ActivityId",
                (report_id, rc.effective_end_text, rc.start_text),
            ).fetchall()
            for is_active, start_text, end_text in rows:
                start_s = parse_db_time(start_text)
                end_s = parse_db_time(end_text)
                if start_s is None or end_s is None:
                    malformed += 1
                    continue
                b = max(start_s, rc.start_s)
                f = min(end_s, rc.effective_end_s)
                if f <= b:
                    continue
                if is_active == 1:
                    active_parts.append((b, f))
                elif is_active == 0:
                    away_parts.append((b, f))
                else:
                    unknown_state += 1

        active = merge_intervals(active_parts)
        away_all = merge_intervals(away_parts)
        conflict = intersect_merged(away_all, active)
        away = subtract_merged(away_all, active)
        if malformed:
            _warn(
                warnings,
                "malformed_time_rows",
                f"有 {malformed} 条记录的时间无法解析，已忽略。",
            )
        if unknown_state:
            _warn(
                warnings,
                "unknown_activity_state",
                f"有 {unknown_state} 条电脑状态记录的值无法识别，已忽略。",
            )
        if conflict:
            _warn(
                warnings,
                "active_away_conflict",
                "活跃与离开记录存在重叠，重叠部分已优先计入活跃。",
            )
        return _ActiveContext(
            active=active,
            active_index=MergedIndex(active),
            active_seconds=merged_length(active),
            away=away,
            away_seconds=merged_length(away),
        )

    # ------------------------------------------------------------ 数据范围

    def get_data_range(self) -> dict[str, Any]:
        now = self._clock().replace(microsecond=0)
        with readonly_database(self._settings.db_path) as connection:
            info = inspect_schema(connection)
            items: list[dict[str, Any]] = []
            warnings: list[dict[str, str]] = []
            for kind in ("computer_usage", "applications", "documents", "tags", "auto_tags"):
                available, reason = timeline_status(info, kind)
                entry: dict[str, Any] = {
                    "timeline": kind,
                    "schema": TIMELINE_SPECS[kind],
                    "available": available,
                    "earliest_start": None,
                    "latest_end": None,
                }
                if available:
                    report_id = info.timelines[kind][0]
                    row = connection.execute(
                        "SELECT MIN(StartLocalTime), MAX(EndLocalTime) "
                        "FROM Ar_Activity WHERE ReportId = ?",
                        (report_id,),
                    ).fetchone()
                    if row is not None:
                        earliest, latest = row[0], row[1]
                        if parse_db_time(earliest) is not None:
                            entry["earliest_start"] = earliest
                        if parse_db_time(latest) is not None:
                            entry["latest_end"] = latest
                else:
                    entry["reason"] = reason
                    _warn(
                        warnings,
                        f"timeline_{reason}",
                        f"{TIMELINE_LABELS[kind]}时间线不可用（{reason}）。",
                    )
                items.append(entry)
        return {
            "ok": True,
            "as_of": format_local(now),
            "local_now": format_local(now),
            "timezone": local_timezone_label(now),
            "database_available": True,
            "items": items,
            "warnings": warnings,
        }

    # -------------------------------------------------------------- 时间汇总

    def get_time_summary(
        self, start: object, end: object, bucket: object = "auto"
    ) -> dict[str, Any]:
        rc = self._prepare_range(start, end)
        kind = resolve_bucket_kind(bucket, rc.start_dt, rc.end_dt)
        buckets = build_buckets(kind, rc.start_dt, rc.end_dt, rc.effective_end_dt)
        warnings: list[dict[str, str]] = []
        with readonly_database(self._settings.db_path) as connection:
            info = inspect_schema(connection)
            active_ctx = self._load_active_context(connection, info, rc, warnings)

        items: list[dict[str, Any]] = []
        total_active = 0
        total_away = 0
        total_uncovered = 0
        for bucket_start_dt, bucket_end_dt in buckets:
            bucket_start = to_seconds(bucket_start_dt)
            bucket_end = to_seconds(bucket_end_dt)
            window_end = min(bucket_end, rc.effective_end_s)
            if window_end <= bucket_start:
                continue
            active_seconds = merged_length(
                clip_merged(active_ctx.active, bucket_start, window_end)
            )
            away_seconds = merged_length(
                clip_merged(active_ctx.away, bucket_start, window_end)
            )
            uncovered_seconds = (window_end - bucket_start) - active_seconds - away_seconds
            if uncovered_seconds < 0:
                uncovered_seconds = 0
            items.append(
                {
                    "start": format_local(bucket_start_dt),
                    "end": format_local(bucket_end_dt),
                    "active_seconds": active_seconds,
                    "away_seconds": away_seconds,
                    "uncovered_seconds": uncovered_seconds,
                }
            )
            total_active += active_seconds
            total_away += away_seconds
            total_uncovered += uncovered_seconds

        if rc.effective_end_s > rc.start_s and not active_ctx.active and not active_ctx.away:
            _warn(
                warnings,
                "no_records",
                "统计区间内没有活跃或离开记录，全部计为未覆盖。",
            )
        result = self._base_result(rc, items, warnings)
        result["bucket"] = kind
        result["total"] = {
            "active_seconds": total_active,
            "away_seconds": total_away,
            "uncovered_seconds": total_uncovered,
        }
        return result

    # -------------------------------------------------------------- 应用排名

    def get_application_usage(
        self,
        start: object,
        end: object,
        limit: object = DEFAULT_LIMIT,
        offset: object = 0,
    ) -> dict[str, Any]:
        limit, offset = _validate_pagination(limit, offset)
        rc = self._prepare_range(start, end)
        warnings: list[dict[str, str]] = []
        malformed = 0
        masked = 0
        unknown = 0
        intervals_by_label: dict[str, list[Interval]] = defaultdict(list)
        with readonly_database(self._settings.db_path) as connection:
            info = inspect_schema(connection)
            active_ctx = self._load_active_context(connection, info, rc, warnings)
            report_id = require_timeline_report_id(info, "applications")
            groups = _load_groups(connection, info, report_id)
            if rc.effective_end_s > rc.start_s:
                rows = connection.execute(
                    "SELECT GroupId, StartLocalTime, EndLocalTime FROM Ar_Activity "
                    "WHERE ReportId = ? AND StartLocalTime < ? AND EndLocalTime > ? "
                    "ORDER BY StartLocalTime, ActivityId",
                    (report_id, rc.effective_end_text, rc.start_text),
                ).fetchall()
                for group_id, start_text, end_text in rows:
                    start_s = parse_db_time(start_text)
                    end_s = parse_db_time(end_text)
                    if start_s is None or end_s is None:
                        malformed += 1
                        continue
                    b = max(start_s, rc.start_s)
                    f = min(end_s, rc.effective_end_s)
                    if f <= b:
                        continue
                    entry = groups.get(group_id) if isinstance(group_id, int) else None
                    cleaned = sanitize_application(entry[0] if entry else None)
                    if cleaned is None:
                        label = UNKNOWN_APPLICATION_LABEL
                        unknown += 1
                    elif is_sensitive_app(cleaned):
                        label = MASKED_APPLICATION_LABEL
                        masked += 1
                    else:
                        label = cleaned
                    pieces = active_ctx.active_index.intersections(b, f)
                    if pieces:
                        intervals_by_label[label].extend(pieces)

        items: list[dict[str, Any]] = []
        for label, pieces in intervals_by_label.items():
            seconds = merged_length(merge_intervals(pieces))
            if seconds <= 0:
                continue
            share = (
                round(seconds / active_ctx.active_seconds, 6)
                if active_ctx.active_seconds > 0
                else None
            )
            items.append(
                {
                    "application": label,
                    "active_seconds": seconds,
                    "share_of_active": share,
                }
            )
        items.sort(key=lambda item: (-item["active_seconds"], item["application"]))
        page, pagination = _paginate(items, limit, offset)

        if malformed:
            _warn(
                warnings,
                "malformed_time_rows",
                f"有 {malformed} 条记录的时间无法解析，已忽略。",
            )
        if unknown:
            _warn(
                warnings,
                "unresolved_group",
                f"有 {unknown} 条应用记录缺少可用的应用名称，已归入未知应用。",
            )
        if masked:
            _warn(
                warnings,
                "sensitive_applications_masked",
                f"有 {masked} 条记录属于敏感应用，应用名称已隐藏。",
            )
        if not items and rc.effective_end_s > rc.start_s:
            _warn(warnings, "no_matches", "统计区间内没有可统计的应用使用记录。")

        result = self._base_result(rc, page, warnings)
        result["active_seconds_total"] = active_ctx.active_seconds
        result["pagination"] = pagination
        return result

    # -------------------------------------------------------------- 网站排名

    def get_website_usage(
        self,
        start: object,
        end: object,
        limit: object = DEFAULT_LIMIT,
        offset: object = 0,
    ) -> dict[str, Any]:
        limit, offset = _validate_pagination(limit, offset)
        rc = self._prepare_range(start, end)
        warnings: list[dict[str, str]] = []
        malformed = 0
        unresolved = 0
        unknown_type = 0
        hidden = 0
        intervals_by_domain: dict[str | None, list[Interval]] = defaultdict(list)
        with readonly_database(self._settings.db_path) as connection:
            info = inspect_schema(connection)
            active_ctx = self._load_active_context(connection, info, rc, warnings)
            report_id = require_timeline_report_id(info, "documents")
            groups = _load_groups(connection, info, report_id)
            if rc.effective_end_s > rc.start_s:
                rows = connection.execute(
                    "SELECT GroupId, StartLocalTime, EndLocalTime FROM Ar_Activity "
                    "WHERE ReportId = ? AND StartLocalTime < ? AND EndLocalTime > ? "
                    "ORDER BY StartLocalTime, ActivityId",
                    (report_id, rc.effective_end_text, rc.start_text),
                ).fetchall()
                for group_id, start_text, end_text in rows:
                    start_s = parse_db_time(start_text)
                    end_s = parse_db_time(end_text)
                    if start_s is None or end_s is None:
                        malformed += 1
                        continue
                    b = max(start_s, rc.start_s)
                    f = min(end_s, rc.effective_end_s)
                    if f <= b:
                        continue
                    entry = groups.get(group_id) if isinstance(group_id, int) else None
                    if entry is None:
                        unresolved += 1
                        continue
                    group_type = entry[1]
                    if group_type == "ManicTime/Files":
                        continue
                    if group_type != "ManicTime/WebSites":
                        unknown_type += 1
                        continue
                    domain = normalize_domain(entry[0])
                    if domain is None:
                        hidden += 1
                    pieces = active_ctx.active_index.intersections(b, f)
                    if pieces:
                        intervals_by_domain[domain].extend(pieces)

        items: list[dict[str, Any]] = []
        for domain, pieces in intervals_by_domain.items():
            seconds = merged_length(merge_intervals(pieces))
            if seconds <= 0:
                continue
            items.append({"website": domain, "active_seconds": seconds})
        items.sort(
            key=lambda item: (
                -item["active_seconds"],
                item["website"] is None,
                item["website"] or "",
            )
        )
        page, pagination = _paginate(items, limit, offset)

        if malformed:
            _warn(
                warnings,
                "malformed_time_rows",
                f"有 {malformed} 条记录的时间无法解析，已忽略。",
            )
        if unresolved:
            _warn(
                warnings,
                "unresolved_group",
                f"有 {unresolved} 条文档记录缺少可用的分组信息，已忽略。",
            )
        if unknown_type:
            _warn(
                warnings,
                "unknown_document_type",
                f"有 {unknown_type} 条文档记录类型未知，未计入网站统计。",
            )
        if hidden:
            _warn(
                warnings,
                "website_domain_hidden",
                f"有 {hidden} 条网站记录无法安全解析域名，域名已隐藏。",
            )
        if not items and rc.effective_end_s > rc.start_s:
            _warn(warnings, "no_matches", "统计区间内没有可统计的网站使用记录。")

        result = self._base_result(rc, page, warnings)
        result["pagination"] = pagination
        return result

    # -------------------------------------------------------------- 文档排名

    def get_document_usage(
        self,
        start: object,
        end: object,
        limit: object = DEFAULT_LIMIT,
        offset: object = 0,
    ) -> dict[str, Any]:
        limit, offset = _validate_pagination(limit, offset)
        rc = self._prepare_range(start, end)
        warnings: list[dict[str, str]] = []
        malformed = 0
        unresolved = 0
        unknown_type = 0
        hidden_filename = 0
        invalid_relation = 0
        intervals_by_file: dict[str | None, list[Interval]] = defaultdict(list)
        file_app_intervals: dict[str | None, dict[str, list[Interval]]] = defaultdict(
            lambda: defaultdict(list)
        )
        uncertain_files: set[str | None] = set()
        with readonly_database(self._settings.db_path) as connection:
            info = inspect_schema(connection)
            active_ctx = self._load_active_context(connection, info, rc, warnings)
            report_id = require_timeline_report_id(info, "documents")
            doc_groups = _load_groups(connection, info, report_id)
            apps_available, _ = timeline_status(info, "applications")
            app_report_id = info.timelines["applications"][0] if apps_available else None
            app_groups = (
                _load_groups(connection, info, app_report_id)
                if app_report_id is not None
                else {}
            )
            if rc.effective_end_s > rc.start_s:
                if app_report_id is not None:
                    rows = connection.execute(
                        "SELECT d.GroupId, d.StartLocalTime, d.EndLocalTime, "
                        "app.StartLocalTime, app.EndLocalTime, app.GroupId "
                        "FROM Ar_Activity d "
                        "LEFT JOIN Ar_Activity app ON app.ReportId = ? "
                        "AND app.ActivityId = d.RelatedActivityId "
                        "WHERE d.ReportId = ? AND d.StartLocalTime < ? AND d.EndLocalTime > ? "
                        "ORDER BY d.StartLocalTime, d.ActivityId",
                        (app_report_id, report_id, rc.effective_end_text, rc.start_text),
                    ).fetchall()
                else:
                    rows = connection.execute(
                        "SELECT GroupId, StartLocalTime, EndLocalTime, NULL, NULL, NULL "
                        "FROM Ar_Activity "
                        "WHERE ReportId = ? AND StartLocalTime < ? AND EndLocalTime > ? "
                        "ORDER BY StartLocalTime, ActivityId",
                        (report_id, rc.effective_end_text, rc.start_text),
                    ).fetchall()

                for (
                    group_id,
                    start_text,
                    end_text,
                    app_start_text,
                    app_end_text,
                    app_group_id,
                ) in rows:
                    start_s = parse_db_time(start_text)
                    end_s = parse_db_time(end_text)
                    if start_s is None or end_s is None:
                        malformed += 1
                        continue
                    b = max(start_s, rc.start_s)
                    f = min(end_s, rc.effective_end_s)
                    if f <= b:
                        continue
                    entry = doc_groups.get(group_id) if isinstance(group_id, int) else None
                    if entry is None:
                        unresolved += 1
                        continue
                    group_type = entry[1]
                    if group_type == "ManicTime/WebSites":
                        continue
                    if group_type != "ManicTime/Files":
                        unknown_type += 1
                        continue
                    filename = sanitize_filename(entry[0])
                    if filename is None:
                        hidden_filename += 1
                    pieces = active_ctx.active_index.intersections(b, f)
                    if not pieces:
                        continue
                    intervals_by_file[filename].extend(pieces)

                    if app_report_id is None:
                        invalid_relation += 1
                        uncertain_files.add(filename)
                        continue
                    app_start_s = parse_db_time(app_start_text)
                    app_end_s = parse_db_time(app_end_text)
                    if (
                        app_start_s is None
                        or app_end_s is None
                        or app_end_s <= app_start_s
                        or not _overlaps((app_start_s, app_end_s), (start_s, end_s))
                    ):
                        invalid_relation += 1
                        uncertain_files.add(filename)
                        continue
                    app_entry = (
                        app_groups.get(app_group_id)
                        if isinstance(app_group_id, int)
                        else None
                    )
                    cleaned_app = sanitize_application(app_entry[0] if app_entry else None)
                    if cleaned_app is None:
                        invalid_relation += 1
                        uncertain_files.add(filename)
                        continue
                    app_label = (
                        MASKED_APPLICATION_LABEL
                        if is_sensitive_app(cleaned_app)
                        else cleaned_app
                    )
                    file_app_intervals[filename][app_label].extend(pieces)

        items: list[dict[str, Any]] = []
        for filename, pieces in intervals_by_file.items():
            seconds = merged_length(merge_intervals(pieces))
            if seconds <= 0:
                continue
            app_lengths: dict[str, int] = {}
            for app_label, app_pieces in file_app_intervals.get(filename, {}).items():
                length = merged_length(merge_intervals(app_pieces))
                if length > 0:
                    app_lengths[app_label] = length
            dominant_app: str | None = None
            if app_lengths:
                dominant_app = sorted(
                    app_lengths.items(), key=lambda pair: (-pair[1], pair[0])
                )[0][0]
            uncertain = filename in uncertain_files or len(app_lengths) > 1
            items.append(
                {
                    "filename": filename,
                    "application": dominant_app,
                    "active_seconds": seconds,
                    "uncertain": uncertain,
                }
            )
        items.sort(
            key=lambda item: (
                -item["active_seconds"],
                item["filename"] is None,
                item["filename"] or "",
                item["application"] is None,
                item["application"] or "",
            )
        )
        page, pagination = _paginate(items, limit, offset)

        if malformed:
            _warn(
                warnings,
                "malformed_time_rows",
                f"有 {malformed} 条记录的时间无法解析，已忽略。",
            )
        if unresolved:
            _warn(
                warnings,
                "unresolved_group",
                f"有 {unresolved} 条文档记录缺少可用的分组信息，已忽略。",
            )
        if unknown_type:
            _warn(
                warnings,
                "unknown_document_type",
                f"有 {unknown_type} 条文档记录类型未知，未计入文件统计。",
            )
        if hidden_filename:
            _warn(
                warnings,
                "filename_hidden",
                f"有 {hidden_filename} 条文档记录无法安全解析文件名，文件名已隐藏。",
            )
        if invalid_relation:
            _warn(
                warnings,
                "document_relation_uncertain",
                f"有 {invalid_relation} 条文档记录缺少关联应用或关联时间不一致，已标明不确定。",
            )
        if items and not apps_available:
            _warn(
                warnings,
                "application_timeline_unavailable",
                "应用时间线不可用，文档的关联应用无法确定。",
            )
        if not items and rc.effective_end_s > rc.start_s:
            _warn(warnings, "no_matches", "统计区间内没有可统计的文档使用记录。")

        result = self._base_result(rc, page, warnings)
        result["pagination"] = pagination
        return result

    # -------------------------------------------------------------- 标签汇总

    def get_tag_summary(
        self,
        start: object,
        end: object,
        limit: object = DEFAULT_LIMIT,
        offset: object = 0,
    ) -> dict[str, Any]:
        limit, offset = _validate_pagination(limit, offset)
        rc = self._prepare_range(start, end)
        warnings: list[dict[str, str]] = []
        malformed = 0
        unmapped = 0
        intervals_by_tags: dict[tuple[str, ...], list[Interval]] = defaultdict(list)
        uncertain_tags: set[tuple[str, ...]] = set()
        with readonly_database(self._settings.db_path) as connection:
            info = inspect_schema(connection)
            active_ctx = self._load_active_context(connection, info, rc, warnings)
            report_id = require_timeline_report_id(info, "tags")
            list_map = _load_tag_lists(connection, report_id)
            name_expr = "Name" if info.has_column("Ar_Activity", "Name") else "''"
            if rc.effective_end_s > rc.start_s:
                rows = connection.execute(
                    f"SELECT {name_expr}, GroupListId, StartLocalTime, EndLocalTime "
                    "FROM Ar_Activity "
                    "WHERE ReportId = ? AND StartLocalTime < ? AND EndLocalTime > ? "
                    "ORDER BY StartLocalTime, ActivityId",
                    (report_id, rc.effective_end_text, rc.start_text),
                ).fetchall()
                for raw_name, group_list_id, start_text, end_text in rows:
                    start_s = parse_db_time(start_text)
                    end_s = parse_db_time(end_text)
                    if start_s is None or end_s is None:
                        malformed += 1
                        continue
                    b = max(start_s, rc.start_s)
                    f = min(end_s, rc.effective_end_s)
                    if f <= b:
                        continue
                    labels = (
                        list_map.get(group_list_id)
                        if isinstance(group_list_id, int)
                        else None
                    )
                    if not labels:
                        fallback = sanitize_tag(raw_name) or UNMAPPED_TAG_LABEL
                        labels = (fallback,)
                        unmapped += 1
                        uncertain_tags.add(labels)
                    pieces = active_ctx.active_index.intersections(b, f)
                    if pieces:
                        intervals_by_tags[labels].extend(pieces)

        items: list[dict[str, Any]] = []
        for labels, pieces in intervals_by_tags.items():
            seconds = merged_length(merge_intervals(pieces))
            if seconds <= 0:
                continue
            items.append(
                {
                    "tags": list(labels),
                    "active_seconds": seconds,
                    "uncertain": labels in uncertain_tags,
                }
            )
        items.sort(key=lambda item: (-item["active_seconds"], " + ".join(item["tags"])))

        if len(items) > 1:
            _warn(
                warnings,
                "tag_combinations_may_overlap",
                "不同标签组合可能覆盖同一时段，各组合秒数不可直接相加。",
            )
        if malformed:
            _warn(
                warnings,
                "malformed_time_rows",
                f"有 {malformed} 条记录的时间无法解析，已忽略。",
            )
        if unmapped:
            _warn(
                warnings,
                "unmapped_tag_lists",
                f"有 {unmapped} 条标签记录缺少分组列表映射，已使用标签名称并标明不确定。",
            )
        if not items and rc.effective_end_s > rc.start_s:
            _warn(warnings, "no_matches", "统计区间内没有可统计的标签记录。")

        page, pagination = _paginate(items, limit, offset)
        result = self._base_result(rc, page, warnings)
        result["coverage"] = tag_coverage(intervals_by_tags, active_ctx.active_seconds)
        result["pagination"] = pagination
        return result

    # ------------------------------------------------------------ 活动时间线

    def get_activity_timeline(
        self,
        start: object,
        end: object,
        limit: object = DEFAULT_LIMIT,
        offset: object = 0,
    ) -> dict[str, Any]:
        limit, offset = _validate_pagination(limit, offset)
        rc = self._prepare_range(start, end)
        warnings: list[dict[str, str]] = []
        malformed = 0
        masked = 0
        unknown = 0
        invalid_links = 0
        hidden_doc = 0
        unknown_doc_type = 0
        unmapped_tags = 0
        segments: list[_Segment] = []
        items: list[dict[str, Any]] = []
        docs_map: dict[int, set[str]] = defaultdict(set)
        websites_map: dict[int, set[str]] = defaultdict(set)
        seg_tags: list[set[str]] = []
        total = 0
        report_id = 0

        with readonly_database(self._settings.db_path) as connection:
            info = inspect_schema(connection)
            active_ctx = self._load_active_context(connection, info, rc, warnings)
            report_id = require_timeline_report_id(info, "applications")
            apps_groups = _load_groups(connection, info, report_id)
            docs_available, _ = timeline_status(info, "documents")
            tags_available, _ = timeline_status(info, "tags")

            if rc.effective_end_s > rc.start_s:
                count_row = connection.execute(
                    "SELECT COUNT(*) FROM Ar_Activity "
                    "WHERE ReportId = ? AND StartLocalTime < ? AND EndLocalTime > ?",
                    (report_id, rc.effective_end_text, rc.start_text),
                ).fetchone()
                total = int(count_row[0]) if count_row is not None else 0
                name_expr = title_expression(connection, info, self._settings, rc, apps_groups)
                rows = connection.execute(
                    f"SELECT a.ActivityId, a.GroupId, {name_expr}, "
                    "a.StartLocalTime, a.EndLocalTime FROM Ar_Activity a "
                    "WHERE a.ReportId = ? AND a.StartLocalTime < ? AND a.EndLocalTime > ? "
                    "ORDER BY a.StartLocalTime, a.ReportId, a.ActivityId "
                    "LIMIT ? OFFSET ?",
                    (report_id, rc.effective_end_text, rc.start_text, limit, offset),
                ).fetchall()
                for activity_id, group_id, raw_name, start_text, end_text in rows:
                    start_s = parse_db_time(start_text)
                    end_s = parse_db_time(end_text)
                    if start_s is None or end_s is None:
                        malformed += 1
                        continue
                    b = max(start_s, rc.start_s)
                    f = min(end_s, rc.effective_end_s)
                    if f <= b:
                        continue
                    entry = apps_groups.get(group_id) if isinstance(group_id, int) else None
                    cleaned = sanitize_application(entry[0] if entry else None)
                    if cleaned is None:
                        label = UNKNOWN_APPLICATION_LABEL
                        sensitive = False
                        unknown += 1
                    elif is_sensitive_app(cleaned):
                        label = MASKED_APPLICATION_LABEL
                        sensitive = True
                        masked += 1
                    else:
                        label = cleaned
                        sensitive = False
                    segments.append(
                        _Segment(
                            activity_id=activity_id,
                            raw_name=raw_name if isinstance(raw_name, str) else "",
                            start_s=b,
                            end_s=f,
                            orig_start_s=start_s,
                            orig_end_s=end_s,
                            application=label,
                            sensitive=sensitive,
                        )
                    )

            seg_by_id = {segment.activity_id: segment for segment in segments}
            if segments and docs_available:
                docs_report_id = info.timelines["documents"][0]
                min_start = min(segment.start_s for segment in segments)
                max_end = max(segment.end_s for segment in segments)
                placeholders = ",".join("?" for _ in seg_by_id)
                doc_rows = connection.execute(
                    "SELECT d.RelatedActivityId, d.StartLocalTime, d.EndLocalTime, "
                    "g.Name, g.GroupType FROM Ar_Activity d "
                    "JOIN Ar_Group g ON g.ReportId = d.ReportId AND g.GroupId = d.GroupId "
                    f"WHERE d.ReportId = ? AND d.RelatedActivityId IN ({placeholders}) "
                    "AND d.StartLocalTime < ? AND d.EndLocalTime > ?",
                    (
                        docs_report_id,
                        *seg_by_id.keys(),
                        format_local(from_seconds(max_end)),
                        format_local(from_seconds(min_start)),
                    ),
                ).fetchall()
                for related_id, d_start_text, d_end_text, g_name, g_type in doc_rows:
                    segment = seg_by_id.get(related_id)
                    if segment is None:
                        continue
                    ds = parse_db_time(d_start_text)
                    de = parse_db_time(d_end_text)
                    if (
                        ds is None
                        or de is None
                        or de <= ds
                        or not _overlaps((ds, de), (segment.orig_start_s, segment.orig_end_s))
                    ):
                        invalid_links += 1
                        continue
                    if g_type == "ManicTime/Files":
                        filename = sanitize_filename(g_name)
                        if filename is None:
                            hidden_doc += 1
                        else:
                            docs_map[related_id].add(filename)
                    elif g_type == "ManicTime/WebSites":
                        domain = normalize_domain(g_name)
                        if domain is None:
                            hidden_doc += 1
                        else:
                            websites_map[related_id].add(domain)
                    else:
                        unknown_doc_type += 1

            seg_tags = [set() for _ in segments]
            if segments and tags_available:
                tags_report_id = info.timelines["tags"][0]
                list_map = _load_tag_lists(connection, tags_report_id)
                tag_name_expr = (
                    "Name" if info.has_column("Ar_Activity", "Name") else "''"
                )
                min_start = min(segment.start_s for segment in segments)
                max_end = max(segment.end_s for segment in segments)
                tag_rows = connection.execute(
                    f"SELECT {tag_name_expr}, GroupListId, StartLocalTime, EndLocalTime "
                    "FROM Ar_Activity "
                    "WHERE ReportId = ? AND StartLocalTime < ? AND EndLocalTime > ? "
                    "ORDER BY StartLocalTime, ActivityId",
                    (
                        tags_report_id,
                        format_local(from_seconds(max_end)),
                        format_local(from_seconds(min_start)),
                    ),
                ).fetchall()
                parsed_tags: list[tuple[int, int, tuple[str, ...]]] = []
                for raw_name, group_list_id, t_start_text, t_end_text in tag_rows:
                    ts = parse_db_time(t_start_text)
                    te = parse_db_time(t_end_text)
                    if ts is None or te is None or te <= ts:
                        continue
                    labels = (
                        list_map.get(group_list_id)
                        if isinstance(group_list_id, int)
                        else None
                    )
                    if not labels:
                        fallback = sanitize_tag(raw_name) or UNMAPPED_TAG_LABEL
                        labels = (fallback,)
                        unmapped_tags += 1
                    parsed_tags.append((ts, te, labels))
                for index, segment in enumerate(segments):
                    for t_start, t_end, labels in parsed_tags:
                        if t_end <= segment.start_s:
                            continue
                        if t_start >= segment.end_s:
                            break
                        seg_tags[index].update(labels)

            for index, segment in enumerate(segments):
                active_seconds = active_ctx.active_index.intersection_length(
                    segment.start_s, segment.end_s
                )
                item: dict[str, Any] = {
                    "start": format_local(from_seconds(segment.start_s)),
                    "end": format_local(from_seconds(segment.end_s)),
                    "application": segment.application,
                    "active_seconds": active_seconds,
                    "documents": sorted(docs_map.get(segment.activity_id, set())),
                    "websites": sorted(websites_map.get(segment.activity_id, set())),
                    "tags": sorted(seg_tags[index]),
                    "source": {
                        "timeline": "applications",
                        "report_id": report_id,
                        "activity_id": segment.activity_id,
                    },
                }
                if self._settings.include_window_titles:
                    title = sanitize_window_title(
                        segment.raw_name, sensitive_app=segment.sensitive
                    )
                    if title is not None:
                        item["window_title"] = title
                items.append(item)

        if malformed:
            _warn(
                warnings,
                "malformed_time_rows",
                f"有 {malformed} 条记录的时间无法解析，已忽略。",
            )
        if unknown:
            _warn(
                warnings,
                "unresolved_group",
                f"有 {unknown} 条应用记录缺少可用的应用名称，已归入未知应用。",
            )
        if masked:
            _warn(
                warnings,
                "sensitive_applications_masked",
                f"有 {masked} 条记录属于敏感应用，应用名称已隐藏。",
            )
        if not docs_available:
            _warn(warnings, "documents_timeline_unavailable", "文档时间线不可用，时间线不含文档线索。")
        if not tags_available:
            _warn(warnings, "tags_timeline_unavailable", "标签时间线不可用，时间线不含标签线索。")
        if invalid_links:
            _warn(
                warnings,
                "invalid_document_links",
                f"有 {invalid_links} 条文档关联缺少对应应用或时间不重叠，已忽略。",
            )
        if hidden_doc:
            _warn(
                warnings,
                "document_clue_hidden",
                f"有 {hidden_doc} 条文档线索无法安全解析，已隐藏。",
            )
        if unknown_doc_type:
            _warn(
                warnings,
                "unknown_document_type",
                f"有 {unknown_doc_type} 条文档记录类型未知，未作为线索返回。",
            )
        if unmapped_tags:
            _warn(
                warnings,
                "unmapped_tag_lists",
                f"有 {unmapped_tags} 条标签记录缺少分组列表映射，已使用标签名称。",
            )
        if total == 0:
            _warn(warnings, "no_matches", "统计区间内没有应用活动片段。")

        # SQL 已按 limit/offset 分页；这里按同样规则计算分页信息。
        has_more = offset + limit < total
        pagination = {
            "limit": limit,
            "offset": offset,
            "total": total,
            "has_more": has_more,
            "next_offset": offset + limit if has_more else None,
        }
        result = self._base_result(rc, items, warnings)
        result["pagination"] = pagination
        return result

    # ---------------------------------------------------------------- 搜索

    def search_activities(
        self,
        start: object,
        end: object,
        keyword: object,
        limit: object = DEFAULT_LIMIT,
        offset: object = 0,
    ) -> dict[str, Any]:
        limit, offset = _validate_pagination(limit, offset)
        if not isinstance(keyword, str):
            raise ServiceError(INVALID_ARGUMENT, "keyword 必须是非空字符串。")
        query = keyword.strip()
        if not query:
            raise ServiceError(INVALID_ARGUMENT, "keyword 不能为空。")
        if len(query) > MAX_KEYWORD_LENGTH:
            raise ServiceError(
                INVALID_ARGUMENT, f"keyword 长度不能超过 {MAX_KEYWORD_LENGTH} 个字符。"
            )
        folded_needle = query.casefold()
        rc = self._prepare_range(start, end)
        warnings: list[dict[str, str]] = []
        collector = _SearchCollector()
        include_titles = self._settings.include_window_titles

        with readonly_database(self._settings.db_path) as connection:
            info = inspect_schema(connection)
            active_ctx = self._load_active_context(connection, info, rc, warnings)
            apps_report_id = require_timeline_report_id(info, "applications")
            docs_available, _ = timeline_status(info, "documents")
            tags_available, _ = timeline_status(info, "tags")
            has_name_column = info.has_column("Ar_Activity", "Name")
            app_groups = _load_groups(connection, info, apps_report_id)

            if rc.effective_end_s > rc.start_s:
                # 应用名称与（可选）窗口标题
                candidates: dict[int, tuple[str | None, str | None, str | None, str | None]] = {}
                name_expr = title_expression(connection, info, self._settings, rc, app_groups)
                rows = connection.execute(
                    "SELECT a.ActivityId, g.Name, "
                    f"{name_expr}, a.StartLocalTime, a.EndLocalTime "
                    "FROM Ar_Activity a JOIN Ar_Group g "
                    "ON g.ReportId = a.ReportId AND g.GroupId = a.GroupId "
                    "WHERE a.ReportId = ? AND a.StartLocalTime < ? AND a.EndLocalTime > ? "
                    "AND instr(lower(g.Name), lower(?)) > 0",
                    (apps_report_id, rc.effective_end_text, rc.start_text, query),
                ).fetchall()
                for activity_id, group_name, raw_title, start_text, end_text in rows:
                    candidates[activity_id] = (
                        group_name,
                        raw_title,
                        start_text,
                        end_text,
                    )
                if include_titles and has_name_column:
                    rows = connection.execute(
                        f"SELECT a.ActivityId, g.Name, {name_expr}, a.StartLocalTime, a.EndLocalTime "
                        "FROM Ar_Activity a LEFT JOIN Ar_Group g "
                        "ON g.ReportId = a.ReportId AND g.GroupId = a.GroupId "
                        "WHERE a.ReportId = ? AND a.StartLocalTime < ? AND a.EndLocalTime > ? "
                        f"AND instr(lower({name_expr}), lower(?)) > 0",
                        (apps_report_id, rc.effective_end_text, rc.start_text, query),
                    ).fetchall()
                    for activity_id, group_name, raw_title, start_text, end_text in rows:
                        if activity_id in candidates:
                            continue
                        if raw_title is None or not isinstance(raw_title, str):
                            continue
                        candidates[activity_id] = (
                            group_name,
                            raw_title,
                            start_text,
                            end_text,
                        )

                for activity_id, (
                    group_name,
                    raw_title,
                    start_text,
                    end_text,
                ) in candidates.items():
                    start_s = parse_db_time(start_text)
                    end_s = parse_db_time(end_text)
                    if start_s is None or end_s is None:
                        collector.malformed += 1
                        continue
                    b = max(start_s, rc.start_s)
                    f = min(end_s, rc.effective_end_s)
                    if f <= b:
                        continue
                    cleaned_app = sanitize_application(group_name)
                    if cleaned_app is None:
                        continue
                    if is_sensitive_app(cleaned_app):
                        continue
                    matched: list[str] = []
                    display: dict[str, Any] = {"application": cleaned_app}
                    if _contains(cleaned_app, folded_needle):
                        matched.append("application")
                    if include_titles and isinstance(raw_title, str):
                        title = sanitize_window_title(raw_title, sensitive_app=False)
                        if title is not None and _contains(title, folded_needle):
                            matched.append("window_title")
                            display["window_title"] = title
                    if not matched:
                        continue
                    collector.evidence.append(
                        _Evidence(
                            start_s=b,
                            end_s=f,
                            order=TAG_ORDER["applications"],
                            report_id=apps_report_id,
                            activity_id=activity_id,
                            timeline="applications",
                            matched_fields=matched,
                            display=display,
                        )
                    )

                # 文档（文件与网站分开处理）
                if docs_available:
                    docs_report_id = info.timelines["documents"][0]
                    rows = connection.execute(
                        "SELECT d.ActivityId, g.Name, g.GroupType, "
                        "d.StartLocalTime, d.EndLocalTime, "
                        "app.StartLocalTime, app.EndLocalTime, ag.Name "
                        "FROM Ar_Activity d JOIN Ar_Group g "
                        "ON g.ReportId = d.ReportId AND g.GroupId = d.GroupId "
                        "LEFT JOIN Ar_Activity app ON app.ReportId = ? "
                        "AND app.ActivityId = d.RelatedActivityId "
                        "LEFT JOIN Ar_Group ag ON ag.ReportId = ? AND ag.GroupId = app.GroupId "
                        "WHERE d.ReportId = ? AND d.StartLocalTime < ? AND d.EndLocalTime > ? "
                        "AND instr(lower(g.Name), lower(?)) > 0",
                        (
                            apps_report_id,
                            apps_report_id,
                            docs_report_id,
                            rc.effective_end_text,
                            rc.start_text,
                            query,
                        ),
                    ).fetchall()
                    for (
                        activity_id,
                        group_name,
                        group_type,
                        start_text,
                        end_text,
                        app_start_text,
                        app_end_text,
                        app_group_name,
                    ) in rows:
                        start_s = parse_db_time(start_text)
                        end_s = parse_db_time(end_text)
                        if start_s is None or end_s is None:
                            collector.malformed += 1
                            continue
                        b = max(start_s, rc.start_s)
                        f = min(end_s, rc.effective_end_s)
                        if f <= b:
                            continue
                        if group_type == "ManicTime/Files":
                            label = sanitize_filename(group_name)
                            field_name = "document"
                        elif group_type == "ManicTime/WebSites":
                            label = normalize_domain(group_name)
                            field_name = "website"
                        else:
                            collector.unknown_document_type += 1
                            continue
                        if label is None or not _contains(label, folded_needle):
                            continue
                        display = {field_name: label}
                        if (
                            app_group_name is not None
                            and app_start_text is not None
                            and app_end_text is not None
                        ):
                            app_start_s = parse_db_time(app_start_text)
                            app_end_s = parse_db_time(app_end_text)
                            if (
                                app_start_s is not None
                                and app_end_s is not None
                                and app_end_s > app_start_s
                                and _overlaps((app_start_s, app_end_s), (start_s, end_s))
                            ):
                                cleaned_app = sanitize_application(app_group_name)
                                if cleaned_app is not None:
                                    display["application"] = (
                                        MASKED_APPLICATION_LABEL
                                        if is_sensitive_app(cleaned_app)
                                        else cleaned_app
                                    )
                        collector.evidence.append(
                            _Evidence(
                                start_s=b,
                                end_s=f,
                                order=TAG_ORDER["documents"],
                                report_id=docs_report_id,
                                activity_id=activity_id,
                                timeline="documents",
                                matched_fields=[field_name],
                                display=display,
                            )
                        )
                else:
                    _warn(
                        warnings,
                        "documents_timeline_unavailable",
                        "文档时间线不可用，本次未搜索文档与网站。",
                    )

                # 标签
                if tags_available:
                    tags_report_id = info.timelines["tags"][0]
                    list_map = _load_tag_lists(connection, tags_report_id)
                    tag_name_expr = "a.Name" if has_name_column else "''"
                    name_filter = (
                        " OR instr(lower(a.Name), lower(?)) > 0"
                        if has_name_column
                        else ""
                    )
                    params: list[Any] = [
                        tags_report_id,
                        rc.effective_end_text,
                        rc.start_text,
                        query,
                    ]
                    if has_name_column:
                        params.append(query)
                    rows = connection.execute(
                        "SELECT a.ActivityId, a.GroupListId, "
                        f"{tag_name_expr}, a.StartLocalTime, a.EndLocalTime "
                        "FROM Ar_Activity a WHERE a.ReportId = ? "
                        "AND a.StartLocalTime < ? AND a.EndLocalTime > ? "
                        "AND (EXISTS (SELECT 1 FROM Ar_GroupListItem li "
                        "JOIN Ar_Group g ON g.ReportId = li.ReportId AND g.GroupId = li.GroupId "
                        "WHERE li.ReportId = a.ReportId AND li.GroupListId = a.GroupListId "
                        "AND instr(lower(g.Name), lower(?)) > 0)"
                        f"{name_filter})",
                        tuple(params),
                    ).fetchall()
                    for (
                        activity_id,
                        group_list_id,
                        raw_name,
                        start_text,
                        end_text,
                    ) in rows:
                        start_s = parse_db_time(start_text)
                        end_s = parse_db_time(end_text)
                        if start_s is None or end_s is None:
                            collector.malformed += 1
                            continue
                        b = max(start_s, rc.start_s)
                        f = min(end_s, rc.effective_end_s)
                        if f <= b:
                            continue
                        labels = (
                            list_map.get(group_list_id)
                            if isinstance(group_list_id, int)
                            else None
                        )
                        if not labels:
                            fallback = sanitize_tag(raw_name)
                            if fallback is None:
                                continue
                            labels = (fallback,)
                        if not any(_contains(label, folded_needle) for label in labels):
                            continue
                        collector.evidence.append(
                            _Evidence(
                                start_s=b,
                                end_s=f,
                                order=TAG_ORDER["tags"],
                                report_id=tags_report_id,
                                activity_id=activity_id,
                                timeline="tags",
                                matched_fields=["tag"],
                                display={"tags": list(labels)},
                            )
                        )
                else:
                    _warn(
                        warnings,
                        "tags_timeline_unavailable",
                        "标签时间线不可用，本次未搜索标签。",
                    )

            evidence = sorted(
                collector.evidence,
                key=lambda item: (
                    item.start_s,
                    item.order,
                    item.report_id,
                    item.activity_id,
                ),
            )
            total = len(evidence)
            page_evidence = (
                evidence[offset : offset + limit] if offset < total else []
            )
            items: list[dict[str, Any]] = []
            for item in page_evidence:
                entry: dict[str, Any] = {
                    "start": format_local(from_seconds(item.start_s)),
                    "end": format_local(from_seconds(item.end_s)),
                    "active_seconds": active_ctx.active_index.intersection_length(
                        item.start_s, item.end_s
                    ),
                    "matched_fields": list(item.matched_fields),
                }
                entry.update(item.display)
                entry["source"] = {
                    "timeline": item.timeline,
                    "report_id": item.report_id,
                    "activity_id": item.activity_id,
                }
                items.append(entry)

        if collector.malformed:
            _warn(
                warnings,
                "malformed_time_rows",
                f"有 {collector.malformed} 条记录的时间无法解析，已忽略。",
            )
        if collector.unknown_document_type:
            _warn(
                warnings,
                "unknown_document_type",
                f"有 {collector.unknown_document_type} 条文档记录类型未知，未参与搜索。",
            )
        if total > 1:
            _warn(
                warnings,
                "evidence_may_overlap",
                "不同时间线的证据可能覆盖同一时段，各条秒数不可直接相加。",
            )
        if total == 0:
            _warn(warnings, "no_matches", "没有匹配关键词的公开活动证据。")

        has_more = offset + limit < total
        pagination = {
            "limit": limit,
            "offset": offset,
            "total": total,
            "has_more": has_more,
            "next_offset": offset + limit if has_more else None,
        }
        result = self._base_result(rc, items, warnings)
        result["pagination"] = pagination
        return result
