import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from tele_view import TeleView, _video_caption, _visible_len
from tele_view.health import Health
from tele_view.media_errors import VideoError
from tele_view.post import Media, Post
from tele_view.retry import retryable
from tele_view.telemetry import job_id
from tele_view.translate import Translation


class JobSafetyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        cfg = SimpleNamespace(data_dir=Path(self.tmp.name), max_jobs=1, cache_ttl_seconds=0,
                              max_pending_jobs=8, max_per_chat_pending=2, max_album_videos=2,
                              media_job_timeout_seconds=1800, translate_to=None, allowed_chat_ids=frozenset())
        cfg.for_chat = lambda _: cfg
        self.app = TeleView(cfg)
        self.message = SimpleNamespace(message_id=1, chat=SimpleNamespace(id=123),
                                       bot=SimpleNamespace(send_chat_action=AsyncMock()),
                                       answer_photo=AsyncMock(), answer_video=AsyncMock(),
                                       answer_media_group=AsyncMock(), answer=AsyncMock())

    def test_utf16_caption_budget(self):
        v = SimpleNamespace(title="A"*1300, description="", uploader="😀"*100)
        cap = _video_caption(v, "https://x.com/a/status/1", "X")
        self.assertLessEqual(_visible_len(cap), 1024)
        cap = _video_caption(v, "https://x.com/a/status/1", "X", Translation("🌍"*1200, "en"))
        self.assertLessEqual(_visible_len(cap), 1024)
        self.assertIn("Bản gốc", cap)

    async def test_post_caption_budget(self):
        post = Post(author="😀"*150, handle="😀"*150, text="🌍"*1500, note="😀"*300)
        cap = await self.app.post_caption(post, "https://x.com/a/status/1", "X", 1024)
        self.assertLessEqual(_visible_len(cap), 1024)

    async def test_all_transient_album_keeps_retry_reason(self):
        post = Post(media=[Media("video", "https://video.twimg.com/a.mp4"),
                           Media("video", "https://video.twimg.com/b.mp4")])
        error = VideoError("temporary", code="network")
        with patch("tele_view.download_isolated", AsyncMock(side_effect=[error, error])):
            with self.assertRaises(VideoError) as caught:
                await self.app.send_post(self.message, "https://x.com/a/status/1", "X", post)
        self.assertTrue(retryable(caught.exception))
        self.message.answer_media_group.assert_not_awaited()
        self.message.answer_video.assert_not_awaited()

    async def test_partial_album_does_not_request_retry(self):
        post = Post(media=[Media("video", "https://video.twimg.com/a.mp4"),
                           Media("photo", "https://pbs.twimg.com/b.jpg")])
        with patch("tele_view.download_isolated", AsyncMock(side_effect=VideoError("temporary", code="network"))):
            await self.app.send_post(self.message, "https://x.com/a/status/1", "X", post)
        self.message.answer_photo.assert_awaited_once()
        self.assertIn("Bỏ qua 1 mục", self.message.answer_photo.await_args.kwargs["caption"])

    async def test_untrusted_media_never_downloaded(self):
        post = Post(media=[Media("video", "https://example.invalid/a.mp4")])
        with patch("tele_view.download_isolated", AsyncMock()) as download:
            with self.assertRaises(VideoError) as caught:
                await self.app.send_post(self.message, "https://x.com/a/status/1", "X", post)
        self.assertEqual(caught.exception.code, "unsafe_media_url")
        download.assert_not_awaited()

    async def test_overdue_stage_health_reports_503(self):
        token = job_id.set("fixture")
        try:
            self.app._active_since["fixture"] = time.monotonic() - 100
            self.app._stage("media", 30)
            self.assertEqual(self.app.stats()["overdue_jobs"], 0)
            health = Health(None, "fixture", self.app.stats)
            with patch("tele_view.health.version", return_value="test"):
                self.assertEqual((await health._handle(None)).status, 200)
                self.app._active_deadlines["fixture"] = ("media", time.monotonic() - 1)
                response = await health._handle(None)
            self.assertEqual(response.status, 503)
            self.assertEqual(json.loads(response.text)["jobs"]["overdue_jobs"], 1)
        finally:
            job_id.reset(token)

    async def test_reddit_photo_upload_uses_local_input_file(self):
        self.app.cfg.reddit_proxy = "http://vpngate-sg:8888"
        post = Post(media=[Media("photo", "https://i.redd.it/example.jpg")])
        with patch("tele_view.download_photo", AsyncMock(return_value=Path(self.tmp.name) / "test.jpg")) as fetch:
            await self.app.send_post(self.message, "https://www.reddit.com/r/test/comments/abc123/", "Reddit", post)
        self.assertEqual(fetch.await_args.args[:3], ("reddit", "http://vpngate-sg:8888", post.media[0].url))
        self.assertNotIsInstance(self.message.answer_photo.await_args.args[0], str)
