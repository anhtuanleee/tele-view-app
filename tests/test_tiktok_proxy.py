"""Scoped routing, fail-closed errors, and no credential forwarding."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yt_dlp

from tele_view.config import load_config
from tele_view.video import VideoError, _ydl_opts, download, download_route

TT = "https://vt.tiktok.com/example/"
YT = "https://www.youtube.com/shorts/abcdefghijk"
IG = "https://www.instagram.com/reel/abc/"


class TikTokProxyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)
        self.env = {
            "BOT_TOKEN": "test", "DATA_DIR": str(self.path),
            "TIKTOK_PROXY": "http://vpngate:8888",
            "TIKTOK_PROXY_ENABLED": "true", "YOUTUBE_PROXY": "http://other:8888",
            "PROXY_TIMEOUT_SECONDS": "20", "COOKIES_FROM_BROWSER": "chrome",
            "TIKTOK_PROXY_CHAT_IDS": "123,-456",
        }
        cookies = self.path / "fixture.txt"
        cookies.write_text("fake cookie")
        self.env["COOKIES_FILE"] = str(cookies)

    def config(self, **overrides):
        with patch.dict(os.environ, {**self.env, **overrides}, clear=True):
            return load_config()

    def test_disabled_keeps_behavior(self):
        cfg = self.config(TIKTOK_PROXY_ENABLED="false", TIKTOK_PROXY="ignored")
        opts = _ydl_opts(cfg, self.path, TT)
        self.assertNotIn("proxy", opts)
        self.assertIn("cookiefile", opts)
        self.assertEqual(download_route(cfg, TT), "direct")

    def test_country_specific_proxy_for_post_and_cdn(self):
        cfg = self.config(REDDIT_PROXY_ENABLED="true", REDDIT_PROXY="http://vpngate-sg:8888")
        for url, origin, proxy in (
            ("https://www.reddit.com/r/test/comments/abc123/", None, "http://vpngate-sg:8888"),
            ("https://v.redd.it/test/DASH_720.mp4", "reddit", "http://vpngate-sg:8888"),
            ("https://www.tikwm.com/video.mp4", "tiktok", "http://vpngate:8888"),
        ):
            opts = _ydl_opts(cfg, self.path, url, origin)
            self.assertEqual(opts["proxy"], proxy)
            self.assertNotIn("cookiefile", opts)
            self.assertNotIn("cookiesfrombrowser", opts)

    def test_direct_sg_explicitly_disables_inherited_proxy(self):
        cfg = self.config(REDDIT_DIRECT_SG_ENABLED="true")
        for url, origin in (
            ("https://www.reddit.com/r/test/comments/abc123/", None),
            ("https://v.redd.it/test/DASH_720.mp4", "reddit"),
        ):
            self.assertEqual(download_route(cfg, url, origin), "direct_sg")
            self.assertEqual(_ydl_opts(cfg, self.path, url, origin)["proxy"], "")
        self.assertEqual(_ydl_opts(cfg, self.path, TT)["proxy"], "http://vpngate:8888")
        self.assertEqual(_ydl_opts(cfg, self.path, YT)["proxy"], "http://other:8888")

    def test_proxy_only_tiktok_and_no_stored_cookies(self):
        cfg = self.config()
        for url in (TT, "https://www.tiktok.com/@test/video/123"):
            opts = _ydl_opts(cfg, self.path, url)
            self.assertEqual(opts["proxy"], "http://vpngate:8888")
            self.assertEqual(download_route(cfg, url), "vpn")
            self.assertEqual(opts["socket_timeout"], 20)
            self.assertEqual(opts["retries"], 0)
            self.assertEqual(opts["extractor_retries"], 0)
            self.assertEqual(opts["fragment_retries"], 0)
            self.assertNotIn("cookiefile", opts)
            self.assertNotIn("cookiesfrombrowser", opts)
        self.assertEqual(_ydl_opts(cfg, self.path, YT)["proxy"], "http://other:8888")
        for url in (IG, "https://tiktok.com.example.org/video/1", "https://example.org/file.mp4"):
            self.assertNotIn("proxy", _ydl_opts(cfg, self.path, url))

    def test_optional_chat_scope_does_not_disable_entire_bot(self):
        cfg = self.config()
        self.assertFalse(cfg.allowed_chat_ids)
        self.assertEqual(download_route(cfg.for_chat(123), TT), "vpn")
        self.assertEqual(download_route(cfg.for_chat(-456), TT), "vpn")
        self.assertEqual(download_route(cfg.for_chat(999), TT), "direct")
        self.assertEqual(download_route(self.config(TIKTOK_PROXY_CHAT_IDS="").for_chat(999), TT), "vpn")

    def test_bad_settings_rejected_without_echoing_credentials(self):
        for overrides in (
            {"TIKTOK_PROXY_ENABLED": "yes"},
            {"TIKTOK_PROXY": ""},
            {"TIKTOK_PROXY": "http://user:secret@vpngate:8888"},
            {"TIKTOK_PROXY": "https://vpngate:8888"},
            {"TIKTOK_PROXY": "http://vpngate"},
            {"TIKTOK_PROXY": "http://vpngate:99999"},
            {"TIKTOK_PROXY": "http://vpngate:8888/other"},
            {"TIKTOK_PROXY": "http://vpngate:8888?secret=x"},
            {"PROXY_TIMEOUT_SECONDS": "0"},
            {"TIKTOK_PROXY_CHAT_IDS": "wrong"},
        ):
            with self.subTest(overrides=overrides), self.assertRaises(SystemExit) as e:
                self.config(**overrides)
            self.assertNotIn("secret", str(e.exception))

    def test_single_attempt_safe_log_and_restriction_classification(self):
        cfg = self.config(MIN_FREE_MB="128")
        for raw, reason in (
            ("ProxyError: unable to connect to proxy http://vpngate:8888/?token=secret", "proxy_unavailable"),
            ("[TikTok] 1: Video not available, status code 10231", "tiktok_10231"),
            ("Confirm your age", "age_restricted"),
            ("HTTP Error 403", "access_denied"),
        ):
            with self.subTest(reason=reason), patch("tele_view.video.yt_dlp.YoutubeDL") as factory:
                factory.return_value.__enter__.return_value.extract_info.side_effect = yt_dlp.utils.DownloadError(raw)
                with self.assertLogs("tele_view.video", level="INFO") as log, self.assertRaises(VideoError) as error:
                    download(TT, cfg, self.path)
                self.assertEqual(error.exception.code, reason)
                factory.assert_called_once()
                output = "\n".join(log.output)
                self.assertIn("route=vpn", output)
                self.assertNotIn("secret", output)
                self.assertNotIn("vpngate:8888", output)


    def test_reddit_final_auth_retains_unambiguous_403_warning(self):
        cfg = self.config(REDDIT_DIRECT_SG_ENABLED="true", MIN_FREE_MB="128")
        url = "https://www.reddit.com/r/test/comments/abc123/"
        with patch("tele_view.video.yt_dlp.YoutubeDL") as factory:
            def fail(*args, **kwargs):
                factory.call_args.args[0]["logger"].warning("[reddit] HTTP Error 403")
                raise yt_dlp.utils.DownloadError("Account authentication is required")
            factory.return_value.__enter__.return_value.extract_info.side_effect = fail
            with self.assertRaises(VideoError) as caught:
                download(url, cfg, self.path)
        self.assertEqual(caught.exception.code, "reddit_auth_required")
        self.assertEqual(caught.exception.http_status, 403)
