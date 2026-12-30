import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from tele_view.config import load_config
from tele_view.media_errors import VideoError
from tele_view.video_worker import _error_payload, _restore_error, download_isolated, run_worker


class VideoWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_success_and_timeout(self):
        output = await run_worker([sys.executable, "-c", "import sys; print(sys.stdin.read())"], b"fixture", 5)
        self.assertEqual(output.strip(), b"fixture")
        with self.assertRaises(VideoError) as caught:
            await run_worker([sys.executable, "-c", "import time; time.sleep(60)"], b"", 0.1)
        self.assertEqual(caught.exception.code, "media_job_timeout")
        self.assertTrue(caught.exception.limit)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux process group check")
    async def test_cancellation_kills_child_process_group(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "child.pid"
            code = (
                "import subprocess,sys,time,pathlib;"
                "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']);"
                "pathlib.Path(sys.argv[1]).write_text(str(p.pid));time.sleep(60)"
            )
            task = asyncio.create_task(run_worker([sys.executable, "-c", code, str(marker)], b"", 30))
            try:
                for _ in range(100):
                    if marker.exists() and marker.read_text():
                        break
                    await asyncio.sleep(0.025)
                self.assertTrue(marker.exists())
                pid = int(marker.read_text())
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                for _ in range(100):
                    status = Path(f"/proc/{pid}/stat")
                    try:
                        state = status.read_text().rsplit(")", 1)[1].strip().split()[0]
                    except FileNotFoundError:
                        break
                    if state == "Z":
                        break
                    await asyncio.sleep(0.025)
                else:
                    self.fail("worker descendant still running")
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

    def test_error_diagnostics_survive_process_boundary(self):
        original = VideoError("temporary", code="network", http_status=503)
        original.detail = "timeout"
        restored = _restore_error(_error_payload(original))
        self.assertEqual((restored.code, restored.http_status, restored.detail), ("network", 503, "timeout"))

    async def test_config_scope_and_video_path(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "BOT_TOKEN": "not-a-real-token", "DATA_DIR": tmp, "TIKTOK_PROXY_ENABLED": "true",
            "TIKTOK_PROXY": "http://vpngate:8888", "TIKTOK_PROXY_CHAT_IDS": "123",
        }, clear=True):
            cfg = load_config().for_chat(123)
            root = Path(tmp)
            path = root / "test.mp4"
            path.write_bytes(b"fixture")
            output = json.dumps({"video": {"path": str(path), "title": "title", "description": "",
                                           "uploader": "", "duration": 1, "width": 2, "height": 2}}).encode()
            with patch("tele_view.video_worker.run_worker", AsyncMock(return_value=output)) as worker:
                result = await download_isolated("https://www.tiktok.com/@a/video/1", cfg, root)
            self.assertEqual(result.path, path)
            payload = json.loads(worker.await_args.args[1])
            self.assertEqual(payload["config"]["tiktok_proxy"], "http://vpngate:8888")
            self.assertEqual(payload["config"]["bot_token"], "")
            self.assertNotIn("BOT_TOKEN", worker.await_args.kwargs["env"])
            self.assertEqual(worker.await_args.args[2], 1800)
