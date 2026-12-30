import asyncio
import contextlib
import logging
import re
import tempfile
import time
from uuid import uuid4
from html import escape, unescape
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.enums import ChatAction, ParseMode
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramNetworkError
from aiogram.filters import CommandStart
from aiogram.types import (
    FSInputFile,
    InputMediaPhoto,
    InputMediaVideo,
    LinkPreviewOptions,
    Message,
    ReplyParameters,
)

from . import facebook, preview, public_preview, threads, tiktok, tweet, video
from .cache import Cache
from .config import Config, load_config, platform_proxy, country_route_required
from .gateway_route import verify_gateway, download_photo
from .health import Health
from .links import PLATFORM_LABELS, PREVIEW_ONLY, classify, expected_media, extract_urls, reddit_share_link
from .post import Post
from .retry import RetryQueue, retryable
from .media_errors import REDDIT_GATE_CODES, public_challenge_fallback, public_post_fallback
from .translate import Translation, translate
from .telemetry import job_id
from .safe_http import allowed_media
from .video_worker import download_isolated

log = logging.getLogger("tele_view")

HELP = (
    "👋 Thêm tao vào group hoặc gửi link trực tiếp.\n\n"
    "• <b>TikTok, Facebook, Instagram, Threads, X, Reddit, Douyin, YouTube Shorts</b>: "
    "tao tải video khi nền tảng cho phép; nếu không tải được, có thể chỉ trả preview công khai hoặc link gốc.\n"
    "• <b>YouTube thường, Vimeo, Spotify, SoundCloud:</b> tiêu đề, ảnh bìa, link gốc.\n"
    "• <b>Bluesky:</b> bài công khai, chữ, ảnh và số tương tác.\n"
    "• Link ngoài danh sách: bỏ qua."
)

CAPTION_LIMIT = 1024
MESSAGE_LIMIT = 4096
# longer bodies go in a collapsed quote so a long caption doesn't flood the chat
COLLAPSE_CHARS = 200
COLLAPSE_LINES = 4

# error replies delete themselves after this many seconds so failures don't litter the chat
ERROR_TTL = 30
# an upload slower than this per MB is stuck, not slow (the session allows 600s).
# The clock also covers Telegram processing the video after it arrives, so small files still get a wide floor
UPLOAD_SECONDS_PER_MB = 10
MIN_UPLOAD_TIMEOUT = 180

UNREADABLE_POST = "Không đọc được bài này (riêng tư, đã bị xoá, hoặc nền tảng đang chặn bot)."

# platforms whose text and photo posts are shown from their link preview tags
PREVIEW_PLATFORMS = ("facebook", "instagram", "reddit")


def _trim(text: str, limit: int) -> str:
    # Telegram measures length in UTF-16 code units, so most emoji count as two
    if limit <= 0:
        return ""
    units = text.encode("utf-16-le", errors="replace")
    if len(units) // 2 <= limit:
        return units.decode("utf-16-le")
    return units[: (limit - 1) * 2].decode("utf-16-le", "ignore").rstrip() + "…"


def _visible_len(html: str) -> int:
    """Length as Telegram counts it: after parsing tags and entities, in UTF-16 code units."""
    return len(unescape(re.sub(r"<[^>]+>", "", html)).encode("utf-16-le", errors="replace")) // 2


def _text_block(text: str, limit: int) -> str:
    """Escaped text, collapsed into an expandable quote when long."""
    text = _trim(text.strip(), limit)
    if len(text) > COLLAPSE_CHARS or text.count("\n") >= COLLAPSE_LINES:
        return f"<blockquote expandable>{escape(text)}</blockquote>"
    return escape(text)


def _body(text: str, limit: int, translation: Translation | None = None) -> str:
    """Post text; when translated, the translation comes first and the original sits collapsed below."""
    if translation is None:
        return _text_block(text, limit)
    note = f"🌐 Bản gốc ({_trim(translation.source.upper(), 24)}):"
    half = (limit - _visible_len(escape(note)) - 2) // 2
    if half <= 0:
        return _text_block(text, limit)
    original = escape(_trim(text.strip(), half))
    return f"{_text_block(translation.text, half)}\n<blockquote expandable>{escape(note)}\n{original}</blockquote>"


