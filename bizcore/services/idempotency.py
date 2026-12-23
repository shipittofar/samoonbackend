"""Doing a request once, however many times it arrives.

The key is stored in the transaction of the work: a repeat that arrives while
the first is still running waits for it, then gets the same result. If the
first failed, its key went with it and the repeat is carried out normally.
"""
from __future__ import annotations

import hashlib
import json

from django.db import IntegrityError, transaction

from bizcore.errors import RequestKeyReusedException
from bizcore.models import RequestKey


def fingerprint(payload) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def once(*, tenant_id, actor, action: str, key: str, payload, run, load):
    """``run()`` returns a saved object; a repeat gets ``load(its id)``."""
    if not key or len(key) > 100:
        raise ValueError("A request key of 1 to 100 characters is needed.")
    wanted = fingerprint(payload)
    with transaction.atomic():
        try:
            with transaction.atomic():
                row = RequestKey.objects.create(
                    tenant_id=tenant_id, actor=actor, action=action, key=key, fingerprint=wanted)
        except IntegrityError:
            row = RequestKey.objects.get(tenant_id=tenant_id, actor=actor, action=action, key=key)
            if row.fingerprint != wanted:
                raise RequestKeyReusedException()
            return load(row.result_id)
        result = run()
        row.result_id = str(result.pk)
        row.save(update_fields=["result_id"])
        return result
