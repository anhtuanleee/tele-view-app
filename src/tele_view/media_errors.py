"""Conservative classification of extractor messages, not proof of access rights."""
import re
from urllib.parse import urlsplit


class VideoError(Exception):
    """A failure whose message is safe to show users as is."""

    def __init__(self, message: str, no_video: bool = False, *, blocked: bool = False,
                 limit: bool = False, code: str = "unknown",
                 upstream_status: int | None = None, http_status: int | None = None):
        super().__init__(message)
        self.no_video = no_video
        self.blocked = blocked
        self.limit = limit
        self.code = code
        self.upstream_status = upstream_status
        self.http_status = http_status
        # Optional safe diagnostic fields; never store raw messages or URLs.
        self.detail = "none"
        self.extractor = "none"
        self.target_kind = "none"
        self.warning_detail = "none"


# Specific access restrictions must win over generic login/bot-check wording.
# Do not conflate a server-side challenge or extractor failure with a deleted post.
RULES = (
    ("age_restricted", ("age-restricted", "age restricted", "age restriction",
                       "confirm your age", "verify your age", "age verification",
                       "comfortable for some audiences", "inappropriate for some users",
                       "over 18", "at least 18", "under 18"),
     "Nền tảng báo nội dung bị giới hạn độ tuổi. Hãy mở link gốc bằng tài khoản đủ điều kiện.", True, False),
    ("private", ("private video", "video is private", "private account", "account is private",
                 "private post", "post is private", "permission to view", "not authorized to view",
                 "members-only", "members only", "subscriber-only", "subscribers only",
                 "private subreddit", "reason given: private"),
     "Nội dung riêng tư hoặc cần quyền truy cập.", True, False),
    ("restricted", ("quarantined subreddit", "reason given: quarantined"),
     "Subreddit bị hạn chế truy cập. Hãy xem trực tiếp trên Reddit nếu có quyền.", True, False),
    ("geo_restricted", ("not available in your country", "not available in your region",
                        "geo restrict", "geo-restrict", "blocked in your country"),
     "Nền tảng báo giới hạn theo khu vực.", True, False),
    ("removed", ("has been removed", "has been deleted", "video was removed", "video was deleted",
                 "post was deleted", "does not exist"),
     "Nền tảng báo nội dung đã bị xoá hoặc không tồn tại.", True, False),
    ("restricted", ("copyright claim", "copyright infringement", "copyright grounds",
                    "community guidelines", "violates our policies", "violates our terms"),
     "Nền tảng báo nội dung bị hạn chế theo chính sách.", True, False),
    ("rate_limited", ("http error 429", "http status 429", "status code 429",
                      "too many requests", "rate-limit", "rate limit"),
     "Nền tảng đang giới hạn số request. Thử lại sau.", True, False),
    ("access_denied", ("http error 403", "http status 403", "status code 403",
                       "ip address is blocked", "access denied", "forbidden"),
     "Nền tảng từ chối truy cập từ máy chủ. Chưa xác định được nguyên nhân.", True, False),
    ("restricted", ("private", "inappropriate"),
     "Nền tảng báo nội dung bị hạn chế truy cập.", True, False),
    ("bot_check", ("not a bot", "not a robot", "bot detection", "captcha", "automated requests"),
     "Nền tảng yêu cầu xác minh chống bot. Chưa thể kết luận video bị giới hạn tuổi hay riêng tư.", True, False),
    ("format_unavailable", ("requested format is not available", "requested format is unavailable"),
     "Không có định dạng video phù hợp để tải trong cấu hình hiện tại.", False, False),
    ("unavailable", ("http error 404", "http status 404", "status code 404",
                     "not available", "unavailable", "unviewable"),
     "Không truy cập được nội dung. Có thể đã xoá, bị hạn chế hoặc tạm thời không khả dụng.", True, False),
    ("login_required", ("login", "log in", "sign in", "sign-in", "log-in", "cookies", "authentication required"),
     "Nền tảng yêu cầu đăng nhập hoặc phiên truy cập hợp lệ. Chưa xác định có giới hạn độ tuổi hay không.", True, False),
    ("unsupported", ("unsupported url", "playlist type is unviewable"),
     "Link này chưa được hỗ trợ.", True, False),
    ("no_formats", ("no video formats",),
     "Không tìm được định dạng video từ trình trích xuất.", False, False),
    ("parse_failure", ("cannot parse data",),
     "Không phân tích được dữ liệu công khai của bài viết.", False, False),
    ("extractor", ("failed to extract any player response", "unable to extract", "status code"),
     "Không lấy được dữ liệu video từ nền tảng. Có thể trình trích xuất đang gặp lỗi.", False, False),
    ("no_video", ("no video could be found", "there's no video", "no video in this post", "no media found"),
     "Không tìm thấy video trong bài này.", False, True),
    ("network", ("timed out", "timeout", "connection", "network", "temporary failure"),
     "Không kết nối được tới nền tảng. Thử lại sau.", False, False),
)


