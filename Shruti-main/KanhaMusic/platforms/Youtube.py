import asyncio
import os
import re
import uuid
import logging
from urllib.parse import quote
from typing import Union
import yt_dlp
from pyrogram.enums import MessageEntityType
from pyrogram.types import Message
from py_yt import VideosSearch, Playlist
import aiohttp
import httpx
import config

logger = logging.getLogger(__name__)

API_URL = os.environ.get("API_URL", "https://api.riteshyt.in")
API_KEY = os.environ.get("API_KEY", "riteshfree7a13156394b9c397822c0006")

DOWNLOAD_DIR = "downloads"


def time_to_seconds(time):
    stringt = str(time)
    return sum(int(x) * 60 ** i for i, x in enumerate(reversed(stringt.split(":"))))


def _extract_id(link: str) -> str:
    if "v=" in link:
        return link.split("v=")[-1].split("&")[0]
    if "youtu.be/" in link:
        return link.split("youtu.be/")[-1].split("?")[0].split("&")[0]
    return link


def _yt_dlp_metadata(link: str, limit: int = 1):
    """Return normalized YouTube metadata using yt-dlp as a resilient fallback."""
    target = link if re.search(r"(youtube\.com|youtu\.be)/", link, re.I) else f"ytsearch{limit}:{link}"
    options = {"quiet": True, "no_warnings": True, "skip_download": True, "extract_flat": False}
    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(target, download=False)
    entries = info.get("entries") if info else None
    if entries is not None:
        return [entry for entry in entries if entry][:limit]
    return [info] if info else []


async def _video_results(link: str, limit: int = 1):
    """Try py-yt-search first, then yt-dlp without blocking the event loop."""
    try:
        search = VideosSearch(link, limit=limit)
        payload = await search.next()
        results = (payload or {}).get("result") or []
        if results:
            return results
    except Exception:
        pass

    try:
        raw_items = await asyncio.to_thread(_yt_dlp_metadata, link, limit)
        normalized = []
        for item in raw_items:
            video_id = item.get("id")
            if not video_id:
                continue
            duration = item.get("duration_string")
            if not duration and item.get("duration") is not None:
                seconds = int(item["duration"])
                hours, remainder = divmod(seconds, 3600)
                minutes, secs = divmod(remainder, 60)
                duration = f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"
            thumbnail = item.get("thumbnail")
            if not thumbnail:
                thumbs = item.get("thumbnails") or []
                thumbnail = next((t.get("url") for t in reversed(thumbs) if t.get("url")), None)
            normalized.append({
                "title": item.get("title") or "Unknown title",
                "duration": duration or "0:00",
                "id": video_id,
                "link": item.get("webpage_url") or f"https://www.youtube.com/watch?v={video_id}",
                "thumbnails": [{"url": thumbnail}] if thumbnail else [],
            })
        return normalized
    except Exception:
        return []


async def _download_response(session, url: str, destination: str, timeout: int, headers=None):
    """Stream a provider's media URL to disk and validate the result."""
    async with session.get(
        url,
        headers=headers,
        timeout=aiohttp.ClientTimeout(total=timeout),
        allow_redirects=True,
    ) as response:
        if response.status != 200:
            raise RuntimeError(f"media response HTTP {response.status}")
        content_type = response.headers.get("Content-Type", "").lower()
        if "json" in content_type:
            payload = await response.json(content_type=None)
            raise RuntimeError(f"provider returned JSON instead of media: {payload.get('error') or payload.get('message') or 'unknown response'}")
        with open(destination, "wb") as output:
            async for chunk in response.content.iter_chunked(131072):
                output.write(chunk)
    if not os.path.isfile(destination) or os.path.getsize(destination) <= 10000:
        raise RuntimeError("downloaded media is empty or too small")
    return destination


async def _provider_inflex(session, query: str, destination: str, dl_type: str, timeout: int):
    base = (getattr(config, "INFLEX_API_URL", "") or "").rstrip("/")
    key = getattr(config, "INFLEX_API_KEY", "") or ""
    if not base or not key:
        raise RuntimeError("Inflex API is not configured")
    # Inflex's published contract is POST /download with X-API-KEY and JSON {url,type}.
    async with session.post(
        f"{base}/download",
        json={"url": query, "type": dl_type},
        headers={"X-API-KEY": key},
        timeout=aiohttp.ClientTimeout(total=timeout),
    ) as response:
        if response.status != 200:
            raise RuntimeError(f"Inflex API HTTP {response.status}")
        data = await response.json(content_type=None)
    if data.get("status") not in (None, "success"):
        raise RuntimeError(data.get("message") or data.get("error") or "Inflex API reported failure")
    media_url = data.get("stream_url") or data.get("download_url") or data.get("url")
    if not media_url:
        raise RuntimeError("Inflex API response has no media URL")
    return await _download_response(session, media_url, destination, timeout)


