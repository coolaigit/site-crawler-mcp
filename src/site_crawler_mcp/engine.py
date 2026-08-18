"""核心引擎 — site-crawler-mcp

封装 crawl4ai v1.x：
- crawl_site: BFS 全站爬取 + 时间/标题/URL/域名筛选 + robots.txt/限速（决策 D11）
- scrape_page: 单页抓取
- summarize_page: LLM 概括（DeepSeek/GLM 现有 key），失败回落本地提取（决策 D6）
- click_link: CSS 选择器/链接文本定位点击（决策 D6）
- download: 文件下载到 crawler-output（决策 D6）

注：crawl4ai v1.x 的 URLFilter 只在 URL 层面工作，时间/标题的内容级过滤
在本模块对 result 执行（filters.content_passes）。
"""
from __future__ import annotations

import asyncio
import os
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

from crawl4ai import (
    AsyncWebCrawler,
    BrowserConfig,
    CacheMode,
    CrawlerRunConfig,
    LLMConfig,
    LLMExtractionStrategy,
)
from crawl4ai.deep_crawling import BFSDeepCrawlStrategy
from crawl4ai.deep_crawling.filters import (
    DomainFilter,
    FilterChain,
    URLPatternFilter,
)

from . import db
from .filters import (
    TitleFilter,
    TimeRangeFilter,
    content_passes,
    extract_published_at,
)

DEFAULT_OUTPUT_DIR = Path(r"E:\Reasonix-项目\crawler-output")

_robots_cache: dict[str, tuple[float, RobotFileParser]] = {}


def _can_fetch(url: str, ua: str = "site-crawler-mcp/1.0") -> bool:
    """robots.txt 检查（带缓存）。"""
    parsed = urlparse(url)
    base = f"{parsed.scheme}://{parsed.netloc}"
    now = time.time()
    cached = _robots_cache.get(base)
    if cached and now - cached[0] < 3600:
        return cached[1].can_fetch(ua, url)
    rp = RobotFileParser()
    try:
        rp.set_url(f"{base}/robots.txt")
        rp.read()
    except Exception:
        return True  # 读不到 robots.txt 默认放行
    _robots_cache[base] = (now, rp)
    return rp.can_fetch(ua, url)


def _title_of_meta(meta: dict[str, Any] | None) -> str | None:
    if not meta:
        return None
    for k in ("title", "og:title", "twitter:title"):
        if meta.get(k):
            return str(meta[k])
    return None


def _page_summary(result: Any, published: str | None, time_source: str) -> dict:
    meta = getattr(result, "metadata", None) or {}
    markdown = getattr(result, "markdown", None) or ""
    links = getattr(result, "links", None) or {}
    internal = links.get("internal", []) if isinstance(links, dict) else []
    return {
        "url": getattr(result, "url", None),
        "title": _title_of_meta(meta),
        "published_at": published,
        "time_source": time_source,
        "status_code": getattr(result, "status_code", None),
        "success": bool(getattr(result, "success", False)),
        "markdown_preview": markdown[:2000],
        "links_count": len(internal),
    }


def _store_page(result: Any, job_id: int | None) -> tuple[str | None, str]:
    """入库页面，返回 (published_at, time_source)。"""
    url = getattr(result, "url", None) or ""
    html = getattr(result, "html", None)
    meta = getattr(result, "metadata", None) or {}
    published = extract_published_at(html, url)
    time_source = "published" if published else "crawled"
    db.upsert_page(
        job_id=job_id,
        url=url,
        title=_title_of_meta(meta),
        published_at=published,
        time_source=time_source,
        depth=None,
        status_code=getattr(result, "status_code", None),
        success=bool(getattr(result, "success", False)),
        markdown=getattr(result, "markdown", None),
        metadata=dict(meta),
    )
    return published, time_source


# ---------------------------------------------------------------- crawl_site

