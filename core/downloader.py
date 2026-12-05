from __future__ import annotations

import asyncio
import html
import http.cookiejar
import json
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

import yt_dlp

from core.system import (
    cleanup_temp_cookie_file,
    ensure_output_dir,
    prepare_cookie_opts,
    release_reserved_path,
    reserve_unique_filepath,
    resolve_ffmpeg_binaries,
    sanitize_filename,
)

VIDEO_TIERS = [
    {"id": "2160", "height": 2160, "label": "2160p", "badge": "4K"},
    {"id": "1080", "height": 1080, "label": "1080p", "badge": "FHD"},
    {"id": "720", "height": 720, "label": "720p", "badge": "HD"},
    {"id": "480", "height": 480, "label": "480p", "badge": "SD"},
]

AUDIO_TIERS = [
    {"id": "mp3_320", "codec": "mp3", "bitrate": "320", "label": "MP3", "badge": "320kbps"},
    {"id": "m4a", "codec": "m4a", "bitrate": "256", "label": "M4A", "badge": "AAC"},
    {"id": "wav", "codec": "wav", "bitrate": "0", "label": "WAV", "badge": "Lossless"},
    {"id": "flac", "codec": "flac", "bitrate": "0", "label": "FLAC", "badge": "Lossless"},
]

AUDIO_TIER_MAP = {t["id"]: t for t in AUDIO_TIERS}
VIDEO_HEIGHTS = {t["id"]: t["height"] for t in VIDEO_TIERS}

_YOUTUBE_CLIENT_FALLBACKS: list[Optional[dict[str, Any]]] = [
    None,
    {"youtube": {"player_client": ["tv_embedded", "web_creator"]}},
    {"youtube": {"player_client": ["android", "web"]}},
    {"youtube": {"player_client": ["ios", "web"]}},
    {"youtube": {"player_client": ["mweb", "web"]}},
]

_DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    )
}

_SPOTIFY_RE = re.compile(
    r"^https?://open\.spotify\.com/(?:intl-[a-z-]+/)?(track|album|playlist)/([A-Za-z0-9]+)",
    re.IGNORECASE,
)
_GDRIVE_FILE_RE = re.compile(
    r"https?://(?:drive|docs)\.google\.com/(?:file/d/|open\?[^#]*\bid=|uc\?[^#]*\bid=)([A-Za-z0-9_-]{10,})",
    re.IGNORECASE,
)


class DownloadCancelledError(Exception):
    """Raised inside yt-dlp hooks or streams when the user cancels an active task."""


def _is_youtube_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(
        domain in host
        for domain in ("youtube.com", "youtu.be", "youtube-nocookie.com")
    )


