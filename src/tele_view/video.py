import json
import logging
import shutil
import subprocess
import math
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import yt_dlp

from .config import Config
from .links import classify, is_youtube
from .limits import reject_info
from .media_errors import VideoError, explain_error as _explain

log = logging.getLogger(__name__)

# Prefer a single H.264/AAC MP4 (no merge or re-encoding), then separate
# compatible streams, then other video+audio formats. Bound both dimensions
# so landscape and portrait Shorts can reach 720p without selecting 4K.
# This selects formats already offered by the extractor; it does not change
# player clients, authentication, permissions, or access restrictions.
SHORTS_FORMAT = (
    "b[ext=mp4][vcodec^=avc1][acodec^=mp4a][width<=1280][height<=1280]/"
    "bv[ext=mp4][vcodec^=avc1][width<=1280][height<=1280]+ba[ext=m4a]/"
    "b[width<=1280][height<=1280]/"
    "bv[width<=1280][height<=1280]+ba"
)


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

    def __init__(self):
        self.challenge = None

    def debug(self, msg: str) -> None:
        log.debug(msg)

    def warning(self, msg: str) -> None:
        # YouTube's real failure reasons (bot checks, blocked clients) only show up as warnings
        # before the generic "Failed to extract any player response"
        error = _explain(msg)
        # A player may fail with a generic extractor error after reporting a challenge.
        # Keep explicit restrictions (if present) ahead of a generic login/bot challenge.
        if error.blocked and error.code != "unsupported":
            if self.challenge is None or (
                self.challenge.code in ("bot_check", "login_required")
                and error.code not in ("bot_check", "login_required")
            ):
                self.challenge = error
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
        "js_runtimes": {"deno": {}, "node": {}, "bun": {}},
    }
    if cfg.max_download_mb:
        opts["max_filesize"] = cfg.max_download_mb * 1024 * 1024
    if classify(url) == "youtube":
        opts["format"] = SHORTS_FORMAT
        # H.264/AAC are preferred before expensive AV1/VP9 transcoding.
        opts["format_sort"] = ["res:720", "vcodec:h264", "acodec:aac", "ext:mp4:m4a"]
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
                              capture_output=True, text=True, timeout=cfg.ffmpeg_timeout or None)
    except subprocess.TimeoutExpired as e:
        raise VideoError("Xử lý video quá thời gian cho phép của VPS.", limit=True) from e
    if proc.returncode != 0:
        log.warning("ffmpeg failed: %s", proc.stderr.strip()[-500:])
        raise VideoError("Không xử lý được file video này.")


