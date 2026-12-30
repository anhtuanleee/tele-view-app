import os
import shutil
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

load_dotenv()

MB = 1024 * 1024


@dataclass(frozen=True)
class Config:
    bot_token: str
    # URL of a self-hosted Local Bot API Server (raises the upload limit from 50MB to 2000MB)
    bot_api_url: str | None
    allowed_chat_ids: frozenset[int]
    cookies_file: str | None
    cookies_from_browser: str | None
    data_dir: Path
    max_jobs: int
    # set by hosts like Render: serve /health there so an external pinger keeps the service awake
    port: int | None
    # language captions and titles are translated into; None turns translation off
    translate_to: str | None
    # proxy for YouTube only, which blocks datacenter IPs; the Docker image turns "warp" into a local WARP tunnel
    youtube_proxy: str | None
    # PO Token provider for YouTube (e.g. http://bgutil-provider:4416)
    pot_provider_url: str | None
    max_pending_jobs: int = 8
    max_per_chat_pending: int = 2
    max_download_mb: int = 0  # 0 disables the per-video download size cap
    max_video_seconds: int = 900
    ffmpeg_threads: int = 1
    ffmpeg_timeout: int = 0  # 0 disables the total transcode timeout
    min_free_mb: int = 512
    cache_ttl_seconds: int = 0
    max_album_videos: int = 2
    youtube_shorts_preview: bool = False
    tiktok_proxy: str | None = None
    tiktok_proxy_chat_ids: frozenset[int] = frozenset()
    reddit_proxy: str | None = None
    reddit_direct_sg_enabled: bool = False
    proxy_timeout_seconds: int = 15
    media_job_timeout_seconds: int = 1800  # full isolated download + processing deadline

    def for_chat(self, chat_id: int) -> "Config":
        if self.tiktok_proxy_chat_ids and chat_id not in self.tiktok_proxy_chat_ids:
            return replace(self, tiktok_proxy=None)
        return self

    @property
    def max_upload_bytes(self) -> int:
        # keep a little headroom under Telegram's hard limits
        return (1950 if self.bot_api_url else 49) * MB


def env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        raise SystemExit(f"{name} phải là số nguyên") from None
    if not minimum <= value <= maximum:
        raise SystemExit(f"{name} phải nằm trong khoảng {minimum}–{maximum}")
    return value


def platform_proxy(cfg: Config, kind: str | None) -> str | None:
    return getattr(cfg, f"{kind}_proxy", None) if kind in ("reddit", "tiktok") else None


def country_route_required(cfg: Config, kind: str | None) -> bool:
    return bool(platform_proxy(cfg, kind) or (
        kind == "reddit" and getattr(cfg, "reddit_direct_sg_enabled", False)
    ))


def _reddit_direct_sg_enabled(reddit_proxy: str | None) -> bool:
    value = os.getenv("REDDIT_DIRECT_SG_ENABLED", "false").strip().lower()
    if value not in ("true", "false", "1", "0"):
        raise SystemExit("REDDIT_DIRECT_SG_ENABLED phải là true/false hoặc 1/0")
    enabled = value in ("true", "1")
    if enabled and reddit_proxy:
        raise SystemExit("Chỉ bật một trong REDDIT_DIRECT_SG_ENABLED và REDDIT_PROXY_ENABLED")
    return enabled


def _platform_proxy(platform: str) -> str | None:
    name = platform.upper() + "_PROXY"
    enabled = os.getenv(name + "_ENABLED", "false").strip().lower()
    if enabled not in ("true", "false", "1", "0"):
        raise SystemExit(f"{name}_ENABLED phải là true/false hoặc 1/0")
    if enabled in ("false", "0"):
        return None
    value = os.getenv(name, "")
    try:
        url = urlsplit(value)
        if (not value or any(c.isspace() or ord(c) < 32 for c in value)
                or url.scheme != "http" or not url.hostname or not url.port
                or url.username is not None or url.password is not None
                or url.path not in ("", "/") or url.query or url.fragment):
            raise ValueError
    except ValueError:
        raise SystemExit(f"{name} cần địa chỉ HTTP nội bộ hợp lệ") from None
    return value


