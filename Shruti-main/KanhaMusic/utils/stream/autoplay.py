# Copyright (C) 2026 by Kanha-Team@Github, < https://github.com/Kanha-Team>.
#
# This file is part of < https://github.com/Kanha-Team/KanhaMusic > project,
# and is released under the "GNU v3.0 License Agreement".
# Please see < https://github.com/Kanha-Team/KanhaMusic/blob/master/LICENSE >
#
# All rights reserved

import asyncio
import os
import random
import re

try:
    from py_yt import VideosSearch
except Exception:
    from youtubesearchpython.__future__ import VideosSearch

try:
    from py_yt.core.requests import RequestCore
except Exception:
    RequestCore = object

import config
from KanhaMusic import YouTube, anu
from KanhaMusic.misc import db
from KanhaMusic.platforms.Youtube import get_http_client, is_external_path
from KanhaMusic.utils.database import get_lang, is_autoplay
from KanhaMusic.utils.formatters import seconds_to_min, time_to_seconds
from KanhaMusic.utils.logger import autoplay_logs
from KanhaMusic.utils.rich_stream import send_now_playing_rich
from KanhaMusic.utils.stream.history import (
    clean_song_title,
    is_same_song,
    record_played,
    was_recently_played,
)
from KanhaMusic.utils.stream.queue import put_queue
from KanhaMusic.utils.stream.seed import get_seed
from KanhaMusic.utils.thumbnails import get_thumb
from strings import get_string

PREFETCH_AFTER = 5
DOWNLOAD_TIMEOUT = 90
FALLBACK_TIMEOUT = 40
READY_WAIT = 45
API_TIMEOUT = 25
API_RETRIES = 3

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_cache = {}


def _new_entry(source_id, carry=None, video=False, failed=None, source_title=""):
    return {
        "source_id": source_id,
        "source_title": source_title,
        "video": video,
        "tracks": [],
        "carry": carry or [],
        "failed": set(failed or ()),
        "ready": None,
        "inflight": None,
        "task": None,
    }


def _in_any_queue(path):
    for queue in db.values():
        for item in queue or []:
            if item.get("file") == path:
                return True
    return False


def _release_file(path):
    if not path or is_external_path(path) or _in_any_queue(path):
        return
    try:
        if os.path.exists(path):
            os.remove(path)
    except Exception:
        pass


def _discard_entry(entry):
    picked = entry.get("ready")
    entry["ready"] = None
    if picked:
        _release_file(picked[3])


def discard_prefetch(chat_id):
    entry = _cache.pop(chat_id, None)
    if entry:
        _discard_entry(entry)


_EXCLUDE_TERMS = (
    "trailer",
    "teaser",
    "1 hour",
    "10 hour",
    "jukebox",
    "full album",
    "full movie",
    "reaction",
    "interview",
    "review",
    "status video",
    "whatsapp status",
    "ringtone",
    "behind the scenes",
    "making of",
    "karaoke",
    "instrumental",
    "slowed",
    "reverb",
    "bass boosted",
    "8d audio",
    "speed up",
    "sped up",
    "nightcore",
    "shorts",
    "#shorts",
)
_UNWANTED_WORDS = _EXCLUDE_TERMS

_LABELS = {
    "tseries", "t-series", "sony music", "zee music", "tips", "yrf",
    "speed records", "geet mp3", "white hill", "dharma", "vevo",
    "saregama", "eros now", "desi music factory", "aditya music",
    "lahari music", "svf", "dm - desi music factory", "apna punjab"
}


def _extract_music_meta(title: str):
    if not title:
        return {"song": "", "artist": "", "keywords": []}
    clean = re.sub(r"\[.*?\]|\(.*?\)", "", title).strip()
    parts = re.split(r"\s*[|\-–—:]\s*", clean)
    parts = [p.strip() for p in parts if p.strip()]

    song = parts[0] if parts else clean
    song = re.sub(r"\b(official|video|audio|full song|lyrical|lyrics|song|4k|hd|8k)\b", "", song, flags=re.I).strip()

    artist = ""
    keywords = []
    for p in parts[1:]:
        p_clean = re.sub(r"\b(official|video|audio|lyric|lyrics|full song|song|remix|hd|4k|8k|version|full|feat|ft)\b", "", p, flags=re.I).strip()
        p_lower = p_clean.lower()
        if not p_clean or len(p_clean) < 3:
            continue
        if any(lbl in p_lower for lbl in _LABELS):
            continue
        if not artist and not any(ch.isdigit() for ch in p_clean):
            artist = p_clean
        keywords.append(p_clean)

    return {"song": song, "artist": artist, "keywords": keywords}


