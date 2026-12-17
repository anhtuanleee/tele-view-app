import json
import logging
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import yt_dlp

from .config import Config
from .links import is_youtube
from .limits import reject_info

log = logging.getLogger(__name__)


class VideoError(Exception):
    """A failure whose message is safe to show users as is."""

    def __init__(self, message: str, no_video: bool = False, *, blocked: bool = False, limit: bool = False):
        super().__init__(message)
        # the post exists but holds no video (a text or photo post), so its text can be shown instead
        self.no_video = no_video
        self.blocked = blocked
        self.limit = limit


# yt-dlp error text → (reason shown to users, whether the post just has no video), first match wins
REASONS = [
    # TikTok answers removed and geo-blocked posts with the same status, which yt-dlp reports as an IP block
    (("ip address is blocked",),
     "Video đã bị xoá, bị giới hạn khu vực, hoặc nền tảng đang chặn máy chủ của bot.", False),
    (("available in your country", "geo restrict", "geo-restrict"),
     "Video bị giới hạn theo khu vực, không xem được từ máy chủ của bot.", False),
    (("private", "permission to view", "login", "log in", "sign in", "cookies", "not a bot",
      "comfortable for some audiences", "age-restricted", "age restricted", "inappropriate"),
     "Video riêng tư, giới hạn độ tuổi, hoặc nền tảng yêu cầu đăng nhập.", False),
    # "no media found" is Reddit's text posts, "cannot parse data" Facebook's text and photo posts
    (("no video formats", "no video could be found", "there's no video", "no video in this post",
      "no media found", "cannot parse data"),
     "Bài này không có video.", True),
    (("unsupported url", "playlist type is unviewable", "unviewable"),
     "Link này không có video hoặc chưa được hỗ trợ.", True),
    # YouTube raises "failed to extract any player response" once it has blocked every player client
    (("http error 429", "too many requests", "rate-limit", "rate limit", "http error 403",
      "failed to extract any player response"),
     "Nền tảng đang tạm chặn bot. Thử lại sau ít phút.", False),
    (("removed", "deleted", "not available", "unavailable", "does not exist", "http error 404", "status code"),
     "Video đã bị xoá hoặc không còn tồn tại.", False),
    (("timed out", "timeout", "connection", "network", "temporary failure"),
     "Không kết nối được tới nền tảng. Thử lại sau.", False),
]


def _explain(error: str) -> VideoError:
    lowered = error.lower()
    if "teleview_limit:" in lowered:
        return VideoError("Video vượt ngân sách xử lý của VPS.", limit=True)
    denied = ("available in your country", "geo restrict", "geo-restrict", "private", "permission to view",
              "login", "log in", "sign in", "cookies", "not a bot", "age-restricted", "age restricted",
              "inappropriate", "comfortable for some audiences", "removed", "deleted", "http error 404",
              "http error 403", "ip address is blocked", "not available", "unavailable", "does not exist")
    blocked = any(n in lowered for n in denied) or "http error 429" in lowered or "too many requests" in lowered
    for needles, reason, no_video in REASONS:
        if any(n in lowered for n in needles):
            return VideoError(reason, no_video, blocked=blocked)
    return VideoError("Không tải được video từ link này.", blocked=blocked)




@dataclass
class Video:
    path: Path
    title: str
    description: str
    uploader: str
    duration: int
    width: int | None
    height: int | None


class _YdlLogger:
    """yt-dlp prints errors to stderr on its own; keep its output at debug, download() logs failures once."""

    def debug(self, msg: str) -> None:
        log.debug(msg)

    def warning(self, msg: str) -> None:
        # YouTube's real failure reasons (bot checks, blocked clients) only show up as warnings
        # before the generic "Failed to extract any player response"
        log.warning(msg)

    info = error = debug


def _ydl_opts(cfg: Config, workdir: Path, url: str) -> dict:
    opts = {
        # bytes-capped: direct CDN links (e.g. from tikwm) get their whole query string as the id,
        # which overflows the 255-byte file name limit
        "outtmpl": str(workdir / "%(id).80B.%(ext)s"),
        "format": "bv*+ba/b",
        # prefer <=720p H.264 in mp4: plays everywhere in Telegram and stays small
        "format_sort": ["res:720", "vcodec:h264", "ext:mp4:m4a"],
        "merge_output_format": "mp4",
        "noplaylist": True,
        "playlist_items": "1",
        "quiet": True,
        "noprogress": True,
        "logger": _YdlLogger(),
        "socket_timeout": 15,
        "retries": 1,
        "fragment_retries": 1,
        "concurrent_fragment_downloads": 1,
        "max_filesize": cfg.max_download_mb * 1024 * 1024,
        "js_runtimes": {"deno": {}, "node": {}, "bun": {}},
    }
    if cfg.cookies_file:
        opts["cookiefile"] = cfg.cookies_file
    if cfg.cookies_from_browser:
        opts["cookiesfrombrowser"] = (cfg.cookies_from_browser,)
    if cfg.youtube_proxy and is_youtube(url):
        opts["proxy"] = cfg.youtube_proxy
    if is_youtube(url):
        pot_url = cfg.pot_provider_url or "http://127.0.0.1:4416"
        opts.setdefault("extractor_args", {})["youtubepot-bgutilhttp"] = {
            "base_url": [pot_url]
        }
    return opts


def _probe(path: Path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True, text=True, check=True, timeout=30,
    ).stdout
    return json.loads(out)


