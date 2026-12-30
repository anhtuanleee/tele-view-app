"""Run one media download in a disposable subprocess, not an unkillable thread.

The Docker target is Linux: child yt-dlp/FFmpeg processes share a new process
group, so the whole job can be terminated before its temporary directory is removed.
"""
import asyncio
import json
import logging
import os
import signal
import sys
from dataclasses import asdict
from pathlib import Path

from .config import Config
from .media_errors import VideoError
from .telemetry import job_id

log = logging.getLogger(__name__)
ERROR_FIELDS = ("detail", "extractor", "target_kind", "warning_detail")


def _error_payload(error):
    return {"message": str(error), "no_video": error.no_video, "blocked": error.blocked,
            "limit": error.limit, "code": error.code, "upstream_status": error.upstream_status,
            "http_status": error.http_status,
            **{name: getattr(error, name) for name in ERROR_FIELDS}}


def _restore_error(payload):
    error = VideoError(**{key: payload[key] for key in
                         ("message", "no_video", "blocked", "limit", "code", "upstream_status", "http_status")})
    for name in ERROR_FIELDS:
        setattr(error, name, payload[name])
    return error


async def _terminate(proc, communicate):
    # Always kill the process group even if its leader already exited.
    # The leader's descendants may still have inherited stdio.
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        elif proc.returncode is None:
            proc.kill()
    except ProcessLookupError:
        pass
    try:
        await asyncio.wait_for(asyncio.shield(communicate), timeout=10)
    except (TimeoutError, OSError):
        communicate.cancel()
        await asyncio.gather(communicate, return_exceptions=True)


async def run_worker(command, payload, timeout, *, env=None):
    """Bound the entire subprocess and clean up on timeout or cancellation."""
    proc = await asyncio.create_subprocess_exec(
        *command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=None, start_new_session=(os.name == "posix"), env=env,
    )
    communicate = asyncio.create_task(proc.communicate(payload))
    try:
        stdout, _ = await asyncio.wait_for(asyncio.shield(communicate), timeout=timeout)
    except TimeoutError as exc:
        await _terminate(proc, communicate)
        raise VideoError("Tác vụ tải/xử lý video vượt thời gian cho phép.", limit=True,
                         code="media_job_timeout") from exc
    except (asyncio.CancelledError, OSError):
        await _terminate(proc, communicate)
        raise
    if proc.returncode != 0:
        raise VideoError("Tiến trình xử lý video kết thúc bất thường.", code="worker_failed")
    return stdout


async def download_isolated(url: str, cfg: Config, workdir: Path, *, origin: str | None = None):
    from .video import Video

    workdir = workdir.resolve()
    config = asdict(cfg)
    # Chat scope has already been applied by the caller. The child needs
    # neither Telegram credentials nor the chat allowlist.
    config.update(bot_token="", data_dir=str(cfg.data_dir), allowed_chat_ids=[], tiktok_proxy_chat_ids=[])
    payload = json.dumps({"url": url, "config": config, "workdir": str(workdir), "job": job_id.get(), "origin": origin}).encode()
    env = dict(os.environ)
    env.pop("BOT_TOKEN", None)
    try:
        raw = await run_worker([sys.executable, "-c", "from tele_view.video_worker import main; main()"],
                               payload, cfg.media_job_timeout_seconds, env=env)
        if len(raw) > 128 * 1024:
            raise ValueError("worker result too large")
        response = json.loads(raw)
        if not isinstance(response, dict):
            raise ValueError("invalid worker result")
        if "error" in response:
            raise _restore_error(response["error"])
        result = response["video"]
        path = Path(result["path"]).resolve()
        if path.parent != workdir or not path.is_file() or not 0 < path.stat().st_size <= cfg.max_upload_bytes:
            raise ValueError("invalid worker output")
        result["path"] = path
        return Video(**result)
    except VideoError:
        raise
    except (ValueError, TypeError, KeyError, OSError) as exc:
        log.warning("event=worker.failed job=%s error_type=%s", job_id.get(), type(exc).__name__)
        raise VideoError("Không nhận được kết quả xử lý video.", code="worker_failed") from exc


def main():
    from .video import download

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        request = json.load(sys.stdin)
        config = request["config"]
        config.update(data_dir=Path(config["data_dir"]),
                      allowed_chat_ids=frozenset(config["allowed_chat_ids"]),
                      tiktok_proxy_chat_ids=frozenset(config["tiktok_proxy_chat_ids"]))
        job_id.set(request["job"])
        v = download(request["url"], Config(**config), Path(request["workdir"]), origin=request.get("origin"))
        result = asdict(v)
        result.update(path=str(v.path), title=v.title[:5000], description=v.description[:5000], uploader=v.uploader[:512])
        response = {"video": result}
    except VideoError as e:
        response = {"error": _error_payload(e)}
    except Exception as exc:
        log.warning("event=worker.failed job=%s error_type=%s", job_id.get(), type(exc).__name__)
        response = {"error": _error_payload(VideoError("Lỗi tiến trình xử lý video.", code="worker_failed"))}
    print(json.dumps(response), flush=True)
