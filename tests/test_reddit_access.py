import unittest

from tele_view.media_errors import explain_error, public_challenge_fallback, public_post_fallback
from tele_view.retry import retryable


class RedditAccessTests(unittest.TestCase):
    def test_403_not_proof_of_ip_or_private(self):
        error = explain_error("HTTP Error 403 Forbidden", platform="reddit")
        self.assertEqual(error.code, "reddit_access_denied")
        self.assertEqual(error.http_status, 403)
        self.assertTrue(error.blocked)
        self.assertIn("chưa thể kết luận", str(error))
        self.assertFalse(retryable(error))
        self.assertFalse(public_post_fallback("reddit", error))
        self.assertFalse(public_challenge_fallback("reddit", error))

    def test_explicit_diagnostics(self):
        for raw, expected in (
            ("[Reddit] Your IP address is unable to access the Reddit API", "reddit_api_denied"),
            ("HTTP Error 403: Account authentication is required", "reddit_auth_required"),
            ("HTTP Error 403; reason given: private", "private"),
            ("HTTP Error 403; Quarantined subreddit; an account is required", "restricted"),
            ("HTTP Error 403; Confirm your age", "age_restricted"),
            ("HTTP Error 429: Too Many Requests", "rate_limited"),
            ("Video has been removed", "removed"),
        ):
            with self.subTest(raw=raw):
                error = explain_error(raw, platform="reddit")
                self.assertEqual(error.code, expected)
                self.assertTrue(error.blocked)
                self.assertFalse(retryable(error))
                self.assertFalse(public_post_fallback("reddit", error))

    def test_non_reddit_not_changed(self):
        self.assertEqual(explain_error("HTTP Error 403", platform="youtube").code, "access_denied")
        self.assertEqual(explain_error("Authentication required", platform="instagram").code, "login_required")
        self.assertTrue(retryable(explain_error("Connection reset", platform="reddit")))
        self.assertTrue(retryable(explain_error("HTTP Error 503", platform="reddit")))