async def _crawl_site(
    start_url: str,
    *,
    max_depth: int = 3,
    max_pages: int = 100,
    published_after: str | None = None,
    published_before: str | None = None,
    title_contains: str | None = None,
    title_exclude: str | None = None,
    url_pattern: str | None = None,
    include_external: bool = False,
    respect_robots: bool = True,
    rate_limit: float = 0.5,
    output_dir: str | None = None,
) -> dict:
    if respect_robots and not _can_fetch(start_url):
        return {"error": "robots.txt 禁止抓取该站点", "start_url": start_url}

    filters: list[Any] = []
    if url_pattern:
        filters.append(URLPatternFilter(patterns=[url_pattern]))
    if not include_external:
        domain = urlparse(start_url).netloc
        filters.append(DomainFilter(allowed_domains=[domain]))
    filters.append(TimeRangeFilter(after=published_after, before=published_before))
    filters.append(TitleFilter(contains=title_contains, exclude=title_exclude))
    filter_chain = FilterChain(filters)

    crawl_strategy = BFSDeepCrawlStrategy(
        max_depth=max_depth,
        max_pages=max_pages,
        include_external=include_external,
        filter_chain=filter_chain,
    )

    browser_config = BrowserConfig(
        headless=True,
        accept_downloads=True,
        downloads_path=str(output_dir or DEFAULT_OUTPUT_DIR),
    )
    run_config = CrawlerRunConfig(
        cache_mode=CacheMode.BYPASS,
        deep_crawl_strategy=crawl_strategy,
        stream=True,
    )

    options = {
        "max_depth": max_depth,
        "max_pages": max_pages,
        "published_after": published_after,
        "published_before": published_before,
        "title_contains": title_contains,
        "title_exclude": title_exclude,
        "url_pattern": url_pattern,
        "include_external": include_external,
        "respect_robots": respect_robots,
        "rate_limit": rate_limit,
    }
    job_id = db.create_job(start_url, "BFSDeepCrawlStrategy", options)

    pages: list[dict] = []
    async with AsyncWebCrawler(config=browser_config) as crawler:
        async for result in await crawler.arun(start_url, config=run_config):
            if rate_limit > 0:
                await asyncio.sleep(rate_limit)
            meta = getattr(result, "metadata", None) or {}
            html = getattr(result, "html", None)
            url = getattr(result, "url", None) or ""
            published = extract_published_at(html, url)
            ts = "published" if published else "crawled"
            # 内容级过滤：时间区间 + 标题包含/排除
            if not content_passes(
                meta=meta,
                html=html,
                url=url,
                published_at=published,
                time_source=ts,
                title_contains=title_contains,
                title_exclude=title_exclude,
                published_after=published_after,
                published_before=published_before,
            ):
                continue
            _store_page(result, job_id)
            pages.append(_page_summary(result, published, ts))

    stats = {"pages_crawled": len(pages), "success": sum(1 for p in pages if p["success"])}
    db.finish_job(job_id, stats)
    return {"job_id": job_id, "stats": stats, "pages": pages}


# ---------------------------------------------------------------- scrape_page

async def _scrape_page(
    url: str,
    *,
    respect_robots: bool = True,
    store: bool = True,
    output_dir: str | None = None,
) -> dict:
    if respect_robots and not _can_fetch(url):
        return {"error": "robots.txt 禁止抓取该 URL", "url": url}
    browser_config = BrowserConfig(
        headless=True,
        accept_downloads=True,
        downloads_path=str(output_dir or DEFAULT_OUTPUT_DIR),
    )
    run_config = CrawlerRunConfig(cache_mode=CacheMode.BYPASS)
    async with AsyncWebCrawler(config=browser_config) as crawler:
        result = await crawler.arun(url, config=run_config)
    if store:
        job_id = db.create_job(url, "single", {"store": True})
        published, ts = _store_page(result, job_id)
        db.finish_job(job_id, {"pages_crawled": 1, "success": int(bool(getattr(result, "success", False)))})
    else:
        job_id, published, ts = None, None, "none"
    links = getattr(result, "links", None) or {}
    internal = links.get("internal", []) if isinstance(links, dict) else []
    return {
        "url": url,
        "success": bool(getattr(result, "success", False)),
        "title": _title_of_meta(getattr(result, "metadata", None) or {}),
        "published_at": published,
        "time_source": ts,
        "markdown": (getattr(result, "markdown", None) or "")[:50000],
        "links": [dict(l) for l in internal][:200],
        "job_id": job_id,
    }


# ---------------------------------------------------------------- summarize

_LOCAL_SUMMARY_KEYWORDS = 5


def _local_summary(markdown: str, max_chars: int = 800) -> str:
    """本地提取：首段 + 高频关键词（决策 D6 兜底）。"""
    text = re.sub(r"\s+", " ", markdown or "").strip()
    if not text:
        return "（无内容）"
    first_para = text[:max_chars]
    words = re.findall(r"[\u4e00-\u9fff]{2,}|[A-Za-z]{4,}", text.lower())
    freq: dict[str, int] = {}
    for w in words:
        freq[w] = freq.get(w, 0) + 1
    top = sorted(freq.items(), key=lambda x: -x[1])[:_LOCAL_SUMMARY_KEYWORDS]
    keywords = [w for w, _ in top]
    return f"首段：{first_para}\n\n高频词：{'、'.join(keywords)}"


