class MediaError(Exception):
    """An expected failure whose message is safe to show to end users."""


class BotCheckError(MediaError):
    """The site demanded a login / bot check (typically YouTube on server IPs)."""
