"""输出脱敏：应用名、文件名、域名、窗口标题。"""

from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlsplit

MAX_NAME_LENGTH = 120
MAX_TAG_LENGTH = 80
MAX_WINDOW_TITLE_LENGTH = 120

UNKNOWN_APPLICATION_LABEL = "(unknown application)"
MASKED_APPLICATION_LABEL = "(sensitive application)"

SENSITIVE_APP_KEYWORDS = (
    "1password",
    "bitwarden",
    "keepass",
    "lastpass",
    "dashlane",
    "enpass",
    "authenticator",
    "password manager",
    "密钥管理器",
    "密码管理器",
)

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")
_LABEL_RE = re.compile(r"^[a-z0-9_](?:[a-z0-9_-]*[a-z0-9_])?$")
_URL_RE = re.compile(r"(?i)\b(?:https?|ftp)://[^\s<>\"']+")
_EMAIL_RE = re.compile(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b")
_WINDOWS_PATH_RE = re.compile(r"(?i)(?:[a-z]:\\|\\\\)[^\s<>\"|?*]+")
_SECRET_KV_RE = re.compile(
    r"(?i)\b(?:access[_-]?token|refresh[_-]?token|id[_-]?token|token|password|passwd|pwd|"
    r"secret|api[_-]?key|apikey|authorization|auth|session[_-]?id|session|cookie|sig|signature)"
    r"\s*[:=]\s*[^\s&,;]+"
)
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]+=*")
_LONG_TOKEN_RE = re.compile(
    r"\b(?=[A-Za-z0-9._-]{20,}\b)(?=.*\d)(?=.*[A-Za-z])[A-Za-z0-9._-]{20,}\b"
)


def _strip_controls(value: str) -> str:
    return _CONTROL_RE.sub(" ", value)


def clean_text(value: object, max_length: int = MAX_NAME_LENGTH) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(_strip_controls(value).split())
    if not text:
        return None
    if len(text) > max_length:
        if max_length <= 1:
            return text[:max_length]
        return text[: max_length - 1].rstrip() + "…"
    return text


def is_sensitive_app(name: object) -> bool:
    cleaned = clean_text(name, 200)
    if cleaned is None:
        return False
    lowered = cleaned.casefold()
    return any(keyword in lowered for keyword in SENSITIVE_APP_KEYWORDS)


def sanitize_application(name: object) -> str | None:
    return clean_text(name, MAX_NAME_LENGTH)


def sanitize_tag(name: object) -> str | None:
    return clean_text(name, MAX_TAG_LENGTH)


def sanitize_filename(raw: object) -> str | None:
    """仅保留文件名（去掉目录、盘符、URL 参数），并限制长度。"""
    if not isinstance(raw, str):
        return None
    text = _strip_controls(raw).strip()
    if not text:
        return None
    text = text.split("?", 1)[0].split("#", 1)[0]
    if len(text) >= 2 and text[1] == ":" and text[0].isalpha():
        text = text[2:]
    parts = [part for part in re.split(r"[\\/]+", text) if part not in ("", ".", "..")]
    if not parts:
        return None
    base = parts[-1]
    return clean_text(base, MAX_NAME_LENGTH)


def normalize_domain(raw: object) -> str | None:
    """从域名或 URL 中提取规范化主机名；无法安全解析时返回 None。"""
    if not isinstance(raw, str):
        return None
    text = _strip_controls(raw).strip()
    if not text or len(text) > 2048 or any(ch.isspace() for ch in text):
        return None

    host: str | None
    try:
        if "://" in text:
            host = urlsplit(text).hostname
        elif text.startswith("//"):
            host = urlsplit("http:" + text).hostname
        else:
            hostport = text.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
            if "@" in hostport:
                hostport = hostport.rsplit("@", 1)[1]
            if hostport.startswith("["):
                closing = hostport.find("]")
                if closing == -1:
                    return None
                host = hostport[1:closing]
            elif hostport.count(":") == 1:
                maybe_host, maybe_port = hostport.rsplit(":", 1)
                host = maybe_host if maybe_port.isdigit() else None
            else:
                host = hostport or None
    except ValueError:
        return None

    if not host:
        return None
    host = host.strip().rstrip(".").lower()
    if not host:
        return None

    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None:
        return address.compressed

    try:
        ascii_host = host.encode("idna").decode("ascii").lower()
    except (UnicodeError, UnicodeDecodeError):
        return None
    ascii_host = ascii_host.rstrip(".")
    if ascii_host.startswith("www.") and ascii_host.count(".") >= 2:
        ascii_host = ascii_host[4:]
    if not ascii_host or len(ascii_host) > 253:
        return None

    labels = ascii_host.split(".")
    if any(not label or len(label) > 63 or not _LABEL_RE.match(label) for label in labels):
        return None
    if not any(ch.isalnum() for ch in ascii_host):
        return None
    return ascii_host


def sanitize_window_title(raw: object, *, sensitive_app: bool = False) -> str | None:
    """生成脱敏窗口标题摘要；敏感应用或无法解析时返回 None。"""
    if sensitive_app or not isinstance(raw, str):
        return None
    text = _strip_controls(raw).strip()
    if not text:
        return None

    def _replace_url(match: re.Match[str]) -> str:
        domain = normalize_domain(match.group(0))
        return domain if domain else "[url]"

    def _replace_path(match: re.Match[str]) -> str:
        basename = sanitize_filename(match.group(0))
        return basename if basename else "[path]"

    text = _URL_RE.sub(_replace_url, text)
    text = _EMAIL_RE.sub("[email]", text)
    text = _WINDOWS_PATH_RE.sub(_replace_path, text)
    text = _BEARER_RE.sub("Bearer [redacted]", text)
    text = _SECRET_KV_RE.sub("[redacted]", text)
    text = _LONG_TOKEN_RE.sub("[token]", text)
    return clean_text(text, MAX_WINDOW_TITLE_LENGTH)