REDDIT_GATE_CODES = frozenset(("reddit_access_denied", "reddit_api_denied", "reddit_auth_required"))


def explain_error(error: str, *, platform: str | None = None) -> VideoError:
    lowered = error.lower()
    reddit = platform == "reddit" or (platform is None and ("[reddit]" in lowered or "reddit api" in lowered))
    # Only extract numeric codes from known error shapes; never log raw
    # exception text, signed URLs, cookies, tokens, or request headers.
    status = re.search(r"\[tiktok\][^\r\n]{0,200}?\bstatus code\s+(\d{5})(?!\d)", lowered)
    http = re.search(r"\b(?:http (?:error|status)(?: code)?|status code)\s+([1-5]\d{2})(?!\d)", lowered)
    details = {"upstream_status": int(status[1]) if status else None,
               "http_status": int(http[1]) if http else None}
    if "teleview_limit:" in lowered:
        # Only these internal markers produce specific user-facing messages.
        # Extractor text itself may contain sensitive URLs or headers.
        for marker, code, message in (
            ("livestream", "livestream", "Bot không hỗ trợ livestream hoặc video chưa phát."),
            ("duration", "duration_limit", "Video dài hơn thời lượng tối đa cho phép."),
            ("download_size", "download_size", "Video vượt giới hạn dung lượng tải xuống đang cấu hình."),
            ("disk_space", "disk_space", "VPS không còn đủ dung lượng trống để xử lý video."),
        ):
            if f"teleview_limit: {marker}" in lowered:
                return VideoError(message, limit=True, code=code, **details)
        return VideoError("Video vượt ngân sách xử lý của VPS.", limit=True, code="limit")
    for code, needles, reason, blocked, no_video in RULES:
        if reddit and code == "access_denied":
            # An explicit platform report is stronger evidence than a generic
            # forbidden status. Access restrictions above still take precedence.
            if ("your ip address is unable to access the reddit api" in lowered
                    or "your ip address is blocked from accessing the reddit api" in lowered):
                return VideoError(
                    "Reddit báo kết nối hiện tại không được truy cập API. "
                    "Cần quyền truy cập Reddit hợp lệ; đổi link không giải quyết được.",
                    blocked=True, code="reddit_api_denied", **details,
                )
            if any(marker in lowered for marker in (
                    "account authentication is required", "authentication is required",
                    "login required", "must be logged in", "log in to access")):
                return VideoError(
                    "Reddit yêu cầu xác thực hợp lệ. Hãy mở bài gốc bằng tài khoản có quyền truy cập.",
                    blocked=True, code="reddit_auth_required", **details,
                )
            if any(n in lowered for n in needles):
                return VideoError(
                    "Reddit từ chối truy cập từ máy chủ. "
                    "Có thể cần xác thực/quyền API; chưa thể kết luận video bị xóa hay IP bị chặn.",
                    blocked=True, code="reddit_access_denied", **details,
                )
        if reddit and code == "login_required" and any(n in lowered for n in needles):
            return VideoError(
                "Reddit yêu cầu xác thực hợp lệ. Hãy mở bài gốc bằng tài khoản có quyền truy cập.",
                blocked=True, code="reddit_auth_required", **details,
            )
        # HTTP 5xx is an upstream service failure unless the message also
        # identifies an access restriction. Do not relabel login/age gates.
        if code == "unavailable" and details["http_status"] in (500, 502, 503, 504):
            explicit_gate = any(
                any(n in lowered for n in markers)
                for gate, markers, _, denied, _ in RULES
                if denied and gate != "unavailable"
            )
            if not explicit_gate:
                return VideoError("Nền tảng đang gặp lỗi máy chủ tạm thời. Thử lại sau.",
                                  code="upstream_temporary", **details)
        # 10231 is observed on region-limited TikTok posts, but it is not
        # a public, authoritative code mapping. Do not assert a definite cause.
        if code == "geo_restricted" and details["upstream_status"] == 10231:
            return VideoError(
                "TikTok không cung cấp video từ kết nối hiện tại (mã 10231). Có thể bị giới hạn theo khu vực.",
                blocked=True, code="tiktok_10231", **details,
            )
        if any(n in lowered for n in needles):
            return VideoError(reason, no_video, blocked=blocked, code=code, **details)
    return VideoError("Không tải được video từ link này.", **details)


