import json
import re

import httpx

from .post import Media, Post
from .safe_http import PAGE_HOSTS, request_bytes, allowed_media, array, obj, string

# yt-dlp has no Threads extractor. Logged-out browsers get a login wall, but the page served to
# search crawlers embeds the post as JSON, including its video and photo URLs
CRAWLER_UA = "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"
POST_RE = re.compile(r"/post/([\w-]+)")
JSON_RE = re.compile(r'<script type="application/json"[^>]*>(.*?)</script>', re.S)


def _find(node, code: str) -> dict | None:
    if isinstance(node, dict):
        if node.get("code") == code and ("video_versions" in node or "image_versions2" in node):
            return node
        children = node.values()
    elif isinstance(node, list):
        children = node
    else:
        return None
    for child in children:
        if found := _find(child, code):
            return found
    return None


def _media(item: dict) -> Media | None:
    videos = array(item.get("video_versions"))
    if videos:
        return next((Media("video", url) for v in videos
                     if allowed_media("threads", url := obj(v).get("url"))), None)
    images = array(obj(item.get("image_versions2")).get("candidates"))
    return next((Media("photo", url) for v in images
                 if allowed_media("threads", url := obj(v).get("url"))), None)


async def fetch(url: str) -> Post | None:
    m = POST_RE.search(url)
    if not m:
        return None
    code = m.group(1)
    async with httpx.AsyncClient(timeout=15, follow_redirects=False, trust_env=False,
                                 headers={"User-Agent": CRAWLER_UA}) as client:
        result = await request_bytes(client, url, PAGE_HOSTS["threads"], timeout=25)
    if result is None:
        return None
    _, raw = result
    post = None
    for match in JSON_RE.finditer(raw.decode("utf-8", errors="replace")):
        blob = match[1]
        if code in blob:
            try:
                post = _find(json.loads(blob), code)
            except (ValueError, RecursionError):
                continue
            if post:
                break
    if post is None:
        return None

    media = [m for item in (array(post.get("carousel_media")) or [post])[:10] if (m := _media(obj(item)))]
    user = obj(post.get("user"))
    text = string(obj(post.get("caption")).get("text"))
    if not (text or media):
        return None
    return Post(
        author=string(user.get("full_name") or user.get("username"), 128),
        handle=string(user.get("username"), 128),
        text=text,
        media=media,
    )
