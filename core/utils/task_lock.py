"""Keep a scheduled job from running twice at the same time.

Celery beat can fire again while the previous run is still busy, or two beat
processes can run by mistake after a deploy. Each run takes a short lock in
the cache (Redis); a run that finds the lock taken skips its turn.

If the cache itself is unreachable the job still runs: missing a release of
held funds is worse than the rare double run, and the jobs are written to be
safe to repeat.
"""
from __future__ import annotations

import logging
import uuid
from contextlib import contextmanager

from django.core.cache import cache

logger = logging.getLogger(__name__)

PREFIX = "task-lock:"


@contextmanager
def single_run(name: str, *, ttl: int = 600):
    """Yield True when this run holds the lock (or the cache is down),
    False when another run already holds it. ``ttl`` (seconds) frees the lock
    if a worker dies mid-run; keep it longer than the job normally takes."""
    key = PREFIX + name
    token = uuid.uuid4().hex
    acquired = False
    try:
        acquired = bool(cache.add(key, token, ttl))
        if not acquired and cache.get(key) is None:
            # add() failed but nothing is stored: the cache is not answering.
            logger.warning("task lock %s: cache unavailable, running without a lock", name)
            yield True
            return
    except Exception:  # noqa: BLE001 — a cache outage must not stop the job
        logger.warning("task lock %s: cache error, running without a lock", name, exc_info=True)
        yield True
        return

    if not acquired:
        logger.info("task lock %s: previous run still busy, skipping", name)
        yield False
        return
    try:
        yield True
    finally:
        try:
            if cache.get(key) == token:  # never release a lock someone else took after expiry
                cache.delete(key)
        except Exception:  # noqa: BLE001
            pass
