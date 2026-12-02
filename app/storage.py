"""Redis-backed storage for downloaded files and pending bot sessions (all keys expire)."""

import secrets
import time

from redis.asyncio import Redis

from app.downloader import DownloadedFile
from app.models import MediaInfo, Session, StoredFile


class Store:
    def __init__(self, redis: Redis, file_ttl: int, session_ttl: int):
        self.redis = redis
        self.file_ttl = file_ttl
        self.session_ttl = session_ttl

    # ── files ───────────────────────────────────────────────────────────────

    async def save_file(self, dl: DownloadedFile) -> StoredFile:
        meta = StoredFile(
            file_id=secrets.token_urlsafe(16),
            kind=dl.kind,
            filename=dl.filename,
            content_type=dl.content_type,
            size_bytes=len(dl.data),
            title=dl.title,
            uploader=dl.uploader,
            duration=dl.duration,
            width=dl.width,
            height=dl.height,
            expires_at=time.time() + self.file_ttl,
        )
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.set(self._meta_key(meta.file_id), meta.model_dump_json(), ex=self.file_ttl)
            pipe.set(self._data_key(meta.file_id), dl.data, ex=self.file_ttl)
            await pipe.execute()
        return meta

    async def get_meta(self, file_id: str) -> StoredFile | None:
        raw = await self.redis.get(self._meta_key(file_id))
        return StoredFile.model_validate_json(raw) if raw else None

    async def load_file(self, file_id: str) -> tuple[StoredFile, bytes] | None:
        async with self.redis.pipeline(transaction=False) as pipe:
            pipe.get(self._meta_key(file_id))
            pipe.get(self._data_key(file_id))
            raw_meta, data = await pipe.execute()
        if not raw_meta or data is None:
            return None
        return StoredFile.model_validate_json(raw_meta), data

    async def delete_file(self, file_id: str) -> bool:
        return bool(await self.redis.delete(self._meta_key(file_id), self._data_key(file_id)))

    # ── bot sessions ────────────────────────────────────────────────────────

    async def save_session(self, info: MediaInfo, user_id: int | None) -> str:
        sid = secrets.token_urlsafe(6)  # short: Telegram callback data is capped at 64 bytes
        session = Session(user_id=user_id, info=info)
        await self.redis.set(self._session_key(sid), session.model_dump_json(), ex=self.session_ttl)
        return sid

    async def load_session(self, sid: str) -> Session | None:
        raw = await self.redis.get(self._session_key(sid))
        return Session.model_validate_json(raw) if raw else None

    # ── keys ────────────────────────────────────────────────────────────────

    @staticmethod
    def _meta_key(file_id: str) -> str:
        return f"file:{file_id}:meta"

    @staticmethod
    def _data_key(file_id: str) -> str:
        return f"file:{file_id}:data"

    @staticmethod
    def _session_key(sid: str) -> str:
        return f"session:{sid}"