async def _ritesh_mix(video_id: str, limit: int = 10) -> list:
    """Fetch high quality autoplay mix recommendations via Ritesh API /api/mix"""
    api_url = getattr(config, "API_URL", None) or getattr(config, "RITESH_API_URL", None) or "https://api.riteshyt.in"
    api_key = getattr(config, "API_KEY", None) or getattr(config, "RITESH_API_KEY", None) or "riteshfree7a13156394b9c397822c0006"
    if not api_url or not api_key or not video_id:
        return []
    try:
        client = get_http_client()
        resp = await client.get(
            f"{api_url.rstrip('/')}/api/mix",
            params={"query": video_id, "limit": limit, "api_key": api_key},
            timeout=6.0,
        )
        if resp.status_code == 200:
            data = resp.json()
            results = data.get("result", [])
            tracks = []
            for item in results:
                vid = item.get("id")
                if not vid or vid == video_id:
                    continue
                title = item.get("title") or "Track"
                dur = item.get("duration") or "00:00"
                tracks.append({
                    "video_id": vid,
                    "title": title,
                    "duration": time_to_seconds(dur),
                })
            return tracks
    except Exception:
        pass
    return []


# ── YouTube Autoplay & Recommendations Fetcher ──────────────────────────────────
class YouTubeAutoplayFetcher(RequestCore):
    def __init__(self, timeout: float = 15.0, max_retries: int = 2):
        if RequestCore is not object:
            super().__init__(timeout=timeout, max_retries=max_retries)
        self.timeout = timeout
        self.max_retries = max_retries

    async def fetch_mix_and_related(self, video_id: str) -> list:
        # Fast path 1: Ritesh API /api/mix (KartikMusic pattern)
        try:
            mix_tracks = await _ritesh_mix(video_id, limit=10)
            if mix_tracks:
                return mix_tracks
        except Exception:
            pass

        # Fast path 2: YouTube WEB Client watchNext
        if RequestCore is object:
            return []
        self.url = self._build_url("next")
        self.data = self._build_payload(
            client_name="WEB",
            client_version="2.20260820.08.00",
            videoId=video_id,
            playlistId=f"RD{video_id}",
        )
        tracks = []
        seen = {video_id}
        try:
            resp = await self.post_request()
            if not resp:
                return tracks
            data = await resp.json()
        except Exception:
            return tracks

        two_col = data.get("contents", {}).get("twoColumnWatchNextResults", {})
        p_items = two_col.get("playlist", {}).get("playlist", {}).get("contents", [])
        for item in p_items:
            vr = item.get("playlistPanelVideoRenderer")
            if not vr:
                continue
            vid = vr.get("videoId")
            if not vid or vid in seen:
                continue
            title = vr.get("title", {}).get("simpleText") or ""
            dur_str = vr.get("lengthText", {}).get("simpleText") or "0"
            seen.add(vid)
            tracks.append({
                "video_id": vid,
                "title": title,
                "duration": time_to_seconds(dur_str),
            })
        return tracks

    async def fetch_simple_related(self, video_id: str) -> list:
        if RequestCore is object:
            return []
        self.url = self._build_url("next")
        self.data = self._build_payload(
            client_name="WEB",
            client_version="2.20260820.08.00",
            videoId=video_id,
        )
        tracks = []
        seen = {video_id}
        try:
            resp = await self.post_request()
            if not resp:
                return tracks
            data = await resp.json()
        except Exception:
            return tracks

        two_col = data.get("contents", {}).get("twoColumnWatchNextResults", {})
        sec = two_col.get("secondaryResults", {}).get("secondaryResults", {}).get("results", [])
        for item in sec:
            if "lockupViewModel" in item:
                lvm = item["lockupViewModel"]
                vid = lvm.get("contentId")
                if not vid or vid in seen:
                    continue
                meta = lvm.get("metadata", {}).get("lockupMetadataViewModel", {})
                title = meta.get("title", {}).get("content") or ""
                dur_str = "0"
                overlays = lvm.get("contentImage", {}).get("thumbnailViewModel", {}).get("overlays", [])
                for o in overlays:
                    badges = o.get("thumbnailBottomOverlayViewModel", {}).get("badges", [])
                    for b in badges:
                        tb = b.get("thumbnailBadgeViewModel", {})
                        if tb.get("text"):
                            dur_str = tb["text"]
                            break
                seen.add(vid)
                tracks.append({
                    "video_id": vid,
                    "title": title,
                    "duration": time_to_seconds(dur_str),
                })
            elif "compactVideoRenderer" in item:
                cvr = item["compactVideoRenderer"]
                vid = cvr.get("videoId")
                if not vid or vid in seen:
                    continue
                title = cvr.get("title", {}).get("simpleText") or ""
                dur_str = cvr.get("lengthText", {}).get("simpleText") or "0"
                seen.add(vid)
                tracks.append({
                    "video_id": vid,
                    "title": title,
                    "duration": time_to_seconds(dur_str),
                })
        return tracks


