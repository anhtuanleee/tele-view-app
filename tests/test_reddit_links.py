import unittest

from tele_view.links import classify, normalize_url
from tele_view.media_errors import url_kind


class RedditLinks(unittest.TestCase):
    def test_public_post_ignores_browser_session_query(self):
        plain = "https://www.reddit.com/r/Example/comments/abc123/"
        dirty = (plain + "sample_slug/?solution=demo&js_challenge=1&jsc_token=secret"
                 "&jsc_orig_r=&%24deep_link=true&post_fullname=t3_abc123"
                 "&post_index=0&target_user=example&utm_source=sample")
        self.assertEqual(normalize_url(dirty), plain)
        self.assertEqual(normalize_url(plain), plain)
        self.assertEqual(classify(plain), "reddit")
        self.assertEqual(url_kind(plain), "reddit_post")

    def test_do_not_rewrite_other_meanings(self):
        for url in (
            "https://www.reddit.com/r/Example/comments/abc123/title/comment123/?utm_source=x",
            "https://www.reddit.com/r/Example/s/aShareCode?utm_source=x",
            "https://www.reddit.com/r/Example/comments/abc123/?unknown=value",
            "https://v.redd.it/vid/DASH_720.mp4?signature=abc",
            "https://redd.it/abc123?utm_source=x",
            "https://www.reddit.com.evil.example/r/Example/comments/abc123/?utm_source=x",
            "https://user:password@www.reddit.com/r/Example/comments/abc123/",
            "https://www.reddit.com:444/r/Example/comments/abc123/",
        ):
            with self.subTest(url=url):
                self.assertEqual(normalize_url(url), url)

    def test_reddit_diagnostics(self):
        self.assertEqual(url_kind("https://v.redd.it/abc"), "reddit_video")
        self.assertEqual(url_kind("https://redd.it/abc"), "reddit_short")
        self.assertEqual(url_kind("https://www.reddit.com/"), "reddit_other")
