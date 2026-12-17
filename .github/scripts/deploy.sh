#!/usr/bin/env bash
# Runs ON THE SERVER. The deploy workflow pipes it over SSH: bash -s -- <commit-sha>
# Deploys that commit, checks the bot really works, and goes back to the previous commit if not.
set -euo pipefail

SHA=${1:?usage: deploy.sh <commit-sha>}
APP_DIR=${APP_DIR:-$HOME/VideoTelegramBot}
MIN_FREE_MB=2048

say() { printf '\n==> %s\n' "$*"; }
error() { echo "::error::$*"; }
die() { error "$*"; exit 1; }

# The repo is public, so its Actions logs are too: hide tokens, URLs and Telegram user IDs.
redact() {
  sed -E -e 's#[0-9]{6,}:[A-Za-z0-9_-]{30,}#<token>#g' \
    -e 's#[A-Za-z0-9+]+://[^[:space:]]+#<url>#g' \
    -e 's#user [0-9]+#user <id>#g'
}

preflight() {
  say "Checking the server"
  cd "$APP_DIR" 2>/dev/null || die "$APP_DIR does not exist on the server."
  git rev-parse --git-dir >/dev/null || die "$APP_DIR is not a usable git repository."
  docker info >/dev/null || die "Docker is not running, or this user may not use it (sudo usermod -aG docker \$USER)."
  docker compose version || die "The docker compose plugin is not installed."
  grep -Eq '^TELEGRAM_BOT_TOKEN=.+' .env 2>/dev/null || die ".env is missing or TELEGRAM_BOT_TOKEN is empty in it."

  local free_mb
  free_mb=$(($(df -Pk . | awk 'NR==2 {print $4}') / 1024))
  echo "Free disk: ${free_mb} MB"
  ((free_mb >= MIN_FREE_MB)) || die "Only ${free_mb} MB of disk left, need ${MIN_FREE_MB}. Try: docker image prune"

  if [[ -n $(git status --porcelain --untracked-files=no) ]]; then
    echo "::warning::Tracked files were edited directly on the server. They are kept, unless they conflict."
    git status --short --untracked-files=no
  fi
}

restarts() { docker inspect -f '{{.RestartCount}}' "$1"; }

# Called from `if`, where `set -e` is off, so every step needs its own `|| return`.
start_and_verify() {
  say "Building and starting containers"
  # --wait also waits for the redis and api healthchecks.
  docker compose up -d --build --wait --wait-timeout 180 || { error "Build or startup failed."; return 1; }

  say "Checking the bot stays up (20s)"
  local cid before state
  cid=$(docker compose ps -aq bot)
  before=$(restarts "$cid") || return 1
  sleep 20
  state=$(docker inspect -f '{{.State.Status}}' "$cid") || return 1
  if [[ $state != running || $(restarts "$cid") != "$before" ]]; then
    error "The bot container keeps crashing (state: $state)."
    return 1
  fi

  say "Checking the bot can log in to Telegram"
  docker compose exec -T bot python - <<'PY' 2>&1 | redact || { error "The bot cannot log in to Telegram (bad token or no network)."; return 1; }
import asyncio

from app.bot import build_bot
from app.config import get_settings


async def main():
    async with build_bot(get_settings()) as bot:
        await bot.get_me()
        print("Telegram login OK")


asyncio.run(main())
PY

  if docker compose logs --since 15s bot 2>&1 | grep TelegramConflictError >/dev/null; then
    echo "::warning::Another copy of this bot is running with the same token, so messages may be missed."
  fi
}

main() {
  preflight

  local previous
  previous=$(git rev-parse HEAD)

  say "Updating code: ${previous:0:7} -> ${SHA:0:7}"
  git fetch origin "$SHA" || die "git fetch failed."
  # Checks out exactly the tested commit. A plain pull would merge when the branch differs.
  git checkout --quiet --detach "$SHA" || die "git checkout failed, see above. Nothing was changed."

  if start_and_verify; then
    docker compose ps
    say "Deployed ${SHA:0:7}"
    return
  fi

  say "Container status and recent logs"
  docker compose ps -a
  docker compose logs --tail 40 bot api 2>&1 | redact

  if [[ $previous == "$SHA" ]]; then
    die "Deploy failed. This commit was already deployed, so there is nothing to roll back to."
  fi
  say "Rolling back to ${previous:0:7}"
  git checkout --quiet --detach "$previous" || die "Deploy failed AND the rollback checkout failed. Log in to the server."
  if start_and_verify; then
    die "Deploy failed. Rolled back to ${previous:0:7}, which is running."
  fi
  die "Deploy failed AND the rollback failed. The bot is probably down, log in to the server."
}

# stdin is this script itself, so keep docker and git from reading it.
main </dev/null
