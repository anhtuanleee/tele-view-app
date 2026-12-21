import asyncio
import unittest
from unittest.mock import AsyncMock

from tele_view.media_errors import VideoError, explain_error
from tele_view.retry import RETRY_DELAYS, RetryQueue, retryable


TRANSIENT = VideoError("temporary", code="network")


class RetryPolicyTests(unittest.TestCase):
    def test_known_temporary_only(self):
        for error in (TRANSIENT, VideoError("proxy", code="proxy_unavailable"),
                      explain_error("HTTP Error 503: Service Unavailable")):
            self.assertTrue(retryable(error))
        self.assertTrue(retryable(VideoError("server error", http_status=502)))
        for error in (
            explain_error("private video"), explain_error("confirm your age"),
            explain_error("HTTP Error 403"), explain_error("HTTP Error 429"),
            explain_error("HTTP Error 503: unavailable; login required"),
            explain_error("video has been removed"), explain_error("Unsupported URL"),
            explain_error("TeleView_limit: duration"), explain_error("no video in this post"),
            VideoError("unknown"), VideoError("blocked", code="network", blocked=True),
            RuntimeError("uncertain upload"),
        ):
            self.assertFalse(retryable(error), error.code if isinstance(error, VideoError) else type(error).__name__)


class RetryQueueTests(unittest.IsolatedAsyncioTestCase):
    async def test_delays_and_success(self):
        slept = []
        async def sleep(delay):
            slept.append(delay)
        q = RetryQueue(8, 2, sleep=sleep)
        results = iter((TRANSIENT, None))
        async def next_result(_):
            return next(results)
        attempt = AsyncMock(side_effect=next_result)
        finish = AsyncMock()
        key = (1, "https://example.com/a")
        self.assertTrue(q.schedule(key, "job", "reddit", TRANSIENT, attempt, finish))
        self.assertFalse(q.schedule(key, "job2", "reddit", TRANSIENT, attempt, finish))
        await q.tasks[key]
        self.assertEqual(slept, list(RETRY_DELAYS))
        self.assertEqual(attempt.await_count, 2)
        finish.assert_not_awaited()
        self.assertEqual(len(q), 0)

    async def test_exhaustion_and_final_error(self):
        q = RetryQueue(8, 2, sleep=AsyncMock())
        key = (1, "https://example.com/a")
        attempt, finish = AsyncMock(return_value=TRANSIENT), AsyncMock()
        self.assertTrue(q.schedule(key, "job", "reddit", TRANSIENT, attempt, finish))
        await q.tasks[key]
        self.assertEqual(attempt.await_count, 2)
        finish.assert_awaited_once_with(TRANSIENT)
        blocked = explain_error("HTTP Error 403")
        attempt, finish = AsyncMock(return_value=blocked), AsyncMock()
        self.assertTrue(q.schedule(key, "job", "reddit", TRANSIENT, attempt, finish))
        await q.tasks[key]
        self.assertEqual(attempt.await_count, 1)
        finish.assert_awaited_once_with(blocked)

    async def test_capacity_and_shutdown(self):
        hold = asyncio.Event()
        async def sleep(_):
            await hold.wait()
        q = RetryQueue(2, 1, sleep=sleep)
        attempt, finish = AsyncMock(), AsyncMock()
        self.assertTrue(q.schedule((1, "a"), "job", "reddit", TRANSIENT, attempt, finish))
        self.assertFalse(q.schedule((1, "b"), "job", "reddit", TRANSIENT, attempt, finish))
        self.assertTrue(q.schedule((2, "b"), "job", "reddit", TRANSIENT, attempt, finish))
        self.assertFalse(q.schedule((3, "c"), "job", "reddit", TRANSIENT, attempt, finish))
        await q.close()
        self.assertEqual(len(q), 0)
        self.assertFalse(q.schedule((3, "c"), "job", "reddit", TRANSIENT, attempt, finish))
        attempt.assert_not_awaited()
