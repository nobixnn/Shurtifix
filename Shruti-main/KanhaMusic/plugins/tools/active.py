# Copyright (C) 2026 by Kanha-Team@Github, < https://github.com/Kanha-Team>.
#
# This file is part of < https://github.com/Kanha-Team/KanhaMusic > project,
# and is released under the "GNU v3.0 License Agreement".
# Please see < https://github.com/Kanha-Team/KanhaMusic/blob/master/LICENSE >
#
# All rights reserved

import asyncio
import html
import logging
import time

from pyrogram import filters
from pyrogram.enums import ParseMode
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

from KanhaMusic import anu
from KanhaMusic.misc import SUDOERS
from KanhaMusic.utils.database import get_active_chats, get_active_video_chats

LOGGER = logging.getLogger(__name__)
REFRESH_COOLDOWN = 5
DISPLAY_LIMIT = 60
_last_refresh = {}


async def _active_ids(kind):
    # These database helpers are async in this repository.
    ids = await (get_active_chats() if kind == "vc" else get_active_video_chats())
    return sorted(set(int(chat_id) for chat_id in (ids or [])))


async def _chat_line(index, chat_id):
    try:
        chat = await anu.get_chat(chat_id)
        title = html.escape((getattr(chat, "title", None) or str(chat_id)).strip())
        username = getattr(chat, "username", None)
        if username:
            username = html.escape(username)
            title = f'<a href="https://t.me/{username}">{title}</a>'
    except Exception as exc:
        # A metadata lookup failure must not remove a tracked active chat.
        LOGGER.warning("Active chat title lookup failed for %s: %s", chat_id, exc)
        title = f"Chat {chat_id}"
    return f"{index}. {title} <code>{chat_id}</code>"


async def _render(kind, message):
    started = time.monotonic()
    chat_ids = await _active_ids(kind)
    label = "voice chats" if kind == "vc" else "video chats"

    if not chat_ids:
        text = (
            f"<b>Active {label}: 0</b>\n\n"
            "No sessions are currently tracked by this bot process."
        )
    else:
        lines = await asyncio.gather(
            *(_chat_line(i, chat_id) for i, chat_id in enumerate(chat_ids, 1))
        )
        text = f"<b>Active {label}: {len(chat_ids)}</b>\n\n" + "\n".join(lines[:DISPLAY_LIMIT])
        if len(lines) > DISPLAY_LIMIT:
            text += f"\n\nAnd {len(lines) - DISPLAY_LIMIT} more chats."

    text += f"\n\n<code>Fetched in {time.monotonic() - started:.2f}s</code>"
    keyboard = InlineKeyboardMarkup(
        [[
            InlineKeyboardButton("🔄 Refresh", callback_data=f"ACTIVE r|{kind}"),
            InlineKeyboardButton("✖️ Close", callback_data="ACTIVE x"),
        ]]
    )
    return await message.edit_text(
        text,
        reply_markup=keyboard,
        parse_mode=ParseMode.HTML,
    )


async def _launch(message: Message, kind):
    label = "voice" if kind == "vc" else "video"
    loading = await message.reply_text(f"⏳ Fetching active {label} chats...")
    try:
        await _render(kind, loading)
    except Exception as exc:
        LOGGER.exception("Active %s chat report failed", kind)
        detail = html.escape(f"{type(exc).__name__}: {exc}")[:700]
        try:
            await loading.edit_text(
                f"<b>Active chat report failed.</b>\n<code>{detail}</code>",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass


@anu.on_message(
    filters.command(["activevc", "activevoice", "activechats", "avc", "ac"])
    & SUDOERS
)
async def activevc(client, message: Message):
    await _launch(message, "vc")


@anu.on_message(
    filters.command(["activev", "activevideo", "activevideos", "avideo", "av"])
    & SUDOERS
)
async def activevi_(client, message: Message):
    await _launch(message, "video")


@anu.on_callback_query(filters.regex(r"^ACTIVE ") & SUDOERS)
async def active_callback(client, cq):
    action, _, kind = cq.data.split(" ", 1)[1].partition("|")
    if action == "x":
        await cq.answer()
        return await cq.message.delete()
    if action != "r" or kind not in ("vc", "video"):
        return await cq.answer("Invalid refresh request.", show_alert=True)

    key = (cq.message.chat.id, cq.message.id)
    now = time.monotonic()
    if now - _last_refresh.get(key, 0) < REFRESH_COOLDOWN:
        return await cq.answer("Please wait a few seconds before refreshing.", show_alert=False)
    _last_refresh[key] = now
    await cq.answer("Refreshing...")
    try:
        await _render(kind, cq.message)
    except Exception as exc:
        LOGGER.exception("Active %s chat refresh failed", kind)
        detail = html.escape(f"{type(exc).__name__}: {exc}")[:700]
        try:
            await cq.message.edit_text(
                f"<b>Active chat refresh failed.</b>\n<code>{detail}</code>",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass
