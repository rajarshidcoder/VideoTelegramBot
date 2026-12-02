"""HTTP API exposing the same service layer the Telegram bot uses."""

import hmac
import logging
from contextlib import asynccontextmanager
from urllib.parse import quote

from fastapi import Depends, FastAPI, HTTPException, Request, Response, Security
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader
from pydantic import BaseModel

from app.config import get_settings
from app.errors import MediaError
from app.logging_config import setup_logging
from app.models import MediaInfo, MediaKind, StoredFile
from app.service import MediaService, create_service

log = logging.getLogger(__name__)
_api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


class InfoRequest(BaseModel):
    url: str


class DownloadRequest(BaseModel):
    url: str
    kind: MediaKind
    quality: str  # an option `id` from /info, e.g. "720" or "192"


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    setup_logging(settings.log_level)
    if not settings.api_key:
        log.warning("API_KEY is empty: the API is unauthenticated. Set it before exposing the port.")
    app.state.service = create_service(settings)
    yield
    await app.state.service.aclose()


app = FastAPI(title="Video Downloader API", lifespan=lifespan)


def get_service(request: Request) -> MediaService:
    return request.app.state.service


def require_api_key(key: str | None = Security(_api_key_header)) -> None:
    expected = get_settings().api_key
    if expected and not (key and hmac.compare_digest(key, expected)):
        raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key")


@app.exception_handler(MediaError)
async def media_error_handler(_: Request, exc: MediaError) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.get("/health")
async def health(service: MediaService = Depends(get_service)) -> dict:
    try:
        await service.ping()
    except Exception:
        raise HTTPException(status_code=503, detail="redis unavailable")
    return {"status": "ok"}


@app.post("/info", response_model=MediaInfo, dependencies=[Depends(require_api_key)])
async def info(body: InfoRequest, service: MediaService = Depends(get_service)) -> MediaInfo:
    """Metadata plus the available video/audio qualities with size estimates."""
    return await service.get_info(body.url)


@app.post("/downloads", response_model=StoredFile, dependencies=[Depends(require_api_key)])
async def create_download(body: DownloadRequest, service: MediaService = Depends(get_service)) -> StoredFile:
    """Download and keep the file in Redis until `expires_at`; fetch it from /files/{file_id}."""
    return await service.download(body.url, body.kind, body.quality)


@app.get("/files/{file_id}/meta", response_model=StoredFile, dependencies=[Depends(require_api_key)])
async def file_meta(file_id: str, service: MediaService = Depends(get_service)) -> StoredFile:
    meta = await service.store.get_meta(file_id)
    if not meta:
        raise HTTPException(status_code=404, detail="File not found or expired")
    return meta


@app.get("/files/{file_id}", dependencies=[Depends(require_api_key)])
async def get_file(file_id: str, service: MediaService = Depends(get_service)) -> Response:
    loaded = await service.store.load_file(file_id)
    if not loaded:
        raise HTTPException(status_code=404, detail="File not found or expired")
    meta, data = loaded
    disposition = f"attachment; filename*=UTF-8''{quote(meta.filename)}"
    return Response(content=data, media_type=meta.content_type, headers={"Content-Disposition": disposition})


@app.delete("/files/{file_id}", status_code=204, dependencies=[Depends(require_api_key)])
async def delete_file(file_id: str, service: MediaService = Depends(get_service)) -> Response:
    if not await service.store.delete_file(file_id):
        raise HTTPException(status_code=404, detail="File not found or expired")
    return Response(status_code=204)
