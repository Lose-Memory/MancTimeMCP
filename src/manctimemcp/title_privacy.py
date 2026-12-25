"""所有工具共用的窗口标题读取策略。"""

import re

from .db import timeline_status
from .sanitize import is_sensitive_app, normalize_domain

BROWSERS = {
    "google chrome", "chrome", "microsoft edge", "msedge", "firefox", "mozilla firefox",
    "brave", "opera", "vivaldi", "arc", "chromium", "360安全浏览器", "qq浏览器",
}
PLATFORMS = {
    "Bilibili": ("bilibili.com", "哔哩哔哩|bilibili"),
    "YouTube": ("youtube.com", "youtube"),
    "芒果TV": ("mgtv.com", "芒果tv"),
    "GitHub": ("github.com", "github"),
    "知乎": ("zhihu.com", "知乎"),
    "中国知网": ("cnki.net", "中国知网"),
}


def _page_title(title):
    return re.sub(r"\s+[-–—]\s+(Google Chrome|Microsoft Edge|Mozilla Firefox)$", "", title.strip(), flags=re.I)


def platform_for(domain, title):
    if domain:
        for platform, (host, _) in PLATFORMS.items():
            if domain == host or domain.endswith("." + host):
                return platform
        return domain
    # 只匹配站点后缀，避免把标题正文中提到的其他网站当作来源。
    if title:
        page = _page_title(title)
        for platform, (_, marker) in PLATFORMS.items():
            if re.search(rf"(?:^|[\s_·|—-])(?:{marker})(?:-天生青春.*)?$", page, re.I):
                return platform
    return None


def title_expression(db, info, settings, rc, app_groups):
    """生成仅供 Ar_Activity a 查询使用的表达式，已知禁止项不取 a.Name。"""
    if not settings.include_window_titles or not info.has_column("Ar_Activity", "Name"):
        return "NULL"
    excluded = settings.exclude_window_title_apps
    blocked = {gid for gid, (name, _) in app_groups.items()
               if is_sensitive_app(name) or name.strip().casefold() in excluded}
    domains = settings.exclude_window_title_domains
    keywords = settings.exclude_window_title_keywords
    known = set()
    denied = set()

    def forbidden(host):
        return any(host == d or host.endswith("." + d) for d in domains)

    if domains and timeline_status(info, "documents")[0]:
        # 检查整条前台记录的关联域名，避免用更窄的查询时间绕过排除。
        # 固定网站记录在前，按应用主键查找，避免每条前台活动都扫描文档时间索引。
        rows = db.execute(
            "SELECT d.RelatedActivityId, g.Name FROM Ar_Activity d "
            "JOIN Ar_Group g ON g.ReportId=d.ReportId AND g.GroupId=d.GroupId "
            "CROSS JOIN Ar_Activity a ON a.ActivityId=d.RelatedActivityId "
            "WHERE d.ReportId=? AND a.ReportId=? AND a.StartLocalTime < ? AND a.EndLocalTime > ? "
            "AND d.StartLocalTime < a.EndLocalTime AND d.EndLocalTime > a.StartLocalTime "
            "AND g.GroupType='ManicTime/WebSites'",
            (info.timelines["documents"][0], info.timelines["applications"][0],
             rc.effective_end_text, rc.start_text),
        )
        for aid, name in rows:
            host = normalize_domain(name)
            if host:
                known.add(aid)
                if forbidden(host):
                    denied.add(aid)

    def permitted(gid, aid):
        return gid not in blocked and aid not in denied

    db.create_function("title_allowed", 2, permitted)
    value = "a.Name"
    if domains or keywords:
        browsers = {gid for gid, (name, _) in app_groups.items() if name.casefold() in BROWSERS}

        def filter_title(gid, aid, title):
            if not isinstance(title, str):
                return None
            if keywords:
                folded = title.casefold()
                if any(keyword in folded for keyword in keywords):
                    return None
            if not domains or aid in known or gid not in browsers:
                return title
            platform = platform_for(None, title)
            if platform:
                return None if forbidden(PLATFORMS[platform][0]) else title
            page = _page_title(title)
            suffix = re.split(r"\s+[-–—|·]\s+", page)[-1].strip()
            host = normalize_domain(suffix)
            if host and forbidden(host):
                return None
            return title

        db.create_function("filter_window_title", 3, filter_title)
        value = "filter_window_title(a.GroupId,a.ActivityId,a.Name)"
    return f"CASE WHEN title_allowed(a.GroupId,a.ActivityId) THEN {value} END"