def _extract_domain(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return host or "web"


def _format_duration(seconds: Any) -> str:
    if seconds is None:
        return "Live"
    try:
        total = int(float(seconds))
    except (TypeError, ValueError):
        return "--:--"
    if total <= 0:
        return "Live"
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _format_speed(bps: Optional[float]) -> str:
    if not bps or bps <= 0:
        return "--"
    mbps = bps / (1024 * 1024)
    if mbps >= 1.0:
        return f"{mbps:.1f} MB/s"
    kbps = bps / 1024
    return f"{kbps:.0f} KB/s"


def _format_eta(seconds: Any) -> str:
    if seconds is None:
        return "--"
    try:
        total = int(float(seconds))
    except (TypeError, ValueError):
        return "--"
    if total < 0:
        return "--"
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _clean_error_message(raw: str, cookie_source: Optional[str] = None) -> str:
    msg = (raw or "Unknown error").strip()
    lower = msg.lower()

    if (
        "could not copy chrome cookie database" in lower
        or "could not copy edge cookie database" in lower
        or "dpapi" in lower
        or ("permissionerror" in lower and "cookie" in lower)
        or "app-bound" in lower
    ):
        browser = (cookie_source or "browser").capitalize()
        return (
            f"Unable to unlock {browser} cookies directly while the browser is running. "
            "Drag & drop a cookies.txt file onto Relay (or close the browser and retry)."
        )
    if "sign in to confirm" in lower or ("bot" in lower and "confirm" in lower):
        return (
            "Site requested sign-in / anti-bot verification. "
            "Select Browser Cookies or drag & drop a cookies.txt file onto Relay."
        )
    if "private video" in lower or "members-only" in lower or "join this channel" in lower:
        return (
            "This video is restricted / members-only. "
            "Load an authenticated cookies.txt (drag & drop onto Relay) or select Browser Cookies."
        )
    if "unsupported url" in lower:
        return "Unsupported or invalid media URL."

    if msg.startswith("ERROR:"):
        msg = msg[6:].strip()
    if len(msg) > 260:
        msg = msg[:257] + "..."
    return msg


def _should_retry_client(error_msg: str) -> bool:
    lower = error_msg.lower()
    non_retryable = (
        "unsupported url",
        "this video has been removed",
        "could not copy",
        "cookies.txt",
        "dpapi",
        "app-bound",
        "ffmpeg",
    )
    return not any(token in lower for token in non_retryable)


def _pick_best_thumbnail(info: dict[str, Any]) -> Optional[str]:
    thumb = info.get("thumbnail")
    if thumb:
        return str(thumb)
    thumbs = info.get("thumbnails") or []
    if thumbs:
        best = max(
            thumbs,
            key=lambda t: (t.get("width") or 0) * (t.get("height") or 0),
        )
        return best.get("url")
    return None


def _http_get_text(url: str, timeout: int = 12) -> str:
    req = urllib.request.Request(url, headers=dict(_DEFAULT_HEADERS))
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _http_get_bytes(url: str, timeout: int = 12, max_bytes: int = 10 * 1024 * 1024) -> tuple[bytes, str]:
    req = urllib.request.Request(url, headers=dict(_DEFAULT_HEADERS))
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        ctype = resp.headers.get("Content-Type", "image/jpeg").split(";")[0].strip()
        data = resp.read(max_bytes)
        return data, ctype


def _resolve_redirect_url(url: str, timeout: int = 10) -> str:
    req = urllib.request.Request(url, headers=dict(_DEFAULT_HEADERS))
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.geturl()


def _parse_spotify_url(url: str) -> Optional[tuple[str, str]]:
    clean = url.strip()
    host = (urlparse(clean).hostname or "").lower()
    if host in ("spotify.link", "spotify.app.link"):
        try:
            clean = _resolve_redirect_url(clean)
        except Exception:
            return None
    m = _SPOTIFY_RE.match(clean)
    if not m:
        return None
    return m.group(1).lower(), m.group(2)


def _extract_spotify_cover(entity: dict[str, Any]) -> Optional[str]:
    sources = (entity.get("coverArt") or {}).get("sources") or []
    if not sources:
        visual = entity.get("visualIdentity") or {}
        sources = (visual.get("image") or [])
    if sources:
        best = max(sources, key=lambda s: (s.get("maxWidth") or s.get("width") or 0))
        return best.get("url")
    return None


def _fetch_spotify_metadata(kind: str, spotify_id: str) -> dict[str, Any]:
    canonical_url = f"https://open.spotify.com/{kind}/{spotify_id}"
    embed_url = f"https://open.spotify.com/embed/{kind}/{spotify_id}"

    entity: dict[str, Any] = {}
    html_text = ""
    try:
        html_text = _http_get_text(embed_url, timeout=14)
        next_match = re.search(
            r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>',
            html_text,
            re.DOTALL | re.IGNORECASE,
        )
        if next_match:
            data = json.loads(next_match.group(1))
            entity = (
                data.get("props", {})
                .get("pageProps", {})
                .get("state", {})
                .get("data", {})
                .get("entity", {})
            ) or {}
    except Exception:
        entity = {}

    oembed_data: dict[str, Any] = {}
    if not entity:
        try:
            oembed_raw = _http_get_text(
                f"https://open.spotify.com/oembed?url={urllib.parse.quote(canonical_url, safe='')}",
                timeout=10,
            )
            oembed_data = json.loads(oembed_raw)
        except Exception:
            oembed_data = {}

    if kind == "track":
        track_name = entity.get("name") or entity.get("title") or oembed_data.get("title")
        artists_list = [a.get("name") for a in (entity.get("artists") or []) if a.get("name")]
        artist_name = ", ".join(artists_list) or entity.get("subtitle") or ""
        album_name = (entity.get("albumOfTrack") or {}).get("name") or ""
        duration_ms = entity.get("duration")
        duration_sec = (float(duration_ms) / 1000.0) if duration_ms else None
        cover_url = _extract_spotify_cover(entity) or oembed_data.get("thumbnail_url")

        # Fallback to public page OpenGraph tags if embed didn't provide artist/title
        if not track_name or not artist_name:
            try:
                page_html = _http_get_text(canonical_url, timeout=12)
                if not track_name:
                    m_t = re.search(r'<meta property="og:title" content="([^"]+)"', page_html)
                    if m_t:
                        track_name = html.unescape(m_t.group(1))
                if not artist_name:
                    m_d = re.search(r'<meta property="og:description" content="([^"]+)"', page_html)
                    if m_d:
                        desc = html.unescape(m_d.group(1))
                        # Spotify og:description is typically "Artist · Song · Year"
                        parts = [p.strip() for p in desc.split("·") if p.strip()]
                        if parts:
                            artist_name = parts[0]
                if not cover_url:
                    m_i = re.search(r'<meta property="og:image" content="([^"]+)"', page_html)
                    if m_i:
                        cover_url = html.unescape(m_i.group(1))
            except Exception:
                pass

        if not track_name:
            raise RuntimeError("Could not resolve Spotify track metadata.")

        display_title = f"{artist_name} - {track_name}" if artist_name else track_name
        return {
            "kind": "track",
            "url": canonical_url,
            "track": track_name,
            "artist": artist_name or "Unknown Artist",
            "album": album_name or track_name,
            "title": display_title,
            "duration": duration_sec,
            "duration_str": _format_duration(duration_sec) if duration_sec else "--:--",
            "thumbnail": cover_url,
        }

    # Album or Playlist
    collection_title = entity.get("name") or entity.get("title") or oembed_data.get("title") or f"Spotify {kind.capitalize()}"
    owner_name = (
        entity.get("subtitle")
        or ", ".join(a.get("name") for a in (entity.get("artists") or []) if a.get("name"))
        or "Spotify"
    )
    cover_url = _extract_spotify_cover(entity) or oembed_data.get("thumbnail_url")
    raw_tracks = entity.get("trackList") or []

    tracks: list[dict[str, Any]] = []
    total_dur_sec = 0.0
    for item in raw_tracks:
        t_name = item.get("title") or item.get("name")
        if not t_name:
            continue
        t_artist = item.get("subtitle") or owner_name
        t_dur_ms = item.get("duration")
        t_dur_sec = (float(t_dur_ms) / 1000.0) if t_dur_ms else None
        if t_dur_sec:
            total_dur_sec += t_dur_sec
        uri = item.get("uri") or ""
        t_id = uri.split(":")[-1] if uri.startswith("spotify:track:") else ""
        t_url = f"https://open.spotify.com/track/{t_id}" if t_id else canonical_url
        tracks.append(
            {
                "track": t_name,
                "artist": t_artist,
                "album": collection_title if kind == "album" else "",
                "title": f"{t_artist} - {t_name}" if t_artist else t_name,
                "duration": t_dur_sec,
                "duration_str": _format_duration(t_dur_sec) if t_dur_sec else "--:--",
                "thumbnail": cover_url,
                "url": t_url,
            }
        )

    if not tracks:
        raise RuntimeError(f"Could not extract tracks from this Spotify {kind} (it may be private or empty).")

    return {
        "kind": kind,
        "url": canonical_url,
        "title": collection_title,
        "uploader": owner_name,
        "duration": total_dur_sec or None,
        "duration_str": _format_duration(total_dur_sec) if total_dur_sec else f"{len(tracks)} tracks",
        "thumbnail": cover_url,
        "tracks": tracks,
    }


def _embed_audio_metadata(
    filepath: Path,
    title: str,
    artist: str,
    album: str,
    cover_url: Optional[str],
) -> None:
    """Embed ID3 / MP4 / FLAC tags and cover artwork into downloaded audio."""
    cover_bytes: Optional[bytes] = None
    cover_mime = "image/jpeg"
    if cover_url:
        try:
            cover_bytes, cover_mime = _http_get_bytes(cover_url, timeout=12)
        except Exception:
            cover_bytes = None

    ext = filepath.suffix.lower()
    try:
        if ext == ".mp3":
            from mutagen.id3 import APIC, ID3, TALB, TIT2, TPE1, ID3NoHeaderError
            from mutagen.mp3 import MP3

            audio = MP3(str(filepath))
            if audio.tags is None:
                try:
                    audio.add_tags()
                except Exception:
                    pass
            tags = audio.tags if isinstance(audio.tags, ID3) else ID3()
            tags.add(TIT2(encoding=3, text=title))
            if artist:
                tags.add(TPE1(encoding=3, text=artist))
            if album:
                tags.add(TALB(encoding=3, text=album))
            if cover_bytes:
                tags.add(
                    APIC(
                        encoding=3,
                        mime=cover_mime,
                        type=3,
                        desc="Cover",
                        data=cover_bytes,
                    )
                )
            audio.tags = tags
            audio.save(v2_version=3)

        elif ext == ".m4a":
            from mutagen.mp4 import MP4, MP4Cover

            mp4 = MP4(str(filepath))
            mp4["\xa9nam"] = [title]
            if artist:
                mp4["\xa9ART"] = [artist]
            if album:
                mp4["\xa9alb"] = [album]
            if cover_bytes:
                fmt = MP4Cover.FORMAT_PNG if "png" in cover_mime.lower() else MP4Cover.FORMAT_JPEG
                mp4["covr"] = [MP4Cover(cover_bytes, imageformat=fmt)]
            mp4.save()

        elif ext == ".flac":
            from mutagen.flac import FLAC, Picture

            flac = FLAC(str(filepath))
            flac["title"] = title
            if artist:
                flac["artist"] = artist
            if album:
                flac["album"] = album
            if cover_bytes:
                pic = Picture()
                pic.type = 3
                pic.mime = cover_mime
                pic.desc = "Cover"
                pic.data = cover_bytes
                flac.clear_pictures()
                flac.add_picture(pic)
            flac.save()

        elif ext == ".wav":
            from mutagen.id3 import APIC, TALB, TIT2, TPE1
            from mutagen.wave import WAVE

            wav = WAVE(str(filepath))
            if wav.tags is None:
                wav.add_tags()
            wav.tags.add(TIT2(encoding=3, text=title))
            if artist:
                wav.tags.add(TPE1(encoding=3, text=artist))
            if album:
                wav.tags.add(TALB(encoding=3, text=album))
            if cover_bytes:
                wav.tags.add(
                    APIC(
                        encoding=3,
                        mime=cover_mime,
                        type=3,
                        desc="Cover",
                        data=cover_bytes,
                    )
                )
            wav.save()
    except Exception:
        # Never fail an already-completed audio download over optional tag embedding
        pass


def _extract_gdrive_id(url: str) -> Optional[str]:
    m = _GDRIVE_FILE_RE.search(url.strip())
    if m:
        return m.group(1)
    parsed = urlparse(url.strip())
    if (parsed.hostname or "").lower() in ("drive.google.com", "docs.google.com"):
        qs = parse_qs(parsed.query)
        if "id" in qs and qs["id"]:
            return qs["id"][0]
    return None


def _normalize_media_url(url: str) -> str:
    clean = url.strip()
    gdrive_id = _extract_gdrive_id(clean)
    if gdrive_id:
        return f"https://drive.google.com/file/d/{gdrive_id}/view"

    host = (urlparse(clean).hostname or "").lower()
    if host == "photos.app.goo.gl":
        try:
            return _resolve_redirect_url(clean)
        except Exception:
            return clean
    return clean


def _build_urllib_opener_with_cookies(cookiefile: Optional[str]) -> urllib.request.OpenerDirector:
    cj = http.cookiejar.MozillaCookieJar()
    if cookiefile and Path(cookiefile).is_file():
        try:
            cj.load(cookiefile, ignore_discard=True, ignore_expires=True)
        except Exception:
            pass
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))