async def _provider_ritesh(session, query: str, destination: str, dl_type: str, timeout: int):
    base = (getattr(config, "RITESH_API_URL", None) or getattr(config, "API_URL", "") or "").rstrip("/")
    key = getattr(config, "RITESH_API_KEY", None) or getattr(config, "API_KEY", "") or ""
    if not base or not key:
        raise RuntimeError("Ritesh API is not configured")
    async with session.get(
        f"{base}/download",
        params={"query": query, "dl_type": dl_type, "api_key": key},
        timeout=aiohttp.ClientTimeout(total=timeout),
    ) as response:
        if response.status != 200:
            raise RuntimeError(f"Ritesh API HTTP {response.status}")
        content_type = response.headers.get("Content-Type", "").lower()
        if "json" not in content_type:
            with open(destination, "wb") as output:
                async for chunk in response.content.iter_chunked(131072):
                    output.write(chunk)
        else:
            data = await response.json(content_type=None)
            media_url = (
                data.get("url") or data.get("download_url") or data.get("link")
                or (data.get("data") or {}).get("url")
            )
            if not media_url:
                raise RuntimeError(data.get("message") or data.get("error") or "Ritesh API response has no media URL")
            return await _download_response(session, media_url, destination, timeout)
    if not os.path.isfile(destination) or os.path.getsize(destination) <= 10000:
        raise RuntimeError("Ritesh media response is empty or too small")
    return destination


async def _provider_nub(session, query: str, destination: str, dl_type: str, timeout: int):
    base = (getattr(config, "YTUBE_API_BASE_URL", None) or getattr(config, "NUB_YT_API_BASE_URL", "") or "").rstrip("/")
    token = getattr(config, "YTUBE_API_TOKEN", None) or getattr(config, "YT_API_TOKEN", "") or ""
    if not base or not token:
        raise RuntimeError("NUB API URL/token is not configured")
    # NUB's public API exposes an authenticated stream redirect, not a file-download JSON route.
    await _download_response(
        session,
        f"{base}/stream/redirect?q={quote(query, safe='')}&mode={dl_type}",
        destination,
        timeout,
        headers={"Authorization": f"Bearer {token}"},
    )
    return destination


def _yt_dlp_download(link: str, video_id: str, dl_type: str, ext: str):
    """Last-resort direct extraction; run in a worker thread, never on the event loop."""
    os.makedirs(DOWNLOAD_DIR, exist_ok=True)
    output_template = os.path.join(DOWNLOAD_DIR, f"{video_id}.%(ext)s")
    options = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "outtmpl": output_template,
        "retries": 2,
        "fragment_retries": 2,
        "socket_timeout": 30,
    }
    if dl_type == "audio":
        options.update({
            "format": "bestaudio/best",
            "postprocessors": [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "192",
            }],
        })
        expected = os.path.join(DOWNLOAD_DIR, f"{video_id}.mp3")
    else:
        options.update({
            "format": "best[ext=mp4]/best",
            "merge_output_format": "mp4",
        })
        expected = os.path.join(DOWNLOAD_DIR, f"{video_id}.mp4")
    with yt_dlp.YoutubeDL(options) as ydl:
        ydl.download([link])
    if os.path.isfile(expected) and os.path.getsize(expected) > 10000:
        return expected
    # Some extractors choose a different final extension; return the largest valid file for this ID.
    candidates = [
        os.path.join(DOWNLOAD_DIR, name)
        for name in os.listdir(DOWNLOAD_DIR)
        if name.startswith(f"{video_id}.") and not name.endswith((".part", ".ytdl"))
    ]
    candidates = [p for p in candidates if os.path.isfile(p) and os.path.getsize(p) > 10000]
    return max(candidates, key=os.path.getsize) if candidates else None


