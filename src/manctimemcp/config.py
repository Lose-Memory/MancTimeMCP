"""本地配置加载。

配置文件固定为程序目录下的可选 ``config.toml``：
- 打包后：实际 EXE 所在目录（sys.executable），不依赖工作目录或临时解包目录；
- 源码模式：项目根目录。
"""

from __future__ import annotations

import os
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .errors import ConfigError

DEFAULT_RELATIVE_DB = Path("Finkit") / "ManicTime" / "ManicTimeReports.db"


@dataclass(frozen=True)
class Settings:
    db_path: Path
    include_window_titles: bool = False


def app_dir() -> Path:
    """返回定位 config.toml 的目录。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def config_file_path() -> Path:
    return app_dir() / "config.toml"


def default_db_path() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / DEFAULT_RELATIVE_DB
    return Path.home() / "AppData" / "Local" / DEFAULT_RELATIVE_DB


def load_settings(config_file: Path | None = None) -> Settings:
    """读取可选 config.toml；文件不存在时使用默认值。"""
    path = config_file if config_file is not None else config_file_path()
    db_path = default_db_path()
    include_window_titles = False

    if path.is_file():
        try:
            with path.open("rb") as handle:
                data = tomllib.load(handle)
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise ConfigError("config.toml 无法读取或格式不是有效的 TOML。") from exc

        database = data.get("database", {})
        if not isinstance(database, dict):
            raise ConfigError("config.toml 的 [database] 必须是表。")
        configured_path = database.get("path")
        if configured_path is not None:
            if not isinstance(configured_path, str) or not configured_path.strip():
                raise ConfigError("config.toml 的 database.path 必须是非空字符串。")
            candidate = Path(configured_path).expanduser()
            if not candidate.is_absolute():
                candidate = path.resolve().parent / candidate
            db_path = candidate

        privacy = data.get("privacy", {})
        if not isinstance(privacy, dict):
            raise ConfigError("config.toml 的 [privacy] 必须是表。")
        configured_flag = privacy.get("include_window_titles", False)
        if not isinstance(configured_flag, bool):
            raise ConfigError("config.toml 的 privacy.include_window_titles 必须是布尔值。")
        include_window_titles = configured_flag

    return Settings(
        db_path=db_path.resolve() if db_path.is_absolute() else db_path,
        include_window_titles=include_window_titles,
    )
