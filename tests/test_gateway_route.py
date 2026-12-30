import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from tele_view.config import load_config, platform_proxy, country_route_required
from tele_view.gateway_route import download_photo, verify_gateway
from tele_view.media_errors import VideoError


class GatewayRouteTests(unittest.IsolatedAsyncioTestCase):
    def test_independent_proxy_configuration(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "BOT_TOKEN": "fixture", "DATA_DIR": tmp,
            "TIKTOK_PROXY_ENABLED": "true", "TIKTOK_PROXY": "http://vpngate:8888",
            "REDDIT_PROXY_ENABLED": "true", "REDDIT_PROXY": "http://vpngate-sg:8888",
            "TIKTOK_PROXY_CHAT_IDS": "123",
        }, clear=True):
            cfg = load_config()
            self.assertEqual(platform_proxy(cfg.for_chat(123), "tiktok"), "http://vpngate:8888")
            self.assertEqual(platform_proxy(cfg.for_chat(999), "reddit"), "http://vpngate-sg:8888")
            self.assertIsNone(platform_proxy(cfg.for_chat(999), "tiktok"))
            self.assertIsNone(platform_proxy(cfg, "facebook"))
            with patch.dict(os.environ, {"REDDIT_PROXY": "http://user:secret@vpngate-sg:8888"}):
                with self.assertRaises(SystemExit):
                    load_config()

    def test_direct_sg_config_is_explicit_and_exclusive(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "BOT_TOKEN": "fixture", "DATA_DIR": tmp, "REDDIT_DIRECT_SG_ENABLED": "true",
            "TIKTOK_PROXY_ENABLED": "true", "TIKTOK_PROXY": "http://vpngate:8888",
        }, clear=True):
            cfg = load_config()
            self.assertTrue(country_route_required(cfg, "reddit"))
            self.assertIsNone(platform_proxy(cfg, "reddit"))
            self.assertEqual(platform_proxy(cfg, "tiktok"), "http://vpngate:8888")
            self.assertFalse(country_route_required(cfg, "facebook"))
            with patch.dict(os.environ, {"REDDIT_PROXY_ENABLED": "true",
                                        "REDDIT_PROXY": "http://vpngate-sg:8888"}):
                with self.assertRaises(SystemExit):
                    load_config()
            with patch.dict(os.environ, {"REDDIT_DIRECT_SG_ENABLED": "maybe"}):
                with self.assertRaises(SystemExit):
                    load_config()

    async def test_country_check_pass_and_fail_closed(self):
        original = httpx.AsyncClient
        for kind, proxy, loc in (
            ("reddit", "http://vpngate-sg:8888", "SG"),
            ("reddit", None, "SG"),
            ("reddit", None, "VN"),
            ("reddit", None, ""),
            ("tiktok", "http://vpngate:8888", "VN"),
            ("reddit", "http://vpngate-sg:8888", "VN"),
            ("tiktok", "http://vpngate:8888", "SG"),
            ("reddit", "http://vpngate-sg:8888", ""),
        ):
            calls = []
            def factory(**kwargs):
                calls.append(kwargs.pop("proxy"))
                self.assertFalse(kwargs["trust_env"])
                return original(**kwargs, transport=httpx.MockTransport(
                    lambda r: httpx.Response(200, text=f"loc={loc}\n")))
            with patch("tele_view.gateway_route.httpx.AsyncClient", side_effect=factory):
                if (kind, loc) in {("reddit", "SG"), ("tiktok", "VN")}:
                    await verify_gateway(kind, proxy)
                else:
                    with self.assertRaises(VideoError) as caught:
                        await verify_gateway(kind, proxy)
                    self.assertEqual(caught.exception.code, "proxy_unavailable")
            self.assertEqual(calls, [proxy])

    async def test_photo_download_uses_selected_proxy(self):
        original = httpx.AsyncClient
        calls = []
        def factory(**kwargs):
            calls.append(kwargs.pop("proxy"))
            return original(**kwargs, transport=httpx.MockTransport(
                lambda r: httpx.Response(200, content=b"\xff\xd8\xfffixture")))
        with tempfile.TemporaryDirectory() as tmp, patch("tele_view.gateway_route.httpx.AsyncClient", side_effect=factory):
            path = await download_photo("reddit", "http://vpngate-sg:8888",
                                        "https://i.redd.it/a.jpg", Path(tmp) / "photo")
            self.assertEqual(path.suffix, ".jpg")
            self.assertTrue(path.read_bytes().startswith(b"\xff\xd8\xff"))
        self.assertEqual(calls, ["http://vpngate-sg:8888"])

    async def test_photo_untrusted_url_never_contacts_proxy(self):
        with patch("tele_view.gateway_route.httpx.AsyncClient") as client:
            with self.assertRaises(VideoError):
                await download_photo("reddit", "http://vpngate-sg:8888",
                                     "https://example.invalid/a.jpg", Path("unused"))
        client.assert_not_called()
