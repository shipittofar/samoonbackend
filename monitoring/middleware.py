"""Times every request for the server status page (reporter.counters)."""
from __future__ import annotations

import time
from inspect import iscoroutinefunction

from django.conf import settings
from django.core.exceptions import MiddlewareNotUsed
from django.utils.decorators import sync_and_async_middleware

from monitoring.reporter import UNMATCHED, counters

# Asked every few seconds by Docker and by the page itself: not visitors.
IGNORED = ("/api/core/health/", "/api/core/ready/", "/api/superadmin/monitoring/")


def _record(request, response, started: float) -> None:
    if request.path.startswith(IGNORED):
        return
    match = getattr(request, "resolver_match", None)
    counters.add(
        method=request.method or "",
        route=f"/{match.route}" if match and match.route else UNMATCHED,
        status=response.status_code,
        ms=(time.perf_counter() - started) * 1000,
    )


@sync_and_async_middleware
def request_metrics(get_response):
    if not settings.MONITOR_INSTANCE:
        raise MiddlewareNotUsed

    if iscoroutinefunction(get_response):
        async def middleware(request):
            started = time.perf_counter()
            response = await get_response(request)
            _record(request, response, started)
            return response
    else:
        def middleware(request):
            started = time.perf_counter()
            response = get_response(request)
            _record(request, response, started)
            return response

    return middleware
