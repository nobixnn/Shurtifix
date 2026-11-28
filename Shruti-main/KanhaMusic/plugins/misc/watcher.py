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

welcome = 20
close = 30


@anu.on_message(filters.video_chat_started, group=welcome)
@anu.on_message(filters.video_chat_ended, group=close)
async def welcome(_, message: Message):
    await Kanha.stop_stream_force(message.chat.id)