def _ffmpeg(args: list[str], cfg: Config) -> None:
    try:
        proc = subprocess.run(["ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                               "-threads", str(cfg.ffmpeg_threads), "-filter_threads", "1", *args],
                              capture_output=True, text=True, timeout=cfg.ffmpeg_timeout)
    except subprocess.TimeoutExpired as e:
        raise VideoError("Xử lý video quá thời gian cho phép của VPS.", limit=True) from e
    if proc.returncode != 0:
        log.warning("ffmpeg failed: %s", proc.stderr.strip()[-500:])
        raise VideoError("Không xử lý được file video này.")


def _make_telegram_friendly(src: Path, cfg: Config) -> Path:
    """Ensure H.264/HEVC mp4 with faststart (streamable in Telegram) and under the upload limit."""
    max_bytes = cfg.max_upload_bytes
    info = _probe(src)
    vstream = next((s for s in info["streams"] if s.get("codec_type") == "video"), None)
    if vstream is None:
        # e.g. TikTok photo slideshows, which yt-dlp returns as audio only
        raise VideoError("Bài này không có video (có thể là bài ảnh).", no_video=True)
    duration = float(info["format"].get("duration") or 0)
    size = src.stat().st_size
    if duration > cfg.max_video_seconds or size > cfg.max_download_mb * 1024 * 1024:
        raise VideoError("Video vượt ngân sách xử lý của VPS.", limit=True)
    dst = src.with_name(src.stem + ".tg.mp4")

    if vstream.get("codec_name") in ("h264", "hevc") and size <= max_bytes:
        _ffmpeg(["-i", str(src), "-c", "copy", "-movflags", "+faststart", str(dst)], cfg)
        if dst.stat().st_size > max_bytes:
            raise VideoError("Video vượt giới hạn upload.", limit=True)
        return dst

    if duration <= 0:
        raise VideoError("Không xử lý được file video này.")
    audio_kbps = 96
    video_kbps = int(max_bytes * 8 * 0.9 / duration / 1000) - audio_kbps
    if video_kbps < 150:
        raise VideoError(f"Video quá dài ({int(duration // 60)} phút) so với giới hạn upload.", limit=True)
    video_kbps = min(video_kbps, 2500)
    _ffmpeg([
        "-i", str(src),
        "-vf", "scale=-2:'min(720,ih)'",
        "-c:v", "libx264", "-threads", str(cfg.ffmpeg_threads), "-preset", "veryfast",
        "-b:v", f"{video_kbps}k", "-maxrate", f"{video_kbps}k", "-bufsize", f"{video_kbps * 2}k",
        "-c:a", "aac", "-b:a", f"{audio_kbps}k",
        "-movflags", "+faststart", str(dst),
    ], cfg)
    if dst.stat().st_size > max_bytes:
        raise VideoError("Video quá nặng, nén rồi vẫn vượt giới hạn upload của Telegram.", limit=True)
    return dst


def download(url: str, cfg: Config, workdir: Path) -> Video:
    """Blocking: run via asyncio.to_thread."""
    if is_youtube(url) and (m := re.search(r"/shorts/([a-zA-Z0-9_-]+)", urlparse(url).path, re.I)):
        url = f"https://www.youtube.com/shorts/{m.group(1)}"
    workdir.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(workdir).free < cfg.min_free_mb * 1024 * 1024:
        raise VideoError("VPS không còn đủ chỗ trống để xử lý video.", limit=True)
    started = time.monotonic()
    rejected = None

    def match_filter(info, *, incomplete=False):
        nonlocal rejected
        rejected = reject_info(info, cfg)
        return rejected

    def progress(data):
        if (time.monotonic() - started > 180
                or (data.get("downloaded_bytes") or 0) > cfg.max_download_mb * 1024 * 1024
                or shutil.disk_usage(workdir).free < cfg.min_free_mb * 1024 * 1024):
            raise yt_dlp.utils.DownloadError("TeleView_limit: download budget exceeded")

    opts = _ydl_opts(cfg, workdir, url)
    opts.update(match_filter=match_filter, progress_hooks=[progress])
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
    except yt_dlp.utils.DownloadError as e:
        log.warning("yt-dlp failed on %s: %s", url, e)
        raise _explain(str(e)) from e

    if rejected:
        raise VideoError("Video vượt ngân sách xử lý của VPS.", limit=True)
    if not isinstance(info, dict):
        raise VideoError("Không có video tải được.")
    if info.get("_type") == "playlist" and info.get("entries"):
        info = next((entry for entry in info["entries"] if isinstance(entry, dict)), {})
    downloads = info.get("requested_downloads") or []
    if not downloads:
        raise VideoError("Không có file video tải được trong ngân sách của VPS.", limit=True)
    sources = [Path(d["filepath"]) for d in downloads if isinstance(d, dict) and d.get("filepath")]
    if not sources or not sources[0].is_file():
        raise VideoError("Không lấy được file video.", limit=True)
    if sum(p.stat().st_size for p in workdir.rglob("*") if p.is_file()) > cfg.max_download_mb * 1024 * 1024:
        raise VideoError("Video vượt giới hạn dung lượng tải.", limit=True)
    try:
        path = _make_telegram_friendly(sources[0], cfg)
        probe = _probe(path)
    except (subprocess.SubprocessError, OSError, ValueError) as e:
        raise VideoError("Không xử lý được file video này.") from e
    vstream = next(s for s in probe["streams"] if s.get("codec_type") == "video")
    return Video(
        path=path,
        title=(info.get("title") or "").strip(),
        description=(info.get("description") or "").strip(),
        uploader=(info.get("uploader") or info.get("channel") or "").strip(),
        # direct files and some Instagram posts carry no duration in their metadata
        duration=int(info.get("duration") or float(probe["format"].get("duration") or 0)),
        width=vstream.get("width"),
        height=vstream.get("height"),
    )
