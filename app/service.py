"""Application service: the single entry point used by BOTH the Telegram bot and the HTTP API."""

import asyncio
import logging
from collections.abc import Awaitable, Callable

from redis.asyncio import Redis

from app.config import Settings
from app.errors import BotCheckError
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

    async def _retry_on_bot_check(self, fn, *args, on_retry: Callable[[], Awaitable[None]] | None):
        """Run fn in a thread; if the site shows a bot check, wait and retry once.

        The retry re-reads cookies.txt and asks the PO-token provider for a fresh token,
        so dropping in new cookies fixes things without a restart.
        """
        try:
            return await asyncio.to_thread(fn, *args)
        except BotCheckError:
            log.warning("Bot check hit, retrying once")
            if on_retry:
                await on_retry()
            await asyncio.sleep(5)
            return await asyncio.to_thread(fn, *args)

    async def get_info(self, url: str, on_retry: Callable[[], Awaitable[None]] | None = None) -> MediaInfo:
        return await self._retry_on_bot_check(self.downloader.fetch_info, url, on_retry=on_retry)

    async def download(
        self, url: str, kind: MediaKind, quality: str, on_retry: Callable[[], Awaitable[None]] | None = None
    ) -> StoredFile:
        """Download, put the file in Redis (expires after FILE_TTL_SECONDS) and return its metadata."""
        async with self._slots:
            downloaded = await self._retry_on_bot_check(
                self.downloader.download, url, kind, quality, on_retry=on_retry
            )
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
