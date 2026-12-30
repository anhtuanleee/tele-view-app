import asyncio
import json
import re

from curl_cffi import requests
from curl_cffi.requests.exceptions import RequestException

from .post import Media, Post
from .safe_http import (PAGE_HOSTS, MAX_HTML, MAX_REDIRECTS, REDIRECTS, allowed_url,
                        redirect_target, bounded_bytes, allowed_media, array, obj, string)

# Facebook answers logged-out requests that look like a real Chrome with the full post page, which
# embeds the post as Relay JSON: the whole text (Open Graph tags cut it to ~200 characters), photos,
# and video file URLs. Anything less browser-like gets 400/404 or a login wall
JSON_RE = re.compile(r'<script type="application/json"[^>]*>(.*?)</script>', re.S)


def _first(node, match) -> dict | None:
    if isinstance(node, dict):
        if match(node):
            return node
        children = node.values()
    elif isinstance(node, list):
        children = node
    else:
        return None
    for child in children:
        if (found := _first(child, match)) is not None:
            return found
    return None


def _media(node, out: list[Media], seen: set[str]) -> None:
    """Photos and videos under a story's attachments, in order. A video's thumbnail is not a photo."""
    if isinstance(node, list):
        for child in node:
            _media(child, out, seen)
        return
    if not isinstance(node, dict):
        return
    kind = node.get("__typename")
    if len(out) >= 10:
        return
    if kind in ("Video", "Photo"):
        if kind == "Video":
            fields = obj(node.get("videoDeliveryLegacyFields")) or node
            url = fields.get("browser_native_hd_url") or fields.get("browser_native_sd_url")
        else:
            url = obj(node.get("photo_image") or node.get("viewer_image") or node.get("image")).get("uri")
        if allowed_media("facebook", url) and url not in seen:
            seen.add(url)
            out.append(Media(kind.lower(), url))
        return
    for child in node.values():
        _media(child, out, seen)


async def fetch(url: str) -> Post | None:
    raw = None
    try:
        async with asyncio.timeout(35):
            async with requests.AsyncSession(impersonate="chrome", timeout=20, trust_env=False) as session:
                for attempt in range(MAX_REDIRECTS + 1):
                    if not allowed_url(url, PAGE_HOSTS["facebook"]):
                        return None
                    async with session.stream("GET", url, allow_redirects=False,
                                              headers={"Accept-Language": "vi,en;q=0.8"}) as resp:
                        if resp.status_code in REDIRECTS:
                            if attempt == MAX_REDIRECTS:
                                return None
                            url = redirect_target(url, resp.headers.get("location"), PAGE_HOSTS["facebook"])
                            if url is None:
                                return None
                            continue
                        if resp.status_code != 200:
                            return None
                        raw = await bounded_bytes(resp.aiter_content(), MAX_HTML)
                        break
    except (RequestException, ValueError, TimeoutError):
        return None
    if raw is None:
        return None

    story = None
    for match in JSON_RE.finditer(raw.decode("utf-8", errors="replace")):
        blob = match[1]
        if "RelayPrefetchedStreamCache" not in blob:
            continue
        try:
            data = json.loads(blob)
            # The post itself is the first story with layout sections.
            story = _first(data, lambda o: o.get("__typename") == "Story" and "comet_sections" in o)
        except (ValueError, RecursionError):
            continue
        if story:
            break
    if story is None:
        return None

    content = obj(obj(obj(story.get("comet_sections")).get("content")).get("story"))
    text = string(obj(content.get("message") or story.get("message")).get("text"))
    media: list[Media] = []
    try:
        _media(story.get("attachments") or [], media, set())
    except RecursionError:
        return None
    if not (text or media):
        return None
    actors = array(story.get("actors")) or array(content.get("actors")) or [{}]
    return Post(author=string(obj(actors[0]).get("name"), 128), text=text, media=media)
