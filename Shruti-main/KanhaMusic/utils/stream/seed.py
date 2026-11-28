# Copyright (C) 2026 by Kanha-Team@Github, < https://github.com/Kanha-Team>.
#
# This file is part of < https://github.com/Kanha-Team/KanhaMusic > project,
# and is released under the "GNU v3.0 License Agreement".
# Please see < https://github.com/Kanha-Team/KanhaMusic/blob/master/LICENSE >
#
# All rights reserved

_seed = {}


def set_seed(chat_id, video_id):
    if video_id:
        _seed[chat_id] = video_id


def get_seed(chat_id):
    return _seed.get(chat_id)