def _resolve_gdrive_direct_stream(
    file_id: str,
    cookiefile: Optional[str] = None,
) -> tuple[urllib.request.OpenerDirector, Any, str]:
    """
    Resolve a direct Google Drive download response, handling virus-scan / large-file
    confirmation pages cleanly. Caller is responsible for closing the returned response.
    """
    opener = _build_urllib_opener_with_cookies(cookiefile)
    candidates = [
        f"https://drive.usercontent.google.com/download?id={file_id}&export=download&confirm=t",
        f"https://drive.google.com/uc?export=download&id={file_id}&confirm=t",
    ]

    for target in candidates:
        req = urllib.request.Request(target, headers=dict(_DEFAULT_HEADERS))
        resp = opener.open(req, timeout=20)
        ctype = (resp.headers.get("Content-Type") or "").lower()

        if "text/html" not in ctype:
            filename = _filename_from_headers(resp.headers, f"gdrive_{file_id}.mp4")
            return opener, resp, filename

        # Parse confirmation form or confirm token from HTML
        body = resp.read(512 * 1024).decode("utf-8", errors="replace")
        resp.close()

        form_action_m = re.search(r'<form[^>]+id="download-form"[^>]+action="([^"]+)"', body)
        inputs = dict(re.findall(r'<input[^>]+type="hidden"[^>]+name="([^"]+)"[^>]+value="([^"]*)"', body))
        if form_action_m:
            action = html.unescape(form_action_m.group(1))
            query = urllib.parse.urlencode(inputs)
            sep = "&" if "?" in action else "?"
            confirm_url = f"{action}{sep}{query}" if query else action
            req2 = urllib.request.Request(confirm_url, headers=dict(_DEFAULT_HEADERS))
            resp2 = opener.open(req2, timeout=20)
            ctype2 = (resp2.headers.get("Content-Type") or "").lower()
            if "text/html" not in ctype2:
                filename = _filename_from_headers(resp2.headers, f"gdrive_{file_id}.mp4")
                return opener, resp2, filename
            resp2.close()

        confirm_m = re.search(r"confirm=([0-9A-Za-z_]+)", body)
        if confirm_m:
            confirm_url = f"https://drive.google.com/uc?export=download&confirm={confirm_m.group(1)}&id={file_id}"
            req3 = urllib.request.Request(confirm_url, headers=dict(_DEFAULT_HEADERS))
            resp3 = opener.open(req3, timeout=20)
            ctype3 = (resp3.headers.get("Content-Type") or "").lower()
            if "text/html" not in ctype3:
                filename = _filename_from_headers(resp3.headers, f"gdrive_{file_id}.mp4")
                return opener, resp3, filename
            resp3.close()

    raise RuntimeError(
        "Google Drive file requires authentication or permission. "
        "Ensure sharing is enabled or load your Google cookies via cookies.txt."
    )


