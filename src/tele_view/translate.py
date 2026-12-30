import json
import logging
from dataclasses import dataclass

import httpx

from .safe_http import MAX_JSON, request_bytes

log = logging.getLogger(__name__)

# the endpoint Google's own web widgets use: free and keyless, but unofficial, so any failure just
# means "no translation" and the original text is shown as before
API = "https://translate.googleapis.com/translate_a/single"
MAX_CHARS = 5000

# letters only Vietnamese uses; text with a few of them is already Vietnamese, skip the request
VIETNAMESE_LETTERS = set("ăâđêôơưạảấầẩẫậắằẳẵặẹẻẽếềểễệỉịọỏốồổỗộớờởỡợụủứừửữựỳỵỷỹ")


@dataclass
class Translation:
    text: str
    # detected language of the original, e.g. "en", "zh-CN"
    source: str


async def translate(text: str, target: str) -> Translation | None:
    """Translate into `target`, or None if the text is already in it, untranslatable, or the call fails."""
    text = text.strip()
    if not text:
        return None
    if target == "vi" and sum(c in VIETNAMESE_LETTERS for c in text.lower()) >= 3:
        return None
    params = {"client": "gtx", "sl": "auto", "tl": target, "dt": "t"}
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=False, trust_env=False) as client:
            result = await request_bytes(client, str(httpx.URL(API, params=params)),
                                         ("translate.googleapis.com",), method="POST",
                                         data={"q": text[:MAX_CHARS]}, max_bytes=MAX_JSON, timeout=12, redirects=0)
        if result is None:
            return None
        data = json.loads(result[1])
        if not isinstance(data, list) or len(data) < 3 or not isinstance(data[0], list) or not isinstance(data[2], str):
            return None
        translated = "".join(part[0] for part in data[0]
                             if isinstance(part, list) and part and isinstance(part[0], str)).strip()[:MAX_CHARS]
        source = data[2][:24]
    except (httpx.HTTPError, ValueError, LookupError, TypeError, RecursionError) as e:
        log.info("translation failed: %s", type(e).__name__)
        return None
    # hashtags, names and emoji come back unchanged
    if source == target or not translated or translated == text:
        return None
    return Translation(translated, source)
