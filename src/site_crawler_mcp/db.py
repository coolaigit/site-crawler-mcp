"""SQLite 持久化层 — site-crawler-mcp

爬取结果落库，供以后所有项目查询。默认数据库: data/crawls.db
"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

_DB_LOCK = threading.Lock()
_DEFAULT_DB = Path(__file__).resolve().parent.parent.parent / "data" / "crawls.db"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def get_conn(db_path: Path | str | None = None) -> sqlite3.Connection:
    path = Path(db_path) if db_path else _DEFAULT_DB
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    _init_schema(conn)
    return conn


def _init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS crawl_jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            start_url TEXT NOT NULL,
            strategy TEXT NOT NULL,
            options TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'running',
            started_at TEXT NOT NULL,
            finished_at TEXT,
            stats TEXT NOT NULL DEFAULT '{}'
        );
        CREATE TABLE IF NOT EXISTS pages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id INTEGER,
            url TEXT NOT NULL,
            title TEXT,
            published_at TEXT,
            crawled_at TEXT NOT NULL,
            time_source TEXT,            -- 'published' | 'crawled' | 'none'
            depth INTEGER,
            status_code INTEGER,
            success INTEGER NOT NULL DEFAULT 0,
            markdown TEXT,
            metadata TEXT NOT NULL DEFAULT '{}',
            UNIQUE(job_id, url)
        );
        CREATE INDEX IF NOT EXISTS idx_pages_url ON pages(url);
        CREATE INDEX IF NOT EXISTS idx_pages_job ON pages(job_id);
        """
    )
    conn.commit()


def create_job(start_url: str, strategy: str, options: dict) -> int:
    with _DB_LOCK, get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO crawl_jobs (start_url, strategy, options, started_at) VALUES (?,?,?,?)",
            (start_url, strategy, json.dumps(options, ensure_ascii=False), _now()),
        )
        conn.commit()
        return int(cur.lastrowid)


def finish_job(job_id: int, stats: dict) -> None:
    with _DB_LOCK, get_conn() as conn:
        conn.execute(
            "UPDATE crawl_jobs SET status='finished', finished_at=?, stats=? WHERE id=?",
            (_now(), json.dumps(stats, ensure_ascii=False), job_id),
        )
        conn.commit()


def upsert_page(
    job_id: int | None,
    url: str,
    title: str | None,
    published_at: str | None,
    time_source: str,
    depth: int | None,
    status_code: int | None,
    success: bool,
    markdown: str | None,
    metadata: dict,
) -> None:
    with _DB_LOCK, get_conn() as conn:
        conn.execute(
            """
            INSERT INTO pages (job_id, url, title, published_at, crawled_at, time_source, depth, status_code, success, markdown, metadata)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(job_id, url) DO UPDATE SET
                title=excluded.title, published_at=excluded.published_at,
                time_source=excluded.time_source, depth=excluded.depth,
                status_code=excluded.status_code, success=excluded.success,
                markdown=excluded.markdown, metadata=excluded.metadata
            """,
            (
                job_id, url, title, published_at, _now(), time_source, depth,
                status_code, int(success), markdown,
                json.dumps(metadata, ensure_ascii=False),
            ),
        )
        conn.commit()


def query_pages(
    db_path: Path | str | None = None,
    title_contains: str | None = None,
    url_contains: str | None = None,
    published_after: str | None = None,
    published_before: str | None = None,
    success_only: bool = False,
    limit: int = 100,
) -> list[dict]:
    sql = "SELECT * FROM pages WHERE 1=1"
    params: list = []
    if title_contains:
        sql += " AND title LIKE ?"
        params.append(f"%{title_contains}%")
    if url_contains:
        sql += " AND url LIKE ?"
        params.append(f"%{url_contains}%")
    if published_after:
        sql += " AND published_at IS NOT NULL AND published_at >= ?"
        params.append(published_after)
    if published_before:
        sql += " AND published_at IS NOT NULL AND published_at <= ?"
        params.append(published_before)
    if success_only:
        sql += " AND success = 1"
    sql += " ORDER BY crawled_at DESC LIMIT ?"
    params.append(limit)
    with get_conn(db_path) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]
