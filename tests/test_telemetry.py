"""Regression tests: safe diagnostics and job correlation, no live services."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import yt_dlp

from tele_view import video
from tele_view.media_errors import VideoError
from tele_view.telemetry import job_id


class DiagnosticTests(unittest.TestCase):
    def test_warning_does_not_log_secrets(self):
        logger = video._YdlLogger()
        with self.assertLogs("tele_view.video", level="WARNING") as logs:
            logger.warning("[TikTok] 123: Video not available, status code 10231; https://example.com/?token=secret")
        output = "\n".join(logs.output)
        self.assertIn("reason=tiktok_10231", output)
        self.assertIn("upstream_status=10231", output)
        self.assertNotIn("secret", output)
        self.assertNotIn("example.com", output)

    def test_extractor_failure_has_stage_status_and_job(self):
        cfg = SimpleNamespace(tiktok_proxy=None, max_video_seconds=900, min_free_mb=0, max_download_mb=0,
                              cookies_file=None, cookies_from_browser=None, youtube_proxy=None)
        token = job_id.set("testjob")
        try:
            with tempfile.TemporaryDirectory() as tmp, patch.object(video.yt_dlp, "YoutubeDL") as factory:
                factory.return_value.__enter__.return_value.extract_info.side_effect = yt_dlp.utils.DownloadError(
                    "[TikTok] 123: Video not available, status code 10231; https://example.com/?token=secret")
                with self.assertLogs("tele_view.video", level="INFO") as logs, self.assertRaises(VideoError) as failure:
                    video.download("https://vt.tiktok.com/example/", cfg, Path(tmp))
                self.assertEqual(failure.exception.code, "tiktok_10231")
            output = "\n".join(logs.output)
            self.assertIn("event=extract.start job=testjob", output)
            self.assertIn("event=extract.failed job=testjob", output)
            self.assertIn("upstream_status=10231", output)
            self.assertNotIn("secret", output)
            self.assertNotIn("event=upload", output)
        finally:
            job_id.reset(token)


class CorrelationTests(unittest.IsolatedAsyncioTestCase):
    async def test_thread_correlation_and_independent_jobs(self):
        async def worker(key):
            token = job_id.set(key)
            try:
                return await asyncio.to_thread(job_id.get)
            finally:
                job_id.reset(token)
        self.assertEqual(await asyncio.gather(worker("a"), worker("b")), ["a", "b"])
        self.assertEqual(job_id.get(), "-")