def _video_text(v: video.Video) -> str:
    # placeholder titles such as Instagram's "Video by <user>" say nothing
    title = "" if v.title.startswith("Video by ") else v.title
    # TikTok/Douyin titles are usually the description cut short
    if title and v.description and not v.description.startswith(title[:30]):
        return f"{title}\n{v.description}"
    return v.description or title


def _video_caption(v: video.Video, url: str, label: str, translation: Translation | None = None) -> str:
    source = f'🔗 <a href="{escape(url)}">{escape(label)}</a>'
    if v.uploader:
        source += f" · {escape(_trim(v.uploader, 128))}"
    body = _video_text(v)
    # Telegram counts the caption limit after parsing, so tags don't use up room
    room = CAPTION_LIMIT - _visible_len(source) - 2
    content = _body(body, room, translation) if body.strip() and room > 0 else ""
    return f"{content}\n\n{source}" if content else source


def _error_text(kind: str, error: Exception) -> str:
    if kind == "threads":
        title = "Không tải được bài Threads"
    else:
        title = f"Không tải được nội dung {PLATFORM_LABELS[kind]}"
    # only our own errors carry a message meant for users; anything else gets a generic reason
    if isinstance(error, video.VideoError):
        reason = escape(str(error))
        if kind == "reddit" and error.code in REDDIT_GATE_CODES:
            reason += "\nBot sẽ không tự thử lại lỗi truy cập này. Mở link gốc trong Reddit nếu có quyền."
    elif isinstance(error, TelegramNetworkError):
        # a timeout or dropped connection while sending, not Telegram refusing the content
        reason = "Gửi lên Telegram bị quá thời gian hoặc mất kết nối. Thử lại sau."
    elif isinstance(error, TelegramAPIError):
        reason = "Telegram không nhận nội dung này."
    else:
        reason = "Có lỗi khi xử lý link. Thử lại sau."
    return f"⚠️ <b>{title}</b>\n{reason}"


def _telegram_error_reason(error: Exception) -> str:
    """Useful categories without printing raw Telegram descriptions (may include secrets)."""
    if isinstance(error, TelegramNetworkError):
        return "telegram_network"
    if isinstance(error, TelegramBadRequest):
        description = str(error).lower()
        for needles, code in (
            (("file is too big", "file too large", "request entity too large"), "telegram_file_too_large"),
            (("can't parse entities", "caption is too long", "message is too long"), "telegram_caption_invalid"),
            (("video_content_type_invalid", "video content type invalid", "wrong type of the web page content"), "telegram_media_invalid"),
            (("chat not found", "message to be replied not found"), "telegram_destination_invalid"),
        ):
            if any(needle in description for needle in needles):
                return code
        return "telegram_bad_request"
    if isinstance(error, TelegramAPIError):
        return "telegram_api"
    return "runtime_error"


async def _delete_later(message: Message, delay: float) -> None:
    await asyncio.sleep(delay)
    with contextlib.suppress(TelegramAPIError):
        await message.delete()


