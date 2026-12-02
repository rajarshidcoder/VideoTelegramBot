from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _csv(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


class Settings(BaseSettings):
    """All configuration comes from environment variables / .env."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Telegram
    telegram_bot_token: str = ""
    telegram_api_url: str = ""
    allowed_user_ids: str = ""

    # Redis
    redis_url: str = "redis://localhost:6379/0"
    file_ttl_seconds: int = Field(600, ge=1)
    session_ttl_seconds: int = Field(1800, ge=1)

    # Limits
    max_file_mb: int = Field(50, ge=1)
    max_duration_seconds: int = Field(3600, ge=1)
    max_concurrent_downloads: int = Field(2, ge=1)
    audio_bitrates: str = "64,128,192,320"
    max_video_options: int = Field(6, ge=1)

    # yt-dlp
    ytdlp_cookies_file: str = ""
    ytdlp_js_runtime: str = "deno"
    ytdlp_remote_components: str = "ejs:github"
    ytdlp_pot_provider_url: str = ""
    ytdlp_proxy: str = ""
    ytdlp_youtube_clients: str = ""
    allow_generic_extractor: bool = False
    allowed_domains: str = ""

    # API
    api_key: str = ""
    api_host: str = "0.0.0.0"
    api_port: int = 8000

    log_level: str = "INFO"

    @property
    def max_file_bytes(self) -> int:
        return self.max_file_mb * 1024 * 1024

    @property
    def allowed_user_id_set(self) -> set[int]:
        return {int(x) for x in _csv(self.allowed_user_ids)}

    @property
    def allowed_domain_list(self) -> list[str]:
        return [d.lower().lstrip(".") for d in _csv(self.allowed_domains)]

    @property
    def audio_bitrate_list(self) -> list[int]:
        return sorted({int(x) for x in _csv(self.audio_bitrates)})

    @property
    def youtube_client_list(self) -> list[str]:
        return _csv(self.ytdlp_youtube_clients)

    @property
    def remote_component_list(self) -> list[str]:
        return _csv(self.ytdlp_remote_components)


@lru_cache
def get_settings() -> Settings:
    return Settings()
