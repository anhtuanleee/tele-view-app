"""Pure metadata resource-budget checks."""
from .config import Config


def reject_info(info: dict, cfg: Config) -> str | None:
    if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming"):
        return "TeleView_limit: livestream"
    duration = info.get("duration")
    if isinstance(duration, (int, float)) and duration > cfg.max_video_seconds:
        return "TeleView_limit: duration"
    size = info.get("filesize") or info.get("filesize_approx")
    if cfg.max_download_mb and isinstance(size, (int, float)) and size > cfg.max_download_mb * 1024 * 1024:
        return "TeleView_limit: download_size"
    return None
