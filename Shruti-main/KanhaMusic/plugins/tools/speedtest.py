# Copyright (C) 2026 by Kanha-Team@Github, < https://github.com/Kanha-Team>.
#
# This file is part of < https://github.com/Kanha-Team/KanhaMusic > project,
# and is released under the "GNU v3.0 License Agreement".
# Please see < https://github.com/Kanha-Team/KanhaMusic/blob/master/LICENSE >
#
# All rights reserved

import asyncio

import speedtest
from pyrogram import filters
from pyrogram.types import Message

from KanhaMusic import anu
from KanhaMusic.misc import SUDOERS
from KanhaMusic.utils.decorators.language import language


def testspeed():
    try:
        test = speedtest.Speedtest()
        test.get_best_server()
        test.download()
        test.upload()
        test.results.share()
        return test.results.dict()
    except Exception as e:
        return {"error": str(e)}


@anu.on_message(filters.command(["speedtest", "spt"]) & SUDOERS)
@language
async def speedtest_function(client, message: Message, _):
    m = await message.reply_text(_["server_11"])
    loop = asyncio.get_event_loop()
    result = await loop.run_in_executor(None, testspeed)
    if "error" in result:
        return await m.edit_text(f"<code>{result['error']}</code>")
    output = _["server_15"].format(
        result["client"]["isp"],
        result["client"]["country"],
        result["server"]["name"],
        result["server"]["country"],
        result["server"]["cc"],
        result["server"]["sponsor"],
        result["server"]["latency"],
        result["ping"],
    )
    await message.reply_photo(photo=result["share"], caption=output)
    await m.delete()
