"""Application service: the single entry point used by BOTH the Telegram bot and the HTTP API."""

import asyncio
import logging

from redis.asyncio import Redis

from app.config import Settings
from app.downloader import Downloader
from app.models import MediaInfo, MediaKind, StoredFile
from app.storage import Store

log = logging.getLogger(__name__)


class MediaService:
    def __init__(self, settings: Settings, downloader: Downloader, store: Store):
        self.settings = settings
        self.downloader = downloader
        self.store = store
        # yt-dlp + ffmpeg are heavy; bound how many run at once.
        self._slots = asyncio.Semaphore(settings.max_concurrent_downloads)

    async def get_info(self, url: str) -> MediaInfo:
        return await asyncio.to_thread(self.downloader.fetch_info, url)

    async def download(self, url: str, kind: MediaKind, quality: str) -> StoredFile:
        """Download, put the file in Redis (expires after FILE_TTL_SECONDS) and return its metadata."""
        async with self._slots:
            downloaded = await asyncio.to_thread(self.downloader.download, url, kind, quality)
        stored = await self.store.save_file(downloaded)
        log.info("Stored %s (%d bytes), expires in %ds", stored.file_id, stored.size_bytes, self.store.file_ttl)
        return stored

    async def ping(self) -> bool:
        return bool(await self.store.redis.ping())

    async def aclose(self) -> None:
        await self.store.redis.aclose()


def create_service(settings: Settings) -> MediaService:
    redis = Redis.from_url(settings.redis_url)
    store = Store(redis, settings.file_ttl_seconds, settings.session_ttl_seconds)
    return MediaService(settings, Downloader(settings), store)
