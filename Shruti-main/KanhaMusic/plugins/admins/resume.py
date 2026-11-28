# Copyright (C) 2026 by Kanha-Team@Github, < https://github.com/Kanha-Team>.
#
# This file is part of < https://github.com/Kanha-Team/KanhaMusic > project,
# and is released under the "GNU v3.0 License Agreement".
# Please see < https://github.com/Kanha-Team/KanhaMusic/blob/master/LICENSE >
#
# All rights reserved

from pyrogram import filters
from pyrogram.types import Message

from KanhaMusic import anu
from KanhaMusic.core.call import Kanha
from KanhaMusic.utils.database import is_music_playing, music_on
from KanhaMusic.utils.decorators import AdminRightsCheck
from KanhaMusic.utils.inline import close_markup
from KanhaMusic.utils.rich_stream import set_now_playing_state
from config import BANNED_USERS


@anu.on_message(filters.command(["resume", "cresume"]) & filters.group & ~BANNED_USERS)
@AdminRightsCheck
async def resume_com(cli, message: Message, _, chat_id):
    if await is_music_playing(chat_id):
        return await message.reply_text(_["admin_3"])
    await music_on(chat_id)
    await Kanha.resume_stream(chat_id)
    await set_now_playing_state(chat_id, playing=True)
    await message.reply_text(
        _["admin_4"].format(message.from_user.mention), reply_markup=close_markup(_)
    )
