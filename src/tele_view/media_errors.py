"""Conservative classification of extractor messages, not proof of access rights."""
import re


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
                 "members-only", "members only", "subscriber-only", "subscribers only"),
     "Nội dung riêng tư hoặc cần quyền truy cập.", True, False),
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


def explain_error(error: str) -> VideoError:
    lowered = error.lower()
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