def _proxy_chats() -> frozenset[int]:
    try:
        return frozenset(int(x) for x in os.getenv("TIKTOK_PROXY_CHAT_IDS", "").split(",") if x.strip())
    except ValueError:
        raise SystemExit("TIKTOK_PROXY_CHAT_IDS phải là danh sách chat ID phân cách bằng dấu phẩy") from None


def load_config() -> Config:
    token = os.getenv("BOT_TOKEN")
    if not token:
        raise SystemExit("Thiếu BOT_TOKEN trong .env (lấy từ @BotFather)")

    allowed = os.getenv("ALLOWED_CHAT_IDS", "")
    data_dir = Path(os.getenv("DATA_DIR", "data"))
    data_dir.mkdir(parents=True, exist_ok=True)

    cookies_file = os.getenv("COOKIES_FILE") or None
    if cookies_file:
        if not Path(cookies_file).is_file():
            raise SystemExit(f"Không thấy file cookie: {cookies_file}")
        # yt-dlp writes cookies back after every download, and hosts like Render mount secret files
        # read-only, so work on a copy inside the data dir
        writable = data_dir / "cookies.txt"
        if Path(cookies_file).resolve() != writable.resolve():
            shutil.copyfile(cookies_file, writable)
        cookies_file = str(writable)

    youtube_proxy = os.getenv("YOUTUBE_PROXY") or None
    if youtube_proxy == "warp":
        raise SystemExit("YOUTUBE_PROXY=warp chỉ chạy trong Docker; chạy ngoài Docker thì đặt địa chỉ proxy, vd socks5h://127.0.0.1:40000")

    reddit_proxy = _platform_proxy("reddit")
    return Config(
        bot_token=token,
        bot_api_url=os.getenv("BOT_API_URL") or None,
        allowed_chat_ids=frozenset(int(x) for x in allowed.replace(" ", "").split(",") if x),
        cookies_file=cookies_file,
        cookies_from_browser=os.getenv("COOKIES_FROM_BROWSER") or None,
        data_dir=data_dir,
        max_jobs=env_int("MAX_JOBS", 2, 1, 8),
        port=int(port) if (port := os.getenv("PORT")) else None,
        translate_to=os.getenv("TRANSLATE_TO", "vi") or None,
        youtube_proxy=youtube_proxy,
        pot_provider_url=os.getenv("YT_POT_URL") or "http://127.0.0.1:4416",
        max_pending_jobs=env_int("MAX_PENDING_JOBS", 8, 1, 64),
        max_per_chat_pending=env_int("MAX_PER_CHAT_PENDING", 2, 1, 16),
        max_download_mb=env_int("MAX_DOWNLOAD_MB", 0, 0, 2048),
        max_video_seconds=env_int("MAX_VIDEO_SECONDS", 900, 30, 7200),
        ffmpeg_threads=env_int("FFMPEG_THREADS", 1, 1, 8),
        ffmpeg_timeout=env_int("FFMPEG_TIMEOUT", 0, 0, 1800),
        min_free_mb=env_int("MIN_FREE_MB", 512, 128, 16384),
        cache_ttl_seconds=env_int("CACHE_TTL_SECONDS", 0, 0, 86400),
        max_album_videos=env_int("MAX_ALBUM_VIDEOS", 2, 1, 10),
        youtube_shorts_preview=bool(env_int("YOUTUBE_SHORTS_PREVIEW", 0, 0, 1)),
        tiktok_proxy=_platform_proxy("tiktok"),
        reddit_proxy=reddit_proxy,
        reddit_direct_sg_enabled=_reddit_direct_sg_enabled(reddit_proxy),
        tiktok_proxy_chat_ids=_proxy_chats(),
        proxy_timeout_seconds=env_int("PROXY_TIMEOUT_SECONDS", 15, 5, 60),
        media_job_timeout_seconds=env_int("MEDIA_JOB_TIMEOUT_SECONDS", 1800, 60, 7200),
    )
