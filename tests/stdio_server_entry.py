"""源码模式 stdio 测试入口：显式指定合成库路径。"""

from __future__ import annotations

import argparse
from pathlib import Path

from manctimemcp.config import Settings
from manctimemcp.server import create_server


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db-path", required=True)
    parser.add_argument("--include-window-titles", action="store_true")
    args = parser.parse_args()
    settings = Settings(
        db_path=Path(args.db_path).resolve(),
        include_window_titles=args.include_window_titles,
    )
    create_server(settings).run(transport="stdio", show_banner=False)


if __name__ == "__main__":
    main()
