"""Thin, synchronous wrapper around yt-dlp. Run it in a worker thread from async code."""

import logging
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError, sanitize_filename

from app.config import Settings
from app.errors import BotCheckError, MediaError
from app.models import MediaInfo, MediaKind, QualityOption

log = logging.getLogger(__name__)

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_PARTIAL_SUFFIXES = {".part", ".ytdl", ".temp"}
# Prefer H.264/AAC so the result plays natively in Telegram.
_VIDEO_SORT = ["res", "vcodec:h264", "acodec:aac"]


@dataclass
class DownloadedFile:
    kind: MediaKind
    filename: str
    content_type: str
    data: bytes
    title: str
    uploader: str | None
    duration: int | None
    width: int | None
    height: int | None


def _wrap(exc: Exception, prefix: str) -> MediaError:
    text = _clean_error(exc)
    if "not a bot" in text:
        return BotCheckError("YouTube is asking for a login check. The bot admin needs to refresh cookies.txt.")
    return MediaError(f"{prefix}: {text}")


def _clean_error(exc: Exception) -> str:
    text = _ANSI.sub("", str(exc)).replace("ERROR:", "").strip()
    return text[:300] or "unknown error"


_PLATFORM_NAMES = {"Youtube": "YouTube", "Twitter": "X (Twitter)", "Tiktok": "TikTok"}


def _platform_name(raw: dict) -> str | None:
    key = raw.get("extractor_key") or raw.get("extractor")
    if not key:
        return None
    key = str(key).split(":")[0]
    return _PLATFORM_NAMES.get(key, key)


def _is_set(codec: str | None) -> bool:
    return bool(codec) and codec != "none"


def _short_side(fmt: dict) -> int:
    """Resolution label for a format: 1080x1920 (vertical) is still '1080p'."""
    w, h = fmt.get("width"), fmt.get("height")
    return min(w, h) if w and h else h


