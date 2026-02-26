from __future__ import annotations

from .utils import escape


def prompt_heading(title: str) -> str:
    # Bold + underline heading
    return f"<b><u>{escape(title)}</u></b>"


def campaign_announcement_html(
    campaign_type: str,
    title: str,
    description: str,
    date_str: str,
    time_str: str,
) -> str:
    # One unified announcement text.
    badge = "🏆" if campaign_type == "tournament" else "🎁"
    kind = "TOURNAMENT" if campaign_type == "tournament" else "GIVEAWAY"
    return (
        f"{badge} <b>{kind}</b>\n"
        f"<b>{escape(title)}</b>\n\n"
        f"{escape(description)}\n\n"
        f"📅 <b>Date:</b> {escape(date_str)}\n"
        f"⏰ <b>Time:</b> {escape(time_str)}\n\n"
        f"Tap the button below to enter.\n\n"
        f"<i>Sponsored by t.me/oddspvpportal</i>"
    )


def join_welcome_html(campaign_type: str, mention: str, date_str: str) -> str:
    if campaign_type == "tournament":
        return f"Welcome {mention} you have been added to the tournament list for {escape(date_str)}"
    return f"Welcome {mention} you have been added to the giveaway list for {escape(date_str)}"