def _make_telegram_friendly(src: Path, cfg: Config) -> Path:
    """Ensure H.264/AAC MP4 with faststart for Telegram playback and respect the upload limit."""
    max_bytes = cfg.max_upload_bytes
    info = _probe(src)
    vstream = next((s for s in info["streams"] if s.get("codec_type") == "video"), None)
    if vstream is None:
        # e.g. TikTok photo slideshows, which yt-dlp returns as audio only
        raise VideoError("Bài này không có video (có thể là bài ảnh).", no_video=True)
    duration = float(info["format"].get("duration") or 0)
    size = src.stat().st_size
    if not math.isfinite(duration) or duration <= 0:
        raise VideoError("Không xác định được thời lượng video.", code="unknown_duration")
    if duration > cfg.max_video_seconds:
        raise VideoError(f"Video dài hơn {cfg.max_video_seconds / 60:g} phút.", limit=True, code="duration_limit")
    if cfg.max_download_mb and size > cfg.max_download_mb * 1024 * 1024:
        raise _explain("TeleView_limit: download_size")
    # The source can be larger than Telegram's upload limit; reserve the space
    # for the output in addition to the host's disk safety floor.
    if shutil.disk_usage(src.parent).free < cfg.min_free_mb * 1024 * 1024 + max_bytes:
        raise _explain("TeleView_limit: disk_space")
    dst = src.with_name(src.stem + ".tg.mp4")

    audio = [s for s in info["streams"] if s.get("codec_type") == "audio"]
    if (vstream.get("codec_name") == "h264" and size <= max_bytes
            and all(s.get("codec_name") == "aac" for s in audio)):
        _ffmpeg(["-i", str(src), "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", "-movflags", "+faststart", str(dst)], cfg)
        if dst.stat().st_size <= max_bytes:
            return dst
        # Remux overhead can push a nearly full-size video over Telegram's limit.
        # Re-encode instead of rejecting a playable source.
        dst.unlink(missing_ok=True)
    audio_kbps = 96
    video_kbps = int(max_bytes * 8 * 0.9 / duration / 1000) - audio_kbps
    if video_kbps < 150:
        raise VideoError(f"Video quá dài ({int(duration // 60)} phút) so với giới hạn upload.", limit=True)
    video_kbps = min(video_kbps, 2500)
    _ffmpeg([
        "-i", str(src),
        "-map", "0:v:0", "-map", "0:a:0?",
        "-vf", "scale=w='if(gte(iw,ih),min(1280,iw),min(720,iw))':"
               "h='if(gte(iw,ih),min(720,ih),min(1280,ih))':"
               "force_original_aspect_ratio=decrease:force_divisible_by=2",
        "-pix_fmt", "yuv420p",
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
    if classify(url) == "youtube":
        # Remove tracking; use the canonical Shorts URL. Keep classification as Shorts.
        key = urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]
        url = f"https://www.youtube.com/shorts/{key}"
    workdir.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(workdir).free < cfg.min_free_mb * 1024 * 1024:
        raise _explain("TeleView_limit: disk_space")
    rejected = None

    def match_filter(info, *, incomplete=False):
        nonlocal rejected
        rejected = reject_info(info, cfg)
        return rejected

    def progress(data):
        # No total elapsed-time cutoff. Stop only for a prohibited video or
        # depleted disk; optional local download caps still work if enabled.
        reason = reject_info(data.get("info_dict") or {}, cfg)
        if reason:
            raise yt_dlp.utils.DownloadError(reason)
        if cfg.max_download_mb and (data.get("downloaded_bytes") or 0) > cfg.max_download_mb * 1024 * 1024:
            raise yt_dlp.utils.DownloadError("TeleView_limit: download_size")
        if shutil.disk_usage(workdir).free < cfg.min_free_mb * 1024 * 1024:
            raise yt_dlp.utils.DownloadError("TeleView_limit: disk_space")

    opts = _ydl_opts(cfg, workdir, url)
    opts.update(match_filter=match_filter, progress_hooks=[progress])
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
    except yt_dlp.utils.DownloadError as e:
        error = _explain(rejected or str(e))
        challenge = opts["logger"].challenge
        if challenge is not None and (
            error.code in ("unknown", "extractor", "no_video", "format_unavailable")
            or (error.code in ("bot_check", "login_required")
                and challenge.code not in ("bot_check", "login_required"))
        ):
            error = challenge
        log.warning("yt-dlp download failed: reason=%s", error.code)
        raise error from e

    if rejected:
        raise _explain(rejected)
    if not isinstance(info, dict):
        raise VideoError("Không có video tải được.")
    if info.get("_type") == "playlist" and info.get("entries"):
        info = next((entry for entry in info["entries"] if isinstance(entry, dict)), {})
    if reason := reject_info(info, cfg):
        raise _explain(reason)
    downloads = info.get("requested_downloads") or []
    if not downloads:
        raise VideoError("Trình tải không trả về file video.", code="missing_download")
    sources = [Path(d["filepath"]) for d in downloads if isinstance(d, dict) and d.get("filepath")]
    if not sources or not sources[0].is_file():
        raise VideoError("Không lấy được file video.", code="missing_download")
    if cfg.max_download_mb and sum(p.stat().st_size for p in workdir.rglob("*") if p.is_file()) > cfg.max_download_mb * 1024 * 1024:
        raise _explain("TeleView_limit: download_size")
    try:
        path = _make_telegram_friendly(sources[0], cfg)
        probe = _probe(path)
    except (subprocess.SubprocessError, OSError, ValueError) as e:
        raise VideoError("Không xử lý được file video này.") from e
    actual_duration = float(probe["format"].get("duration") or 0)
    if not math.isfinite(actual_duration) or actual_duration <= 0:
        raise VideoError("Không xác định được thời lượng video đầu ra.", code="unknown_duration")
    if actual_duration > cfg.max_video_seconds:
        raise VideoError(f"Video dài hơn {cfg.max_video_seconds / 60:g} phút.", limit=True, code="duration_limit")
    vstream = next((s for s in probe["streams"] if s.get("codec_type") == "video"), None)
    if vstream is None or vstream.get("codec_name") != "h264":
        raise VideoError("File đầu ra không có video H.264 hợp lệ.", code="output_invalid")
    log.info("video ready: platform=%s width=%s height=%s bytes=%d codec=%s",
             classify(url), vstream.get("width"), vstream.get("height"), path.stat().st_size,
             vstream.get("codec_name"))
    return Video(
        path=path,
        title=(info.get("title") or "").strip(),
        description=(info.get("description") or "").strip(),
        uploader=(info.get("uploader") or info.get("channel") or "").strip(),
        # direct files and some Instagram posts carry no duration in their metadata
        duration=int(actual_duration),
        width=vstream.get("width"),
        height=vstream.get("height"),
    )
