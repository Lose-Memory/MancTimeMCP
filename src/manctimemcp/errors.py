"""服务层错误类型。错误消息只包含固定的安全文本，不携带路径或原始数据。"""

from __future__ import annotations

INVALID_ARGUMENT = "invalid_argument"
DATABASE_UNAVAILABLE = "database_unavailable"
DATABASE_LOCKED = "database_locked"
DATA_SOURCE_UNAVAILABLE = "data_source_unavailable"
QUERY_FAILED = "query_failed"


class ServiceError(Exception):
    """可预期错误，由工具层转换为结构化错误响应。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ConfigError(Exception):
    """配置文件缺失必需项或格式错误。"""
