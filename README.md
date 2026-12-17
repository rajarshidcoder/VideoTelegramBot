# Video Downloader

A Telegram bot and HTTP API that download video or audio from links (YouTube, Instagram, X, and anything else yt-dlp supports).

**Bot flow:** send a URL → choose Video or Audio → choose a quality (with a size estimate) → the file is downloaded, held in Redis for 10 minutes, sent to you, then deleted.

## Quick start

```bash
cp .env.example .env        # then set TELEGRAM_BOT_TOKEN (from @BotFather)
docker compose up -d --build
docker compose logs -f bot
```

Three services start: `redis`, `bot` and `api`. The API is at <http://localhost:8000> (interactive docs at `/docs`).

Stop everything with `docker compose down`.

## Configuration

Everything is set in `.env` (see [.env.example](.env.example) for the full list).

| Variable | Default | Purpose |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | – | Required for the bot |
| `ALLOWED_USER_IDS` | empty (everyone) | Comma-separated Telegram user IDs allowed to use the bot |
| `TELEGRAM_API_URL` | empty | Self-hosted Bot API server, lifts the 50 MB upload cap |
| `FILE_TTL_SECONDS` | 600 | How long files stay in Redis |
| `SESSION_TTL_SECONDS` | 1800 | How long the quality menu stays valid |
| `MAX_FILE_MB` | 50 | Largest file we will download and send |
| `MAX_DURATION_SECONDS` | 3600 | Longest video accepted |
| `MAX_CONCURRENT_DOWNLOADS` | 2 | Parallel downloads |
| `AUDIO_BITRATES` | 64,128,192,320 | Audio quality choices (kbps) |
| `MAX_VIDEO_OPTIONS` | 6 | Max video resolutions offered |
| `ALLOWED_DOMAINS` | empty (any) | Restrict to specific sites, e.g. `youtube.com,youtu.be` |
| `ALLOW_GENERIC_EXTRACTOR` | false | Allow arbitrary direct links (off by default for safety) |
| `YTDLP_COOKIES_FILE` | empty | Cookies file for sites that need a login |
| `API_KEY` | empty | If set, API calls need an `X-API-Key` header |
| `API_PORT` | 8000 | Host port for the API (bound to localhost) |

## HTTP API

The bot calls the same service functions directly; the API exposes them for other uses.

| Method | Path | Description |
|---|---|---|
| GET | `/health` | Liveness and Redis check |
| POST | `/info` | `{"url": "..."}` → title, platform, duration, video/audio options with size estimates |
| POST | `/downloads` | `{"url": "...", "kind": "video\|audio", "quality": "<option id>"}` → stored file metadata |
| GET | `/files/{id}` | Download the file |
| GET | `/files/{id}/meta` | File metadata |
| DELETE | `/files/{id}` | Remove the file early |

Example:

```bash
curl -s -X POST localhost:8000/info -H 'content-type: application/json' \
  -d '{"url":"https://www.youtube.com/watch?v=NSAOrGb9orM"}'

curl -s -X POST localhost:8000/downloads -H 'content-type: application/json' \
  -d '{"url":"https://www.youtube.com/watch?v=NSAOrGb9orM","kind":"audio","quality":"128"}'

curl -OJ localhost:8000/files/<file_id>
```

`quality` is the `id` of an option returned by `/info` (a video height such as `720`, or an audio bitrate such as `128`). Files expire after `FILE_TTL_SECONDS`.

## Project layout

```
main.py              entrypoint: `python main.py bot` or `python main.py api`
app/
  config.py          settings from .env
  models.py          pydantic models
  downloader.py      yt-dlp wrapper: info, quality options, size estimates, download
  storage.py         Redis: files and bot sessions, all with expiry
  service.py         MediaService, the one entry point used by bot and API
  bot.py             Telegram bot (aiogram)
  api.py             FastAPI app
Dockerfile, docker-compose.yml
```

## YouTube "Sign in to confirm you're not a bot"

YouTube often blocks server/datacenter IPs. Fix it by giving yt-dlp your cookies:

1. In a browser logged in to YouTube (a throwaway account is safest), export cookies in Netscape format with an extension such as "Get cookies.txt LOCALLY".
2. Save the file as `secrets/cookies.txt` in this project.
3. `docker compose restart bot api`

If cookies alone don't help, your server's IP is probably flagged (common on cloud hosts). Set `YTDLP_PROXY` to a residential proxy, and optionally `YTDLP_YOUTUBE_CLIENTS` (e.g. `tv,android_vr`) to try other player clients.

Cookies expire eventually; re-export when the error comes back. The `secrets/` folder is git-ignored.

## Deploying (GitHub Actions)

**Actions → Deploy → Run workflow → pick the branch.** It only ever runs when you start it.

1. **Build and smoke test** on GitHub: builds the images, imports all the code, starts Redis and the API and checks `/health`. If this fails, the server is not touched.
2. **Deploy** over SSH ([deploy.sh](.github/scripts/deploy.sh)): checks Docker, `.env` and disk space, checks out the tested commit, runs `docker compose up -d --build`, then checks that the API is healthy, the bot is not crash-looping and it can log in to Telegram. If any of those checks fail, it goes back to the previous commit.

Required repository secrets (Settings → Secrets and variables → Actions):

| Secret | Value |
|---|---|
| `SSH_HOST` | Server IP |
| `SSH_USER` | `ubuntu` |
| `SSH_KEY` | Full contents of the private key file |
| `SSH_KNOWN_HOSTS` | Output of `ssh-keygen -F <server-ip>` on a computer that already connects to the server |

The server's port 22 must accept connections from any IP, because GitHub's runners have no fixed address. After a deploy the server's repo is on a "detached HEAD"; that is expected, and `git pull origin main` by hand still works.

## Notes

- **Size estimates** come from yt-dlp's format metadata for video and from duration × bitrate for audio. They are approximate (shown with `~`). Options over `MAX_FILE_MB` are marked ⚠️ and refused.
- **Not supported:** playlists and live streams.
- **Security:** set `API_KEY` before exposing the API beyond localhost, and use `ALLOWED_USER_IDS` to keep the bot private.
- **Running without Docker:** you need Python 3.12, ffmpeg, deno and a Redis instance. Then `pip install -r requirements.txt` and `python main.py bot` (or `api`), with `REDIS_URL` pointing at your Redis.
- Only download content you have the right to download.