class TeleView:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.cache = Cache(cfg.data_dir / "cache.sqlite3", cfg.cache_ttl_seconds)
        self.jobs = asyncio.Semaphore(cfg.max_jobs)
        # link counters since startup, reported by /health
        self.processing = 0
        self.succeeded = 0
        self.failed = 0
        self.rejected = 0
        self.active = 0
        self._busy_notice_at = 0.0
        self._chat_pending: dict[int, int] = {}
        self._inflight: set[tuple[int, str]] = set()
        self._active_since: dict[str, float] = {}
        self._active_deadlines: dict[str, tuple[str, float]] = {}
        self.retries = RetryQueue(cfg.max_pending_jobs, cfg.max_per_chat_pending)
        # strong references keep pending error-reply deletions from being garbage collected
        self.cleanups: set[asyncio.Task] = set()

    async def translate(self, text: str) -> Translation | None:
        return await translate(text, self.cfg.translate_to) if self.cfg.translate_to else None

    def _stage(self, name: str, timeout: float) -> None:
        identifier = job_id.get()
        if identifier in self._active_since:
            self._active_deadlines[identifier] = (name, time.monotonic() + timeout + 15)

    def stats(self) -> dict:
        now = time.monotonic()
        return {
            "active_oldest_s": int(max((now - started for started in self._active_since.values()), default=0)),
            "overdue_jobs": sum(now > deadline for _, deadline in self._active_deadlines.values()),
            "active_stages": {name: sum(stage == name for stage, _ in self._active_deadlines.values())
                              for name in {stage for stage, _ in self._active_deadlines.values()}},
            "processing": self.processing,
            "active": self.active,
            "queued": self.processing - self.active,
            "max_pending": self.cfg.max_pending_jobs,
            "rejected": self.rejected,
            "max_concurrent": self.cfg.max_jobs,
            "succeeded": self.succeeded,
            "failed": self.failed,
            "retry_pending": len(self.retries),
        }

    def _can_admit(self, chat_id: int) -> bool:
        return (self.processing < self.cfg.max_pending_jobs
                and self._chat_pending.get(chat_id, 0) < self.cfg.max_per_chat_pending)

    async def _notify_failure(self, message: Message, text: str) -> None:
        try:
            reply = await message.reply(text, disable_notification=True)
        except TelegramAPIError as e:
            log.warning("event=notice.failed reason=%s", _telegram_error_reason(e))
            return
        if len(self.cleanups) < self.cfg.max_pending_jobs * 2:
            task = asyncio.create_task(_delete_later(reply, ERROR_TTL))
            self.cleanups.add(task)
            task.add_done_callback(self.cleanups.discard)

    async def _report_failure(self, message: Message, url: str, kind: str, error: Exception,
                              *, final_retry: bool = False, identifier: str = "-") -> None:
        text = _error_text(kind, error)
        if final_retry:
            text += "\nĐã dừng tự thử lại."
        # A source link is not a successful upload. Allow the normal Telegram
        # preview only for non-restricted technical media failures, never for
        # Reddit authentication, permission, rate limit or resource-limit errors.
        if kind == "reddit" and isinstance(error, video.VideoError):
            link = reddit_share_link(url)
            technical = not (error.blocked or error.limit) and (
                error.no_video or error.code in ("no_formats", "format_unavailable", "parse_failure",
                                                   "missing_download", "extractor", "unsupported"))
            if link and (error.blocked or technical):
                text += f'\n<a href="{escape(link)}">Mở bài Reddit gốc</a> (chưa tải được media).'
                try:
                    await message.reply(text, disable_notification=True,
                                        link_preview_options=LinkPreviewOptions(is_disabled=not technical))
                    log.info("event=reddit.link_only job=%s reason=%s preview_allowed=%s",
                             identifier, error.code, technical)
                except TelegramAPIError as exc:
                    log.warning("event=notice.failed reason=%s", _telegram_error_reason(exc))
                return
        await self._notify_failure(message, text)

    async def handle(self, message: Message) -> None:
        if self.cfg.allowed_chat_ids and message.chat.id not in self.cfg.allowed_chat_ids:
            return
        for url in extract_urls(message):
            kind = classify(url)
            if kind is None:
                continue
            chat_id = message.chat.id
            key = (chat_id, url)
            if key in self._inflight or key in self.retries:
                # Same chat/link is already running or waiting for recovery.
                await self._notify_failure(message, "⏳ Link này đang được xử lý hoặc chờ tự thử lại.")
                continue
            if not self._can_admit(chat_id):
                self.rejected += 1
                now = time.monotonic()
                if now - self._busy_notice_at > 5:
                    self._busy_notice_at = now
                    await message.reply("Bot đang bận, thử lại sau ít phút.", disable_notification=True)
                return
            identifier = uuid4().hex[:12]
            self._inflight.add(key)
            try:
                error = await self._run_attempt(message, url, kind, identifier, retry_number=0)
                if error is None:
                    continue
                if retryable(error):
                    # Bind each link/message now; the loop may move to another URL
                    # before the sleeping task wakes up.
                    async def attempt(number, m=message, u=url, k=kind, jid=identifier):
                        return await self._retry_attempt(m, u, k, jid, number)

                    async def finish(final_error, m=message, u=url, k=kind, jid=identifier):
                        await self._report_failure(m, u, k, final_error, final_retry=True, identifier=jid)

                    if self.retries.schedule(key, identifier, kind, error, attempt, finish):
                        await self._notify_failure(message, _error_text(kind, error)
                                                   + "\n🔄 Bot sẽ tự thử lại sau 5 phút, tối đa 2 lần.")
                        continue
                    log.warning("event=retry.skipped job=%s platform=%s reason=queue_full_or_closed",
                                identifier, kind)
                await self._report_failure(message, url, kind, error, identifier=identifier)
            finally:
                self._inflight.discard(key)

    async def _retry_attempt(self, message, url, kind, identifier, number):
        # A sleeping retry owns no worker slot. Wait at most two minutes to
        # enter the normal queue; keep foreground traffic and limits intact.
        if self.cfg.allowed_chat_ids and message.chat.id not in self.cfg.allowed_chat_ids:
            return video.VideoError("Chat không còn được phép sử dụng bot.", code="chat_not_allowed")
        for wait in range(5):
            if self._can_admit(message.chat.id):
                return await self._run_attempt(message, url, kind, identifier, retry_number=number)
            if wait < 4:
                log.info("event=retry.defer job=%s platform=%s retry=%d reason=busy",
                         identifier, kind, number)
                await asyncio.sleep(30)
        return video.VideoError("Bot đang bận, hàng đợi thử lại đã đầy.", code="retry_queue_busy")

    async def _run_attempt(self, message, url: str, kind: str, identifier: str,
                           retry_number: int) -> Exception | None:
        # Check/admit happens before the first await, including delayed attempts.
        chat_id = message.chat.id
        self.processing += 1
        self._chat_pending[chat_id] = self._chat_pending.get(chat_id, 0) + 1
        status = None
        token = job_id.set(identifier)
        queued_at = time.monotonic()
        log.info("event=job.queued job=%s platform=%s pending=%d retry=%d",
                 identifier, kind, self.processing, retry_number)
        try:
            async with self.jobs:
                self.active += 1
                self._active_since[identifier] = time.monotonic()
                self._stage("metadata", 120)
                log.info("event=job.start job=%s platform=%s wait_s=%.2f retry=%d", identifier, kind,
                         time.monotonic() - queued_at, retry_number)
                try:
                    if retry_number == 0 and self.cache.get(url) is None:
                        try:
                            async with asyncio.timeout(15):
                                status = await message.reply(f"⏳ Đang xử lý {PLATFORM_LABELS[kind]}…", disable_notification=True)
                        except (TelegramAPIError, TimeoutError):
                            log.info("event=notice.skipped job=%s", identifier)
                    # TelegramNetworkError during a send may mean Telegram accepted
                    # the upload but its response was lost. Do not resend blindly.
                    await self.send_social(message, url, kind)
                    self.succeeded += 1
                    log.info("event=job.handled job=%s platform=%s elapsed_s=%.2f retry=%d",
                             identifier, kind, time.monotonic() - queued_at, retry_number)
                finally:
                    self.active -= 1
                    self._active_since.pop(identifier, None)
                    self._active_deadlines.pop(identifier, None)
            return None
        except Exception as e:
            self.failed += 1
            if isinstance(e, video.VideoError):
                log.warning("event=job.failed job=%s platform=%s reason=%s detail=%s extractor=%s "
                            "target_kind=%s warning_detail=%s upstream_status=%s http_status=%s elapsed_s=%.2f retry=%d",
                            identifier, kind, e.code, e.detail, e.extractor, e.target_kind,
                            e.warning_detail, e.upstream_status, e.http_status,
                            time.monotonic() - queued_at, retry_number)
            else:
                log.warning("event=job.failed job=%s platform=%s reason=%s error_type=%s elapsed_s=%.2f retry=%d",
                            identifier, kind, _telegram_error_reason(e), type(e).__name__,
                            time.monotonic() - queued_at, retry_number)
            return e
        finally:
            self.processing -= 1
            self._chat_pending[chat_id] -= 1
            if not self._chat_pending[chat_id]:
                del self._chat_pending[chat_id]
            try:
                if status:
                    with contextlib.suppress(TelegramAPIError):
                        await status.delete()
            finally:
                job_id.reset(token)

    async def send_social(self, message: Message, url: str, kind: str) -> None:
        """A social post: video, photos, text or a mix, whichever it holds."""
        label = PLATFORM_LABELS[kind]
        cached = self.cache.get(url)
        if cached and cached[0] == "video":
            await self.send_video(message, url, label)
            return

        if kind in PREVIEW_ONLY:
            post = await public_preview.fetch(kind, url)
            if post is None:
                raise video.VideoError(UNREADABLE_POST)
            await self.send_public_preview(message, url, label, post)
            return

        cfg = self.cfg.for_chat(message.chat.id)
        proxy = platform_proxy(cfg, kind)
        if country_route_required(cfg, kind):
            await verify_gateway(kind, proxy)
        expect = expected_media(kind, url)
        # X, Threads and Facebook pages list everything a post holds, so read the post first unless the link
        # is plainly a video; photo links have nothing for yt-dlp either
        post_first = kind in ("x", "threads") or (kind == "facebook" and expect != "video") or expect == "photo"
        if post_first:
            post = await self.fetch_post(kind, url, proxy=proxy) if proxy else await self.fetch_post(kind, url)
            if post is not None:
                await self.send_post(message, url, label, post)
                return
            if kind == "threads" or expect == "photo":
                raise video.VideoError(UNREADABLE_POST)
            # X with FxTwitter down, or a Facebook page that wouldn't load: yt-dlp may still get the video

        try:
            await self.send_video(message, url, label)
        except video.VideoError as e:
            # Shorts are a video feature: a thumbnail must not count as a successful
            # video. Public preview is an explicit opt-in, never a download retry.
            if kind == "youtube" and not self.cfg.youtube_shorts_preview:
                raise
            # A sign-in/bot challenge does not by itself establish privacy or age status.
            # The official YouTube preview may still be available, but never retry an
            # alternate media extractor for a blocked request.
            if public_challenge_fallback(kind, e):
                if kind == "youtube":
                    self._stage("metadata", 120)
                    post = await public_preview.fetch(kind, url)
                    if post is not None:
                        post.note = f"{e}\n{post.note}"
                        await self.send_public_preview(message, url, label, post)
                        return
                # Instagram embed access is not a media download API. If the video
                # cannot be fetched, return source only instead of scraping around
                # the login check or guessing that a post is age-restricted.
                self._stage("upload", 600)
                await message.answer(
                    f"⚠️ <b>{escape(label)} — chưa tải được video</b>\n"
                    f"{escape(str(e))}\n"
                    f'<a href="{escape(url)}">Mở link gốc</a> để xem nếu có quyền truy cập.',
                    link_preview_options=LinkPreviewOptions(is_disabled=True),
                )
                return
            if e.blocked or e.limit:
                raise
            if kind == "tiktok" and self.cfg.for_chat(message.chat.id).tiktok_proxy:
                # A VPN failure must not silently switch to a second media route.
                raise
            if kind == "youtube":
                self._stage("metadata", 120)
                post = await public_preview.fetch(kind, url)
                if post is not None:
                    post.note = f"{e}\n{post.note}"
                    await self.send_public_preview(message, url, label, post)
                    return
            if post_first:
                # the post couldn't be read either, so "no video" would mislead: it's missing or private
                if e.no_video:
                    raise video.VideoError(UNREADABLE_POST) from e
                raise
            # Restore the existing public-post adapter after technical/no-video failures.
            # Never retry media for explicit access restrictions or resource limits.
            if not public_post_fallback(kind, e):
                raise
            post = await self.fetch_post(kind, url, proxy=proxy) if proxy else await self.fetch_post(kind, url)
            if post is None:
                raise
            log.info("event=post.fallback job=%s platform=%s reason=%s", job_id.get(), kind, e.code)
            # only a video link proves there was a video; other posts may simply have none
            if expect == "video" and not post.videos:
                post.note = f"🎬 Không tải được video: {e}"
            await self.send_post(message, url, label, post)

    async def send_public_preview(self, message: Message, url: str, label: str, post: Post) -> None:
        try:
            await self.send_post(message, url, label, post)
        except TelegramBadRequest:
            if not post.media:
                raise
            # Telegram could not fetch an expiring thumbnail; preserve the metadata and original link.
            await self.send_post(message, url, label, Post(author=post.author, handle=post.handle,
                                 text=post.text, note=(post.note + "\nKhông tải được ảnh xem trước.").strip()))

    async def fetch_post(self, kind: str, url: str, *, proxy: str | None = None) -> Post | None:
        self._stage("metadata", 120)
        if kind == "x":
            return await tweet.fetch(url)
        if kind == "threads":
            return await threads.fetch(url)
        if kind == "tiktok":
            return await tiktok.fetch(url, proxy=proxy)
        if kind == "facebook":
            post = await facebook.fetch(url)
            if post is None:
                return await preview.fetch(url)
            if not post.media and (og := await preview.fetch(url)):
                # a photo the page data didn't expose, or a shared link's image
                post.media = og.media
            return post
        if kind in PREVIEW_PLATFORMS:
            return await preview.fetch(url, proxy=proxy)
        return None

    async def send_video(
        self,
        message: Message,
        url: str,
        label: str,
        source: str | None = None,
        post: Post | None = None,
    ) -> None:
        """Download `source` (default: `url`) and send it, captioned from `post` or else the video's own metadata."""
        reply = ReplyParameters(message_id=message.message_id, allow_sending_without_reply=True)
        cached = self.cache.get(url)
        if cached and cached[0] == "video":
            self._stage("upload", 600)
            await message.answer_video(cached[1], caption=cached[2], reply_parameters=reply, supports_streaming=True)
            return

        with contextlib.suppress(TelegramAPIError, TimeoutError):
            async with asyncio.timeout(15):
                await message.bot.send_chat_action(message.chat.id, ChatAction.UPLOAD_VIDEO)
        with tempfile.TemporaryDirectory(dir=self.cfg.data_dir) as tmp:
            cfg = self.cfg.for_chat(message.chat.id)
            self._stage("media", cfg.media_job_timeout_seconds)
            v = await download_isolated(source or url, cfg, Path(tmp), origin=classify(url))
            self._stage("caption", 30)
            if post is not None:
                caption = await self.post_caption(post, url, label, CAPTION_LIMIT)
            else:
                caption = _video_caption(v, url, label, await self.translate(_video_text(v)))
            size_mb = v.path.stat().st_size / 1024 / 1024
            timeout = max(MIN_UPLOAD_TIMEOUT, int(size_mb * UPLOAD_SECONDS_PER_MB))
            log.info("event=upload.start job=%s platform=%s bytes=%d duration_s=%d timeout_s=%d",
                     job_id.get(), classify(url), v.path.stat().st_size, v.duration, timeout)
            started = time.monotonic()
            self._stage("upload", timeout)
            try:
                sent = await message.bot(
                    message.answer_video(
                        FSInputFile(v.path),
                        caption=caption,
                        duration=v.duration or None,
                        width=v.width,
                        height=v.height,
                        supports_streaming=True,
                        reply_parameters=reply,
                    ),
                    request_timeout=timeout,
                )
            except TelegramAPIError as e:
                log.warning("event=upload.failed job=%s platform=%s reason=%s error_type=%s elapsed_s=%.2f",
                            job_id.get(), classify(url), _telegram_error_reason(e),
                            type(e).__name__, time.monotonic() - started)
                raise
            log.info("event=upload.complete job=%s platform=%s has_video=%s elapsed_s=%.2f",
                     job_id.get(), classify(url), bool(sent.video), time.monotonic() - started)
        if sent.video:
            self.cache.put(url, "video", sent.video.file_id, caption)

    async def post_caption(self, post: Post, url: str, label: str, limit: int) -> str:
        self._stage("caption", 30)
        author, handle, note = _trim(post.author, 128), _trim(post.handle, 128), _trim(post.note, 256)
        names = [f"<b>{escape(author)}</b>" if author else "", f"@{escape(handle)}" if handle else ""]
        head = " ".join(filter(None, names))
        tail = f"<i>{escape(note)}</i>" if note else ""
        source = f'🔗 <a href="{escape(url)}">{escape(label)}</a>'
        fixed = [part for part in (head, tail, source) if part]
        room = limit - _visible_len("\n".join(fixed)) - 3
        body = _body(post.text, room, await self.translate(post.text)) if post.text.strip() and room > 0 else ""
        prefix = "\n".join(filter(None, (head, body, tail)))
        return f"{prefix}\n\n{source}" if prefix else source

    async def send_post(self, message: Message, url: str, label: str, post: Post) -> None:
        reply = ReplyParameters(message_id=message.message_id, allow_sending_without_reply=True)
        if post.media:
            kind = classify(url)
            allowed = [m for m in post.media if m.kind in ("photo", "video") and allowed_media(kind, m.url)]
            if not allowed:
                raise video.VideoError("Không có URL media hợp lệ từ nguồn công khai.", blocked=True, code="unsafe_media_url")
            if len(allowed) != len(post.media):
                post = Post(author=post.author, handle=post.handle, text=post.text, media=allowed,
                            note=(post.note + "\nMột số URL media không hợp lệ đã bị bỏ qua.").strip())
        if not post.media:
            text = await self.post_caption(post, url, label, MESSAGE_LIMIT)
            self._stage("upload", 600)
            await message.answer(text, reply_parameters=reply, link_preview_options=LinkPreviewOptions(is_disabled=True))
            return
        if len(post.media) == 1 and post.videos:
            # a lone video goes the usual way, so it streams and is cached
            await self.send_video(message, url, label, source=post.videos[0].url, post=post)
            return

        cfg = self.cfg.for_chat(message.chat.id)
        origin = classify(url)
        proxy = platform_proxy(cfg, origin)
        caption = await self.post_caption(post, url, label, CAPTION_LIMIT)
        if post.videos:
            with contextlib.suppress(TelegramAPIError, TimeoutError):
                async with asyncio.timeout(15):
                    await message.bot.send_chat_action(message.chat.id, ChatAction.UPLOAD_VIDEO)
        with tempfile.TemporaryDirectory(dir=self.cfg.data_dir) as tmp:
            items: list[InputMediaPhoto | InputMediaVideo] = []
            skipped = max(0, len(post.media) - 10)
            video_count = 0
            failures = []
            for i, m in enumerate(post.media[:10]):
                if m.kind == "photo":
                    if country_route_required(cfg, origin):
                        try:
                            self._stage("photo", 35)
                            path = await download_photo(origin, proxy, m.url, Path(tmp) / f"photo-{i}")
                        except video.VideoError as e:
                            failures.append(e)
                            skipped += 1
                            continue
                        items.append(InputMediaPhoto(media=FSInputFile(path)))
                    else:
                        items.append(InputMediaPhoto(media=m.url))
                    continue
                if video_count >= self.cfg.max_album_videos:
                    skipped += 1
                    continue
                video_count += 1
                try:
                    self._stage("media", cfg.media_job_timeout_seconds)
                    v = await download_isolated(m.url, cfg, Path(tmp) / str(i), origin=origin)
                except video.VideoError as e:
                    # one bad item shouldn't sink the rest of the album
                    log.info("event=album.video_skipped job=%s platform=%s reason=%s upstream_status=%s",
                             job_id.get(), classify(url), e.code, e.upstream_status)
                    failures.append(e)
                    skipped += 1
                    continue
                items.append(InputMediaVideo(
                    media=FSInputFile(v.path), duration=v.duration or None, width=v.width, height=v.height,
                    supports_streaming=True,
                ))
            if not items:
                # No Telegram send happened: preserve an entirely transient
                # failure for RetryQueue. Never resend a successful partial album.
                if failures and all(retryable(error) for error in failures):
                    raise failures[0]
                if failures:
                    raise next((error for error in failures if not retryable(error)), failures[0])
                raise video.VideoError("Không tải được ảnh hay video nào trong bài này.")
            if skipped:
                caption += f"\n<i>Bỏ qua {skipped} mục do giới hạn hoặc lỗi xử lý.</i>"
            fits = _visible_len(caption) <= CAPTION_LIMIT
            # aiogram types are frozen, so the caption goes in with a copy of the first item
            items[0] = items[0].model_copy(update={"caption": caption if fits else None})
            log.info("event=upload.album_start job=%s platform=%s items=%d videos=%d",
                     job_id.get(), classify(url), len(items),
                     sum(isinstance(item, InputMediaVideo) for item in items))
            started = time.monotonic()
            self._stage("upload", 600)
            try:
                if len(items) == 1:
                    first = items[0]
                    send = message.answer_photo if isinstance(first, InputMediaPhoto) else message.answer_video
                    await send(first.media, caption=first.caption, reply_parameters=reply)
                else:
                    await message.answer_media_group(items, reply_parameters=reply)
            except TelegramAPIError as e:
                log.warning("event=upload.album_failed job=%s platform=%s reason=%s error_type=%s elapsed_s=%.2f",
                            job_id.get(), classify(url), _telegram_error_reason(e),
                            type(e).__name__, time.monotonic() - started)
                raise
            log.info("event=upload.album_complete job=%s platform=%s items=%d elapsed_s=%.2f",
                     job_id.get(), classify(url), len(items), time.monotonic() - started)
        if not fits:
            self._stage("upload", 600)
            await message.answer(caption, link_preview_options=LinkPreviewOptions(is_disabled=True))


