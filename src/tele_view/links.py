from __future__ import annotations

import re
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlparse

if TYPE_CHECKING:
    from aiogram.types import Message

VIDEO_PLATFORMS = {
    "tiktok": ("tiktok.com",),
    "facebook": ("facebook.com", "fb.watch", "fb.com"),
    "x": ("x.com", "twitter.com"),
    "douyin": ("douyin.com", "iesdouyin.com"),
    "instagram": ("instagram.com", "instagr.am"),
    "threads": ("threads.com", "threads.net"),
    "reddit": ("reddit.com", "redd.it"),
}

PLATFORM_LABELS = {
    "tiktok": "TikTok",
    "facebook": "Facebook",
    "x": "X",
    "douyin": "Douyin",
    "instagram": "Instagram",
    "threads": "Threads",
    "reddit": "Reddit",
    "youtube": "YouTube Shorts",
    "youtube_preview": "YouTube",
    "vimeo": "Vimeo",
    "spotify": "Spotify",
    "soundcloud": "SoundCloud",
    "bluesky": "Bluesky",
}

# URL shapes that tell what a post holds before fetching it; other paths (Instagram /p/, Facebook
# /posts/, Reddit /comments/, tweets) can be text, photos, video or a mix
VIDEO_PATHS = {
    "instagram": ("/reel/", "/reels/", "/tv/"),
    "facebook": ("/videos/", "/watch", "/reel/", "/share/v/", "/share/r/"),
    "tiktok": ("/video/",),
    "douyin": ("/video/",),
}
PHOTO_PATHS = {
    "facebook": ("/photo", "/photos/"),
    "tiktok": ("/photo/",),
}
VIDEO_HOSTS = ("fb.watch", "v.redd.it")
YOUTUBE_HOSTS = ("youtube.com", "youtu.be")
REDDIT_POST_HOSTS = frozenset(("reddit.com", "www.reddit.com", "old.reddit.com",
                              "new.reddit.com", "np.reddit.com", "m.reddit.com"))
# Only canonical public post links; do not rewrite comment permalinks, /s/
# share redirect URLs, signed media URLs or links with unknown query semantics.
REDDIT_POST_PATH = re.compile(r"/r/([A-Za-z0-9_]{1,64})/comments/([A-Za-z0-9]{1,16})(?:/[^/]+)?/?", re.I)
REDDIT_EPHEMERAL_QUERY = frozenset(("solution", "js_challenge", "jsc_token", "jsc_orig_r",
                                    "$deep_link", "post_fullname", "post_index", "target_user",
                                    "share", "share_id", "ref", "si", "rdt"))

MAX_LINKS_PER_MESSAGE = 3
MAX_URL_LENGTH = 2048
PREVIEW_ONLY = frozenset(("youtube_preview", "vimeo", "spotify", "soundcloud", "bluesky"))


def safe_url(url: str) -> bool:
    """Reject malformed URLs, credentials, nonstandard ports and excessive input."""
    if not isinstance(url, str) or len(url) > MAX_URL_LENGTH or any(ord(c) < 32 or c.isspace() for c in url):
        return False
    try:
        parsed = urlparse(url)
        return (parsed.scheme in ("http", "https") and bool(parsed.hostname)
                and parsed.username is None and parsed.password is None
                and parsed.port in (None, 80 if parsed.scheme == "http" else 443))
    except ValueError:
        return False


def _host(url: str) -> str:
    return (urlparse(url).hostname or "").lower() if safe_url(url) else ""


