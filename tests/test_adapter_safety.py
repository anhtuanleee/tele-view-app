import asyncio
import json
import unittest
from unittest.mock import patch

import httpx

from tele_view import preview, threads, tiktok, tweet
from tele_view.safe_http import allowed_media, request_bytes, request_json
from tele_view.translate import translate


class AdapterSafetyTests(unittest.IsolatedAsyncioTestCase):
    async def test_cross_platform_redirect_rejected_before_request(self):
        visited = []

        def handler(request):
            visited.append(str(request.url))
            return httpx.Response(302, headers={"Location": "https://example.invalid/other"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await request_bytes(client, "https://www.facebook.com/post/1", ("facebook.com",))
        self.assertIsNone(result)
        self.assertEqual(len(visited), 1)

    async def test_same_platform_redirect_is_allowed(self):
        def handler(request):
            if request.url.host == "fb.watch":
                return httpx.Response(302, headers={"Location": "https://www.facebook.com/post"})
            return httpx.Response(200, text="hello")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await request_bytes(client, "https://fb.watch/abc", ("fb.watch", "facebook.com"))
        self.assertEqual(result, ("https://www.facebook.com/post", b"hello"))

    async def test_bounded_response_and_wall_clock(self):
        async def slow(request):
            await asyncio.sleep(1)
            return httpx.Response(200, text="hello")

        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"x"*32))) as client:
            self.assertIsNone(await request_bytes(client, "https://www.facebook.com/post", ("facebook.com",), max_bytes=16))
        async with httpx.AsyncClient(transport=httpx.MockTransport(slow)) as client:
            self.assertIsNone(await request_bytes(client, "https://www.facebook.com/post", ("facebook.com",), timeout=0.02))

    async def test_post_never_follows_redirect_and_json_schema(self):
        visited = []
        def handler(request):
            visited.append(request)
            return httpx.Response(307, headers={"Location": "https://www.tikwm.com/next"})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            self.assertIsNone(await request_json(client, "https://www.tikwm.com/api/", ("tikwm.com",), method="POST", data={"url": "fixture"}))
        self.assertEqual(len(visited), 1)
        for body in (b"not json", b"[]", b"null"):
            async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=body))) as client:
                self.assertIsNone(await request_json(client, "https://api.fxtwitter.com/status/1", ("api.fxtwitter.com",)))

    def test_adapter_media_requires_known_https_cdn(self):
        self.assertTrue(allowed_media("x", "https://video.twimg.com/clip.mp4"))
        self.assertTrue(allowed_media("facebook", "https://scontent.example.fbcdn.net/p.jpg"))
        for url in (None, "", "http://video.twimg.com/clip", "https://video.twimg.com.example.invalid/clip",
                    "https://example.invalid/clip", "https://video.twimg.com:1234/clip", "https://user@video.twimg.com/clip",
                    "https://127.0.0.1/clip", "file:///tmp/clip.mp4"):
            self.assertFalse(allowed_media("x", url))

    async def test_malformed_tweet_tiktok_and_translation_are_safe(self):
        original = httpx.AsyncClient
        async def check(module, fn, response):
            def factory(*args, **kwargs):
                return original(*args, **kwargs, transport=httpx.MockTransport(lambda r: response))
            with patch.object(module.httpx, "AsyncClient", side_effect=factory):
                return await fn()

        self.assertIsNone(await check(tweet, lambda: tweet.fetch("https://x.com/name/status/123"),
                                      httpx.Response(200, text="not json")))
        self.assertIsNone(await check(tiktok, lambda: tiktok.fetch("https://www.tiktok.com/@name/photo/123"),
                                      httpx.Response(200, json={"code": 0, "data": []})))

        import importlib
        translation_module = importlib.import_module("tele_view.translate")
        self.assertIsNone(await check(translation_module, lambda: translate("hello", "vi"),
                                      httpx.Response(200, json=[[["text"]], None, 42])))

    async def test_valid_tweet_retains_supported_media(self):
        fixture = {"tweet": {"text": "hello", "author": {"name": "A"}, "media": {"all": [
            {"type": "photo", "url": "https://pbs.twimg.com/test.jpg"},
            {"type": "video", "url": "https://video.twimg.com/vid/1280x720/test.mp4"},
            {"type": "video", "url": "https://example.invalid/unsafe.mp4"}
        ]}}}
        original = httpx.AsyncClient
        with patch.object(tweet.httpx, "AsyncClient", side_effect=lambda *a, **k: original(
                *a, **k, transport=httpx.MockTransport(lambda r: httpx.Response(200, json=fixture)))):
            post = await tweet.fetch("https://x.com/name/status/123")
        self.assertEqual(post.text, "hello")
        self.assertEqual([m.kind for m in post.media], ["photo", "video"])

    async def test_threads_and_preview_keep_valid_metadata(self):
        data = {"code": "abc", "image_versions2": {"candidates": [{"url": "https://scontent.cdninstagram.com/a.jpg"}]},
                "caption": {"text": "hello"}, "user": {"username": "a"}}
        page = '<script type="application/json">' + json.dumps(data) + '</script>'
        original = httpx.AsyncClient
        with patch.object(threads.httpx, "AsyncClient", side_effect=lambda *a, **k: original(
                *a, **k, transport=httpx.MockTransport(lambda r: httpx.Response(200, text=page)))):
            post = await threads.fetch("https://www.threads.com/@a/post/abc")
        self.assertEqual(post.text, "hello")
        self.assertEqual(len(post.media), 1)
        html = '<meta property="og:title" content="test"><meta property="og:description" content="hello"><meta property="og:image" content="https://example.invalid/other">'
        with patch.object(preview.httpx, "AsyncClient", side_effect=lambda *a, **k: original(
                *a, **k, transport=httpx.MockTransport(lambda r: httpx.Response(200, text=html)))):
            post = await preview.fetch("https://www.facebook.com/post/1")
        self.assertEqual(post.text, "hello")
        self.assertEqual(post.media, [])