class Downloader:
    def __init__(self, settings: Settings):
        self.settings = settings

    # ── public API ──────────────────────────────────────────────────────────

    def fetch_info(self, url: str) -> MediaInfo:
        """Resolve a URL to metadata plus the quality choices (with size estimates)."""
        self._validate_url(url)
        with YoutubeDL(self._base_opts()) as ydl:
            raw = self._extract(ydl, url)
        self._validate_media(raw)

        formats = raw.get("formats") or []
        duration = int(raw["duration"]) if raw.get("duration") else None
        return MediaInfo(
            url=url,
            title=raw.get("title") or raw.get("id") or "Untitled",
            duration=duration,
            uploader=raw.get("uploader") or raw.get("channel"),
            platform=_platform_name(raw),
            thumbnail=raw.get("thumbnail"),
            video_options=self._video_options(formats, duration),
            audio_options=self._audio_options(formats, duration),
        )

    def download(self, url: str, kind: MediaKind, quality: str) -> DownloadedFile:
        """Info first, validate, then download. Returns the file bytes (temp files are removed)."""
        self._validate_url(url)
        opts = self._base_opts() | self._kind_opts(kind, quality)

        with tempfile.TemporaryDirectory(prefix="dl_") as tmp:
            opts["outtmpl"] = f"{tmp}/%(id)s.%(ext)s"
            with YoutubeDL(opts) as ydl:
                info = self._extract(ydl, url)
                self._validate_media(info)
                try:
                    result = ydl.process_ie_result(info, download=True)
                except DownloadError as exc:
                    raise _wrap(exc, "Download failed") from exc

            path = self._output_path(result, Path(tmp))
            size = path.stat().st_size
            if size > self.settings.max_file_bytes:
                raise MediaError(
                    f"The file is {size / 1024 / 1024:.1f} MB, over the "
                    f"{self.settings.max_file_mb} MB limit. Pick a lower quality."
                )
            title = result.get("title") or path.stem
            stem = sanitize_filename(title)[:100].strip() or path.stem
            return DownloadedFile(
                kind=kind,
                filename=f"{stem}{path.suffix}",
                content_type="video/mp4" if kind is MediaKind.VIDEO else "audio/mpeg",
                data=path.read_bytes(),
                title=title,
                uploader=result.get("uploader") or result.get("channel"),
                duration=int(result["duration"]) if result.get("duration") else None,
                width=result.get("width"),
                height=result.get("height"),
            )

    # ── validation ──────────────────────────────────────────────────────────

    def _validate_url(self, url: str) -> None:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme not in {"http", "https"} or not host:
            raise MediaError("That doesn't look like a valid http(s) link.")
        allowed = self.settings.allowed_domain_list
        if allowed and not any(host == d or host.endswith(f".{d}") for d in allowed):
            raise MediaError("Links from this website are not allowed.")

    def _validate_media(self, info: dict) -> None:
        if info.get("_type") == "playlist":
            raise MediaError("Playlists aren't supported — send a link to a single video.")
        if info.get("is_live"):
            raise MediaError("Live streams aren't supported.")
        duration = info.get("duration")
        if duration and duration > self.settings.max_duration_seconds:
            raise MediaError(
                f"This is too long ({int(duration) // 60} min). "
                f"The limit is {self.settings.max_duration_seconds // 60} min."
            )

    # ── yt-dlp plumbing ─────────────────────────────────────────────────────

    def _base_opts(self) -> dict:
        s = self.settings
        opts: dict = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "retries": 3,
            "socket_timeout": 30,
            "max_filesize": s.max_file_bytes,
        }
        if s.ytdlp_cookies_file and Path(s.ytdlp_cookies_file).is_file():
            opts["cookiefile"] = s.ytdlp_cookies_file
        if s.ytdlp_js_runtime:
            opts["js_runtimes"] = {s.ytdlp_js_runtime: {}}
        if s.remote_component_list:
            opts["remote_components"] = s.remote_component_list
        if s.ytdlp_proxy:
            opts["proxy"] = s.ytdlp_proxy  # e.g. http://user:pass@host:port (residential proxy)
        extractor_args: dict = {}
        if s.ytdlp_pot_provider_url:
            # bgutil PO-token provider plugin: mints tokens automatically, no manual steps.
            extractor_args["youtubepot-bgutilhttp"] = {"base_url": [s.ytdlp_pot_provider_url]}
        if s.youtube_client_list:
            extractor_args["youtube"] = {"player_client": s.youtube_client_list}
        if extractor_args:
            opts["extractor_args"] = extractor_args
        if not s.allow_generic_extractor:
            opts["allowed_extractors"] = ["default", "-generic"]
        return opts

    def _kind_opts(self, kind: MediaKind, quality: str) -> dict:
        if kind is MediaKind.VIDEO:
            if not quality.isdigit():
                raise MediaError("Invalid video quality.")
            h = int(quality)
            return {
                "format": f"bv*[height<={h}]+ba/b[height<={h}]",
                "format_sort": _VIDEO_SORT,
                "merge_output_format": "mp4",
            }
        if not quality.isdigit() or int(quality) not in self.settings.audio_bitrate_list:
            raise MediaError("Invalid audio quality.")
        return {
            "format": "bestaudio/best",
            "postprocessors": [
                {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": quality}
            ],
        }

    @staticmethod
    def _extract(ydl: YoutubeDL, url: str) -> dict:
        try:
            info = ydl.extract_info(url, download=False)
        except DownloadError as exc:
            raise _wrap(exc, "Couldn't read that link") from exc
        if not info:
            raise MediaError("Couldn't find any media at that link.")
        return info

    @staticmethod
    def _output_path(result: dict, workdir: Path) -> Path:
        for item in result.get("requested_downloads") or []:
            candidate = item.get("filepath")
            if candidate and Path(candidate).is_file():
                return Path(candidate)
        files = [p for p in workdir.iterdir() if p.is_file() and p.suffix not in _PARTIAL_SUFFIXES]
        if not files:
            raise MediaError("Nothing was downloaded (the file may exceed the size limit).")
        return max(files, key=lambda p: p.stat().st_size)

    # ── quality options & size estimates ────────────────────────────────────

    @staticmethod
    def _size(fmt: dict, duration: int | None) -> int | None:
        exact = fmt.get("filesize") or fmt.get("filesize_approx")
        if exact:
            return int(exact)
        if fmt.get("tbr") and duration:
            return int(fmt["tbr"] * 1000 / 8 * duration)
        return None

    def _video_options(self, formats: list[dict], duration: int | None) -> list[QualityOption]:
        videos = [f for f in formats if _is_set(f.get("vcodec")) and f.get("height")]
        audio_only = [f for f in formats if _is_set(f.get("acodec")) and not _is_set(f.get("vcodec"))]
        best_audio = max(audio_only, key=lambda f: f.get("abr") or 0, default=None)
        audio_size = self._size(best_audio, duration) if best_audio else 0

        by_height: dict[int, list[dict]] = {}
        for f in videos:
            by_height.setdefault(f["height"], []).append(f)

        heights = sorted(by_height, reverse=True)
        heights = self._thin_out(heights, self.settings.max_video_options)

        options = []
        for height in heights:
            best = max(by_height[height], key=lambda f: f.get("tbr") or 0)
            size = self._size(best, duration)
            if size is not None and not _is_set(best.get("acodec")):
                size += audio_size or 0
            options.append(
                QualityOption(id=str(height), label=f"{_short_side(best)}p", size_bytes=size)
            )
        return options

    def _audio_options(self, formats: list[dict], duration: int | None) -> list[QualityOption]:
        if not any(_is_set(f.get("acodec")) for f in formats):
            return []
        source_abr = max((f.get("abr") or 0 for f in formats if _is_set(f.get("acodec"))), default=0)
        rates = self.settings.audio_bitrate_list
        # Re-encoding above the source bitrate only wastes space; always keep the lowest rate.
        usable = [r for r in rates if not source_abr or r <= source_abr * 1.1] or rates[:1]
        return [
            QualityOption(
                id=str(r),
                label=f"{r} kbps",
                size_bytes=int(duration * r * 1000 / 8) if duration else None,
            )
            for r in usable
        ]

    @staticmethod
    def _thin_out(items: list[int], limit: int) -> list[int]:
        """Keep at most `limit` items, evenly spread, always including first and last."""
        if len(items) <= limit:
            return items
        if limit == 1:
            return items[:1]
        step = (len(items) - 1) / (limit - 1)
        return [items[round(i * step)] for i in range(limit)]
