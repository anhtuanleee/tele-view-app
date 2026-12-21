"""Small, in-memory retry queue. Never retry an ambiguous Telegram send."""
import asyncio
import logging
from collections.abc import Awaitable, Callable

from .media_errors import VideoError

log = logging.getLogger("tele_view.retry")
RETRY_DELAYS = (300, 900)
RetryKey = tuple[int, str]
Attempt = Callable[[int], Awaitable[Exception | None]]
Finished = Callable[[Exception], Awaitable[None]]


def retryable(error: Exception) -> bool:
    # Only known failures before Telegram upload. Explicit platform restrictions,
    # 429, unknown extractor failures and local resource limits remain terminal.
    return (isinstance(error, VideoError) and not error.blocked and not error.limit
            and not error.no_video and (error.code in ("network", "proxy_unavailable")
                                       or error.http_status in (500, 502, 503, 504)))


class RetryQueue:
    def __init__(self, limit: int, per_chat: int, *, delays=RETRY_DELAYS, sleep=asyncio.sleep):
        self.limit = limit
        self.per_chat = per_chat
        self.delays = tuple(delays)
        self.sleep = sleep
        self.tasks: dict[RetryKey, asyncio.Task] = {}
        self.closed = False

    def __len__(self) -> int:
        return len(self.tasks)

    def __contains__(self, key: RetryKey) -> bool:
        return key in self.tasks

    def schedule(self, key: RetryKey, job: str, platform: str, error: Exception,
                 attempt: Attempt, finish: Finished) -> bool:
        if (self.closed or not self.delays or not retryable(error) or key in self.tasks
                or len(self.tasks) >= self.limit
                or sum(k[0] == key[0] for k in self.tasks) >= self.per_chat):
            return False
        self.tasks[key] = asyncio.create_task(self._run(key, job, platform, error.code, attempt, finish))
        return True

    async def _run(self, key, job, platform, reason, attempt, finish):
        try:
            for number, delay in enumerate(self.delays, 1):
                log.info("event=retry.scheduled job=%s platform=%s retry=%d delay_s=%d reason=%s",
                         job, platform, number, delay, reason)
                await self.sleep(delay)
                log.info("event=retry.start job=%s platform=%s retry=%d", job, platform, number)
                error = await attempt(number)
                if error is None:
                    # A handled post may be text/preview; only upload.complete proves video delivery.
                    log.info("event=retry.handled job=%s platform=%s retry=%d", job, platform, number)
                    return
                if not retryable(error) or number == len(self.delays):
                    break
                # Do not retain traceback chains or media metadata while
                # sleeping between attempts. Keep only the controlled reason.
                reason = error.code
                del error
            log.warning("event=retry.finished job=%s platform=%s reason=%s retries=%d",
                        job, platform, error.code if isinstance(error, VideoError) else "non_video_error", number)
            await finish(error)
        except asyncio.CancelledError:
            log.info("event=retry.cancelled job=%s platform=%s", job, platform)
            raise
        except Exception as exc:
            # No raw errors or URL/chat identifiers in logs.
            log.warning("event=retry.runtime_error job=%s platform=%s error_type=%s",
                        job, platform, type(exc).__name__)
        finally:
            self.tasks.pop(key, None)

    async def close(self):
        self.closed = True
        tasks = tuple(self.tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.tasks.clear()