async def _search_related(title: str, source_id: str, source_meta: dict = None, limit: int = 15) -> list:
    source_meta = source_meta or _extract_music_meta(title)
    cleaned = clean_song_title(title)
    artist = source_meta.get("artist") or ""

    queries = []
    if artist:
        queries.append(f"{artist} top hit songs")
        queries.append(f"{artist} songs playlist")
    if cleaned:
        queries.append(f"{cleaned} radio mix")

    for kw in source_meta.get("keywords", []):
        if len(kw) >= 3 and kw != artist:
            queries.append(f"{kw} hit songs")
            break

    tracks = []
    seen = {source_id}
    for q in queries:
        try:
            results = VideosSearch(q, limit=limit)
            data = await results.next()
            for item in data.get("result", []):
                vid = item.get("id")
                if not vid or vid in seen:
                    continue
                cand_title = item.get("title") or ""
                if title and is_same_song(title, cand_title):
                    continue
                if any(is_same_song(cand_title, tr.get("title", "")) for tr in tracks):
                    continue
                seen.add(vid)
                tracks.append({
                    "video_id": vid,
                    "title": cand_title,
                    "duration": time_to_seconds(item.get("duration") or 0),
                })
        except Exception:
            continue
        if len(tracks) >= 20:
            break

    return tracks


async def get_autoplay(video_id, timeout=25, retries=3, seed_id=None, source_title=None):
    fetcher = YouTubeAutoplayFetcher(timeout=min(15.0, timeout))
    tracks = []
    seen = {video_id} if video_id else set()
    if seed_id:
        seen.add(seed_id)

    source = video_id or seed_id
    if not source_title and source:
        try:
            source_title = await asyncio.wait_for(
                YouTube.title(source, videoid=True), timeout=4
            )
        except Exception:
            source_title = ""

    source_meta = _extract_music_meta(source_title) if source_title else {"song": "", "artist": "", "keywords": []}

    # 1. Primary: Official YouTube Mix / Radio (RD{video_id})
    if video_id:
        try:
            mix_tracks = await fetcher.fetch_mix_and_related(video_id)
            if mix_tracks:
                for t in mix_tracks:
                    vid = t.get("video_id")
                    title = t.get("title", "")
                    dur = t.get("duration", 0)
                    if not vid or vid in seen:
                        continue
                    if dur and (dur < 60 or dur > 720):
                        continue
                    t_lower = title.lower()
                    if any(term in t_lower for term in _EXCLUDE_TERMS):
                        continue
                    if source_title and is_same_song(source_title, title):
                        continue
                    if any(is_same_song(title, tr.get("title", "")) for tr in tracks):
                        continue
                    seen.add(vid)
                    tracks.append(t)
        except Exception:
            pass

    # 2. Secondary: YouTube Watch Next / Up Next sidebar
    if len(tracks) < 10 and video_id:
        try:
            simple_tracks = await fetcher.fetch_simple_related(video_id)
            if simple_tracks:
                for t in simple_tracks:
                    vid = t.get("video_id")
                    title = t.get("title", "")
                    dur = t.get("duration", 0)
                    if not vid or vid in seen:
                        continue
                    if dur and (dur < 60 or dur > 720):
                        continue
                    t_lower = title.lower()
                    if any(term in t_lower for term in _EXCLUDE_TERMS):
                        continue
                    if source_title and is_same_song(source_title, title):
                        continue
                    if any(is_same_song(title, tr.get("title", "")) for tr in tracks):
                        continue
                    seen.add(vid)
                    tracks.append(t)
        except Exception:
            pass

    # 3. Tertiary fallback: Only if YouTube Mix returned fewer than 5 tracks
    if len(tracks) < 5 and (source_title or source_meta.get("artist")):
        try:
            search_tracks = await _search_related(source_title, source, source_meta)
            if search_tracks:
                for t in search_tracks:
                    vid = t.get("video_id")
                    title = t.get("title", "")
                    dur = t.get("duration", 0)
                    if not vid or vid in seen:
                        continue
                    if dur and (dur < 60 or dur > 720):
                        continue
                    t_lower = title.lower()
                    if any(term in t_lower for term in _EXCLUDE_TERMS):
                        continue
                    if source_title and is_same_song(source_title, title):
                        continue
                    if any(is_same_song(title, tr.get("title", "")) for tr in tracks):
                        continue
                    seen.add(vid)
                    tracks.append(t)
        except Exception:
            pass

    return tracks


