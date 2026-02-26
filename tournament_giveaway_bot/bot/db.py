from __future__ import annotations

import os
import asyncio
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import aiosqlite

from .utils import now_utc, to_iso, from_iso


@dataclass
class GroupRow:
    chat_id: int
    title: str
    last_seen_at: str


@dataclass
class CampaignRow:
    id: int
    chat_id: int
    type: str
    title: str
    description: str
    date: str
    time: str
    join_label: str
    photo_file_id: Optional[str]
    is_active: int
    entries_open: int
    created_by_admin_id: int
    created_at: str
    updated_at: str


@dataclass
class ReminderRow:
    chat_id: int
    campaign_id: int
    last_posted_at: Optional[str]
    next_due_at: Optional[str]
    is_enabled: int


class SQLiteDB:
    def __init__(self, path: str):
        self.path = path
        self._conn: Optional[aiosqlite.Connection] = None
        self._lock = asyncio.Lock()

    async def connect(self) -> None:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        self._conn = await aiosqlite.connect(self.path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA foreign_keys = ON;")
        await self._ensure_schema()


    async def deactivate_active_campaign(self, chat_id: int) -> int:
        async with self._lock:
            cur = await self.conn.execute(
                "UPDATE campaigns SET is_active=0, updated_at=? WHERE chat_id=? AND is_active=1",
                (to_iso(now_utc()), chat_id),
            )
            await self.conn.commit()
            return cur.rowcount

    async def close(self) -> None:
        if self._conn:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if not self._conn:
            raise RuntimeError("DB not connected")
        return self._conn

    async def _ensure_schema(self) -> None:
        async with self._lock:
            cur = await self.conn.execute("PRAGMA user_version;")
            row = await cur.fetchone()
            ver = int(row[0] or 0)

            if ver < 1:
                await self.conn.executescript(
                    '''
                    CREATE TABLE IF NOT EXISTS groups(
                        chat_id INTEGER PRIMARY KEY,
                        title TEXT NOT NULL,
                        last_seen_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS campaigns(
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        chat_id INTEGER NOT NULL,
                        type TEXT NOT NULL CHECK(type IN ('tournament','giveaway')),
                        title TEXT NOT NULL,
                        description TEXT NOT NULL,
                        date TEXT NOT NULL,
                        time TEXT NOT NULL,
                        join_label TEXT NOT NULL,
                        photo_file_id TEXT,
                        is_active INTEGER NOT NULL DEFAULT 1,
                        entries_open INTEGER NOT NULL DEFAULT 1,
                        created_by_admin_id INTEGER NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );

                    CREATE INDEX IF NOT EXISTS idx_campaigns_chat_active ON campaigns(chat_id, is_active);

                    CREATE TABLE IF NOT EXISTS entrants(
                        campaign_id INTEGER NOT NULL,
                        chat_id INTEGER NOT NULL,
                        user_id INTEGER NOT NULL,
                        username TEXT NOT NULL,
                        joined_at TEXT NOT NULL,
                        PRIMARY KEY(campaign_id, user_id),
                        FOREIGN KEY(campaign_id) REFERENCES campaigns(id) ON DELETE CASCADE
                    );

                    CREATE TABLE IF NOT EXISTS winners(
                        campaign_id INTEGER NOT NULL,
                        user_id INTEGER NOT NULL,
                        picked_at TEXT NOT NULL,
                        PRIMARY KEY(campaign_id, user_id),
                        FOREIGN KEY(campaign_id) REFERENCES campaigns(id) ON DELETE CASCADE
                    );

                    CREATE TABLE IF NOT EXISTS reminders(
                        chat_id INTEGER PRIMARY KEY,
                        campaign_id INTEGER NOT NULL,
                        last_posted_at TEXT,
                        next_due_at TEXT,
                        is_enabled INTEGER NOT NULL DEFAULT 0,
                        FOREIGN KEY(campaign_id) REFERENCES campaigns(id) ON DELETE CASCADE
                    );
                    '''
                )
                await self.conn.execute("PRAGMA user_version = 1;")
                await self.conn.commit()

    async def upsert_group(self, chat_id: int, title: str) -> None:
        ts = to_iso(now_utc())
        async with self._lock:
            await self.conn.execute(
                '''
                INSERT INTO groups(chat_id, title, last_seen_at)
                VALUES(?, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    title=excluded.title,
                    last_seen_at=excluded.last_seen_at
                ''',
                (chat_id, title or str(chat_id), ts),
            )
            await self.conn.commit()

    async def list_groups(self, offset: int, limit: int) -> List[Tuple[int, str]]:
        cur = await self.conn.execute(
            "SELECT chat_id, title FROM groups ORDER BY last_seen_at DESC LIMIT ? OFFSET ?",
            (limit, offset),
        )
        rows = await cur.fetchall()
        return [(int(r["chat_id"]), str(r["title"])) for r in rows]

    async def count_groups(self) -> int:
        cur = await self.conn.execute("SELECT COUNT(*) AS c FROM groups")
        row = await cur.fetchone()
        return int(row["c"])

    async def get_active_campaign(self, chat_id: int) -> Optional[CampaignRow]:
        cur = await self.conn.execute(
            "SELECT * FROM campaigns WHERE chat_id=? AND is_active=1 ORDER BY id DESC LIMIT 1",
            (chat_id,),
        )
        r = await cur.fetchone()
        if not r:
            return None
        return CampaignRow(**dict(r))

    async def upsert_active_campaign(
        self,
        chat_id: int,
        fields: Dict[str, Any],
        created_by_admin_id: int,
    ) -> CampaignRow:
        # Ensure at most one active campaign: mark others inactive, then insert or update current.
        now = to_iso(now_utc())
        async with self._lock:
            cur = await self.conn.execute(
                "SELECT id FROM campaigns WHERE chat_id=? AND is_active=1 ORDER BY id DESC LIMIT 1",
                (chat_id,),
            )
            row = await cur.fetchone()
            if row:
                campaign_id = int(row["id"])
                # Deactivate any other active campaigns for this chat (safety)
                await self.conn.execute(
                    "UPDATE campaigns SET is_active=0 WHERE chat_id=? AND is_active=1 AND id<>?",
                    (chat_id, campaign_id),
                )
                await self.conn.execute(
                    '''
                    UPDATE campaigns SET
                        type=?,
                        title=?,
                        description=?,
                        date=?,
                        time=?,
                        join_label=?,
                        photo_file_id=?,
                        updated_at=?
                    WHERE id=?
                    ''',
                    (
                        fields["type"],
                        fields["title"],
                        fields["description"],
                        fields["date"],
                        fields["time"],
                        fields["join_label"],
                        fields.get("photo_file_id"),
                        now,
                        campaign_id,
                    ),
                )
            else:
                # No active campaign yet for this group: create one.
                await self.conn.execute(
                    '''
                    INSERT INTO campaigns(
                        chat_id,type,title,description,date,time,join_label,photo_file_id,
                        is_active,entries_open,created_by_admin_id,created_at,updated_at
                    ) VALUES(?,?,?,?,?,?,?,?,1,1,?,?,?)
                    ''',
                    (
                        chat_id,
                        fields["type"],
                        fields["title"],
                        fields["description"],
                        fields["date"],
                        fields["time"],
                        fields["join_label"],
                        fields.get("photo_file_id"),
                        created_by_admin_id,
                        now,
                        now,
                    ),
                )
                # Deactivate older campaigns if any (safety)
                await self.conn.execute(
                    '''
                    UPDATE campaigns SET is_active=0
                    WHERE chat_id=? AND id NOT IN (SELECT id FROM campaigns WHERE chat_id=? ORDER BY id DESC LIMIT 1)
                    ''',
                    (chat_id, chat_id),
                )

            await self.conn.commit()

        camp = await self.get_active_campaign(chat_id)
        if not camp:
            raise RuntimeError("Failed to upsert active campaign")
        return camp

    async def set_entries_open(self, campaign_id: int, is_open: bool) -> None:
        async with self._lock:
            await self.conn.execute(
                "UPDATE campaigns SET entries_open=?, updated_at=? WHERE id=?",
                (1 if is_open else 0, to_iso(now_utc()), campaign_id),
            )
            await self.conn.commit()

    async def set_reminder_state(
        self,
        chat_id: int,
        campaign_id: int,
        is_enabled: bool,
        last_posted_at: Optional[str],
        next_due_at: Optional[str],
    ) -> None:
        async with self._lock:
            await self.conn.execute(
                '''
                INSERT INTO reminders(chat_id, campaign_id, last_posted_at, next_due_at, is_enabled)
                VALUES(?,?,?,?,?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    campaign_id=excluded.campaign_id,
                    last_posted_at=excluded.last_posted_at,
                    next_due_at=excluded.next_due_at,
                    is_enabled=excluded.is_enabled
                ''',
                (chat_id, campaign_id, last_posted_at, next_due_at, 1 if is_enabled else 0),
            )
            await self.conn.commit()

    async def get_reminder(self, chat_id: int) -> Optional[ReminderRow]:
        cur = await self.conn.execute("SELECT * FROM reminders WHERE chat_id=?", (chat_id,))
        r = await cur.fetchone()
        if not r:
            return None
        return ReminderRow(**dict(r))

    async def list_enabled_reminders(self) -> List[ReminderRow]:
        cur = await self.conn.execute("SELECT * FROM reminders WHERE is_enabled=1")
        rows = await cur.fetchall()
        return [ReminderRow(**dict(r)) for r in rows]

    async def touch_last_posted(self, chat_id: int, last_posted_at: str, next_due_at: str) -> None:
        async with self._lock:
            await self.conn.execute(
                "UPDATE reminders SET last_posted_at=?, next_due_at=? WHERE chat_id=?",
                (last_posted_at, next_due_at, chat_id),
            )
            await self.conn.commit()

    async def add_entrant(
        self,
        campaign_id: int,
        chat_id: int,
        user_id: int,
        username: str,
    ) -> bool:
        # Idempotent insert.
        async with self._lock:
            cur = await self.conn.execute(
                '''
                INSERT OR IGNORE INTO entrants(campaign_id, chat_id, user_id, username, joined_at)
                VALUES(?,?,?,?,?)
                ''',
                (campaign_id, chat_id, user_id, username, to_iso(now_utc())),
            )
            await self.conn.commit()
            return cur.rowcount == 1

    async def count_entrants(self, campaign_id: int) -> int:
        cur = await self.conn.execute("SELECT COUNT(*) AS c FROM entrants WHERE campaign_id=?", (campaign_id,))
        row = await cur.fetchone()
        return int(row["c"])

    async def list_entrants(self, campaign_id: int, offset: int, limit: int) -> List[Dict[str, Any]]:
        cur = await self.conn.execute(
            '''
            SELECT user_id, username, joined_at
            FROM entrants
            WHERE campaign_id=?
            ORDER BY joined_at ASC
            LIMIT ? OFFSET ?
            ''',
            (campaign_id, limit, offset),
        )
        rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def clear_entrants(self, campaign_id: int) -> int:
        async with self._lock:
            cur = await self.conn.execute("DELETE FROM entrants WHERE campaign_id=?", (campaign_id,))
            await self.conn.commit()
            return cur.rowcount

    async def pick_random_winner(self, campaign_id: int) -> Optional[Dict[str, Any]]:
        # Pick an entrant not already in winners.
        cur = await self.conn.execute(
            '''
            SELECT e.user_id, e.username
            FROM entrants e
            WHERE e.campaign_id=?
              AND NOT EXISTS (
                  SELECT 1 FROM winners w
                  WHERE w.campaign_id=e.campaign_id AND w.user_id=e.user_id
              )
            ORDER BY RANDOM()
            LIMIT 1
            ''',
            (campaign_id,),
        )
        row = await cur.fetchone()
        if not row:
            return None

        user_id = int(row["user_id"])
        username = str(row["username"])
        async with self._lock:
            await self.conn.execute(
                "INSERT OR IGNORE INTO winners(campaign_id, user_id, picked_at) VALUES(?,?,?)",
                (campaign_id, user_id, to_iso(now_utc())),
            )
            await self.conn.commit()

        return {"user_id": user_id, "username": username}

    async def winner_count(self, campaign_id: int) -> int:
        cur = await self.conn.execute("SELECT COUNT(*) AS c FROM winners WHERE campaign_id=?", (campaign_id,))
        row = await cur.fetchone()
        return int(row["c"])