def _matches(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def is_youtube(url: str) -> bool:
    return any(_matches(_host(url), d) for d in YOUTUBE_HOSTS)


def normalize_url(url: str) -> str:
    if is_youtube(url):
        m = re.search(r"/shorts/([a-zA-Z0-9_-]+)", urlparse(url).path, re.I)
        if m:
            return f"https://www.youtube.com/shorts/{m.group(1)}"
    if _host(url) in REDDIT_POST_HOSTS:
        parsed = urlparse(url)
        match = REDDIT_POST_PATH.fullmatch(parsed.path)
        keys = parse_qs(parsed.query, keep_blank_values=True)
        if match and all(key.startswith("utm_") or key in REDDIT_EPHEMERAL_QUERY for key in keys):
            # Never reuse a browser's challenge/session material. Request the ordinary
            # permalink once; any access restriction from Reddit still applies.
            return f"https://www.reddit.com/r/{match[1]}/comments/{match[2].lower()}/"
    return url


def reddit_share_link(url: str) -> str | None:
    """Return only a clean public-post URL, never a signed or session query."""
    if not safe_url(url):
        return None
    normalized = normalize_url(url)
    parsed = urlparse(normalized)
    if (parsed.scheme == "https" and parsed.hostname == "www.reddit.com"
            and not parsed.query and not parsed.fragment
            and REDDIT_POST_PATH.fullmatch(parsed.path)):
        return normalized
    if (parsed.scheme == "https" and parsed.hostname == "redd.it"
            and not parsed.query and not parsed.fragment
            and re.fullmatch(r"/[A-Za-z0-9]{1,16}/?", parsed.path)):
        return f"https://redd.it/{parsed.path.strip('/').lower()}"
    return None


def classify(url: str) -> str | None:
    """Return a platform key from VIDEO_PLATFORMS, or None for links that aren't from a social platform."""
    host = _host(url)
    if not host:
        return None
    parsed = urlparse(url)
    path = parsed.path
    # Strip harmless tracking only; never accept an unlisted/private access token.
    safe_tracking = all(k.startswith("utm_") or k in ("share", "si", "ref") for k in parse_qs(parsed.query, keep_blank_values=True))
    if is_youtube(url):
        if re.fullmatch(r"/shorts/[A-Za-z0-9_-]{11}/?", path):
            return "youtube"
        if (host == "youtu.be" and re.fullmatch(r"/[A-Za-z0-9_-]{11}/?", path)
                or path == "/watch" and re.fullmatch(r"[A-Za-z0-9_-]{11}", parse_qs(parsed.query).get("v", [""])[0])
                or re.fullmatch(r"/(?:live|embed)/[A-Za-z0-9_-]{11}/?", path)):
            return "youtube_preview"
        return None
    if host in ("vimeo.com", "www.vimeo.com", "player.vimeo.com") and re.fullmatch(r"/(?:video/)?[0-9]{1,15}/?", path) and safe_tracking:
        return "vimeo"
    if host == "open.spotify.com" and re.fullmatch(r"/(?:intl-[a-z-]+/)?(?:track|album|playlist|episode|show)/[A-Za-z0-9]{22}/?", path):
        return "spotify"
    if host in ("soundcloud.com", "www.soundcloud.com") and re.fullmatch(r"/[A-Za-z0-9_-]+/(?:sets/)?[A-Za-z0-9_-]+/?", path) and safe_tracking:
        return "soundcloud"
    if host == "bsky.app" and re.fullmatch(r"/profile/(?:did:[a-z]+:[A-Za-z0-9._:-]+|[A-Za-z0-9.-]+)/post/[A-Za-z0-9_-]+/?", path):
        return "bluesky"
    for platform, domains in VIDEO_PLATFORMS.items():
        if any(_matches(host, d) for d in domains):
            return platform
    return None


def expected_media(kind: str, url: str) -> str | None:
    """"video" or "photo" when the URL alone says what the post holds, None when only fetching it can tell."""
    if kind == "youtube" or any(_matches(_host(url), h) for h in VIDEO_HOSTS):
        return "video"
    path = urlparse(url).path.lower()
    if any(p in path for p in VIDEO_PATHS.get(kind, ())):
        return "video"
    if any(p in path for p in PHOTO_PATHS.get(kind, ())):
        return "photo"
    return None


def extract_urls(message: Message) -> list[str]:
    text = message.text or message.caption or ""
    entities = message.entities or message.caption_entities or []
    urls: list[str] = []
    for e in entities:
        if e.type == "url":
            url = e.extract_from(text)
        elif e.type == "text_link" and e.url:
            url = e.url
        else:
            continue
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        if not safe_url(url):
            continue
        url = normalize_url(url)
        if url not in urls:
            urls.append(url)
    return urls[:MAX_LINKS_PER_MESSAGE]
