from __future__ import annotations

import os
from dataclasses import dataclass
from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Config:
    token: str
    db_path: str
    reminder_minutes: int
    log_level: str


def load_config() -> Config:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise RuntimeError("Missing TELEGRAM_BOT_TOKEN in environment (.env).")

    db_path = os.getenv("DB_PATH", "./data/bot.db").strip()
    reminder_minutes = int(os.getenv("DEFAULT_REMINDER_MINUTES", "45").strip() or "45")
    log_level = os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO"

    return Config(
        token=token,
        db_path=db_path,
        reminder_minutes=reminder_minutes,
        log_level=log_level,
    )
