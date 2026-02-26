from __future__ import annotations

from typing import List, Tuple, Optional
from telegram import InlineKeyboardButton, InlineKeyboardMarkup


def kb(rows: List[List[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(rows)


def main_menu_kb() -> InlineKeyboardMarkup:
    return kb(
        [
            [InlineKeyboardButton("Manage a group", callback_data="menu:groups")],
        ]
    )


def back_to_main_kb() -> InlineKeyboardMarkup:
    return kb([[InlineKeyboardButton("⬅️ Back", callback_data="menu:main")]])


def groups_kb(groups: List[Tuple[int, str]], page: int, has_prev: bool, has_next: bool) -> InlineKeyboardMarkup:
    rows: List[List[InlineKeyboardButton]] = []
    for chat_id, title in groups:
        rows.append([InlineKeyboardButton(title, callback_data=f"group:set:{chat_id}")])

    nav_row: List[InlineKeyboardButton] = []
    if has_prev:
        nav_row.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"menu:groups:{page-1}"))
    nav_row.append(InlineKeyboardButton("⬅️ Back", callback_data="menu:main"))
    if has_next:
        nav_row.append(InlineKeyboardButton("Next ➡️", callback_data=f"menu:groups:{page+1}"))
    rows.append(nav_row)
    return kb(rows)


def group_dashboard_kb(has_campaign: bool, entries_open: bool, reminders_enabled: bool) -> InlineKeyboardMarkup:
    rows: List[List[InlineKeyboardButton]] = []
    rows.append([InlineKeyboardButton("Create/Update campaign", callback_data="camp:setup")])

    if has_campaign:
        rows.append([InlineKeyboardButton("Post to group now", callback_data="camp:post")])
        rows.append(
            [
                InlineKeyboardButton(
                    "Reminders: ON ✅" if reminders_enabled else "Reminders: OFF ⛔️",
                    callback_data="camp:reminders:toggle",
                )
            ]
        )
        rows.append([InlineKeyboardButton("View entrants", callback_data="entrants:list:0")])
        rows.append([InlineKeyboardButton("Pick random winner", callback_data="winner:pick")])
        rows.append(
            [
                InlineKeyboardButton(
                    "Entries: OPEN ✅" if entries_open else "Entries: CLOSED ⛔️",
                    callback_data="camp:entries:toggle",
                )
            ]
        )

        rows.append([InlineKeyboardButton("🛑 Cancel campaign", callback_data="camp:cancel")])

        rows.append([InlineKeyboardButton("Clear entrants", callback_data="entrants:clear")])

    rows.append([InlineKeyboardButton("⬅️ Back", callback_data="menu:groups")])
    return kb(rows)


def image_choice_kb() -> InlineKeyboardMarkup:
    return kb(
        [
            [InlineKeyboardButton("Attach image", callback_data="campimg:yes")],
            [InlineKeyboardButton("No image", callback_data="campimg:no")],
        ]
    )


def join_label_kb() -> InlineKeyboardMarkup:
    return kb(
        [
            [InlineKeyboardButton("✅ Enter tournament", callback_data="joinlbl:tournament")],
            [InlineKeyboardButton("✅ Enter giveaway", callback_data="joinlbl:giveaway")],
            [InlineKeyboardButton("Custom…", callback_data="joinlbl:custom")],
        ]
    )


def campaign_preview_kb() -> InlineKeyboardMarkup:
    return kb(
        [
            [InlineKeyboardButton("Post to group now", callback_data="camp:commit:post")],
            [InlineKeyboardButton("Schedule reminders", callback_data="camp:commit:reminders")],
            [InlineKeyboardButton("Cancel", callback_data="camp:commit:cancel")],
        ]
    )


def join_button_kb(join_label: str, campaign_id: int) -> InlineKeyboardMarkup:
    return kb([[InlineKeyboardButton(join_label, callback_data=f"join:{campaign_id}")]])


def entrants_list_kb(page: int, has_prev: bool, has_next: bool) -> InlineKeyboardMarkup:
    row: List[InlineKeyboardButton] = []
    if has_prev:
        row.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"entrants:list:{page-1}"))
    row.append(InlineKeyboardButton("⬅️ Back", callback_data="menu:dash"))
    if has_next:
        row.append(InlineKeyboardButton("Next ➡️", callback_data=f"entrants:list:{page+1}"))
    return kb([row])


def confirm_clear_kb() -> InlineKeyboardMarkup:
    return kb(
        [
            [InlineKeyboardButton("✅ Yes, clear", callback_data="entrants:clear:confirm")],
            [InlineKeyboardButton("Cancel", callback_data="menu:dash")],
        ]
    )

def confirm_cancel_campaign_kb() -> InlineKeyboardMarkup:
    return kb(
        [
            [InlineKeyboardButton("✅ Yes, cancel campaign", callback_data="camp:cancel:confirm")],
            [InlineKeyboardButton("⬅️ Back", callback_data="menu:dash")],
        ]
    )