"""本地时间解析、秒数换算与自然时间桶。"""

from __future__ import annotations

import re
import time
from datetime import datetime, timedelta

from .errors import INVALID_ARGUMENT, ServiceError

EPOCH = datetime(1970, 1, 1)
ONE_SECOND = timedelta(seconds=1)
MAX_BUCKETS = 400
AUTO_DAY_THRESHOLD_SECONDS = 31 * 86400

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")

BUCKET_KINDS = ("auto", "total", "day", "week", "month", "year")


def parse_input_datetime(value: object, field: str) -> datetime:
    """解析用户输入的本地时间（YYYY-MM-DD 或 YYYY-MM-DDTHH:MM:SS）。"""
    if not isinstance(value, str):
        raise ServiceError(INVALID_ARGUMENT, f"{field} 必须是日期或日期时间字符串。")
    text = value.strip()
    if not text:
        raise ServiceError(INVALID_ARGUMENT, f"{field} 不能为空。")

    if _DATE_RE.match(text):
        try:
            return datetime.strptime(text, "%Y-%m-%d")
        except ValueError as exc:
            raise ServiceError(INVALID_ARGUMENT, f"{field} 不是有效日期。") from exc

    if _DATETIME_RE.match(text):
        try:
            return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S")
        except ValueError as exc:
            raise ServiceError(INVALID_ARGUMENT, f"{field} 不是有效日期时间。") from exc

    raise ServiceError(
        INVALID_ARGUMENT,
        f"{field} 格式无效：仅支持本地时间 YYYY-MM-DD 或 YYYY-MM-DDTHH:MM:SS，不支持时区偏移。",
    )


def format_local(value: datetime) -> str:
    return value.strftime("%Y-%m-%d %H:%M:%S")


def now_local() -> datetime:
    return datetime.now().replace(microsecond=0)


def to_seconds(value: datetime) -> int:
    delta = value - EPOCH
    return delta.days * 86400 + delta.seconds


def from_seconds(seconds: int) -> datetime:
    return EPOCH + timedelta(seconds=seconds)


def parse_db_time(value: object) -> int | None:
    """把库内 YYYY-MM-DD HH:MM:SS 文本转换为整数秒；无效值返回 None。"""
    if not isinstance(value, str) or len(value) != 19:
        return None
    if (
        value[4] != "-"
        or value[7] != "-"
        or value[10] != " "
        or value[13] != ":"
        or value[16] != ":"
    ):
        return None
    try:
        dt = datetime(
            int(value[0:4]),
            int(value[5:7]),
            int(value[8:10]),
            int(value[11:13]),
            int(value[14:16]),
            int(value[17:19]),
        )
    except ValueError:
        return None
    return to_seconds(dt)


def local_timezone_label(at: datetime) -> str:
    offset = at.astimezone().utcoffset()
    total = int(offset.total_seconds()) if offset is not None else 0
    sign = "+" if total >= 0 else "-"
    total = abs(total)
    hours, remainder = divmod(total, 3600)
    minutes = remainder // 60
    return f"UTC{sign}{hours:02d}:{minutes:02d}"


def resolve_bucket_kind(bucket: object, start: datetime, end: datetime) -> str:
    if not isinstance(bucket, str) or bucket not in BUCKET_KINDS:
        raise ServiceError(
            INVALID_ARGUMENT,
            "bucket 必须是 auto、total、day、week、month、year 之一。",
        )
    if bucket == "auto":
        if to_seconds(end) - to_seconds(start) <= AUTO_DAY_THRESHOLD_SECONDS:
            return "day"
        return "month"
    return bucket


def _add_month(value: datetime) -> datetime:
    if value.month == 12:
        return datetime(value.year + 1, 1, 1)
    return datetime(value.year, value.month + 1, 1)


def build_buckets(
    kind: str,
    start: datetime,
    end: datetime,
    effective_end: datetime,
    max_buckets: int = MAX_BUCKETS,
) -> list[tuple[datetime, datetime]]:
    """生成与 [start, end) 相交且在有效统计截止前开始的自然桶。"""
    if effective_end <= start:
        return []
    if kind == "total":
        return [(start, end)]

    if kind == "day":
        cursor = datetime(start.year, start.month, start.day)
        step = "day"
    elif kind == "week":
        cursor = datetime(start.year, start.month, start.day) - timedelta(days=start.weekday())
        step = "week"
    elif kind == "month":
        cursor = datetime(start.year, start.month, 1)
        step = "month"
    elif kind == "year":
        cursor = datetime(start.year, 1, 1)
        step = "year"
    else:  # pragma: no cover - resolve_bucket_kind 已校验
        raise ServiceError(INVALID_ARGUMENT, "不支持的 bucket。")

    buckets: list[tuple[datetime, datetime]] = []
    while cursor < end:
        if step == "day":
            next_cursor = cursor + timedelta(days=1)
        elif step == "week":
            next_cursor = cursor + timedelta(days=7)
        elif step == "month":
            next_cursor = _add_month(cursor)
        else:
            next_cursor = datetime(cursor.year + 1, 1, 1)

        if cursor >= effective_end:
            break
        bucket_start = max(cursor, start)
        bucket_end = min(next_cursor, end)
        if bucket_end > bucket_start:
            buckets.append((bucket_start, bucket_end))
            if len(buckets) > max_buckets:
                raise ServiceError(
                    INVALID_ARGUMENT,
                    f"时间桶数量超过 {max_buckets} 个，请改用更粗粒度（例如 month 或 year）。",
                )
        cursor = next_cursor

    return buckets


def _isdst_at(value: datetime) -> int:
    timestamp = time.mktime(
        (value.year, value.month, value.day, value.hour, value.minute, value.second, 0, 0, -1)
    )
    return time.localtime(timestamp).tm_isdst


def detect_dst_transition(start: datetime, end: datetime) -> bool:
    """粗略检测区间内本地时钟是否发生夏令时切换。"""
    if end <= start:
        return False
    span = end - start
    step = timedelta(hours=6) if span <= timedelta(days=400) else timedelta(days=1)
    previous: int | None = None
    cursor = start
    while True:
        current = _isdst_at(cursor)
        if current >= 0:
            if previous is not None and current != previous:
                return True
            previous = current
        if cursor >= end:
            break
        cursor = min(cursor + step, end)
    return False
