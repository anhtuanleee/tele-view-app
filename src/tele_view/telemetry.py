"""Per-link log correlation, propagated to isolated media workers."""
from contextvars import ContextVar

job_id: ContextVar[str] = ContextVar("teleview_job_id", default="-")