def _clean(chat_id, entry, tracks):
    out = []
    seen = {entry["source_id"]} | entry["failed"]
    src_title = entry.get("source_title") or ""
    for track in tracks or []:
        video_id = track.get("video_id")
        title = track.get("title") or ""
        duration = track.get("duration") or 0
        if not video_id or video_id in seen:
            continue
        if duration and (duration < 45 or duration > 900):
            continue
        t_lower = title.lower()
        if any(w in t_lower for w in _UNWANTED_WORDS):
            continue
        if src_title and is_same_song(src_title, title):
            continue
        if was_recently_played(chat_id, video_id, title):
            continue
        if any(is_same_song(title, t.get("title")) for t in out):
            continue
        seen.add(video_id)
        out.append(track)
    return out


async def _download(next_id, video, timeout):
    task = asyncio.ensure_future(
        YouTube.download(next_id, None, video=video, videoid=True)
    )
    try:
        return await asyncio.wait_for(asyncio.shield(task), timeout)
    except Exception:
        return None, False


async def _pick(chat_id, entry, video, timeout):
    src_title = entry.get("source_title") or ""
    while _cache.get(chat_id) is entry and entry["tracks"]:
        track = entry["tracks"].pop(0)
        next_id = track.get("video_id")
        title = track.get("title") or ""
        if not next_id or was_recently_played(chat_id, next_id, title):
            continue
        if src_title and is_same_song(src_title, title):
            continue
        entry["inflight"] = next_id
        thumb = asyncio.ensure_future(get_thumb(next_id, title=title))
        file_path, direct = await _download(next_id, video, timeout)
        entry["inflight"] = None
        if not file_path or (not is_external_path(file_path) and not os.path.exists(file_path)):
            entry["failed"].add(next_id)
            continue
        title = (title or "Autoplay Track").title()
        duration_min = seconds_to_min(track.get("duration") or 0)
        img = await thumb
        record_played(chat_id, next_id, title)
        return next_id, title, duration_min, file_path, direct, img
    return None


async def _fetch_tracks(chat_id, entry):
    try:
        fresh = await get_autoplay(
            entry["source_id"],
            timeout=API_TIMEOUT,
            retries=API_RETRIES,
            seed_id=get_seed(chat_id),
            source_title=entry.get("source_title") or "",
        )
    except Exception:
        fresh = []
    tracks = _clean(chat_id, entry, fresh)
    if not tracks:
        tracks = _clean(chat_id, entry, entry["carry"])
    entry["tracks"] = tracks


async def _prefetch(chat_id, entry):
    try:
        await _fetch_tracks(chat_id, entry)
        if _cache.get(chat_id) is not entry:
            return
        picked = await _pick(chat_id, entry, entry["video"], DOWNLOAD_TIMEOUT)
    except Exception:
        picked = None
    if picked and _cache.get(chat_id) is not entry:
        _release_file(picked[3])
        picked = None
    entry["ready"] = picked


def _is_youtube_id(value):
    return bool(value) and bool(_ID_RE.match(str(value)))


