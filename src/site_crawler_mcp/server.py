"""MCP server 入口 — site-crawler-mcp

stdio MCP server，注册到 Reasonix config.toml [[plugins]]：
command = E:\\Reasonix-项目\\site-crawler-mcp\\.venv\\Scripts\\python.exe
args    = ["-m", "site_crawler_mcp.server"]
"""
from __future__ import annotations

import os

# stdio 子进程可能不继承父进程的 PLAYWRIGHT_BROWSERS_PATH，
# crawl4ai/playwright 会回落默认路径导致找不到浏览器。兜底设置。
_BROWSERS_CANDIDATES = [
    os.environ.get("PLAYWRIGHT_BROWSERS_PATH"),
    r"E:\AI\playwright-browsers",
    r"C:\Users\admin\AppData\Local\ms-playwright",
]
for _p in _BROWSERS_CANDIDATES:
    if _p and os.path.isdir(_p):
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = _p
        break

from mcp.server.fastmcp import FastMCP

from . import db
from .engine import (
    _click_link,
    _crawl_site,
    _download,
    _scrape_page,
    _summarize_page,
)

mcp = FastMCP("site-crawler-mcp")


@mcp.tool()
async def crawl_site(
    start_url: str,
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
) -> dict:
    """BFS 全站爬取（谷歌爬虫式）：从 start_url 遍历站内所有内链。

    筛选：published_after/before（ISO 时间，发布时间优先、抓取时间兜底）、
    title_contains/title_exclude（标题包含）、url_pattern（glob/regex 模式）。
    默认遵守 robots.txt 并按 0.5s/请求限速，可关闭。
    结果 JSON 返回并持久化到 SQLite。
    """
    return await _crawl_site(
        start_url,
        max_depth=max_depth,
        max_pages=max_pages,
        published_after=published_after,
        published_before=published_before,
        title_contains=title_contains,
        title_exclude=title_exclude,
        url_pattern=url_pattern,
        include_external=include_external,
        respect_robots=respect_robots,
        rate_limit=rate_limit,
    )


@mcp.tool()
async def scrape_page(url: str, respect_robots: bool = True) -> dict:
    """抓取单个页面，返回 markdown、标题、发布时间与链接列表，并持久化。"""
    return await _scrape_page(url, respect_robots=respect_robots)


@mcp.tool()
async def summarize_page(
    url: str,
    mode: str = "auto",
    llm_provider: str | None = None,
    llm_api_key_env: str = "DEEPSEEK_API_KEY",
) -> dict:
    """概括页面内容。mode: auto（LLM 优先，失败回落本地）/ llm / local。

    llm_provider 如 "deepseek/deepseek-chat" 或 "openai/gpt-4o-mini"（LiteLLM 格式）；
    llm_api_key_env 指定 API key 的环境变量名（默认 DEEPSEEK_API_KEY）。
    """
    return await _summarize_page(
        url,
        mode=mode,
        llm_provider=llm_provider,
        llm_api_key_env=llm_api_key_env,
    )


@mcp.tool()
async def click_link(
    url: str,
    selector: str | None = None,
    link_text: str | None = None,
) -> dict:
    """点击页面内指定链接（CSS selector 或链接文本）并抓取目标页内容。"""
    return await _click_link(url, selector=selector, link_text=link_text)


@mcp.tool()
async def download_file(url: str, filename: str | None = None) -> dict:
    """下载页面文件（图片/文档等）到 E:\\Reasonix-项目\\crawler-output。"""
    return await _download(url, filename=filename)


@mcp.tool()
async def query_crawls(
    title_contains: str | None = None,
    url_contains: str | None = None,
    published_after: str | None = None,
    published_before: str | None = None,
    success_only: bool = False,
    limit: int = 100,
) -> dict:
    """查询已持久化的爬取结果（SQLite），供其它项目复用。"""
    rows = db.query_pages(
        title_contains=title_contains,
        url_contains=url_contains,
        published_after=published_after,
        published_before=published_before,
        success_only=success_only,
        limit=limit,
    )
    return {"count": len(rows), "results": rows}


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
