"""SQLite 只读连接与结构检查。"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .errors import (
    DATABASE_LOCKED,
    DATABASE_UNAVAILABLE,
    DATA_SOURCE_UNAVAILABLE,
    QUERY_FAILED,
    ServiceError,
)

LOCK_TIMEOUT_SECONDS = 2.0

TIMELINE_SPECS: dict[str, str] = {
    "computer_usage": "ManicTime/ComputerUsage",
    "applications": "ManicTime/Applications",
    "documents": "ManicTime/Documents",
    "tags": "ManicTime/Tags",
    "auto_tags": "ManicTime/AutoTags",
}

TIMELINE_LABELS: dict[str, str] = {
    "computer_usage": "电脑活跃",
    "applications": "应用",
    "documents": "文档",
    "tags": "标签",
    "auto_tags": "自动标签",
}

CORE_TABLES = ("Ar_Timeline", "Ar_Activity")
CORE_COLUMNS: dict[str, frozenset[str]] = {
    "Ar_Timeline": frozenset({"ReportId", "SchemaName"}),
    "Ar_Activity": frozenset(
        {
            "ReportId",
            "ActivityId",
            "GroupId",
            "GroupListId",
            "IsActive",
            "StartLocalTime",
            "EndLocalTime",
            "RelatedActivityId",
        }
    ),
}
OPTIONAL_TABLES = ("Ar_Group", "Ar_GroupListItem")
OPTIONAL_COLUMNS: dict[str, frozenset[str]] = {
    "Ar_Group": frozenset({"ReportId", "GroupId", "Name", "GroupType"}),
    "Ar_GroupListItem": frozenset({"ReportId", "GroupListId", "GroupId", "DisplayOrder"}),
}


@dataclass(frozen=True)
class SchemaInfo:
    tables: frozenset[str]
    columns: dict[str, frozenset[str]]
    timelines: dict[str, tuple[int, ...]]

    def has_table(self, table: str) -> bool:
        return table in self.tables

    def has_column(self, table: str, column: str) -> bool:
        return column in self.columns.get(table, frozenset())


def _map_sqlite_error(exc: sqlite3.Error) -> ServiceError:
    message = str(exc).lower()
    if "locked" in message or "busy" in message:
        return ServiceError(DATABASE_LOCKED, "数据库正被其他程序占用（锁冲突），请稍后重试。")
    if any(
        token in message
        for token in (
            "not a database",
            "malformed",
            "unable to open",
            "no such table",
            "no such column",
            "readonly",
            "file is encrypted",
        )
    ):
        return ServiceError(DATABASE_UNAVAILABLE, "数据库不可用或结构不受支持。")
    return ServiceError(QUERY_FAILED, "查询数据库失败。")


@contextmanager
def readonly_database(
    db_path: Path, timeout: float = LOCK_TIMEOUT_SECONDS
) -> Iterator[sqlite3.Connection]:
    """以绝对路径 file URI + mode=ro 打开数据库，并保证连接关闭。"""
    try:
        exists = db_path.is_file()
    except OSError:
        exists = False
    if not exists:
        raise ServiceError(DATABASE_UNAVAILABLE, "数据库文件不存在或不可访问。")

    connection: sqlite3.Connection | None = None
    try:
        uri = db_path.resolve().as_uri() + "?mode=ro"
        connection = sqlite3.connect(uri, uri=True, timeout=timeout)
        connection.execute("PRAGMA query_only = ON")
        connection.execute("BEGIN")
        yield connection
    except sqlite3.Error as exc:
        raise _map_sqlite_error(exc) from None
    finally:
        if connection is not None:
            try:
                connection.close()
            except sqlite3.Error:
                pass


def _table_columns(connection: sqlite3.Connection, table: str) -> frozenset[str]:
    rows = connection.execute(f'PRAGMA table_info("{table}")').fetchall()
    return frozenset(str(row[1]) for row in rows)


def inspect_schema(connection: sqlite3.Connection) -> SchemaInfo:
    """检查必要表列并动态解析各 SchemaName 对应的 ReportId。"""
    tables = frozenset(
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    )
    for table in CORE_TABLES:
        if table not in tables:
            raise ServiceError(DATABASE_UNAVAILABLE, "数据库结构不受支持：缺少必要的表。")

    columns: dict[str, frozenset[str]] = {}
    for table in CORE_TABLES:
        columns[table] = _table_columns(connection, table)
        if not CORE_COLUMNS[table].issubset(columns[table]):
            raise ServiceError(DATABASE_UNAVAILABLE, "数据库结构不受支持：缺少必要的列。")
    for table in OPTIONAL_TABLES:
        if table in tables:
            columns[table] = _table_columns(connection, table)

    timeline_map: dict[str, list[int]] = {}
    for report_id, schema_name in connection.execute(
        "SELECT ReportId, SchemaName FROM Ar_Timeline ORDER BY ReportId"
    ).fetchall():
        if not isinstance(report_id, int) or not isinstance(schema_name, str):
            continue
        timeline_map.setdefault(schema_name, []).append(report_id)

    timelines: dict[str, tuple[int, ...]] = {}
    for kind, schema_name in TIMELINE_SPECS.items():
        timelines[kind] = tuple(timeline_map.get(schema_name, ()))
    return SchemaInfo(tables=tables, columns=columns, timelines=timelines)


def timeline_status(info: SchemaInfo, kind: str) -> tuple[bool, str | None]:
    """返回某类时间线是否可用于查询，以及不可用原因代码。"""
    ids = info.timelines.get(kind, ())
    if not ids:
        return False, "missing_timeline"
    if len(ids) > 1:
        return False, "ambiguous_multiple_timelines"

    if kind == "applications":
        if not info.has_table("Ar_Group") or not {
            "ReportId",
            "GroupId",
            "Name",
        }.issubset(info.columns.get("Ar_Group", frozenset())):
            return False, "missing_group_data"
    elif kind == "documents":
        if not info.has_table("Ar_Group") or not {
            "ReportId",
            "GroupId",
            "Name",
            "GroupType",
        }.issubset(info.columns.get("Ar_Group", frozenset())):
            return False, "missing_group_data"
    elif kind == "tags":
        if not info.has_table("Ar_Group") or not {
            "ReportId",
            "GroupId",
            "Name",
        }.issubset(info.columns.get("Ar_Group", frozenset())):
            return False, "missing_group_data"
        if not info.has_table("Ar_GroupListItem") or not OPTIONAL_COLUMNS[
            "Ar_GroupListItem"
        ].issubset(info.columns.get("Ar_GroupListItem", frozenset())):
            return False, "missing_tag_list_data"
    return True, None


def require_timeline_report_id(info: SchemaInfo, kind: str) -> int:
    available, reason = timeline_status(info, kind)
    label = TIMELINE_LABELS.get(kind, kind)
    if not available:
        if reason == "ambiguous_multiple_timelines":
            raise ServiceError(
                DATA_SOURCE_UNAVAILABLE,
                f"{label}时间线存在多条来源，无法确定使用哪一条。",
            )
        raise ServiceError(DATA_SOURCE_UNAVAILABLE, f"{label}时间线不可用。")
    return info.timelines[kind][0]
