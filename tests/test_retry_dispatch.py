import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import SendMessage

from tele_view import TeleView
from tele_view.media_errors import VideoError
from tele_view.retry import RetryQueue

URL = "https://www.reddit.com/r/Example/comments/abc123/"


class RetryDispatchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.app = object.__new__(TeleView)
        self.app.cfg = SimpleNamespace(allowed_chat_ids=frozenset(), max_pending_jobs=8,
                                       max_per_chat_pending=2, max_jobs=1)
        self.app.cache = SimpleNamespace(get=Mock(return_value=None))
        self.app.jobs = asyncio.Semaphore(1)
        self.app.processing = self.app.active = self.app.succeeded = self.app.failed = self.app.rejected = 0
        self.app._chat_pending = {}
        self.app._inflight = set()
        self.app._active_since = {}
        self.app._active_deadlines = {}
        self.app._busy_notice_at = 0
        self.app.cleanups = set()
        self.message = SimpleNamespace(chat=SimpleNamespace(id=123), reply=AsyncMock(
            return_value=SimpleNamespace(delete=AsyncMock())))
        self.app._notify_failure = AsyncMock()
        self.app.send_social = AsyncMock()
        self.wake = asyncio.Event()
        async def sleep(_):
            await self.wake.wait()
        self.app.retries = RetryQueue(8, 2, sleep=sleep)

    async def asyncTearDown(self):
        await self.app.retries.close()

    async def test_transient_releases_slot_dedup_and_reuses_job(self):
        error = VideoError("temporary", code="network")
        self.app.send_social.side_effect = [error, None]
        with patch("tele_view.extract_urls", return_value=[URL]), self.assertLogs("tele_view", "INFO") as logs:
            await self.app.handle(self.message)
            self.assertEqual(self.app.processing, 0)
            self.assertEqual(self.app.active, 0)
            self.assertEqual(len(self.app.retries), 1)
            await self.app.handle(self.message)
            self.assertEqual(self.app.send_social.await_count, 1)
            task = self.app.retries.tasks[(123, URL)]
            self.wake.set()
            await task
        self.assertEqual(self.app.send_social.await_count, 2)
        self.assertEqual(self.app.succeeded, 1)
        self.assertEqual(self.app.processing, 0)
        self.assertEqual(self.app._chat_pending, {})
        starts = [line.split("job=")[1].split()[0] for line in logs.output if "event=job.start" in line]
        self.assertEqual(len(starts), 2)
        self.assertEqual(starts[0], starts[1])

    async def test_ambiguous_telegram_send_never_retries(self):
        self.app.send_social.side_effect = TelegramNetworkError(
            method=SendMessage(chat_id=123, text="test"), message="timeout")
        with patch("tele_view.extract_urls", return_value=[URL]):
            await self.app.handle(self.message)
        self.assertEqual(len(self.app.retries), 0)
        self.assertEqual(self.app.send_social.await_count, 1)
        self.assertEqual(self.app.processing, 0)

    async def test_explicit_block_never_retries(self):
        self.app.send_social.side_effect = VideoError("restricted", blocked=True, code="access_denied")
        with patch("tele_view.extract_urls", return_value=[URL]):
            await self.app.handle(self.message)
        self.assertEqual(len(self.app.retries), 0)
        self.assertEqual(self.app.send_social.await_count, 1)


    async def test_reddit_403_returns_persistent_source_not_upload_or_preview(self):
        self.app.send_social.side_effect = VideoError("authentication required", blocked=True,
                                                    code="reddit_auth_required", http_status=403)
        with patch("tele_view.extract_urls", return_value=[URL]), self.assertLogs("tele_view", "INFO") as logs:
            await self.app.handle(self.message)
        self.assertEqual(self.app.failed, 1)
        self.assertEqual(self.app.succeeded, 0)
        self.assertEqual(len(self.app.retries), 0)
        self.app._notify_failure.assert_not_awaited()
        notice = self.message.reply.await_args
        self.assertIn("Mở bài Reddit gốc", notice.args[0])
        self.assertIn(URL.lower(), notice.args[0].lower())
        self.assertTrue(notice.kwargs["link_preview_options"].is_disabled)
        self.assertTrue(any("event=reddit.link_only" in line for line in logs.output))
        self.assertFalse(self.app.cleanups)

    async def test_reddit_nonblocked_media_failure_allows_normal_link_preview(self):
        self.app.send_social.side_effect = VideoError("no formats", code="no_formats")
        with patch("tele_view.extract_urls", return_value=[URL]):
            await self.app.handle(self.message)
        self.assertEqual(self.app.failed, 1)
        self.assertEqual(self.app.succeeded, 0)
        self.assertFalse(self.message.reply.await_args.kwargs["link_preview_options"].is_disabled)

    async def test_reddit_secret_url_not_resent(self):
        self.app.send_social.side_effect = VideoError("denied", blocked=True, code="reddit_access_denied")
        with patch("tele_view.extract_urls", return_value=[URL + "?private_token=secret"]):
            await self.app.handle(self.message)
        self.app._notify_failure.assert_awaited_once()
        self.assertNotIn("secret", self.app._notify_failure.await_args.args[1])
