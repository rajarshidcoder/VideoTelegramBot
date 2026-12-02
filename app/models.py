from enum import StrEnum

from pydantic import BaseModel


class MediaKind(StrEnum):
    VIDEO = "video"
    AUDIO = "audio"


class QualityOption(BaseModel):
    id: str  # what you pass back as `quality` when downloading
    label: str  # human readable, e.g. "720p" or "192 kbps"
    size_bytes: int | None = None  # estimate; None if it cannot be determined


class MediaInfo(BaseModel):
    url: str
    title: str
    duration: int | None = None
    uploader: str | None = None
    platform: str | None = None  # e.g. "YouTube"
    thumbnail: str | None = None
    video_options: list[QualityOption] = []
    audio_options: list[QualityOption] = []

    def options(self, kind: MediaKind) -> list[QualityOption]:
        return self.video_options if kind is MediaKind.VIDEO else self.audio_options


class StoredFile(BaseModel):
    """Metadata of a file held in Redis (the bytes are stored under a separate key)."""

    file_id: str
    kind: MediaKind
    filename: str
    content_type: str
    size_bytes: int
    title: str
    uploader: str | None = None
    duration: int | None = None
    width: int | None = None
    height: int | None = None
    expires_at: float  # unix timestamp


class Session(BaseModel):
    """A pending bot interaction: what the user was shown, and who it belongs to."""

    user_id: int | None = None
    info: MediaInfo
