"""pytest 公共夹具。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Callable

import pytest

from manctimemcp.config import Settings
from manctimemcp.service import ManicTimeService
from synth import cross_midnight_builder, fixed_sample_builder

FIXED_NOW = datetime(2026, 12, 25, 12, 0, 0)


@pytest.fixture
def fixed_db(tmp_path: Path) -> Path:
    return fixed_sample_builder(tmp_path / "fixed.db").build()


@pytest.fixture
def cross_midnight_db(tmp_path: Path) -> Path:
    return cross_midnight_builder(tmp_path / "cross.db").build()


@pytest.fixture
def service_factory() -> Callable[..., ManicTimeService]:
    def _factory(
        db_path: Path,
        *,
        now: datetime = FIXED_NOW,
        include_window_titles: bool = False,
    ) -> ManicTimeService:
        settings = Settings(
            db_path=Path(db_path), include_window_titles=include_window_titles
        )
        return ManicTimeService(settings, clock=lambda: now)

    return _factory
