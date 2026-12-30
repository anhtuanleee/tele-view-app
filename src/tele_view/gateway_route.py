"""Country-specific gateway preflight and bounded image fetches."""
import logging
from pathlib import Path

import httpx

from .media_errors import VideoError
from .safe_http import MEDIA_HOSTS, allowed_media, request_bytes
from .telemetry import job_id

log = logging.getLogger(__name__)
COUNTRIES = {"reddit": "SG", "tiktok": "VN"}
TRACE_URL = "https://www.cloudflare.com/cdn-cgi/trace"
MAX_PHOTO = 10 * 1024 * 1024


async def verify_gateway(kind: str, proxy: str | None) -> None:
    """Check the observed egress country on the explicit route: HTTP proxy or direct.

    This is a point-in-time GeoIP check, not a guarantee against reconnects.
    Never fall back to a different route on a missing/wrong location.
    """
    expected = COUNTRIES[kind]
    async with httpx.AsyncClient(proxy=proxy, trust_env=False, follow_redirects=False, timeout=10) as client:
        result = await request_bytes(client, TRACE_URL, ("www.cloudflare.com",),
                                     max_bytes=4096, timeout=12, redirects=0)
    locations = [] if result is None else [
        line[4:] for line in result[1].decode("ascii", errors="replace").splitlines()
        if line.startswith("loc=")
    ]
    observed = locations[0] if len(locations) == 1 and locations[0].isascii() and len(locations[0]) == 2 and locations[0].isupper() else "unknown"
    if observed != expected:
        log.warning("event=gateway.country_mismatch job=%s platform=%s expected=%s observed=%s",
                    job_id.get(), kind, expected, observed)
        raise VideoError(f"VPN Gateway {expected} chưa xác minh được đúng quốc gia. Thử lại sau.",
                         code="proxy_unavailable")
    log.info("event=gateway.route_verified job=%s platform=%s country=%s route=%s", job_id.get(), kind, expected, "vpn" if proxy else "direct")


async def download_photo(kind: str, proxy: str | None, url: str, destination: Path) -> Path:
    """Send a local file to Telegram rather than asking Telegram to fetch the URL."""
    if not allowed_media(kind, url):
        raise VideoError("URL ảnh không hợp lệ.", blocked=True, code="unsafe_media_url")
    async with httpx.AsyncClient(proxy=proxy, trust_env=False, follow_redirects=False, timeout=15) as client:
        result = await request_bytes(client, url, MEDIA_HOSTS[kind], max_bytes=MAX_PHOTO, timeout=30)
    if result is None:
        # HTTP status is intentionally not hidden behind a retryable network
        # error: an explicit 403/429 must not trigger an alternate route.
        raise VideoError("Không tải được ảnh qua VPN Gateway.", code="photo_fetch_failed")
    raw = result[1]
    extension = (".jpg" if raw.startswith(b"\xff\xd8\xff") else
                 ".png" if raw.startswith(b"\x89PNG\r\n\x1a\n") else None)
    if not extension:
        raise VideoError("Định dạng ảnh không được hỗ trợ.", code="photo_format")
    path = destination.with_suffix(extension)
    path.write_bytes(raw)
    return path