def _make_bot(cfg: Config) -> Bot:
    # long timeout: uploading a large video can take minutes
    session = AiohttpSession(timeout=600)
    if cfg.bot_api_url:
        session = AiohttpSession(api=TelegramAPIServer.from_base(cfg.bot_api_url, is_local=True), timeout=600)
    return Bot(cfg.bot_token, session=session, default=DefaultBotProperties(parse_mode=ParseMode.HTML))


async def run() -> None:
    cfg = load_config()
    app = TeleView(cfg)
    bot = _make_bot(cfg)
    dp = Dispatcher()

    @dp.message(CommandStart())
    async def start(message: Message) -> None:
        await message.answer(HELP)

    @dp.message(F.text | F.caption)
    async def on_message(message: Message) -> None:
        await app.handle(message)

    me = await bot.get_me()
    log.info("event=bot.ready username=@%s upload_limit_mib=%d max_duration_s=%d max_jobs=%d cache_ttl_s=%d",
             me.username, cfg.max_upload_bytes // 1024 // 1024, cfg.max_video_seconds,
             cfg.max_jobs, cfg.cache_ttl_seconds)
    health = Health(bot, me.username, app.stats) if cfg.port else None
    if health:
        await health.start(cfg.port)
    try:
        await dp.start_polling(bot, allowed_updates=["message"], tasks_concurrency_limit=cfg.max_pending_jobs + 2,
                               close_bot_session=False)
    finally:
        await app.retries.close()
        if health:
            await health.stop()
        await bot.session.close()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    asyncio.run(run())
