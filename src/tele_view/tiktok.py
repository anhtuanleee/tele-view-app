import httpx

from .post import Media, Post
from .safe_http import request_json, allowed_media, array, obj, string

# Existing third-party adapter for photo posts and known no-video cases.
# Link is disclosed to that service; explicit upstream access restrictions must stop fallback.
TIKWM_API = "https://www.tikwm.com/api/"


async def fetch(url: str, *, proxy: str | None = None) -> Post | None:
    async with httpx.AsyncClient(timeout=20, follow_redirects=False, trust_env=False, proxy=proxy) as client:
        body = await request_json(client, TIKWM_API, ("tikwm.com",), method="POST",
                                  data={"url": url, "hd": "0"})
    body = obj(body)
    data = obj(body.get("data")) if body.get("code") == 0 else {}
    if not data:
        return None
    photos = array(data.get("images"))
    if photos:
        media = [Media("photo", p) for p in photos[:10] if allowed_media("tiktok", p)]
    else:
        video = data.get("hdplay") or data.get("play")
        media = [Media("video", video)] if allowed_media("tiktok", video) else []
    author = obj(data.get("author"))
    text = string(data.get("title"))
    if not (text or media):
        return None
    return Post(author=string(author.get("nickname"), 128), handle=string(author.get("unique_id"), 128),
                text=text, media=media)