def public_challenge_fallback(kind: str, error: VideoError) -> bool:
    """An ordinary public link/official preview, never an alternative media download."""
    return kind in ("youtube", "instagram") and error.code in ("bot_check", "login_required") and not error.limit


def public_post_fallback(kind: str, error: VideoError) -> bool:
    """Restore existing post adapters for technical/no-video failures only."""
    if error.blocked or error.limit:
        return False
    return error.no_video or (
        kind in ("tiktok", "facebook", "instagram", "reddit")
        and error.code in ("no_formats", "parse_failure")
    )


def url_kind(url: str) -> str:
    """Describe URL shape without emitting hostnames, accounts, IDs or queries."""
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower().rstrip(".")
        if parsed.scheme not in ("http", "https") or not host:
            return "unknown"
        if host == "reddit.com" or host.endswith(".reddit.com"):
            if re.match(r"^/r/[^/]+/comments/[a-z0-9]+(?:/|$)", parsed.path, re.I):
                return "reddit_post"
            return "reddit_other"
        if host == "v.redd.it":
            return "reddit_video"
        if host == "redd.it":
            return "reddit_short"
        if host != "tiktok.com" and not host.endswith(".tiktok.com"):
            return "other_platform"
        path = parsed.path.lower()
        if path in ("", "/"):
            return "tiktok_homepage"
        if host in ("vt.tiktok.com", "vm.tiktok.com") or path.startswith("/t/"):
            return "tiktok_short"
        if re.match(r"^/@[^/]+/video/\d+(?:/|$)", path):
            return "tiktok_video"
        if re.match(r"^/@[^/]+/photo/\d+(?:/|$)", path):
            return "tiktok_photo"
        if path.startswith(("/login", "/signup")):
            return "tiktok_login"
        if path.startswith(("/captcha", "/verify", "/security")):
            return "tiktok_challenge"
        return "tiktok_other"
    except (ValueError, UnicodeError):
        return "unknown"


def extractor_kind(message: str) -> str:
    tag = re.search(r"\[(vm\.tiktok|tiktok|generic|youtube|instagram|facebook|reddit|twitter|douyin)\]",
                    message[:512].lower())
    return tag[1].replace(".", "_") if tag else "none"


def extractor_diagnostics(message: str) -> tuple[str, str, str]:
    """Return only controlled labels for operator logs, not raw upstream text."""
    message = message[:8192]
    lowered = message.lower()
    extractor = extractor_kind(message)
    unsupported = re.search(r"unsupported url:\s*(https?://[^\s<>]{1,2048})", message, re.I)
    target = url_kind(unsupported[1]) if unsupported else "none"
    # A generic extractor message alone is not proof of a redirect, an access
    # restriction, deletion or a network failure.
    if "unsupported url" in lowered:
        detail = "unsupported_url"
    elif "falling back on generic information extractor" in lowered:
        detail = "generic_fallback"
    elif "challenge" in lowered and any(t in lowered for t in ("failed", "unable", "could not")):
        detail = "challenge_failed"
    elif "redirect" in lowered and any(t in lowered for t in ("too many", "loop", "failed")):
        detail = "redirect_failed"
    elif any(t in lowered for t in ("unable to extract", "failed to extract", "cannot parse",
                                    "unable to parse", "unable to find", "no json")):
        detail = "extractor_parse_failed"
    elif any(t in lowered for t in ("proxyerror", "proxy error", "proxy connection", "connect tunnel",
                                    "tunnel connection failed", "unable to connect to proxy")):
        detail = "proxy_connect_failed"
    elif any(t in lowered for t in ("timeout", "timed out")):
        detail = "timeout"
    elif any(t in lowered for t in ("connection refused", "connection reset", "network is unreachable",
                                    "remote end closed", "name resolution")):
        detail = "connection_failed"
    elif re.search(r"\bstatus code\s+\d{5}\b", lowered):
        detail = "upstream_status"
    elif re.search(r"\b(?:http (?:error|status)(?: code)?|status code)\s+[1-5]\d{2}\b", lowered):
        detail = "http_status"
    elif "requested format" in lowered or "no video formats" in lowered:
        detail = "format_unavailable"
    elif "teleview_limit:" in lowered:
        detail = "resource_limit"
    elif explain_error(message).blocked:
        detail = "access_restriction"
    else:
        detail = "unclassified"
    return detail, extractor, target
