import unittest

from tele_view.media_errors import VideoError, explain_error, public_challenge_fallback, public_post_fallback


class MediaErrors(unittest.TestCase):
    def test_precise_errors(self):
        cases = [
            ("Sign in to confirm you’re not a bot", "bot_check", True),
            ("Login required; pass cookies", "login_required", True),
            ("Sign in to confirm your age", "age_restricted", False),
            ("Private video. Sign in to view.", "private", False),
            ("Private content; log in first", "restricted", False),
            ("Video not available in your region", "geo_restricted", False),
            ("Video has been removed", "removed", False),
            ("HTTP Error 403: Forbidden", "access_denied", False),
            ("HTTP Error 429: Too Many Requests", "rate_limited", False),
            ("HTTP Error 404: Not Found", "unavailable", False),
            ("no video formats found", "no_formats", False),
            ("Requested format is not available", "format_unavailable", False),
            ("no video in this post", "no_video", False),
            ("TeleView_limit: download budget exceeded", "limit", False),
            ("TeleView_limit: duration", "duration_limit", False),
            ("TeleView_limit: livestream", "livestream", False),
            ("TeleView_limit: disk_space", "disk_space", False),
            ("TeleView_limit: download_size", "download_size", False),
            ("connection timed out", "network", False),
        ]
        for message, code, fallback in cases:
            with self.subTest(message=message):
                result = explain_error(message)
                self.assertEqual(result.code, code)
                for kind in ("youtube", "instagram"):
                    self.assertEqual(public_challenge_fallback(kind, result), fallback)
                self.assertFalse(public_challenge_fallback("facebook", result))
        self.assertTrue(explain_error("no video in this post").no_video)
        self.assertFalse(explain_error("http error 403").no_video)
        self.assertFalse(explain_error("no video formats found").no_video)

    def test_explicit_restrictions_win(self):
        for message in ("Private video. Sign in to confirm you're not a bot",
                        "Confirm your age, login required", "HTTP Error 429: captcha",
                        "HTTP Error 403: sign in to confirm you are not a bot"):
            with self.subTest(message=message):
                self.assertFalse(public_challenge_fallback("youtube", explain_error(message)))
        self.assertFalse(public_challenge_fallback("youtube", VideoError("limit", code="bot_check", limit=True)))

    def test_public_post_fallback_only_on_known_technical_errors(self):
        for reason in ("no video formats found", "cannot parse data", "no media found"):
            for kind in ("tiktok", "facebook", "instagram", "reddit"):
                self.assertTrue(public_post_fallback(kind, explain_error(reason)))
        for reason in ("no video formats: private video", "no video formats: confirm your age",
                       "cannot parse data: HTTP Error 403", "no video formats: community guidelines",
                       "HTTP Error 429: no video formats", "failed to extract any player response",
                       "TeleView_limit: duration", "TeleView_limit: livestream"):
            self.assertFalse(public_post_fallback("tiktok", explain_error(reason)), reason)
        self.assertFalse(public_post_fallback("youtube", explain_error("no video formats found")))

    def test_tiktok_status_10231_is_not_generic_or_retryable(self):
        error = explain_error("ERROR: [TikTok] 7720031034259098898: Video not available, status code 10231; please report this issue")
        self.assertEqual(error.code, "tiktok_10231")
        self.assertEqual(error.upstream_status, 10231)
        self.assertIsNone(error.http_status)
        self.assertTrue(error.blocked)
        self.assertFalse(public_post_fallback("tiktok", error))
        self.assertIn("Có thể", str(error))
        self.assertEqual(explain_error("ERROR: [Other] Video not available, status code 10231").code, "unavailable")
        self.assertEqual(explain_error("[TikTok] Video not available, status code 102310").code, "unavailable")

    def test_numeric_status_is_safe_and_distinct_from_http(self):
        error = explain_error("HTTP Error 403: Forbidden https://example.com/?secret=private")
        self.assertEqual(error.http_status, 403)
        self.assertIsNone(error.upstream_status)
        self.assertNotIn("secret", str(error))
        error = explain_error("[TikTok] 123: Video not available, status code 10204")
        self.assertEqual(error.code, "unavailable")
        self.assertEqual(error.upstream_status, 10204)
