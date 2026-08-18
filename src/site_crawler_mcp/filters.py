"""筛选层 — site-crawler-mcp

crawl4ai v1.x 的 URLFilter 只在 URL 层面工作（apply(url) -> bool）。
因此本层职责：
- TimeRangeFilter / TitleFilter：URL 层面快速剪枝（URL 日期模式、URL 关键词），
  内容级（页面 meta 发布时间、页面标题）的精确过滤在 engine 层对 result 执行。

时间语义（决策 D5）：发布时间优先（meta/JSON-LD/URL 提取），提取不到回落抓取时间。
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from crawl4ai.deep_crawling.filters import URLFilter

_META_DATE_PATTERNS = [
    re.compile(r'article:published_time"\s+content="([^"]+)"', re.I),
    re.compile(r'article:modified_time"\s+content="([^"]+)"', re.I),
    re.compile(r'property="datePublished"\s+content="([^"]+)"', re.I),
    re.compile(r'name="date"\s+content="([^"]+)"', re.I),
    re.compile(r'"datePublished"\s*:\s*"([^"]+)"', re.I),
    re.compile(r'<time[^>]*datetime="([^"]+)"', re.I),
]
_URL_DATE_PATTERN = re.compile(r"/(\d{4})/(\d{1,2})/(\d{1,2})/")


def parse_datetime(s: str | None) -> str | None:
    """把各种日期字符串规整为 ISO 'YYYY-MM-DDTHH:MM:SS'；失败返回 None。"""
    if not s:
        return None
    s = s.strip().strip('"').strip("'")
    if not s:
        return None
    s = re.sub(r"(Z|[+-]\d{2}:?\d{2})$", "", s).strip()
    for fmt in (
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%dT%H:%M",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
        "%Y/%m/%d",
    ):
        try:
            return datetime.strptime(s, fmt).isoformat(timespec="seconds")
        except ValueError:
            continue
    return None


def extract_published_at(html: str | None, url: str | None) -> str | None:
    """从页面 HTML 或 URL 提取发布时间；None 表示提取不到。"""
    if html:
        for pat in _META_DATE_PATTERNS:
            m = pat.search(html)
            if m:
                dt = parse_datetime(m.group(1))
                if dt:
                    return dt
    if url:
        m = _URL_DATE_PATTERN.search(url)
        if m:
            y, mo, d = m.group(1), m.group(2), m.group(3)
            dt = parse_datetime(f"{y}-{mo}-{d}")
            if dt:
                return dt
    return None


def url_contains_date(url: str | None) -> str | None:
    """从 URL 提取日期（YYYY-MM-DD）用于 URL 层面剪枝。"""
    if not url:
        return None
    m = _URL_DATE_PATTERN.search(url)
    if m:
        return parse_datetime(f"{m.group(1)}-{m.group(2)}-{m.group(3)}")
    return None


class TimeRangeFilter(URLFilter):
    """URL 层面时间剪枝：URL 带日期且不在区间内则排除；URL 无日期则放行（内容级在 engine 过滤）。"""

    def __init__(self, after: str | None = None, before: str | None = None) -> None:
        super().__init__("TimeRangeFilter")
        self.after = parse_datetime(after)
        self.before = parse_datetime(before)

    def apply(self, url: str) -> bool:
        if not self.after and not self.before:
            return True
        d = url_contains_date(url)
        if d is None:
            return True
        if self.after and d < self.after:
            return False
        if self.before and d > self.before:
            return False
        return True


class TitleFilter(URLFilter):
    """URL 层面标题剪枝：URL 含关键词才放行（页面标题的精确匹配在 engine 层）。"""

    def __init__(self, contains: str | None = None, exclude: str | None = None) -> None:
        super().__init__("TitleFilter")
        self.contains = (contains or "").lower()
        self.exclude = (exclude or "").lower()

    def apply(self, url: str) -> bool:
        if self.exclude and self.exclude in url.lower():
            return False
        if self.contains and self.contains not in url.lower():
            # URL 不含关键词不立即排除——页面标题可能含关键词，engine 层再判断
            return True
        return True


# ---------------------------------------------------------------- 内容级过滤

def title_of(meta: dict[str, Any] | None, html: str | None) -> str | None:
    if meta:
        for key in ("title", "og:title", "twitter:title"):
            v = meta.get(key)
            if v:
                return str(v)
    if html:
        m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
        if m:
            return re.sub(r"\s+", " ", m.group(1)).strip()
    return None


def content_passes(
    *,
    meta: dict[str, Any] | None,
    html: str | None,
    url: str,
    published_at: str | None,
    time_source: str,
    title_contains: str | None = None,
    title_exclude: str | None = None,
    published_after: str | None = None,
    published_before: str | None = None,
) -> bool:
    """内容级过滤：发布时间区间 + 标题包含/排除。False = 该页不收录。"""
    if title_contains or title_exclude:
        t = (title_of(meta, html) or "").lower()
        if title_contains and title_contains.lower() not in t:
            # 标题提取不到或不含关键词 → 用 URL 兜底
            if title_contains.lower() not in url.lower():
                return False
        if title_exclude and title_exclude.lower() in t:
            return False
    if published_after or published_before:
        # 发布时间优先；提取不到回落抓取时间（决策 D5）
        dt = parse_datetime(published_at) if published_at and time_source == "published" else None
        if dt is None:
            return True  # 提取不到 → 兜底不排除
        if published_after and dt < parse_datetime(published_after):
            return False
        if published_before and dt > parse_datetime(published_before):
            return False
    return True
