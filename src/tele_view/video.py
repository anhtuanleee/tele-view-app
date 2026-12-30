import json
import logging
import shutil
import subprocess
import math
import time
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from urllib.parse import urlparse

import yt_dlp

from .config import Config, platform_proxy, country_route_required
from .links import classify, is_youtube, normalize_url
from .limits import reject_info
from .media_errors import (VideoError, REDDIT_GATE_CODES, explain_error as _explain,
                           extractor_diagnostics, extractor_kind, url_kind)
from .telemetry import job_id

log = logging.getLogger(__name__)

# Prefer a single H.264/AAC MP4 (no merge or re-encoding), then separate
# compatible streams, then the original selector as a fallback. A missing
# dimension or a higher-resolution-only source must not prevent downloading.
# This selects formats already offered by the extractor; it does not change
# player clients, authentication, permissions, or access restrictions.
SHORTS_FORMAT = (
    "b[ext=mp4][vcodec^=avc1][acodec^=mp4a][width<=1280][height<=1280]/"
    "bv[ext=mp4][vcodec^=avc1][width<=1280][height<=1280]+ba[ext=m4a]/"
    "b[width<=1280][height<=1280]/"
    "bv[width<=1280][height<=1280]+ba/bv*+ba/b"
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
    """Capture structured diagnostics instead of raw yt-dlp text (may contain secrets)."""

    def __init__(self, platform: str | None = None):
        self.platform = platform
        self.challenge = None
        self.last_extractor = "none"
        self.last_warning = "none"
        self.reddit_gate_statuses = set()

    def debug(self, msg: str) -> None:
        # Track the last recognized extractor, without logging raw debug text.
        extractor = extractor_kind(msg)
        if extractor != "none":
            self.last_extractor = extractor

    def warning(self, msg: str) -> None:
        # YouTube's real failure reasons (bot checks, blocked clients) only show up as warnings
        # before the generic "Failed to extract any player response"
        error = _explain(msg, platform=self.platform)
        detail, extractor, _ = extractor_diagnostics(msg)
        self.last_warning = detail
        if self.platform == "reddit" and error.code in REDDIT_GATE_CODES and error.http_status in (401, 403):
            self.reddit_gate_statuses.add(error.http_status)
        if extractor != "none":
            self.last_extractor = extractor
        lowered = msg.lower()
        # A skipped format/PO-token client warning is not itself a content access
        # restriction. Only ignore precise technical warnings, never explicit gates.
        if error.code in ("unavailable", "login_required") and any(
            text in lowered for text in ("formats have been skipped as they are missing a url",
                                         "po token provider is not available",
                                         "po token is not available")
        ) and not any(text in lowered for text in ("sign in", "log in", "login required", "authentication required", "private video")):
            log.warning("event=extract.warning job=%s reason=format_or_token_warning", job_id.get())
            return
        # A player may fail with a generic extractor error after reporting a challenge.
        # Keep explicit restrictions (if present) ahead of a generic login/bot challenge.
        if error.blocked and error.code != "unsupported":
            if self.challenge is None or (
                self.challenge.code in ("bot_check", "login_required", *REDDIT_GATE_CODES)
                and error.code not in ("bot_check", "login_required", *REDDIT_GATE_CODES)
            ):
                self.challenge = error
        log.warning("event=extract.warning job=%s reason=%s detail=%s extractor=%s upstream_status=%s http_status=%s",
                    job_id.get(), error.code, detail, self.last_extractor, error.upstream_status, error.http_status)

    info = error = debug


def download_route(cfg: Config, url: str, platform: str | None = None) -> str:
    if platform_proxy(cfg, platform or classify(url)):
        return "vpn"
    if country_route_required(cfg, platform or classify(url)):
        return "direct_sg"
    if cfg.youtube_proxy and is_youtube(url):
        return "youtube_proxy"
    return "direct"


def _ydl_opts(cfg: Config, workdir: Path, url: str, platform: str | None = None) -> dict:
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
        "logger": _YdlLogger(platform or classify(url)),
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
    route = download_route(cfg, url, platform)
    # Never send stored user sessions over a volunteer VPN gateway.
    if route == "vpn":
        opts["proxy"] = platform_proxy(cfg, platform or classify(url))
        opts["socket_timeout"] = cfg.proxy_timeout_seconds
        opts["retries"] = 0
        opts["fragment_retries"] = 0
        opts["extractor_retries"] = 0
    else:
        if cfg.cookies_file:
            opts["cookiefile"] = cfg.cookies_file
        if cfg.cookies_from_browser:
            opts["cookiesfrombrowser"] = (cfg.cookies_from_browser,)
        if route == "youtube_proxy":
            opts["proxy"] = cfg.youtube_proxy
        elif route == "direct_sg":
            # yt-dlp uses an empty proxy string to explicitly disable inherited proxies.
            opts["proxy"] = ""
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


def _positive_seconds(value) -> float | None:
    try:
        seconds = float(value)
        return seconds if math.isfinite(seconds) and seconds > 0 else None
    except (ValueError, TypeError, OverflowError):
        return None


def _media_duration(info: dict) -> float | None:
    """Use container duration and actual stream timing; some valid files have N/A."""
    durations = []
    if value := _positive_seconds(info.get("format", {}).get("duration")):
        durations.append(value)
    for stream in info.get("streams", []):
        if stream.get("codec_type") not in ("video", "audio"):
            continue
        value = _positive_seconds(stream.get("duration"))
        if value is None:
            try:
                value = _positive_seconds(Fraction(str(stream["duration_ts"])) * Fraction(stream["time_base"]))
            except (KeyError, TypeError, ValueError, ZeroDivisionError, OverflowError):
                pass
        if value is not None:
            durations.append(value)
    return max(durations, default=None)


def _checked_duration(info: dict, cfg: Config) -> float:
    duration = _media_duration(info)
    if duration is None:
        raise VideoError("Không xác định được thời lượng video.", code="unknown_duration")
    if duration > cfg.max_video_seconds:
        raise VideoError(f"Video dài hơn {cfg.max_video_seconds / 60:g} phút.", limit=True, code="duration_limit")
    return duration


def _ffmpeg(args: list[str], cfg: Config) -> None:
    try:
        proc = subprocess.run(["ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                               "-threads", str(cfg.ffmpeg_threads), "-filter_threads", "1", *args],
                              capture_output=True, text=True, timeout=cfg.ffmpeg_timeout or None)
    except subprocess.TimeoutExpired as e:
        raise VideoError("Xử lý video quá thời gian cho phép của VPS.", limit=True, code="ffmpeg_timeout") from e
    if proc.returncode != 0:
        log.warning("event=ffmpeg.failed job=%s exit_code=%d", job_id.get(), proc.returncode)
        raise VideoError("Không xử lý được file video này.", code="ffmpeg_failed")


def _make_telegram_friendly(src: Path, cfg: Config) -> Path:
    """Prefer lossless H.264/HEVC MP4 remux; transcode only where necessary."""
    max_bytes = cfg.max_upload_bytes
    info = _probe(src)
    vstream = next((s for s in info["streams"] if s.get("codec_type") == "video"), None)
    if vstream is None:
        # e.g. TikTok photo slideshows, which yt-dlp returns as audio only
        raise VideoError("Bài này không có video (có thể là bài ảnh).", no_video=True)
    duration = _checked_duration(info, cfg)
    size = src.stat().st_size
    if cfg.max_download_mb and size > cfg.max_download_mb * 1024 * 1024:
        raise _explain("TeleView_limit: download_size")
    # The source can be larger than Telegram's upload limit; reserve the space
    # for the output in addition to the host's disk safety floor.
    if shutil.disk_usage(src.parent).free < cfg.min_free_mb * 1024 * 1024 + max_bytes:
        raise _explain("TeleView_limit: disk_space")
    dst = src.with_name(src.stem + ".tg.mp4")

    audio = next((s for s in info["streams"] if s.get("codec_type") == "audio"), None)
    if vstream.get("codec_name") in ("h264", "hevc") and size <= max_bytes:
        # Preserve the original fast path, even with non-AAC input audio.
        audio_args = ["-c:a", "copy"] if audio is None or audio.get("codec_name") == "aac" else ["-c:a", "aac", "-b:a", "96k"]
        tag_args = ["-tag:v", "hvc1"] if vstream.get("codec_name") == "hevc" else []
        try:
            _ffmpeg(["-i", str(src), "-map", "0:v:0", "-map", "0:a:0?",
                     "-c:v", "copy", *audio_args, *tag_args, "-movflags", "+faststart", str(dst)], cfg)
        except VideoError as error:
            if error.limit:
                raise
            log.info("event=process.remux_fallback job=%s reason=%s", job_id.get(), error.code)
        else:
            if dst.is_file() and 0 < dst.stat().st_size <= max_bytes:
                log.info("event=process.remux job=%s bytes=%d", job_id.get(), dst.stat().st_size)
                return dst
        # A failed remux or overhead can require a full re-encode.
        dst.unlink(missing_ok=True)
    audio_kbps = 96
    video_kbps = int(max_bytes * 8 * 0.9 / duration / 1000) - audio_kbps
    if video_kbps < 150:
        raise VideoError(f"Video quá dài ({int(duration // 60)} phút) so với giới hạn upload.", limit=True)
    video_kbps = min(video_kbps, 2500)
    log.info("event=process.transcode job=%s target_kbps=%d duration_s=%.2f", job_id.get(), video_kbps, duration)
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


def _downloaded_source(info: dict, workdir: Path) -> Path:
    """Recover a completed file if yt-dlp changes its result metadata."""
    root = workdir.resolve()
    extensions = {".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v", ".ts", ".flv", ".mpeg", ".mpg", ".3gp", ".m4a", ".mp3", ".opus", ".ogg", ".aac"}
    def candidate(value, *, inferred=False):
        if not isinstance(value, (str, Path)):
            return None
        path = Path(value).resolve()
        if (path.parent == root and path.is_file() and path.stat().st_size > 0
                and path.suffix.lower() != ".part" and (not inferred or path.suffix.lower() in extensions)):
            return path
        return None

    # Final postprocessed filepath is preferred over the pre-merge name.
    for item in [info, *(info.get("requested_downloads") or [])]:
        if isinstance(item, dict):
            if path := candidate(item.get("filepath")):
                return path
    # Unique completed video/audio only. Never choose thumbnails/parts or guess among multiple files.
    files = [p for p in (candidate(path, inferred=True) for path in root.iterdir()) if p is not None]
    if len(files) == 1:
        return files[0]
    raise VideoError("Không lấy được file video.", code="missing_download")


def download(url: str, cfg: Config, workdir: Path, *, origin: str | None = None) -> Video:
    """Blocking download, with origin retained for validated adapter CDN URLs."""
    platform = origin or classify(url) or "direct_media"
    started = time.monotonic()
    route = download_route(cfg, url, platform)
    log.info("event=extract.start job=%s platform=%s route=%s input_kind=%s max_duration_s=%d",
             job_id.get(), platform, route, url_kind(url), cfg.max_video_seconds)
    if platform == "youtube":
        # Remove tracking; use the canonical Shorts URL. Keep classification as Shorts.
        key = urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]
        url = f"https://www.youtube.com/shorts/{key}"
    if platform == "reddit":
        url = normalize_url(url)
    workdir.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(workdir).free < cfg.min_free_mb * 1024 * 1024:
        raise _explain("TeleView_limit: disk_space")
    rejected = None
    download_started = False

    def match_filter(info, *, incomplete=False):
        nonlocal rejected
        rejected = reject_info(info, cfg)
        return rejected

    def progress(data):
        nonlocal download_started
        if not download_started and data.get("status") in ("downloading", "finished"):
            download_started = True
            log.info("event=download.start job=%s platform=%s", job_id.get(), platform)
        # No total elapsed-time cutoff. Stop only for a prohibited video or
        # depleted disk; optional local download caps still work if enabled.
        reason = reject_info(data.get("info_dict") or {}, cfg)
        if reason:
            raise yt_dlp.utils.DownloadError(reason)
        if cfg.max_download_mb and (data.get("downloaded_bytes") or 0) > cfg.max_download_mb * 1024 * 1024:
            raise yt_dlp.utils.DownloadError("TeleView_limit: download_size")
        if shutil.disk_usage(workdir).free < cfg.min_free_mb * 1024 * 1024:
            raise yt_dlp.utils.DownloadError("TeleView_limit: disk_space")

    opts = _ydl_opts(cfg, workdir, url, platform)
    opts.update(match_filter=match_filter, progress_hooks=[progress])
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
    except yt_dlp.utils.DownloadError as e:
        error = _explain(rejected or str(e), platform=platform)
        if route == "vpn" and not error.blocked and not error.limit:
            raw = str(e).lower()
            if any(marker in raw for marker in ("proxyerror", "proxy error", "proxy connection",
                                                "connect tunnel failed", "tunnel connection failed",
                                                "unable to connect to proxy", "failed to connect to vpngate")):
                error = VideoError("VPN Gateway chưa sẵn sàng. Thử lại sau.", code="proxy_unavailable")
        challenge = opts["logger"].challenge
        if challenge is not None and (
            error.code in ("unknown", "extractor", "no_video", "no_formats", "parse_failure", "format_unavailable", "unsupported")
            or (error.code in ("bot_check", "login_required")
                and challenge.code not in ("bot_check", "login_required"))
            or (platform == "reddit" and error.code in REDDIT_GATE_CODES
                and challenge.code in ("private", "age_restricted", "restricted", "geo_restricted", "removed"))
        ):
            error = challenge
        detail, extractor, target = extractor_diagnostics(rejected or str(e))
        error.detail = detail
        error.extractor = extractor if extractor != "none" else opts["logger"].last_extractor
        error.target_kind = target
        error.warning_detail = opts["logger"].last_warning
        # Authentication failures may be reported after a specific HTTP warning.
        # Preserve only an unambiguous matching Reddit gate status.
        statuses = opts["logger"].reddit_gate_statuses
        if platform == "reddit" and error.code in REDDIT_GATE_CODES and error.http_status is None and len(statuses) == 1:
            error.http_status = next(iter(statuses))
        log.warning("event=%s job=%s platform=%s route=%s reason=%s detail=%s extractor=%s "
                    "target_kind=%s warning_detail=%s upstream_status=%s http_status=%s elapsed_s=%.2f",
                    "download.failed" if download_started else "extract.failed",
                    job_id.get(), platform, route, error.code, error.detail, error.extractor,
                    error.target_kind, error.warning_detail, error.upstream_status, error.http_status,
                    time.monotonic() - started)
        raise error from e

    if rejected:
        raise _explain(rejected)
    if not isinstance(info, dict):
        raise VideoError("Không có video tải được.")
    if info.get("_type") == "playlist" and info.get("entries"):
        info = next((entry for entry in info["entries"] if isinstance(entry, dict)), {})
    if reason := reject_info(info, cfg):
        raise _explain(reason)
    source = _downloaded_source(info, workdir)
    if cfg.max_download_mb and sum(p.stat().st_size for p in workdir.rglob("*") if p.is_file()) > cfg.max_download_mb * 1024 * 1024:
        raise _explain("TeleView_limit: download_size")
    log.info("event=download.complete job=%s platform=%s route=%s bytes=%d elapsed_s=%.2f",
             job_id.get(), platform, route, source.stat().st_size, time.monotonic() - started)
    processing_started = time.monotonic()
    log.info("event=process.start job=%s platform=%s", job_id.get(), platform)
    try:
        path = _make_telegram_friendly(source, cfg)
        probe = _probe(path)
        actual_duration = _checked_duration(probe, cfg)
        vstream = next((s for s in probe["streams"] if s.get("codec_type") == "video"), None)
        if vstream is None or vstream.get("codec_name") not in ("h264", "hevc"):
            raise VideoError("File đầu ra không có video hợp lệ.", code="output_invalid")
    except VideoError as e:
        log.warning("event=process.failed job=%s platform=%s reason=%s elapsed_s=%.2f",
                    job_id.get(), platform, e.code, time.monotonic() - processing_started)
        raise
    except (subprocess.SubprocessError, OSError, ValueError) as e:
        log.warning("event=process.failed job=%s platform=%s reason=processing_error error_type=%s elapsed_s=%.2f",
                    job_id.get(), platform, type(e).__name__, time.monotonic() - processing_started)
        raise VideoError("Không xử lý được file video này.", code="processing_error") from e
    log.info("event=video.ready job=%s platform=%s duration_s=%.2f width=%s height=%s bytes=%d codec=%s elapsed_s=%.2f",
             job_id.get(), platform, actual_duration, vstream.get("width"), vstream.get("height"),
             path.stat().st_size, vstream.get("codec_name"), time.monotonic() - processing_started)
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
