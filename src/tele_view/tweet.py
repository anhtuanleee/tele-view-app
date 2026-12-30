import re

import httpx

from .post import Media, Post
from .safe_http import request_json, allowed_media, array, obj, string

# FxTwitter's public API returns tweet text, photos and videos without needing an X login
FX_API = "https://api.fxtwitter.com/status/{id}"
STATUS_RE = re.compile(r"/status(?:es)?/(\d+)")
# its Cloudflare front rejects the default python-httpx agent
USER_AGENT = "TeleView/0.1 (+https://github.com/anhtuanleee/tele-view-app)"
# variant URLs carry their size, e.g. /vid/1280x720/
SIZE_RE = re.compile(r"/(\d+)x(\d+)/")
# same cap as yt-dlp downloads: the default 1080p is ~5x heavier, slow to upload and often over 50MB
MAX_SIDE = 720


def _video_url(item: dict) -> str:
    """The best mp4 whose shorter side is at most 720px, else the default (highest) one."""
    best, best_rate = item.get("url"), -1
    for v in array(item.get("variants")):
        if not isinstance(v, dict):
            continue
        url = v.get("url")
        if not allowed_media("x", url):
            continue
        m = SIZE_RE.search(url)
        if v.get("content_type") != "video/mp4" or not m or min(int(m[1]), int(m[2])) > MAX_SIDE:
            continue
        rate = v.get("bitrate")
        if type(rate) is int and rate > best_rate:
            best, best_rate = url, rate

    return best


async def fetch(url: str) -> Post | None:
    m = STATUS_RE.search(url)
    if not m:
        return None
    async with httpx.AsyncClient(timeout=15, follow_redirects=False, trust_env=False,
                                 headers={"User-Agent": USER_AGENT}) as client:
        body = await request_json(client, FX_API.format(id=m.group(1)), ("api.fxtwitter.com",))
    tweet = obj(obj(body).get("tweet"))
    if not tweet:
        return None
    media = []
    for item in array(obj(tweet.get("media")).get("all"))[:10]:
        if not isinstance(item, dict):
            continue
        kind = "photo" if item.get("type") == "photo" else "video"
        url = item.get("url") if kind == "photo" else _video_url(item)
        if allowed_media("x", url):
            media.append(Media(kind, url))
    author = obj(tweet.get("author"))
    text = string(tweet.get("text"))
    if not (text or media):
        return None
    return Post(author=string(author.get("name"), 128), handle=string(author.get("screen_name"), 128),
                text=text, media=media)
