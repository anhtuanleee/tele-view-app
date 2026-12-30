import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from tele_view import TeleView, video
from tele_view.media_errors import explain_error
from tele_view.post import Media, Post


class ChallengeDispatch(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.app = object.__new__(TeleView)
        self.app.cfg = SimpleNamespace(youtube_shorts_preview=True, tiktok_proxy=None)
        self.app.cfg.for_chat = Mock(return_value=self.app.cfg)
        self.app._active_since = {}
        self.app._active_deadlines = {}
        self.app.cache = SimpleNamespace(get=Mock(return_value=None))
        self.app.send_video = AsyncMock()
        self.app.send_public_preview = AsyncMock()
        self.app.fetch_post = AsyncMock()
        self.message = SimpleNamespace(answer=AsyncMock(), chat=SimpleNamespace(id=123))

    async def test_shorts_video_only_never_reports_thumbnail_as_video(self):
        self.app.cfg.youtube_shorts_preview = False
        url = "https://www.youtube.com/shorts/abcdefghijk"
        self.app.send_video.side_effect = explain_error("Sign in to confirm you're not a bot")
        with patch("tele_view.public_preview.fetch", AsyncMock()) as fetch:
            with self.assertRaises(video.VideoError):
                await self.app.send_social(self.message, url, "youtube")
        self.app.send_video.assert_awaited_once()
        fetch.assert_not_awaited()
        self.app.send_public_preview.assert_not_awaited()
        self.message.answer.assert_not_awaited()

    async def test_shorts_bot_challenge_returns_only_preview(self):
        url = "https://www.youtube.com/shorts/abcdefghijk"
        self.app.send_video.side_effect = explain_error("Sign in to confirm you're not a bot")
        post = Post(text="Public clip", note="Bản xem trước")
        with patch("tele_view.public_preview.fetch", AsyncMock(return_value=post)) as fetch:
            await self.app.send_social(self.message, url, "youtube")
        fetch.assert_awaited_once_with("youtube", url)
        self.app.send_public_preview.assert_awaited_once()
        self.app.send_video.assert_awaited_once()
        self.app.fetch_post.assert_not_awaited()
        self.message.answer.assert_not_awaited()

    async def test_shorts_preview_unavailable_returns_source(self):
        self.app.send_video.side_effect = explain_error("Sign in to confirm you're not a bot")
        with patch("tele_view.public_preview.fetch", AsyncMock(return_value=None)):
            await self.app.send_social(self.message, "https://www.youtube.com/shorts/abcdefghijk", "youtube")
        self.message.answer.assert_awaited_once()
        self.assertIn("Mở link gốc", self.message.answer.await_args.args[0])
        self.app.send_public_preview.assert_not_awaited()
        self.app.fetch_post.assert_not_awaited()

    async def test_instagram_login_returns_source(self):
        self.app.send_video.side_effect = explain_error("Login required")
        with patch("tele_view.public_preview.fetch", AsyncMock()) as fetch:
            await self.app.send_social(self.message, "https://www.instagram.com/reel/abc/", "instagram")
        fetch.assert_not_awaited()
        self.app.fetch_post.assert_not_awaited()
        self.message.answer.assert_awaited_once()
        self.assertTrue(self.message.answer.await_args.kwargs["link_preview_options"].is_disabled)

    async def test_no_fallback_for_actual_restrictions(self):
        for kind, url in (("youtube", "https://www.youtube.com/shorts/abcdefghijk"),
                          ("instagram", "https://www.instagram.com/reel/abc/")):
            for reason in ("confirm your age", "private video", "HTTP Error 429", "HTTP Error 403"):
                self.app.send_video.side_effect = explain_error(reason)
                with self.subTest(kind=kind, reason=reason), patch("tele_view.public_preview.fetch", AsyncMock()) as fetch:
                    with self.assertRaises(video.VideoError):
                        await self.app.send_social(self.message, url, kind)
                    fetch.assert_not_awaited()
        self.app.fetch_post.assert_not_awaited()
        self.message.answer.assert_not_awaited()

    def test_logger_keeps_specific_access_reason(self):
        logger = video._YdlLogger()
        logger.warning("Sign in to confirm you are not a bot")
        self.assertEqual(logger.challenge.code, "bot_check")
        logger.warning("Confirm your age")
        logger.warning("Login required")
        self.assertEqual(logger.challenge.code, "age_restricted")

    async def test_public_video_fallback_restored(self):
        for kind, url, error in (
            ("tiktok", "https://www.tiktok.com/@test/video/123", "no video formats found"),
            ("facebook", "https://www.facebook.com/watch?v=123", "cannot parse data"),
        ):
            self.app.send_video.reset_mock()
            self.app.fetch_post.reset_mock()
            self.app.send_video.side_effect = explain_error(error)
            post = Post(media=[Media("video", "https://example.com/public.mp4")])
            self.app.fetch_post.return_value = post
            self.app.send_post = AsyncMock()
            await self.app.send_social(self.message, url, kind)
            self.app.fetch_post.assert_awaited_once_with(kind, url)
            self.app.send_post.assert_awaited_once_with(self.message, url, {"tiktok": "TikTok", "facebook": "Facebook"}[kind], post)
            self.app.send_video.assert_awaited_once()

    async def test_no_fallback_for_tiktok_blocked_or_limit(self):
        url = "https://www.tiktok.com/@test/video/123"
        for reason in ("confirm your age", "no video formats: HTTP Error 403",
                       "cannot parse data: private video", "TeleView_limit: duration",
                       "[TikTok] 123: Video not available, status code 10231"):
            self.app.send_video.side_effect = explain_error(reason)
            with self.assertRaises(video.VideoError):
                await self.app.send_social(self.message, url, "tiktok")
        self.app.fetch_post.assert_not_awaited()

    def test_logger_does_not_treat_token_provider_warning_as_login(self):
        logger = video._YdlLogger()
        logger.warning("PO token provider is not available")
        self.assertIsNone(logger.challenge)
        logger.warning("Sign in to confirm your age")
        self.assertEqual(logger.challenge.code, "age_restricted")


    async def test_vpn_video_failure_does_not_try_direct_post_adapter(self):
        self.app.cfg.tiktok_proxy = "http://vpngate:8888"
        url = "https://www.tiktok.com/@test/video/123"
        self.app.send_video.side_effect = explain_error("no video formats found")
        with patch("tele_view.verify_gateway", AsyncMock()) as verify:
            with self.assertRaises(video.VideoError):
                await self.app.send_social(self.message, url, "tiktok")
        verify.assert_awaited_once_with("tiktok", self.app.cfg.tiktok_proxy)
        self.app.send_video.assert_awaited_once()
        self.app.fetch_post.assert_not_awaited()

    def test_reddit_logger_keeps_specific_restriction(self):
        logger = video._YdlLogger("reddit")
        logger.warning("HTTP Error 403")
        self.assertEqual(logger.challenge.code, "reddit_access_denied")
        logger.warning("Private subreddit; an approved account is required")
        logger.warning("HTTP Error 403")
        self.assertEqual(logger.challenge.code, "private")

    async def test_reddit_403_is_not_a_preview_or_alternate_download(self):
        url = "https://www.reddit.com/r/Example/comments/abc123/"
        self.app.send_video.side_effect = explain_error("HTTP Error 403", platform="reddit")
        with self.assertRaises(video.VideoError):
            await self.app.send_social(self.message, url, "reddit")
        self.app.send_video.assert_awaited_once()
        self.app.fetch_post.assert_not_awaited()
        self.app.send_public_preview.assert_not_awaited()

    async def test_reddit_wrong_country_stops_before_download(self):
        self.app.cfg.reddit_proxy = "http://vpngate-sg:8888"
        with patch("tele_view.verify_gateway", AsyncMock(side_effect=video.VideoError(
                "wrong country", code="proxy_unavailable"))) as verify:
            with self.assertRaises(video.VideoError):
                await self.app.send_social(self.message, "https://www.reddit.com/r/test/comments/abc123/", "reddit")
        verify.assert_awaited_once_with("reddit", self.app.cfg.reddit_proxy)
        self.app.send_video.assert_not_awaited()
        self.app.fetch_post.assert_not_awaited()

    async def test_reddit_preview_retains_sg_proxy(self):
        self.app.cfg.reddit_proxy = "http://vpngate-sg:8888"
        url = "https://www.reddit.com/r/test/comments/abc123/"
        self.app.send_video.side_effect = video.VideoError("no video", no_video=True)
        self.app.fetch_post.return_value = Post(text="Public")
        self.app.send_post = AsyncMock()
        with patch("tele_view.verify_gateway", AsyncMock()):
            await self.app.send_social(self.message, url, "reddit")
        self.app.fetch_post.assert_awaited_once_with("reddit", url, proxy=self.app.cfg.reddit_proxy)
        self.app.send_post.assert_awaited_once()


    async def test_reddit_direct_sg_preflight_fails_closed(self):
        self.app.cfg.reddit_direct_sg_enabled = True
        with patch("tele_view.verify_gateway", AsyncMock(side_effect=video.VideoError(
                "wrong country", code="proxy_unavailable"))) as verify:
            with self.assertRaises(video.VideoError):
                await self.app.send_social(self.message, "https://www.reddit.com/r/test/comments/abc123/", "reddit")
        verify.assert_awaited_once_with("reddit", None)
        self.app.send_video.assert_not_awaited()
        self.app.fetch_post.assert_not_awaited()

    async def test_reddit_direct_sg_keeps_explicit_403(self):
        self.app.cfg.reddit_direct_sg_enabled = True
        self.app.send_video.side_effect = explain_error("HTTP Error 403", platform="reddit")
        with patch("tele_view.verify_gateway", AsyncMock()) as verify:
            with self.assertRaises(video.VideoError):
                await self.app.send_social(self.message, "https://www.reddit.com/r/test/comments/abc123/", "reddit")
        verify.assert_awaited_once_with("reddit", None)
        self.app.send_video.assert_awaited_once()
        self.app.fetch_post.assert_not_awaited()
