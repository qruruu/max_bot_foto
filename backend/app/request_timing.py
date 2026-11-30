"""Measure request latency and connection acquisition without logging request data."""
import logging
from contextvars import ContextVar
from time import monotonic

from sqlalchemy.pool import NullPool, QueuePool

log = logging.getLogger("uvicorn.error")
_acquisitions: ContextVar[list[float] | None] = ContextVar("db_acquisitions", default=None)


class _MeasureAcquisition:
    def connect(self):
        samples = _acquisitions.get()
        if samples is None:
            return super().connect()
        started = monotonic()
        try:
            return super().connect()
        finally:
            samples.append(monotonic() - started)


class TimedQueuePool(_MeasureAcquisition, QueuePool):
    pass


class TimedNullPool(_MeasureAcquisition, NullPool):
    pass


class RequestTiming:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started = monotonic()
        samples = []
        token = _acquisitions.set(samples)
        status = 500

        async def timed_send(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            return await self.app(scope, receive, timed_send)
        finally:
            elapsed = monotonic() - started
            _acquisitions.reset(token)
            if elapsed >= 1 or status >= 500:
                route = getattr(scope.get("route"), "path", "unmatched")
                log.warning("request_timing route=%s status=%d elapsed_ms=%.0f db_acquire_ms=%.0f db_checkouts=%d",
                            route, status, elapsed * 1000, sum(samples) * 1000, len(samples))
