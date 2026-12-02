"""Entrypoint: `python main.py bot` or `python main.py api`."""

import argparse
import asyncio


def main() -> None:
    parser = argparse.ArgumentParser(description="Video downloader")
    parser.add_argument("service", choices=["bot", "api"], help="which process to run")
    args = parser.parse_args()

    if args.service == "bot":
        from app.bot import run_bot

        asyncio.run(run_bot())
    else:
        import uvicorn

        from app.config import get_settings

        settings = get_settings()
        uvicorn.run("app.api:app", host=settings.api_host, port=settings.api_port)


if __name__ == "__main__":
    main()
