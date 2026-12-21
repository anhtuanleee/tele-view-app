"""Operator-only diagnostic: download one authorized public Shorts, TikTok or Reddit video, no Telegram upload."""
import argparse
import json
import logging
import tempfile
import time
from importlib.metadata import version
from pathlib import Path

from .config import load_config
from .links import classify
from .video import VideoError, _probe, download, download_route


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", help="A public YouTube Shorts, TikTok or Reddit URL that you are permitted to download")
    args = parser.parse_args()
    platform = classify(args.url)
    if platform not in ("youtube", "tiktok", "reddit"):
        parser.error("Requires a YouTube Shorts, TikTok or Reddit URL")
    cfg = load_config()
    started = time.monotonic()
    # No bot token, URLs with query parameters, or cookies in the JSON output.
    result = {"platform": platform, "route": download_route(cfg, args.url), "max_duration_s": cfg.max_video_seconds, "yt_dlp": version("yt-dlp"),
              "yt_dlp_ejs": version("yt-dlp-ejs")}
    try:
        with tempfile.TemporaryDirectory(dir=cfg.data_dir, prefix="probe-") as tmp:
            media = download(args.url, cfg, Path(tmp))
            info = _probe(media.path)
            result.update(status="video_ready", size_bytes=media.path.stat().st_size,
                          duration_seconds=media.duration, width=media.width, height=media.height,
                          video_codec=next((s["codec_name"] for s in info["streams"]
                                            if s["codec_type"] == "video"), None),
                          audio_codec=next((s["codec_name"] for s in info["streams"]
                                            if s["codec_type"] == "audio"), None))
    except VideoError as e:
        result.update(status="video_failed", reason=e.code, message=str(e),
                      upstream_status=e.upstream_status, http_status=e.http_status,
                      detail=e.detail, extractor=e.extractor, target_kind=e.target_kind,
                      warning_detail=e.warning_detail)
    except Exception:
        # Avoid printing exception strings with URL/cookies.
        result.update(status="video_failed", reason="runtime_error",
                      message="Kiểm tra runtime/container logs.")
    result["elapsed_seconds"] = round(time.monotonic() - started, 2)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "video_ready" else 1


if __name__ == "__main__":
    # Output is concise JSON rather than printing raw extractor warnings.
    logging.disable(logging.CRITICAL)
    raise SystemExit(main())
