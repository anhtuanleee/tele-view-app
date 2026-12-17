import json
import unittest

import httpx

from tele_view.links import classify, safe_url
from tele_view.public_preview import fetch


class LinkTests(unittest.TestCase):
    def test_new_links(self):
        cases = {
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ": "youtube_preview",
            "https://youtu.be/dQw4w9WgXcQ": "youtube_preview",
            "https://www.youtube.com/shorts/dQw4w9WgXcQ": "youtube",
            "https://vimeo.com/123456?share=copy": "vimeo",
            "https://open.spotify.com/track/1234567890123456789012?si=example": "spotify",
            "https://soundcloud.com/artist/track?utm_source=app": "soundcloud",
            "https://bsky.app/profile/example.bsky.social/post/3xyz": "bluesky",
            "https://www.instagram.com/p/test/": "instagram",
        }
        for url, expected in cases.items():
            with self.subTest(url=url):
                self.assertEqual(classify(url), expected)

    def test_reject_unsupported_and_bad_links(self):
        for url in ("http://169.254.169.254/latest", "https://www.youtube.com.evil.test/watch?v=dQw4w9WgXcQ",
                    "https://vimeo.com/123456?h=secret", "https://soundcloud.com/artist/track?secret_token=secret",
                    "https://open.spotify.com:1234/track/1234567890123456789012",
                    "https://user@vimeo.com/123456", "https://[invalid", "file:///etc/passwd"):
            with self.subTest(url=url):
                self.assertIsNone(classify(url))
        self.assertFalse(safe_url("https://x.com/" + "a" * 2100))


class PreviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_oembed(self):
        def handler(req):
            self.assertEqual(req.url.host, "open.spotify.com")
            self.assertEqual(req.url.params["url"], "https://open.spotify.com/track/1234567890123456789012")
            return httpx.Response(200, json={"title": "Song", "thumbnail_url": "https://i.scdn.co/image/a",
                                             "html": "<script>do not render</script>"})
        result = await fetch("spotify", "https://open.spotify.com/track/1234567890123456789012?si=abc",
                             transport=httpx.MockTransport(handler))
        self.assertEqual(result.text, "Song")
        self.assertEqual(len(result.media), 1)
        self.assertNotIn("script", result.text)

    async def test_shorts_uses_public_oembed_only(self):
        url = "https://www.youtube.com/shorts/abcdefghijk?si=example"
        def handler(req):
            self.assertEqual(req.url.host, "www.youtube.com")
            self.assertEqual(req.url.path, "/oembed")
            self.assertEqual(req.url.params["url"], "https://www.youtube.com/watch?v=abcdefghijk")
            self.assertNotIn("cookie", req.headers)
            return httpx.Response(200, json={"title": "Public clip", "author_name": "Channel"})
        result = await fetch("youtube", url, transport=httpx.MockTransport(handler))
        self.assertEqual(result.text, "Public clip")
        self.assertIn("Bản xem trước", result.note)
        for status in (401, 403, 404, 429):
            self.assertIsNone(await fetch("youtube", url, transport=httpx.MockTransport(
                lambda r: httpx.Response(status))))

    async def test_bad_thumbnail_and_redirect(self):
        url = "https://vimeo.com/123456"
        result = await fetch("vimeo", url, transport=httpx.MockTransport(
            lambda r: httpx.Response(200, json={"title": "Title", "thumbnail_url": "http://169.254.169.254/"})))
        self.assertEqual(result.media, [])
        def redirect(r):
            self.assertEqual(r.url.host, "vimeo.com")
            return httpx.Response(302, headers={"Location": "http://169.254.169.254/"})
        self.assertIsNone(await fetch("vimeo", url, transport=httpx.MockTransport(redirect)))

    async def test_response_cap_and_unavailable(self):
        for response in (httpx.Response(200, content=json.dumps({"title": "x" * 300000}).encode()),
                         httpx.Response(403), httpx.Response(429), httpx.Response(200, json=[])):
            with self.subTest(status=response.status_code):
                self.assertIsNone(await fetch("vimeo", "https://vimeo.com/123456",
                                              transport=httpx.MockTransport(lambda r: response)))

    async def test_bluesky_text_images_and_labels(self):
        uri = "at://did:plc:abc/app.bsky.feed.post/3xyz"
        for labels in ([], [{"val": "adult"}]):
            def handler(req):
                self.assertEqual(req.url.host, "public.api.bsky.app")
                if req.url.path.endswith("getProfile"):
                    return httpx.Response(200, json={"did": "did:plc:abc"})
                self.assertTrue(req.url.path.endswith("getPosts"))
                self.assertEqual(req.url.params["uris"], uri)
                return httpx.Response(200, json={"posts": [{"uri": uri, "labels": labels,
                    "author": {"handle": "example.bsky.social"},
                    "record": {"text": "Public post"}, "likeCount": 3,
                    "embed": {"$type": "app.bsky.embed.images#view", "images": [
                        {"thumb": "https://cdn.bsky.app/img/test"},
                        {"thumb": "https://untrusted.test/test"}]}}]})
            result = await fetch("bluesky", "https://bsky.app/profile/example.bsky.social/post/3xyz",
                                 transport=httpx.MockTransport(handler))
            if labels:
                self.assertEqual(result.text, "")
                self.assertEqual(result.media, [])
                self.assertIn("nhãn", result.note)
            else:
                self.assertEqual(result.text, "Public post")
                self.assertEqual(len(result.media), 1)
                self.assertIn("Thích: 3", result.note)


if __name__ == "__main__":
    unittest.main()
