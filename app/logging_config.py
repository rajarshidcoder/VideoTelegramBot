import logging


def setup_logging(level: str = "INFO") -> None:
    logging.basicConfig(
        level=level.upper(),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    # Keep noisy libraries quiet unless debugging.
    for noisy in ("aiogram.event", "httpx", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
