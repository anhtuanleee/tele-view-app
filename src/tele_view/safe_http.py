"""Bounded metadata requests to known platform hosts, not arbitrary URLs."""
import asyncio
import json
from urllib.parse import urljoin, urlsplit

import httpx

from .links import safe_url

MAX_HTML = 8 * 1024 * 1024
MAX_JSON = 512 * 1024
MAX_REDIRECTS = 4
REDIRECTS = {301, 302, 303, 307, 308}

PAGE_HOSTS = {
    "facebook": ("facebook.com", "fb.com", "fb.watch"),
    "instagram": ("instagram.com", "instagr.am"),
    "reddit": ("reddit.com", "redd.it"),
    "threads": ("threads.com", "threads.net"),
}

MEDIA_HOSTS = {
    "facebook": ("fbcdn.net", "fbsbx.com"),
    "instagram": ("cdninstagram.com", "fbcdn.net"),
    "threads": ("cdninstagram.com", "fbcdn.net"),
    "x": ("twimg.com",),
    "tiktok": ("tikwm.com", "tiktokcdn.com", "tiktokcdn-us.com", "tiktokcdn-eu.com",
               "tiktokv.com", "byteoversea.com", "ibytedtos.com", "byteimg.com"),
    "reddit": ("redd.it", "redditmedia.com", "redditstatic.com"),
    "youtube": ("ytimg.com", "img.youtube.com"),
    "youtube_preview": ("ytimg.com", "img.youtube.com"),
    "spotify": ("scdn.co", "spotifycdn.com"),
    "vimeo": ("vimeocdn.com",),
    "soundcloud": ("sndcdn.com",),
    "bluesky": ("cdn.bsky.app",),
}


def allowed_url(url, hosts, *, https_only=False) -> bool:
    if not safe_url(url) or "\\" in url:
        return False
    parsed = urlsplit(url)
    if https_only and parsed.scheme != "https":
        return False
    host = parsed.hostname or ""
    if not host.isascii() or "%" in host or any(ord(c) == 127 for c in url):
        return False
    return any(host == suffix or host.endswith("." + suffix) for suffix in hosts)


def allowed_media(kind, url) -> bool:
    return allowed_url(url, MEDIA_HOSTS.get(kind, ()), https_only=True)


def redirect_target(current, location, hosts):
    if not isinstance(location, str) or not location or any(ord(c) < 32 or c.isspace() for c in location):
        return None
    try:
        target = urljoin(current, location)
        return target if allowed_url(target, hosts, https_only=current.startswith("https://")) else None
    except ValueError:
        return None


async def bounded_bytes(chunks, limit):
    body = bytearray()
    async for chunk in chunks:
        if len(chunk) > limit - len(body):
            return None
        body.extend(chunk)
    return bytes(body)


async def request_bytes(client, url, hosts, *, method="GET", data=None, max_bytes=MAX_HTML,
                        timeout=30, redirects=MAX_REDIRECTS):
    """Return (final URL, body), or None. Never follow cross-platform redirects."""
    try:
        async with asyncio.timeout(timeout):
            for attempt in range(redirects + 1):
                if not allowed_url(url, hosts):
                    return None
                async with client.stream(method, url, data=data, follow_redirects=False) as response:
                    if response.status_code in REDIRECTS:
                        if method != "GET" or attempt == redirects:
                            return None
                        url = redirect_target(url, response.headers.get("location"), hosts)
                        if url is None:
                            return None
                        continue
                    response.raise_for_status()
                    raw = await bounded_bytes(response.aiter_bytes(chunk_size=16384), max_bytes)
                    return (url, raw) if raw is not None else None
    except (httpx.HTTPError, ValueError, TimeoutError):
        return None
    return None


async def request_json(client, url, hosts, *, method="GET", data=None, timeout=25):
    result = await request_bytes(client, url, hosts, method=method, data=data,
                                 max_bytes=MAX_JSON, timeout=timeout, redirects=0)
    if result is None:
        return None
    try:
        value = json.loads(result[1])
        return value if isinstance(value, dict) else None
    except (ValueError, UnicodeError, RecursionError):
        return None


def obj(value):
    return value if isinstance(value, dict) else {}


def array(value):
    return value if isinstance(value, list) else []


def string(value, limit=5000):
    return value[:limit] if isinstance(value, str) else ""