async def _api_download(link: str, dl_type: str, ext: str, timeout: int):
    video_id = _extract_id(link)
    if not video_id or len(video_id) < 3:
        return None

    os.makedirs(DOWNLOAD_DIR, exist_ok=True)
    file_path = os.path.join(DOWNLOAD_DIR, f"{video_id}.{ext}")
    if os.path.exists(file_path) and os.path.getsize(file_path) > 10000:
        return file_path

    query = f"https://www.youtube.com/watch?v={video_id}"
    providers = (
        ("Inflex", _provider_inflex),
        ("Ritesh", _provider_ritesh),
        ("NUB", _provider_nub),
    )
    async with aiohttp.ClientSession() as session:
        for provider_name, provider in providers:
            temp_path = f"{file_path}.{uuid.uuid4().hex}.part"
            try:
                await provider(session, query, temp_path, dl_type, timeout)
                os.replace(temp_path, file_path)
                logger.info("YouTube %s download succeeded via %s", dl_type, provider_name)
                return file_path
            except Exception as exc:
                logger.warning("YouTube %s provider %s failed: %s", dl_type, provider_name, exc)
                try:
                    if os.path.exists(temp_path):
                        os.remove(temp_path)
                except OSError:
                    pass

    try:
        result = await asyncio.wait_for(
            asyncio.to_thread(_yt_dlp_download, query, video_id, dl_type, ext),
            timeout=timeout,
        )
        if result:
            # Keep yt-dlp's actual extension (e.g. webm) rather than renaming
            # a container and leaving the file with a misleading .mp4 suffix.
            logger.info("YouTube %s download succeeded via direct yt-dlp fallback", dl_type)
            return result
        logger.error("YouTube %s direct yt-dlp fallback returned no file", dl_type)
    except Exception as exc:
        logger.exception("YouTube %s direct yt-dlp fallback failed: %s", dl_type, exc)
    return None

async def download_song(link: str) -> str:
    return await _api_download(link, "audio", "mp3", 300)


async def download_video(link: str) -> str:
    return await _api_download(link, "video", "mp4", 600)