async def _summarize_page(
    url: str,
    *,
    mode: str = "auto",
    llm_provider: str | None = None,
    llm_api_key_env: str = "DEEPSEEK_API_KEY",
    max_chars: int = 800,
) -> dict:
    scraped = await _scrape_page(url, store=False)
    if "error" in scraped:
        return scraped
    markdown = scraped.get("markdown", "")

    summary: str | None = None
    used = "local"
    if mode in ("auto", "llm"):
        api_key = os.environ.get(llm_api_key_env)
        if api_key:
            try:
                llm_config = LLMConfig(
                    provider=llm_provider or "deepseek/deepseek-chat",
                    api_token=api_key,
                )
                strategy = LLMExtractionStrategy(
                    llm_config=llm_config,
                    extraction_type="block",
                    instruction="用中文简要概括该页面内容，200 字以内。",
                    input_format="markdown",
                )
                browser_config = BrowserConfig(headless=True)
                run_config = CrawlerRunConfig(
                    cache_mode=CacheMode.BYPASS,
                    extraction_strategy=strategy,
                )
                async with AsyncWebCrawler(config=browser_config) as crawler:
                    result = await crawler.arun(url, config=run_config)
                extracted = getattr(result, "extracted_content", None)
                if extracted:
                    summary = str(extracted).strip()
                    used = "llm"
            except Exception as e:
                summary = None
                used = f"local(llm_error: {type(e).__name__})"
    if summary is None:
        summary = _local_summary(markdown, max_chars)
    return {
        "url": url,
        "title": scraped.get("title"),
        "summary": summary,
        "mode": used,
        "published_at": scraped.get("published_at"),
    }


# ---------------------------------------------------------------- click_link

async def _click_link(
    url: str,
    *,
    selector: str | None = None,
    link_text: str | None = None,
    respect_robots: bool = True,
) -> dict:
    """点击页面内指定链接（CSS 选择器或链接文本）并抓取目标页。"""
    if not selector and not link_text:
        return {"error": "必须提供 selector 或 link_text 之一"}
    if respect_robots and not _can_fetch(url):
        return {"error": "robots.txt 禁止抓取该 URL", "url": url}
    if selector:
        js = f"""
        const el = document.querySelector({selector!r});
        if (el) {{ el.click(); return true; }} else {{ return false; }}
        """
    else:
        js = f"""
        const links = [...document.querySelectorAll('a')];
        const el = links.find(a => (a.textContent||'').trim().includes({link_text!r}));
        if (el) {{ el.click(); return true; }} else {{ return false; }}
        """
    browser_config = BrowserConfig(headless=True)
    run_config = CrawlerRunConfig(
        cache_mode=CacheMode.BYPASS,
        js_code=js,
    )
    async with AsyncWebCrawler(config=browser_config) as crawler:
        result = await crawler.arun(url, config=run_config)
    return {
        "url": url,
        "success": bool(getattr(result, "success", False)),
        "clicked": bool(getattr(result, "success", False)),
        "title": _title_of_meta(getattr(result, "metadata", None) or {}),
        "final_url": getattr(result, "redirected_url", None) or getattr(result, "url", url),
        "markdown_preview": (getattr(result, "markdown", None) or "")[:5000],
    }


# ---------------------------------------------------------------- download

async def _download(
    url: str,
    *,
    output_dir: str | None = None,
    filename: str | None = None,
) -> dict:
    """下载文件（图片/文档等）到输出目录。

    直接用 HTTP 下载（比浏览器 accept_downloads 更可靠，覆盖静态文件 URL）。
    """
    import urllib.request

    out = Path(output_dir or DEFAULT_OUTPUT_DIR)
    out.mkdir(parents=True, exist_ok=True)
    name = filename or Path(urlparse(url).path).name or "download.bin"
    dest = out / name
    req = urllib.request.Request(url, headers={"User-Agent": "site-crawler-mcp/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp, open(dest, "wb") as f:
            f.write(resp.read())
        return {
            "url": url,
            "downloaded_files": [str(dest)],
            "output_dir": str(out),
            "success": True,
            "size": dest.stat().st_size,
        }
    except Exception as e:
        return {"url": url, "success": False, "error": f"{type(e).__name__}: {e}"}