def _filename_from_headers(headers: Any, default_name: str) -> str:
    cd = headers.get("Content-Disposition") or ""
    m_star = re.search(r"filename\*=UTF-8''([^;\r\n]+)", cd, re.IGNORECASE)
    if m_star:
        return urllib.parse.unquote(m_star.group(1)).strip(' "\'')
    m_plain = re.search(r'filename="?([^";\r\n]+)"?', cd, re.IGNORECASE)
    if m_plain:
        return m_plain.group(1).strip(' "\'')
    return default_name


@dataclass
class DownloadTask:
    task_id: str
    url: str
    title: str
    mode: str
    quality: str
    format_label: str
    output_dir: Path
    cookie_source: str = "none"
    cookie_file: Optional[str] = None
    thumbnail: Optional[str] = None
    domain: str = "web"
    spotify_meta: Optional[dict[str, Any]] = None

    status: str = "queued"
    percent: float = 0.0
    speed: str = "--"
    eta: str = "--"
    filename: str = ""
    filepath: Optional[str] = None
    error: Optional[str] = None
    created_at: float = field(default_factory=time.time)

    cancel_requested: bool = False
    _subscribers: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = field(
        default_factory=list, repr=False
    )
    _last_emit_ts: float = 0.0
    _last_emit_percent: float = -1.0

    def to_payload(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "url": self.url,
            "title": self.title,
            "thumbnail": self.thumbnail,
            "domain": self.domain,
            "mode": self.mode,
            "quality": self.quality,
            "format_label": self.format_label,
            "status": self.status,
            "percent": round(float(self.percent), 1),
            "speed": self.speed,
            "eta": self.eta,
            "filename": self.filename,
            "filepath": self.filepath,
            "error": self.error,
        }

    def subscribe(self, loop: asyncio.AbstractEventLoop) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._subscribers.append((loop, queue))
        queue.put_nowait(self.to_payload())
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers = [(lp, q) for (lp, q) in self._subscribers if q is not queue]

    def emit(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force:
            if (now - self._last_emit_ts) < 0.08 and abs(self.percent - self._last_emit_percent) < 1.0:
                return
        self._last_emit_ts = now
        self._last_emit_percent = self.percent

        payload = self.to_payload()
        for loop, queue in list(self._subscribers):
            if not loop.is_closed():
                loop.call_soon_threadsafe(queue.put_nowait, payload)

    def is_terminal(self) -> bool:
        return self.status in ("completed", "failed", "cancelled")


class RelayDownloader:
    """ThreadPool-backed yt-dlp + Spotify + Google Drive download engine with SSE telemetry."""

    def __init__(self, max_concurrent_downloads: int = 3) -> None:
        self._info_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="relay-info")
        self._dl_executor = ThreadPoolExecutor(
            max_workers=max_concurrent_downloads, thread_name_prefix="relay-dl"
        )
        self._tasks: dict[str, DownloadTask] = {}
        self._output_dir: Path = ensure_output_dir()
        self._shutdown = False

    @property
    def output_dir(self) -> Path:
        return self._output_dir

    def set_output_dir(self, path: str | Path) -> Path:
        self._output_dir = ensure_output_dir(path)
        return self._output_dir

    def get_task(self, task_id: str) -> Optional[DownloadTask]:
        return self._tasks.get(task_id)

    def list_tasks(self) -> list[dict[str, Any]]:
        tasks = sorted(self._tasks.values(), key=lambda t: t.created_at, reverse=True)
        return [t.to_payload() for t in tasks]

    def remove_task(self, task_id: str) -> bool:
        task = self._tasks.get(task_id)
        if not task or not task.is_terminal():
            return False
        self._tasks.pop(task_id, None)
        return True

    async def inspect_url(
        self,
        url: str,
        cookie_source: Optional[str] = None,
        cookie_file: Optional[str] = None,
    ) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            self._info_executor,
            self._inspect_url_sync,
            url,
            cookie_source,
            cookie_file,
        )

    def _inspect_url_sync(
        self,
        url: str,
        cookie_source: Optional[str],
        cookie_file: Optional[str],
    ) -> dict[str, Any]:
        # 1. Check Spotify first
        spotify_parsed = _parse_spotify_url(url)
        if spotify_parsed:
            kind, sp_id = spotify_parsed
            sp_meta = _fetch_spotify_metadata(kind, sp_id)
            return self._serialize_spotify_info(sp_meta)

        # 2. Normalize Google Drive / Google Photos links
        normalized_url = _normalize_media_url(url)
        bins = resolve_ffmpeg_binaries()
        clients = _YOUTUBE_CLIENT_FALLBACKS if _is_youtube_url(normalized_url) else [None]
        last_error: Optional[str] = None

        cookie_opts, temp_cookie_path = prepare_cookie_opts(cookie_source, cookie_file)
        try:
            for client_args in clients:
                ydl_opts: dict[str, Any] = {
                    "quiet": True,
                    "no_warnings": True,
                    "skip_download": True,
                    "noplaylist": True,
                    "extract_flat": "in_playlist",
                    "socket_timeout": 20,
                    "retries": 3,
                    "geo_bypass": True,
                    "http_headers": dict(_DEFAULT_HEADERS),
                    **cookie_opts,
                }
                if bins.ytdlp_ffmpeg_location:
                    ydl_opts["ffmpeg_location"] = bins.ytdlp_ffmpeg_location
                if client_args:
                    ydl_opts["extractor_args"] = client_args

                try:
                    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                        info = ydl.extract_info(normalized_url, download=False)
                    if not info:
                        raise ValueError("No media information returned.")

                    if "entries" in info and not info.get("formats"):
                        entries = [e for e in (info.get("entries") or []) if e]
                        if not entries:
                            raise ValueError("Playlist or feed contains no playable entries.")
                        first = entries[0]
                        first_url = first.get("webpage_url") or first.get("url")
                        if first_url and first_url != normalized_url and not first.get("formats"):
                            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                                info = ydl.extract_info(first_url, download=False)
                        else:
                            info = first

                    return self._serialize_info(normalized_url, info)
                except ValueError:
                    raise
                except Exception as exc:
                    last_error = str(exc)
                    if not _should_retry_client(last_error):
                        break

            # 3. Google Drive direct stream fallback if yt-dlp failed on Drive link
            gdrive_id = _extract_gdrive_id(normalized_url)
            if gdrive_id:
                try:
                    _, resp, filename = _resolve_gdrive_direct_stream(
                        gdrive_id,
                        cookiefile=cookie_opts.get("cookiefile"),
                    )
                    content_len = resp.headers.get("Content-Length")
                    resp.close()
                    stem = Path(filename).stem or f"Google Drive Video ({gdrive_id[:8]})"
                    synthetic_info = {
                        "webpage_url": normalized_url,
                        "title": stem,
                        "uploader": "Google Drive",
                        "extractor_key": "GoogleDrive",
                        "duration": None,
                        "formats": [
                            {
                                "vcodec": "h264",
                                "acodec": "aac",
                                "height": 1080,
                                "filesize": int(content_len) if content_len and content_len.isdigit() else None,
                            }
                        ],
                    }
                    serialized = self._serialize_info(normalized_url, synthetic_info)
                    serialized["duration_str"] = "Direct"
                    return serialized
                except Exception as drive_exc:
                    last_error = str(drive_exc)

            raise RuntimeError(_clean_error_message(last_error or "Failed to inspect URL", cookie_source))
        finally:
            cleanup_temp_cookie_file(temp_cookie_path)

    def _serialize_spotify_info(self, sp_meta: dict[str, Any]) -> dict[str, Any]:
        audio_options = [
            {
                "id": t["id"],
                "label": t["label"],
                "badge": t["badge"],
                "available": True,
            }
            for t in AUDIO_TIERS
        ]
        video_options = [
            {
                "id": t["id"],
                "label": t["label"],
                "badge": t["badge"],
                "available": False,
                "estimated_bytes": None,
            }
            for t in VIDEO_TIERS
        ]

        kind = sp_meta["kind"]
        if kind == "track":
            return {
                "source_type": "spotify_track",
                "url": sp_meta["url"],
                "title": sp_meta["title"],
                "uploader": sp_meta["artist"],
                "album": sp_meta.get("album"),
                "domain": "open.spotify.com",
                "extractor": "Spotify",
                "duration": sp_meta.get("duration"),
                "duration_str": sp_meta.get("duration_str", "--:--"),
                "thumbnail": sp_meta.get("thumbnail"),
                "has_video": False,
                "max_height": 0,
                "recommended_mode": "audio",
                "recommended_quality": "mp3_320",
                "video_options": video_options,
                "audio_options": audio_options,
                "spotify_meta": sp_meta,
            }

        tracks = sp_meta.get("tracks") or []
        return {
            "source_type": f"spotify_{kind}",
            "url": sp_meta["url"],
            "title": sp_meta["title"],
            "uploader": sp_meta.get("uploader", "Spotify"),
            "domain": "open.spotify.com",
            "extractor": f"Spotify {kind.capitalize()}",
            "duration": sp_meta.get("duration"),
            "duration_str": f"{len(tracks)} tracks",
            "thumbnail": sp_meta.get("thumbnail"),
            "has_video": False,
            "max_height": 0,
            "recommended_mode": "audio",
            "recommended_quality": "mp3_320",
            "video_options": video_options,
            "audio_options": audio_options,
            "track_count": len(tracks),
            "tracks": tracks,
        }

    def _serialize_info(self, original_url: str, info: dict[str, Any]) -> dict[str, Any]:
        formats = info.get("formats") or []
        max_height = 0
        has_video = False
        best_audio_size = 0
        height_sizes: dict[int, int] = {}

        for fmt in formats:
            vcodec = fmt.get("vcodec")
            acodec = fmt.get("acodec")
            height = fmt.get("height") or 0
            size = fmt.get("filesize") or fmt.get("filesize_approx") or 0

            if vcodec not in (None, "none") or height > 0:
                has_video = True
                if height > max_height:
                    max_height = int(height)
                if height:
                    prev = height_sizes.get(int(height), 0)
                    if size > prev:
                        height_sizes[int(height)] = int(size)
            elif acodec not in (None, "none"):
                if size > best_audio_size:
                    best_audio_size = int(size)

        video_options: list[dict[str, Any]] = []
        for tier in VIDEO_TIERS:
            th = tier["height"]
            if not has_video and formats:
                available = False
            elif max_height > 0:
                available = max_height >= th or (th == 480)
            else:
                available = th <= 1080

            est_bytes = None
            if available and height_sizes:
                matching = [sz for h, sz in height_sizes.items() if h <= th]
                if matching:
                    est_bytes = max(matching) + best_audio_size

            video_options.append(
                {
                    "id": tier["id"],
                    "label": tier["label"],
                    "badge": tier["badge"],
                    "available": available,
                    "estimated_bytes": est_bytes,
                }
            )

        audio_options = [
            {
                "id": t["id"],
                "label": t["label"],
                "badge": t["badge"],
                "available": True,
            }
            for t in AUDIO_TIERS
        ]

        recommended_video = "1080"
        for cand in ("1080", "720", "2160", "480"):
            opt = next((o for o in video_options if o["id"] == cand), None)
            if opt and opt["available"]:
                recommended_video = cand
                break

        webpage_url = info.get("webpage_url") or original_url
        domain = _extract_domain(webpage_url)
        uploader = (
            info.get("uploader")
            or info.get("channel")
            or info.get("creator")
            or info.get("extractor_key")
            or domain
        )

        return {
            "source_type": "media",
            "url": webpage_url,
            "title": info.get("title") or "Untitled Media",
            "uploader": str(uploader),
            "domain": domain,
            "extractor": info.get("extractor_key") or domain,
            "duration": info.get("duration"),
            "duration_str": _format_duration(info.get("duration")),
            "thumbnail": _pick_best_thumbnail(info),
            "has_video": has_video or not formats,
            "max_height": max_height,
            "recommended_mode": "video" if (has_video or not formats) else "audio",
            "recommended_quality": recommended_video if (has_video or not formats) else "mp3_320",
            "video_options": video_options,
            "audio_options": audio_options,
        }

    def enqueue_download(
        self,
        url: str,
        mode: str = "video",
        quality: str = "1080",
        title: Optional[str] = None,
        thumbnail: Optional[str] = None,
        cookie_source: Optional[str] = None,
        cookie_file: Optional[str] = None,
        output_dir: Optional[str] = None,
        spotify_meta: Optional[dict[str, Any]] = None,
    ) -> DownloadTask:
        target_dir = ensure_output_dir(output_dir) if output_dir else self._output_dir

        is_spotify = bool(spotify_meta) or bool(_parse_spotify_url(url))
        clean_mode = "audio" if (mode == "audio" or is_spotify) else "video"

        if clean_mode == "audio":
            tier = AUDIO_TIER_MAP.get(quality, AUDIO_TIER_MAP["mp3_320"])
            clean_quality = tier["id"]
            format_label = f"{tier['label']} {tier['badge']}"
        else:
            clean_quality = quality if quality in VIDEO_HEIGHTS else "1080"
            format_label = f"{clean_quality}p MP4"

        task_id = uuid.uuid4().hex[:12]
        task = DownloadTask(
            task_id=task_id,
            url=url.strip(),
            title=(title or "Preparing download...").strip(),
            mode=clean_mode,
            quality=clean_quality,
            format_label=format_label,
            output_dir=target_dir,
            cookie_source=(cookie_source or "none").strip().lower(),
            cookie_file=cookie_file,
            thumbnail=thumbnail,
            domain=_extract_domain(url),
            spotify_meta=spotify_meta,
            status="queued",
            filename=sanitize_filename(title or "relay_media"),
        )
        self._tasks[task_id] = task
        self._dl_executor.submit(self._run_download_task, task)
        return task

    def enqueue_batch(
        self,
        tracks: list[dict[str, Any]],
        quality: str = "mp3_320",
        cookie_source: Optional[str] = None,
        cookie_file: Optional[str] = None,
        output_dir: Optional[str] = None,
    ) -> list[DownloadTask]:
        created: list[DownloadTask] = []
        for item in tracks:
            t_url = item.get("url") or ""
            if not t_url:
                continue
            sp_meta = {
                "kind": "track",
                "track": item.get("track") or item.get("title") or "Track",
                "artist": item.get("artist") or "",
                "album": item.get("album") or "",
                "title": item.get("title") or item.get("track") or "Track",
                "thumbnail": item.get("thumbnail"),
                "url": t_url,
            }
            task = self.enqueue_download(
                url=t_url,
                mode="audio",
                quality=quality,
                title=sp_meta["title"],
                thumbnail=item.get("thumbnail"),
                cookie_source=cookie_source,
                cookie_file=cookie_file,
                output_dir=output_dir,
                spotify_meta=sp_meta,
            )
            created.append(task)
        return created

    def cancel_task(self, task_id: str) -> Optional[DownloadTask]:
        task = self._tasks.get(task_id)
        if not task:
            return None
        if task.is_terminal():
            return task

        task.cancel_requested = True
        if task.status == "queued":
            task.status = "cancelled"
            task.speed = "--"
            task.eta = "--"
            task.emit(force=True)
        return task

    def _run_download_task(self, task: DownloadTask) -> None:
        if task.cancel_requested or self._shutdown:
            task.status = "cancelled"
            task.speed = "--"
            task.eta = "--"
            task.emit(force=True)
            return

        reserved_path: Optional[Path] = None
        temp_cookie_path: Optional[Path] = None
        try:
            task.status = "fetching"
            task.percent = 0.0
            task.emit(force=True)

            bins = resolve_ffmpeg_binaries()

            # Resolve Spotify track metadata if URL is Spotify
            sp_parsed = _parse_spotify_url(task.url)
            sp_meta = task.spotify_meta
            if sp_parsed and not sp_meta:
                kind, sp_id = sp_parsed
                fetched = _fetch_spotify_metadata(kind, sp_id)
                if fetched["kind"] == "track":
                    sp_meta = fetched
                else:
                    # Fallback if someone directly queued a playlist URL via /api/download
                    first = (fetched.get("tracks") or [None])[0]
                    if not first:
                        raise RuntimeError("No tracks found in Spotify link.")
                    sp_meta = first
                task.spotify_meta = sp_meta
                task.title = sp_meta["title"]
                task.thumbnail = task.thumbnail or sp_meta.get("thumbnail")
                task.mode = "audio"

            if task.mode == "audio":
                tier = AUDIO_TIER_MAP[task.quality]
                target_ext = f".{tier['codec']}"
                if not bins.ffmpeg_ready and tier["codec"] != "m4a":
                    raise RuntimeError(
                        "FFmpeg is required for audio transcoding. Drop ffmpeg.exe into ./bin/ or reinstall imageio-ffmpeg."
                    )
            else:
                target_ext = ".mp4"

            normalized_url = _normalize_media_url(task.url)

            if not sp_meta and task.title in ("", "Preparing download..."):
                try:
                    info = self._inspect_url_sync(normalized_url, task.cookie_source, task.cookie_file)
                    task.title = info["title"]
                    task.thumbnail = task.thumbnail or info.get("thumbnail")
                except Exception:
                    task.title = "relay_media"

            reserved_path = reserve_unique_filepath(task.output_dir, task.title, target_ext)
            task.filename = reserved_path.name
            task.emit(force=True)

            cookie_opts, temp_cookie_path = prepare_cookie_opts(task.cookie_source, task.cookie_file)
            outtmpl = str(reserved_path.with_suffix("")) + ".%(ext)s"

            # Determine extraction target(s)
            if sp_meta:
                artist = (sp_meta.get("artist") or "").strip()
                track = (sp_meta.get("track") or task.title).strip()
                q_primary = f"{artist} - {track} official audio" if artist else f"{track} official audio"
                q_fallback = f"{artist} - {track}" if artist else track
                download_targets = [f"ytsearch1:{q_primary}", f"ytsearch1:{q_fallback}"]
                clients = [None, {"youtube": {"player_client": ["android", "web"]}}]
            else:
                download_targets = [normalized_url]
                clients = _YOUTUBE_CLIENT_FALLBACKS if _is_youtube_url(normalized_url) else [None]

            last_error: Optional[str] = None
            completed_filepath: Optional[str] = None

            for target_url in download_targets:
                for client_args in clients:
                    if task.cancel_requested or self._shutdown:
                        raise DownloadCancelledError()

                    ydl_opts = self._build_download_opts(
                        task=task,
                        outtmpl=outtmpl,
                        bins=bins,
                        client_args=client_args,
                        cookie_opts=cookie_opts,
                    )

                    hook_state: dict[str, Optional[str]] = {"filepath": None}

                    def progress_hook(d: dict[str, Any]) -> None:
                        if task.cancel_requested or self._shutdown:
                            raise DownloadCancelledError()

                        st = d.get("status")
                        if st == "downloading":
                            task.status = "downloading"
                            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                            downloaded = d.get("downloaded_bytes") or 0
                            if total > 0:
                                task.percent = min(99.5, (downloaded / total) * 100.0)
                            elif d.get("_percent_str"):
                                try:
                                    task.percent = float(d["_percent_str"].replace("%", "").strip())
                                except ValueError:
                                    pass
                            task.speed = _format_speed(d.get("speed"))
                            task.eta = _format_eta(d.get("eta"))
                            task.emit(force=False)
                        elif st == "finished":
                            if d.get("filename"):
                                hook_state["filepath"] = d["filename"]
                            task.status = "processing"
                            task.percent = 99.8
                            task.speed = "--"
                            task.eta = "00:00"
                            task.emit(force=True)

                    def postprocessor_hook(d: dict[str, Any]) -> None:
                        if task.cancel_requested or self._shutdown:
                            raise DownloadCancelledError()
                        st = d.get("status")
                        if st in ("started", "processing"):
                            task.status = "processing"
                            task.speed = "--"
                            task.eta = "--"
                            task.emit(force=True)
                        elif st == "finished":
                            info_dict = d.get("info_dict") or {}
                            fp = info_dict.get("filepath") or info_dict.get("_filename")
                            if fp:
                                hook_state["filepath"] = fp

                    ydl_opts["progress_hooks"] = [progress_hook]
                    ydl_opts["postprocessor_hooks"] = [postprocessor_hook]

                    try:
                        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                            info = ydl.extract_info(target_url, download=True)

                        completed_filepath = self._resolve_final_filepath(
                            info=info,
                            hook_filepath=hook_state["filepath"],
                            reserved_path=reserved_path,
                        )
                        last_error = None
                        break
                    except DownloadCancelledError:
                        raise
                    except Exception as exc:
                        last_error = str(exc)
                        if not _should_retry_client(last_error):
                            break

                if last_error is None:
                    break

            # Google Drive direct stream fallback if yt-dlp couldn't download Drive URL
            if last_error is not None and not sp_meta:
                gdrive_id = _extract_gdrive_id(normalized_url)
                if gdrive_id:
                    completed_filepath = self._download_gdrive_direct(
                        task=task,
                        file_id=gdrive_id,
                        reserved_path=reserved_path,
                        bins=bins,
                        cookiefile=cookie_opts.get("cookiefile"),
                    )
                    last_error = None

            if last_error is not None:
                raise RuntimeError(_clean_error_message(last_error, task.cookie_source))

            final_path: Optional[Path] = None
            if completed_filepath and Path(completed_filepath).is_file():
                final_path = Path(completed_filepath).resolve()
            elif reserved_path.is_file():
                final_path = reserved_path

            # Embed Spotify ID3 tags and cover artwork
            if final_path and sp_meta:
                task.status = "processing"
                task.emit(force=True)
                _embed_audio_metadata(
                    final_path,
                    title=sp_meta.get("track") or task.title,
                    artist=sp_meta.get("artist") or "",
                    album=sp_meta.get("album") or "",
                    cover_url=sp_meta.get("thumbnail") or task.thumbnail,
                )

            if final_path:
                task.filepath = str(final_path)
                task.filename = final_path.name

            task.status = "completed"
            task.percent = 100.0
            task.speed = "--"
            task.eta = "00:00"
            task.error = None
            task.emit(force=True)

        except DownloadCancelledError:
            self._cleanup_partial_files(reserved_path)
            task.status = "cancelled"
            task.speed = "--"
            task.eta = "--"
            task.error = None
            task.emit(force=True)
        except Exception as exc:
            self._cleanup_partial_files(reserved_path)
            task.status = "failed"
            task.speed = "--"
            task.eta = "--"
            task.error = _clean_error_message(str(exc), task.cookie_source)
            task.emit(force=True)
        finally:
            cleanup_temp_cookie_file(temp_cookie_path)
            release_reserved_path(reserved_path)

    def _download_gdrive_direct(
        self,
        task: DownloadTask,
        file_id: str,
        reserved_path: Path,
        bins: Any,
        cookiefile: Optional[str],
    ) -> str:
        _, resp, raw_name = _resolve_gdrive_direct_stream(file_id, cookiefile=cookiefile)
        temp_part = Path(f"{reserved_path}.part")
        total_header = resp.headers.get("Content-Length")
        total_bytes = int(total_header) if total_header and total_header.isdigit() else 0

        downloaded = 0
        start_t = time.monotonic()
        try:
            with open(temp_part, "wb") as fh:
                while True:
                    if task.cancel_requested or self._shutdown:
                        raise DownloadCancelledError()
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    fh.write(chunk)
                    downloaded += len(chunk)
                    elapsed = max(0.05, time.monotonic() - start_t)
                    bps = downloaded / elapsed
                    task.status = "downloading"
                    if total_bytes > 0:
                        task.percent = min(99.0, (downloaded / total_bytes) * 100.0)
                        rem_secs = (total_bytes - downloaded) / max(bps, 1.0)
                        task.eta = _format_eta(rem_secs)
                    task.speed = _format_speed(bps)
                    task.emit(force=False)
        finally:
            resp.close()

        task.status = "processing"
        task.percent = 99.8
        task.speed = "--"
        task.eta = "00:00"
        task.emit(force=True)

        if task.mode == "audio" and bins.ffmpeg_ready:
            tier = AUDIO_TIER_MAP[task.quality]
            cmd = [bins.ffmpeg_path, "-y", "-i", str(temp_part), "-vn"]
            if tier["codec"] == "mp3":
                cmd += ["-c:a", "libmp3lame", "-b:a", "320k"]
            elif tier["codec"] == "m4a":
                cmd += ["-c:a", "aac", "-b:a", "256k"]
            elif tier["codec"] == "flac":
                cmd += ["-c:a", "flac"]
            elif tier["codec"] == "wav":
                cmd += ["-c:a", "pcm_s16le"]
            cmd.append(str(reserved_path))
            subprocess.run(cmd, check=True, capture_output=True)
            temp_part.unlink(missing_ok=True)
        else:
            src_ext = Path(raw_name).suffix.lower()
            if src_ext == ".mp4" or not bins.ffmpeg_ready:
                shutil.move(str(temp_part), str(reserved_path))
            else:
                subprocess.run(
                    [bins.ffmpeg_path, "-y", "-i", str(temp_part), "-c", "copy", str(reserved_path)],
                    check=True,
                    capture_output=True,
                )
                temp_part.unlink(missing_ok=True)

        return str(reserved_path)

    def _build_download_opts(
        self,
        task: DownloadTask,
        outtmpl: str,
        bins: Any,
        client_args: Optional[dict[str, Any]],
        cookie_opts: dict[str, Any],
    ) -> dict[str, Any]:
        ydl_opts: dict[str, Any] = {
            "outtmpl": outtmpl,
            "noplaylist": True,
            "overwrites": False,
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "retries": 5,
            "fragment_retries": 5,
            "socket_timeout": 20,
            "geo_bypass": True,
            "concurrent_fragment_downloads": 4,
            "http_headers": dict(_DEFAULT_HEADERS),
            **cookie_opts,
        }

        if bins.ytdlp_ffmpeg_location:
            ydl_opts["ffmpeg_location"] = bins.ytdlp_ffmpeg_location
        if client_args:
            ydl_opts["extractor_args"] = client_args

        if task.mode == "audio":
            tier = AUDIO_TIER_MAP[task.quality]
            ydl_opts["format"] = "bestaudio/best"
            if bins.ffmpeg_ready:
                pp: dict[str, Any] = {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": tier["codec"],
                }
                if tier["bitrate"] != "0":
                    pp["preferredquality"] = tier["bitrate"]
                ydl_opts["postprocessors"] = [pp]
        else:
            height = VIDEO_HEIGHTS.get(task.quality, 1080)
            if bins.ffmpeg_ready:
                ydl_opts["format"] = (
                    f"bestvideo[height<={height}][ext=mp4]+bestaudio[ext=m4a]/"
                    f"bestvideo[height<={height}]+bestaudio/"
                    f"best[height<={height}]/best"
                )
                ydl_opts["merge_output_format"] = "mp4"
            else:
                ydl_opts["format"] = f"best[height<={height}][ext=mp4]/best[height<={height}]/best"

        return ydl_opts

    def _resolve_final_filepath(
        self,
        info: Any,
        hook_filepath: Optional[str],
        reserved_path: Path,
    ) -> Optional[str]:
        if reserved_path.is_file():
            return str(reserved_path)
        if hook_filepath and Path(hook_filepath).is_file():
            return str(Path(hook_filepath).resolve())
        if isinstance(info, dict):
            # Handle ytsearch1 entries wrapper
            if "entries" in info and info["entries"]:
                first = info["entries"][0]
                if isinstance(first, dict):
                    nested = self._resolve_final_filepath(first, hook_filepath, reserved_path)
                    if nested:
                        return nested
            req = info.get("requested_downloads") or []
            for item in req:
                fp = item.get("filepath")
                if fp and Path(fp).is_file():
                    return str(Path(fp).resolve())
            fp = info.get("filepath") or info.get("_filename")
            if fp and Path(fp).is_file():
                return str(Path(fp).resolve())

        stem = reserved_path.stem
        for sibling in reserved_path.parent.glob(f"{stem}.*"):
            if sibling.is_file() and not sibling.name.endswith((".part", ".ytdl", ".temp")):
                return str(sibling.resolve())
        return None

    def _cleanup_partial_files(self, reserved_path: Optional[Path]) -> None:
        if not reserved_path:
            return
        stem = reserved_path.stem
        for candidate in reserved_path.parent.glob(f"{stem}.*"):
            if candidate.name.endswith((".part", ".ytdl", ".temp")) or ".part-" in candidate.name:
                try:
                    candidate.unlink(missing_ok=True)
                except OSError:
                    pass

    def shutdown(self) -> None:
        self._shutdown = True
        for task in list(self._tasks.values()):
            if not task.is_terminal():
                task.cancel_requested = True
        self._info_executor.shutdown(wait=False, cancel_futures=True)
        self._dl_executor.shutdown(wait=False, cancel_futures=True)
