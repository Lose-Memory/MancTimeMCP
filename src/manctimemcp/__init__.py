"""ManicTime MCP 只读服务入口。"""

from __future__ import annotations

import logging
import sys


def main() -> None:
    """加载本地配置并通过 stdio 启动 MCP 服务。"""
    from .config import load_settings
    from .errors import ConfigError
    from .server import create_server

    logging.basicConfig(
        level=logging.WARNING,
        stream=sys.stderr,
        format="%(levelname)s %(name)s: %(message)s",
    )
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        raise SystemExit(2) from None

    server = create_server(settings)
    server.run(transport="stdio", show_banner=False)


__all__ = ["main"]
