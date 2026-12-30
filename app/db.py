from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import aiosqlite


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def to_iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def from_iso(raw: str | None) -> datetime | None:
    if not raw:
        return None
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


@dataclass
class DraftRecord:
    id: int
    platform: str  # "reddit" | "reels" | "telegram" | "article" | "x_threads"
    lang: str  # "ru" | "en"
    kind: str  # "post" | "comment"
    subreddit: str
    task_prompt: str
    target_thing_id: str | None
    target_url: str | None
    target_title: str | None
    title: str
    body: str
    rules_note: str
    status: str  # "pending" | "published" | "rejected"
    published_url: str | None
    created_at: datetime
    published_at: datetime | None


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS seen_posts (
    reddit_id TEXT PRIMARY KEY,
    subreddit TEXT NOT NULL,
    seen_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS subreddits (
    name TEXT PRIMARY KEY,
    added_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kv_store (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS drafts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    platform TEXT NOT NULL DEFAULT 'reddit',
    lang TEXT NOT NULL DEFAULT 'en',
    kind TEXT NOT NULL,
    subreddit TEXT NOT NULL,
    task_prompt TEXT NOT NULL,
    target_thing_id TEXT,
    target_url TEXT,
    target_title TEXT,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    rules_note TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    published_url TEXT,
    created_at TEXT NOT NULL,
    published_at TEXT
);
"""


class Database:
    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        self._conn: aiosqlite.Connection | None = None

    async def connect(self) -> None:
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.db_path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL;")
        await self._conn.executescript(SCHEMA_SQL)
        await self._migrate_drafts_columns()
        await self._conn.commit()

    async def _migrate_drafts_columns(self) -> None:
        """Backwards-compatible migration for existing SQLite databases."""
        assert self._conn is not None
        async with self._conn.execute("PRAGMA table_info(drafts)") as c:
            cols = {str(row["name"]) for row in await c.fetchall()}
        if "platform" not in cols:
            await self._conn.execute(
                "ALTER TABLE drafts ADD COLUMN platform TEXT NOT NULL DEFAULT 'reddit'"
            )
        if "lang" not in cols:
            await self._conn.execute(
                "ALTER TABLE drafts ADD COLUMN lang TEXT NOT NULL DEFAULT 'en'"
            )

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not connected")
        return self._conn

    @staticmethod
    def _row_to_draft(row: aiosqlite.Row) -> DraftRecord:
        keys = row.keys()
        return DraftRecord(
            id=int(row["id"]),
            platform=str(row["platform"]) if "platform" in keys and row["platform"] else "reddit",
            lang=str(row["lang"]) if "lang" in keys and row["lang"] else "en",
            kind=row["kind"],
            subreddit=row["subreddit"],
            task_prompt=row["task_prompt"],
            target_thing_id=row["target_thing_id"],
            target_url=row["target_url"],
            target_title=row["target_title"],
            title=row["title"],
            body=row["body"],
            rules_note=row["rules_note"] or "",
            status=row["status"],
            published_url=row["published_url"],
            created_at=from_iso(row["created_at"]) or utc_now(),
            published_at=from_iso(row["published_at"]),
        )

    # === Subreddits ===

    async def seed_subreddits_if_empty(self, defaults: list[str]) -> None:
        async with self.conn.execute("SELECT COUNT(*) FROM subreddits") as c:
            count = int((await c.fetchone())[0])
        if count == 0 and defaults:
            now_iso = to_iso(utc_now())
            for sub in defaults:
                cleaned = sub.removeprefix("r/").removeprefix("/r/").strip("/")
                if cleaned:
                    await self.conn.execute(
                        "INSERT OR IGNORE INTO subreddits (name, added_at) VALUES (?, ?)",
                        (cleaned, now_iso),
                    )
            await self.conn.commit()

    async def list_subreddits(self) -> list[str]:
        async with self.conn.execute(
            "SELECT name FROM subreddits ORDER BY LOWER(name) ASC"
        ) as c:
            rows = await c.fetchall()
        return [str(r["name"]) for r in rows]

    async def add_subreddit(self, name: str) -> str:
        cleaned = name.strip().removeprefix("r/").removeprefix("/r/").strip("/")
        await self.conn.execute(
            "INSERT OR IGNORE INTO subreddits (name, added_at) VALUES (?, ?)",
            (cleaned, to_iso(utc_now())),
        )
        await self.conn.commit()
        return cleaned

    async def remove_subreddit(self, name: str) -> bool:
        cleaned = name.strip().removeprefix("r/").removeprefix("/r/").strip("/")
        cursor = await self.conn.execute(
            "DELETE FROM subreddits WHERE LOWER(name) = LOWER(?)", (cleaned,)
        )
        await self.conn.commit()
        return cursor.rowcount > 0

    # === KV settings (e.g. product_brief) ===

    async def get_kv(self, key: str, default: str = "") -> str:
        async with self.conn.execute(
            "SELECT value FROM kv_store WHERE key = ?", (key,)
        ) as c:
            row = await c.fetchone()
        return str(row["value"]) if row else default

    async def set_kv(self, key: str, value: str) -> None:
        await self.conn.execute(
            "INSERT INTO kv_store (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        await self.conn.commit()

    # === Seen posts ===

    async def is_post_seen(self, reddit_id: str) -> bool:
        async with self.conn.execute(
            "SELECT 1 FROM seen_posts WHERE reddit_id = ? LIMIT 1", (reddit_id,)
        ) as c:
            return (await c.fetchone()) is not None

    async def mark_post_seen(self, reddit_id: str, subreddit: str) -> None:
        await self.conn.execute(
            "INSERT OR IGNORE INTO seen_posts (reddit_id, subreddit, seen_at) VALUES (?, ?, ?)",
            (reddit_id, subreddit, to_iso(utc_now())),
        )
        await self.conn.commit()

    # === Drafts ===

    async def create_draft(
        self,
        *,
        kind: str,
        subreddit: str,
        task_prompt: str,
        title: str,
        body: str,
        platform: str = "reddit",
        lang: str = "en",
        rules_note: str = "",
        target_thing_id: str | None = None,
        target_url: str | None = None,
        target_title: str | None = None,
    ) -> DraftRecord:
        cursor = await self.conn.execute(
            """
            INSERT INTO drafts (
                platform, lang, kind, subreddit, task_prompt, target_thing_id, target_url,
                target_title, title, body, rules_note, status, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
            """,
            (
                platform,
                lang,
                kind,
                subreddit,
                task_prompt,
                target_thing_id,
                target_url,
                target_title,
                title,
                body,
                rules_note,
                to_iso(utc_now()),
            ),
        )
        await self.conn.commit()
        draft = await self.get_draft(int(cursor.lastrowid))
        assert draft is not None
        return draft

    async def get_draft(self, draft_id: int) -> DraftRecord | None:
        async with self.conn.execute(
            "SELECT * FROM drafts WHERE id = ?", (draft_id,)
        ) as c:
            row = await c.fetchone()
        return self._row_to_draft(row) if row else None

    async def list_pending_drafts(self, limit: int = 5) -> list[DraftRecord]:
        async with self.conn.execute(
            "SELECT * FROM drafts WHERE status = 'pending' ORDER BY id DESC LIMIT ?",
            (limit,),
        ) as c:
            rows = await c.fetchall()
        return [self._row_to_draft(r) for r in rows]

    async def update_draft_content(
        self,
        draft_id: int,
        *,
        title: str,
        body: str,
        rules_note: str | None = None,
        target_url: str | None = None,
        lang: str | None = None,
    ) -> DraftRecord | None:
        await self.conn.execute(
            """
            UPDATE drafts
            SET title = ?,
                body = ?,
                rules_note = COALESCE(?, rules_note),
                target_url = COALESCE(?, target_url),
                lang = COALESCE(?, lang)
            WHERE id = ?
            """,
            (title, body, rules_note, target_url, lang, draft_id),
        )
        await self.conn.commit()
        return await self.get_draft(draft_id)

    async def set_draft_status(
        self,
        draft_id: int,
        status: str,
        *,
        published_url: str | None = None,
    ) -> None:
        pub_at = to_iso(utc_now()) if status == "published" else None
        await self.conn.execute(
            """
            UPDATE drafts
            SET status = ?,
                published_url = COALESCE(?, published_url),
                published_at = COALESCE(?, published_at)
            WHERE id = ?
            """,
            (status, published_url, pub_at, draft_id),
        )
        await self.conn.commit()

    async def count_published_last_24h(self) -> int:
        day_ago = to_iso(utc_now() - timedelta(hours=24))
        async with self.conn.execute(
            "SELECT COUNT(*) FROM drafts WHERE status = 'published' AND published_at >= ?",
            (day_ago,),
        ) as c:
            return int((await c.fetchone())[0])

    async def get_stats(self) -> dict[str, int]:
        async with self.conn.execute("SELECT COUNT(*) FROM drafts WHERE status = 'pending'") as c:
            pending = int((await c.fetchone())[0])
        async with self.conn.execute("SELECT COUNT(*) FROM drafts WHERE status = 'published'") as c:
            published = int((await c.fetchone())[0])
        async with self.conn.execute("SELECT COUNT(*) FROM seen_posts") as c:
            seen = int((await c.fetchone())[0])
        published_24h = await self.count_published_last_24h()
        return {
            "pending": pending,
            "published_total": published,
            "published_24h": published_24h,
            "seen_threads": seen,
        }
