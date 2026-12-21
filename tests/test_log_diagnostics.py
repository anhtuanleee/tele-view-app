import unittest

from tele_view.media_errors import extractor_diagnostics, extractor_kind, explain_error, url_kind


class LogDiagnosticsTests(unittest.TestCase):
    def test_homepage_redirect_shape(self):
        error = "ERROR: [generic] Unsupported URL: https://www.tiktok.com/?token=SECRET"
        self.assertEqual(extractor_diagnostics(error), ("unsupported_url", "generic", "tiktok_homepage"))
        self.assertEqual(explain_error(error).code, "unsupported")

    def test_known_labels_only(self):
        checks = {
            "[generic] Falling back on generic information extractor": "generic_fallback",
            "[TikTok] challenge failed": "challenge_failed",
            "[TikTok] Video not available, status code 10231": "upstream_status",
            "[TikTok] HTTP Error 429": "http_status",
            "ProxyError: unable to connect to proxy": "proxy_connect_failed",
            "Connection reset by peer": "connection_failed",
            "Read timed out": "timeout",
            "unsupported url: https://example.org/?secret=TOKEN": "unsupported_url",
            "Random error with cookies? no information": "access_restriction",
        }
        for error, expected in checks.items():
            with self.subTest(error=error):
                self.assertEqual(extractor_diagnostics(error)[0], expected)
        self.assertEqual(extractor_diagnostics("garbage TOKEN"), ("unclassified", "none", "none"))
        self.assertEqual(extractor_kind("[vm.tiktok] Downloading webpage"), "vm_tiktok")

    def test_safe_url_shape(self):
        for url, kind in (
            ("https://vt.tiktok.com/SECRET/", "tiktok_short"),
            ("https://www.tiktok.com/@ACCOUNT/video/1234?token=SECRET", "tiktok_video"),
            ("https://www.tiktok.com/@ACCOUNT/photo/1234", "tiktok_photo"),
            ("https://www.tiktok.com/login?token=SECRET", "tiktok_login"),
            ("https://www.tiktok.com/verify", "tiktok_challenge"),
            ("https://tiktok.com.example.org/private", "other_platform"),
            ("https://[invalid", "unknown"),
        ):
            self.assertEqual(url_kind(url), kind)


if __name__ == "__main__":
    unittest.main()
