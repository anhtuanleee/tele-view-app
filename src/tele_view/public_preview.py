"""Small, unauthenticated public metadata adapters; never follow arbitrary user URLs."""
import asyncio
import json
import re
from urllib.parse import parse_qs, urlparse

import httpx

from .links import classify
from .post import Media, Post

MAX_RESPONSE = 256 * 1024
MAX_TEXT = 3000
ENDPOINTS = {
    "youtube": "https://www.youtube.com/oembed",
    "youtube_preview": "https://www.youtube.com/oembed",
    "vimeo": "https://vimeo.com/api/oembed.json",
    "spotify": "https://open.spotify.com/oembed",
    "soundcloud": "https://soundcloud.com/oembed",
}
CDNS = {
    "youtube": ("i.ytimg.com", "img.youtube.com"),
    "youtube_preview": ("i.ytimg.com", "img.youtube.com"),
    "vimeo": ("i.vimeocdn.com",),
    "spotify": ("i.scdn.co", "image-cdn-ak.spotifycdn.com", "mosaic.scdn.co"),
    "soundcloud": ("i1.sndcdn.com", "i2.sndcdn.com", "i3.sndcdn.com", "i4.sndcdn.com"),
    "bluesky": ("cdn.bsky.app",),
}
BSKY = "https://public.api.bsky.app/xrpc/"


def _string(value, cap=MAX_TEXT):
    return value.strip()[:cap] if isinstance(value, str) else ""


def _dict(value):
    return value if isinstance(value, dict) else {}


def _photo(kind: str, url) -> Media | None:
    if not isinstance(url, str) or len(url) > 2048:
        return None
    try:
        parsed = urlparse(url)
        if (parsed.scheme == "https" and parsed.hostname in CDNS[kind]
                and parsed.username is None and parsed.password is None and parsed.port in (None, 443)):
            return Media("photo", url)
    except ValueError:
        pass
    return None


async def _json(client, endpoint, params):
    """A fixed HTTPS API, no redirects, bounded response and wall clock."""
    try:
        async with asyncio.timeout(12):
            async with client.stream("GET", endpoint, params=params) as response:
                response.raise_for_status()
                chunks = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=16384):
                    chunks.extend(chunk)
                    if len(chunks) > MAX_RESPONSE:
                        return None
                value = json.loads(chunks)
                return value if isinstance(value, dict) else None
    except (httpx.HTTPError, ValueError, TimeoutError, RecursionError):
        return None


def canonical_url(kind: str, url: str) -> str:
    parsed = urlparse(url)
    host, path = parsed.hostname, parsed.path.rstrip("/")
    if kind in ("youtube", "youtube_preview"):
        key = path.rsplit("/", 1)[-1] if path != "/watch" else parse_qs(parsed.query)["v"][0]
        return f"https://www.youtube.com/watch?v={key}"
    if kind == "vimeo":
        return f"https://vimeo.com/{path.rsplit('/', 1)[-1]}"
    if kind == "spotify":
        path = re.sub(r"^/intl-[a-z-]+", "", path)
        return "https://open.spotify.com" + path
    return "https://" + ("soundcloud.com" if kind == "soundcloud" else host) + path


async def _bluesky(client, url: str) -> Post | None:
    _, _, actor, _, key = urlparse(url).path.rstrip("/").split("/")
    if actor.startswith("did:"):
        did = actor
    else:
        profile = await _json(client, BSKY + "app.bsky.actor.getProfile", {"actor": actor})
        did = _string(_dict(profile).get("did"), 256)
    if not re.fullmatch(r"did:[a-z]+:[A-Za-z0-9._:-]+", did):
        return None
    uri = f"at://{did}/app.bsky.feed.post/{key}"
    response = await _json(client, BSKY + "app.bsky.feed.getPosts", {"uris": uri})
    posts = _dict(response).get("posts")
    if not isinstance(posts, list):
        return None
    post = next((p for p in posts if isinstance(p, dict) and p.get("uri") == uri), None)
    if not post:
        return None
    author = _dict(post.get("author"))
    record = _dict(post.get("record"))
    # Do not mirror labelled/restricted content; conservative on unknown labels as well.
    labels = (post.get("labels"), author.get("labels"), _dict(record.get("labels")).get("values"))
    if any(isinstance(group, list) and any(isinstance(x, dict) and not x.get("neg") for x in group) for group in labels):
        return Post(note="Bài có nhãn nội dung. Mở link gốc để xem nếu được phép.")
    embed = _dict(post.get("embed"))
    media = []
    if embed.get("$type") == "app.bsky.embed.images#view":
        images = embed.get("images")
        for item in (images[:4] if isinstance(images, list) else []):
            image = _photo("bluesky", _dict(item).get("thumb") or _dict(item).get("fullsize"))
            if image:
                media.append(image)
    text = _string(record.get("text"))
    note = " · ".join(f"{label}: {post[name]}" for name, label in
                      (("likeCount", "Thích"), ("repostCount", "Chia sẻ"), ("replyCount", "Trả lời"))
                      if type(post.get(name)) is int and post[name] >= 0)
    created = _string(record.get("createdAt"), 40)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}T[0-9:.+-]+Z?", created):
        note += ("\n" if note else "") + "Đăng: " + created
    if embed.get("$type") == "app.bsky.embed.video#view":
        note += ("\n" if note else "") + "Video: xem tại link gốc."
    if not (text or media or note):
        return None
    return Post(author=_string(author.get("displayName"), 128), handle=_string(author.get("handle"), 128),
                text=text, media=media, note=note)


async def fetch(kind: str, url: str, *, transport=None) -> Post | None:
    if classify(url) != kind or kind not in (*ENDPOINTS, "bluesky"):
        return None
    async with httpx.AsyncClient(timeout=8, follow_redirects=False, trust_env=False, transport=transport,
                                 headers={"User-Agent": "TeleView/0.2"}) as client:
        if kind == "bluesky":
            return await _bluesky(client, url)
        data = await _json(client, ENDPOINTS[kind], {"url": canonical_url(kind, url), "format": "json"})
        if not data:
            return None
        title = _string(data.get("title"), 512)
        author = _string(data.get("author_name"), 128)
        if not title:
            return None
        desc = _string(data.get("description"))
        note = "Bản xem trước — mở link gốc để phát."
        if type(data.get("duration")) is int and data["duration"] >= 0:
            duration = data["duration"]
            note = f"Thời lượng: {duration // 60}:{duration % 60:02d}\n" + note
        photo = _photo(kind, data.get("thumbnail_url"))
        return Post(author=author, text=f"{title}\n\n{desc}" if desc and desc != title else title,
                    media=[photo] if photo else [], note=note)
