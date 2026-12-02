def format_size(num_bytes: int | None, estimate: bool = False) -> str:
    if num_bytes is None:
        return "size unknown"
    value = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            text = f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
            return f"~{text}" if estimate else text
        value /= 1024
    return str(num_bytes)


def format_duration(seconds: int | None) -> str:
    if not seconds:
        return "unknown"
    h, rem = divmod(int(seconds), 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"