async def schedule_prefetch(chat_id, playing):
    if not playing or len(playing) != 1:
        return
    item = playing[0]
    if item.get("played", 0) < PREFETCH_AFTER:
        return
    source_id = item.get("vidid")
    if not _is_youtube_id(source_id):
        return
    queued = str(item.get("file"))
    if queued.startswith("live_") or queued == "index_url":
        return
    entry = _cache.get(chat_id)
    if entry and entry["source_id"] == source_id:
        return
    if not await is_autoplay(chat_id):
        return
    carry = list(entry["tracks"]) if entry else []
    if entry:
        _discard_entry(entry)
    video = str(item.get("streamtype")) == "video"
    source_title = item.get("title") or ""
    fresh = _new_entry(source_id, carry, video, source_title=source_title)
    _cache[chat_id] = fresh
    fresh["task"] = asyncio.ensure_future(_prefetch(chat_id, fresh))


async def try_autoplay(chat_id, popped) -> bool:
    if not popped:
        return False

    if not await is_autoplay(chat_id):
        return False

    source_id = popped.get("vidid")
    if not source_id or source_id in ("telegram", "soundcloud"):
        return False

    source_title = popped.get("title") or ""
    record_played(chat_id, source_id, source_title)
    original_chat_id = popped.get("chat_id") or chat_id
    if original_chat_id != chat_id:
        record_played(original_chat_id, source_id, source_title)
    video = str(popped.get("streamtype")) == "video"

    fetching_msg = None
    try:
        fetching_msg = await anu.send_message(
            original_chat_id, "» <b>ᴀᴜᴛᴏᴩʟᴀʏ ғᴇᴛᴄʜɪɴɢ ɴᴇxᴛ sᴏɴɢ...</b>"
        )
    except Exception:
        fetching_msg = None

    entry = _cache.get(chat_id)
    picked = None
    leftover = []
    failed = set()

    if entry and entry["source_id"] == source_id:
        task = entry.get("task")
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), READY_WAIT)
            except Exception:
                pass
        picked = entry.get("ready")
        entry["ready"] = None
        if picked and not os.path.exists(picked[3]):
            picked = None
        leftover = list(entry["tracks"])
        failed = set(entry["failed"])
        if entry.get("inflight"):
            failed.add(entry["inflight"])
    elif entry:
        _discard_entry(entry)
        leftover = list(entry["tracks"])

    if not picked:
        same_source = bool(entry) and entry["source_id"] == source_id
        entry = _new_entry(source_id, leftover, video, failed, source_title=source_title)
        _cache[chat_id] = entry
        if same_source:
            entry["tracks"] = _clean(chat_id, entry, leftover)
        if not entry["tracks"]:
            await _fetch_tracks(chat_id, entry)
        picked = await _pick(chat_id, entry, video, FALLBACK_TIMEOUT)

    if not picked:
        if fetching_msg:
            try:
                await fetching_msg.delete()
            except Exception:
                pass
        return False

    next_id, title, duration_min, file_path, direct, img = picked

    from KanhaMusic.core.call import Kanha

    try:
        await Kanha.skip_stream(chat_id, file_path, video=video)
    except Exception:
        if fetching_msg:
            try:
                await fetching_msg.delete()
            except Exception:
                pass
        return False

    if fetching_msg:
        try:
            await fetching_msg.delete()
        except Exception:
            pass

    record_played(chat_id, next_id, title)
    if original_chat_id != chat_id:
        record_played(original_chat_id, next_id, title)

    from KanhaMusic.utils.stream.seed import set_seed
    set_seed(chat_id, next_id)

    await put_queue(
        chat_id,
        original_chat_id,
        file_path if direct else f"vid_{next_id}",
        title,
        duration_min,
        "Autoplay",
        next_id,
        anu.id,
        "video" if video else "audio",
    )

    language = await get_lang(original_chat_id)
    _ = get_string(language)

    run = await send_now_playing_rich(
        anu,
        chat_id,
        original_chat_id,
        img,
        _["stream_1"].format(
            f"https://www.youtube.com/watch?v={next_id}",
            title[:23],
            duration_min,
            "Autoplay",
        ),
    )
    if db.get(chat_id):
        db[chat_id][0]["mystic"] = run
        db[chat_id][0]["markup"] = "stream"
    await autoplay_logs(
        original_chat_id,
        title,
        next_id,
        popped.get("title"),
        video,
    )
    return True
