from __future__ import annotations

import html
from datetime import datetime, timezone, timedelta
from typing import Optional

UTC = timezone.utc


def now_utc() -> datetime:
    return datetime.now(tz=UTC)


def to_iso(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    return dt.astimezone(UTC).isoformat()


def from_iso(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    # datetime.fromisoformat supports offsets.
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def escape(s: str) -> str:
    return html.escape(s or "", quote=False)


def mention_html(user_id: int, name: str) -> str:
    # Telegram allows tg://user?id= links
    return f'<a href="tg://user?id={user_id}">{escape(name)}</a>'


def safe_username(username: Optional[str]) -> str:
    if username:
        u = username.strip()
        if u and not u.startswith("@"):
            u = "@" + u
        return u
    return ""


def dt_in_minutes(minutes: int) -> datetime:
    return now_utc() + timedelta(minutes=minutes)