class YouTubeAPI:
    def __init__(self):
        self.base = "https://www.youtube.com/watch?v="
        self.regex = r"(?:youtube\.com|youtu\.be)"
        self.status = "https://www.youtube.com/oembed?url="
        self.listbase = "https://youtube.com/playlist?list="
        self.reg = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")

    async def exists(self, link: str, videoid: Union[bool, str] = None):
        if videoid:
            link = self.base + link
        return bool(re.search(self.regex, link))

    async def url(self, message_1: Message) -> Union[str, None]:
        """Extract YouTube URLs from command text, captions, replies and text links."""
        messages = [message_1]
        if message_1.reply_to_message:
            messages.append(message_1.reply_to_message)

        for message in messages:
            text_value = message.text or message.caption or ""
            entities = message.entities or message.caption_entities or []
            for entity in entities:
                if entity.type == MessageEntityType.TEXT_LINK and getattr(entity, "url", None):
                    candidate = entity.url
                elif entity.type == MessageEntityType.URL:
                    candidate = text_value[entity.offset: entity.offset + entity.length]
                else:
                    continue
                if re.search(r"(?:youtube\.com|youtu\.be)/", candidate, re.I):
                    return candidate.rstrip(".,!?)]}")

            # Telegram may omit URL entities in edited/forwarded command messages.
            match = re.search(
                r"https?://(?:www\.)?(?:youtube\.com|youtu\.be)/[^\s<>]+",
                text_value,
                re.I,
            )
            if match:
                return match.group(0).rstrip(".,!?)]}")
        return None

    async def details(self, link: str, videoid: Union[bool, str] = None):
        if videoid:
            link = self.base + link
        results = await _video_results(link, 1)
        if not results:
            raise ValueError("No YouTube metadata found")
        result = results[0]
        duration_min = result.get("duration") or "0:00"
        thumbnails = result.get("thumbnails") or []
        thumbnail = (thumbnails[0].get("url") or "").split("?")[0] if thumbnails else ""
        vidid = result.get("id")
        if not vidid:
            raise ValueError("YouTube result has no video ID")
        duration_sec = int(time_to_seconds(duration_min)) if duration_min else 0
        return result.get("title") or "Unknown title", duration_min, duration_sec, thumbnail, vidid

    async def title(self, link: str, videoid: Union[bool, str] = None):
        data = await self.details(link, videoid)
        return data[0]

    async def duration(self, link: str, videoid: Union[bool, str] = None):
        data = await self.details(link, videoid)
        return data[1]

    async def thumbnail(self, link: str, videoid: Union[bool, str] = None):
        data = await self.details(link, videoid)
        return data[3]

    async def video(self, link: str, videoid: Union[bool, str] = None):
        if videoid:
            link = self.base + link
        if "&" in link:
            link = link.split("&")[0]
        try:
            downloaded_file = await download_video(link)
            if downloaded_file:
                return 1, downloaded_file
            return 0, "Video download failed"
        except Exception as e:
            return 0, f"Video download error: {e}"

    async def playlist(self, link, limit, user_id, videoid: Union[bool, str] = None):
        if videoid:
            link = self.listbase + link
        if "&" in link:
            link = link.split("&")[0]
        try:
            plist = await Playlist.get(link)
        except Exception:
            return []
        videos = plist.get("videos") or []
        ids = []
        for data in videos[:limit]:
            if not data:
                continue
            vid = data.get("id")
            if not vid:
                continue
            ids.append(vid)
        return ids

    async def track(self, link: str, videoid: Union[bool, str] = None):
        if videoid:
            link = self.base + link
        results = await _video_results(link, 1)
        if not results:
            raise ValueError("No YouTube track metadata found")
        result = results[0]
        vidid = result.get("id")
        if not vidid:
            raise ValueError("YouTube result has no video ID")
        thumbnails = result.get("thumbnails") or []
        thumbnail = (thumbnails[0].get("url") or "").split("?")[0] if thumbnails else ""
        yturl = result.get("link") or f"https://www.youtube.com/watch?v={vidid}"
        track_details = {
            "title": result.get("title") or "Unknown title",
            "link": yturl,
            "vidid": vidid,
            "duration_min": result.get("duration") or "0:00",
            "thumb": thumbnail,
        }
        return track_details, vidid

    async def formats(self, link: str, videoid: Union[bool, str] = None):
        if videoid:
            link = self.base + link
        if "&" in link:
            link = link.split("&")[0]
        ytdl_opts = {"quiet": True}
        ydl = yt_dlp.YoutubeDL(ytdl_opts)
        with ydl:
            formats_available = []
            r = ydl.extract_info(link, download=False)
            for format in r["formats"]:
                try:
                    if "dash" not in str(format["format"]).lower():
                        formats_available.append(
                            {
                                "format": format["format"],
                                "filesize": format.get("filesize"),
                                "format_id": format["format_id"],
                                "ext": format["ext"],
                                "format_note": format["format_note"],
                                "yturl": link,
                            }
                        )
                except Exception:
                    continue
        return formats_available, link

    async def slider(self, link: str, query_type: int, videoid: Union[bool, str] = None):
        if videoid:
            link = self.base + link
        results = await _video_results(link, 10)
        if not results or query_type < 0 or query_type >= len(results):
            raise ValueError("No YouTube search results available")
        result = results[query_type]
        thumbnails = result.get("thumbnails") or []
        thumbnail = (thumbnails[0].get("url") or "").split("?")[0] if thumbnails else ""
        return result.get("title") or "Unknown title", result.get("duration") or "0:00", thumbnail, result.get("id")

    async def download(
        self,
        link: str,
        mystic,
        video: Union[bool, str] = None,
        videoid: Union[bool, str] = None,
        songaudio: Union[bool, str] = None,
        songvideo: Union[bool, str] = None,
        format_id: Union[bool, str] = None,
        title: Union[bool, str] = None,
    ) -> str:
        if videoid:
            link = self.base + link
        try:
            if video:
                downloaded_file = await download_video(link)
            else:
                downloaded_file = await download_song(link)
            if downloaded_file:
                return downloaded_file, True
            return None, False
        except Exception:
            return None, False


YouTube = YouTubeAPI()


_http_client = None


def get_http_client() -> httpx.AsyncClient:
    global _http_client
    if _http_client is None or _http_client.is_closed:
        _http_client = httpx.AsyncClient(http2=True, timeout=10.0, follow_redirects=True)
    return _http_client


def is_external_path(path) -> bool:
    # Queue entries can be remote stream URLs instead of files on disk.
    return isinstance(path, str) and path.startswith(("http://", "https://"))
