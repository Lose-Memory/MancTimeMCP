"""合成 ManicTimeReports.db 生成器（仅用于测试）。"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_REPORT_IDS: dict[str, int] = {
    "tags": 1,
    "computer_usage": 2,
    "applications": 3,
    "documents": 4,
    "auto_tags": 5,
}

SCHEMA_NAMES: dict[str, str] = {
    "tags": "ManicTime/Tags",
    "computer_usage": "ManicTime/ComputerUsage",
    "applications": "ManicTime/Applications",
    "documents": "ManicTime/Documents",
    "auto_tags": "ManicTime/AutoTags",
}

SCHEMA_SQL = """
CREATE TABLE Ar_Timeline (
    ReportId INTEGER NOT NULL PRIMARY KEY,
    TimelineKey TEXT NOT NULL DEFAULT '',
    PublishKey TEXT NOT NULL DEFAULT '',
    Name TEXT NULL,
    SchemaName TEXT NOT NULL,
    SchemaVersion TEXT NOT NULL DEFAULT '1',
    BaseSchemaName TEXT NOT NULL DEFAULT '',
    BaseSchemaVersion TEXT NOT NULL DEFAULT '1',
    OwnerId INTEGER NOT NULL DEFAULT 0,
    EnvironmentId TEXT NOT NULL DEFAULT '',
    Other TEXT NULL
);
CREATE TABLE Ar_Group (
    ReportId INTEGER NOT NULL,
    GroupId INTEGER NOT NULL,
    ReportGroupType INTEGER NOT NULL DEFAULT 0,
    KeyHash TEXT NOT NULL DEFAULT '',
    "Key" TEXT NOT NULL DEFAULT '',
    Name TEXT NOT NULL,
    Color TEXT NOT NULL DEFAULT '',
    SkipColor INTEGER NOT NULL DEFAULT 0,
    GroupType TEXT NULL,
    PRIMARY KEY (ReportId, GroupId)
);
CREATE TABLE Ar_GroupListItem (
    ReportId INTEGER NOT NULL,
    GroupListId INTEGER NOT NULL,
    GroupId INTEGER NOT NULL,
    DisplayOrder INTEGER NOT NULL,
    PRIMARY KEY (ReportId, GroupListId, GroupId)
);
CREATE TABLE Ar_Activity (
    ReportId INTEGER NOT NULL,
    ActivityId INTEGER NOT NULL,
    Name TEXT NOT NULL DEFAULT '',
    GroupId INTEGER NULL,
    CommonGroupId INTEGER NULL,
    GroupListId INTEGER NULL,
    CommonGroupListId INTEGER NULL,
    IsActive INTEGER NULL,
    IsBillable INTEGER NULL,
    StartLocalTime TEXT NOT NULL,
    StartUtcTime TEXT NOT NULL DEFAULT '',
    EndLocalTime TEXT NOT NULL,
    EndUtcTime TEXT NOT NULL DEFAULT '',
    Notes TEXT NULL,
    RelatedActivityId INTEGER NULL,
    SourceId TEXT NULL,
    PRIMARY KEY (ReportId, ActivityId)
);
CREATE INDEX IX_Ar_Activity_LocalTime ON Ar_Activity(ReportId, StartLocalTime, EndLocalTime);
"""


@dataclass
class SynthDatabase:
    path: Path
    report_ids: dict[str, int] = field(default_factory=lambda: dict(DEFAULT_REPORT_IDS))
    activities: dict[tuple[int, int], tuple[str, str]] = field(default_factory=dict)


class SynthBuilder:
    def __init__(self, path: Path, report_ids: dict[str, int] | None = None) -> None:
        self.path = path
        self.report_ids = dict(DEFAULT_REPORT_IDS if report_ids is None else report_ids)
        self._timelines: list[tuple[int, str]] = []
        self._groups: list[tuple[int, int, str, str | None]] = []
        self._group_list_items: list[tuple[int, int, int, int]] = []
        self._activities: list[tuple[int, int, str, int | None, int | None, int | None, int | None, str, str, int | None]] = []
        self._next_activity_id: dict[int, int] = {}

    def add_timeline(self, kind: str, report_id: int | None = None) -> int:
        rid = self.report_ids[kind] if report_id is None else report_id
        self._timelines.append((rid, SCHEMA_NAMES[kind]))
        return rid

    def add_all_timelines(self) -> None:
        for kind in ("computer_usage", "applications", "documents", "tags", "auto_tags"):
            self.add_timeline(kind)

    def add_group(
        self,
        timeline: str,
        group_id: int,
        name: str,
        group_type: str | None = None,
        report_id: int | None = None,
    ) -> None:
        rid = self.report_ids[timeline] if report_id is None else report_id
        self._groups.append((rid, group_id, name, group_type))

    def set_tag_list(
        self,
        group_list_id: int,
        tags: list[tuple[int, str]],
        report_id: int | None = None,
    ) -> None:
        """tags: [(group_id, display_order), ...]，顺序可乱。"""
        rid = self.report_ids["tags"] if report_id is None else report_id
        for group_id, order in tags:
            self._group_list_items.append((rid, group_list_id, group_id, order))

    def add_app_group(self, group_id: int, name: str) -> None:
        self.add_group("applications", group_id, name, None)

    def add_file_group(self, group_id: int, name: str) -> None:
        self.add_group("documents", group_id, name, "ManicTime/Files")

    def add_website_group(self, group_id: int, name: str) -> None:
        self.add_group("documents", group_id, name, "ManicTime/WebSites")

    def add_tag_group(self, group_id: int, name: str) -> None:
        self.add_group("tags", group_id, name, None)

    def add_activity(
        self,
        timeline: str,
        start: str,
        end: str,
        *,
        report_id: int | None = None,
        activity_id: int | None = None,
        name: str = "",
        group_id: int | None = None,
        group_list_id: int | None = None,
        is_active: int | None = None,
        related_activity_id: int | None = None,
    ) -> int:
        rid = self.report_ids[timeline] if report_id is None else report_id
        if activity_id is None:
            activity_id = self._next_activity_id.get(rid, 0) + 1
        self._next_activity_id[rid] = max(self._next_activity_id.get(rid, 0), activity_id)
        self._activities.append(
            (
                rid,
                activity_id,
                name,
                group_id,
                group_list_id,
                is_active,
                related_activity_id,
                start,
                end,
                "",
            )
        )
        return activity_id

    def add_active(self, start: str, end: str, *, activity_id: int | None = None) -> int:
        return self.add_activity(
            "computer_usage", start, end, activity_id=activity_id, is_active=1
        )

    def add_away(self, start: str, end: str, *, activity_id: int | None = None) -> int:
        return self.add_activity(
            "computer_usage", start, end, activity_id=activity_id, is_active=0
        )

    def build(self) -> Path:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            self.path.unlink()
        connection = sqlite3.connect(str(self.path))
        try:
            connection.executescript(SCHEMA_SQL)
            connection.executemany(
                "INSERT INTO Ar_Timeline (ReportId, SchemaName) VALUES (?, ?)",
                self._timelines,
            )
            connection.executemany(
                "INSERT INTO Ar_Group (ReportId, GroupId, Name, GroupType) VALUES (?, ?, ?, ?)",
                self._groups,
            )
            connection.executemany(
                "INSERT INTO Ar_GroupListItem (ReportId, GroupListId, GroupId, DisplayOrder) VALUES (?, ?, ?, ?)",
                self._group_list_items,
            )
            connection.executemany(
                "INSERT INTO Ar_Activity (ReportId, ActivityId, Name, GroupId, GroupListId, "
                "IsActive, RelatedActivityId, StartLocalTime, EndLocalTime, StartUtcTime) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                self._activities,
            )
            connection.commit()
        finally:
            connection.close()
        return self.path


def fixed_sample_builder(
    path: Path, report_ids: dict[str, int] | None = None
) -> SynthBuilder:
    """执行书第 7 节固定样例。"""
    builder = SynthBuilder(path, report_ids)
    builder.add_all_timelines()
    builder.add_app_group(10, "A")
    builder.add_file_group(20, "D.docx")
    builder.add_tag_group(30, "T")
    builder.set_tag_list(7, [(30, 1)])

    builder.add_active("2026-12-24 08:55:00", "2026-12-24 09:20:00")
    builder.add_away("2026-12-24 09:30:00", "2026-12-24 09:40:00")
    builder.add_active("2026-12-24 09:15:00", "2026-12-24 09:30:00")
    builder.add_active("2026-12-24 09:40:00", "2026-12-24 10:05:00")

    app_id = builder.add_activity(
        "applications",
        "2026-12-24 09:10:00",
        "2026-12-24 09:45:00",
        name="A - Window",
        group_id=10,
    )
    builder.add_activity(
        "documents",
        "2026-12-24 09:10:00",
        "2026-12-24 09:45:00",
        name="D.docx - Editor",
        group_id=20,
        related_activity_id=app_id,
    )
    builder.add_activity(
        "tags",
        "2026-12-24 09:10:00",
        "2026-12-24 09:45:00",
        name="T",
        group_list_id=7,
    )
    return builder


def cross_midnight_builder(path: Path) -> SynthBuilder:
    builder = SynthBuilder(path)
    builder.add_all_timelines()
    builder.add_active("2026-01-01 23:55:00", "2026-01-02 00:05:00")
    return builder
