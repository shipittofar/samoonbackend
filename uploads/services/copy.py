"""Give a tenant its own copy of an existing image asset.

Used when an owner adds a platform-catalog entry: the catalog picture is
copied (original + processed variants) into a new asset that belongs to the
owner's business. Never share one asset between owners — detaching or
replacing it for one would remove it for everyone.
"""
from __future__ import annotations

import uuid
from datetime import timedelta

from django.core.files.base import ContentFile
from django.utils import timezone

from core.exceptions.uploads import UploadStateException
from uploads.keys import original_storage_key, variant_storage_key
from uploads.models import UploadAsset
from uploads.object_store import open_object, save_bytes
from uploads.purposes import get_purpose
from uploads.state import UploadAssetStatus

COPYABLE = {UploadAssetStatus.READY, UploadAssetStatus.ATTACHED}


def _read(key: str) -> ContentFile:
    handle = open_object(key)
    try:
        return ContentFile(handle.read())
    finally:
        close = getattr(handle, "close", None)
        if close:
            close()


def copy_asset_for_tenant(
    *, source: UploadAsset, tenant_id, user, purpose: str, entity_type: str = "", entity_id: str = ""
) -> UploadAsset:
    """A new READY asset of ``purpose`` for ``tenant_id`` with the same picture."""
    if source.status not in COPYABLE:
        raise UploadStateException("Only a processed image can be copied.")
    policy = get_purpose(purpose)
    new_id = uuid.uuid4()
    original_key = original_storage_key(tenant_id=tenant_id, asset_id=new_id, user_id=user.id)
    save_bytes(original_key, _read(source.storage_key), content_type=source.mime_type, public=policy.public_object)
    variants = {}
    for name, key in (source.variant_keys or {}).items():
        target = variant_storage_key(original_key, name)
        save_bytes(target, _read(key), content_type="image/webp", public=policy.public_object)
        variants[name] = target
    now = timezone.now()
    return UploadAsset.objects.create(
        id=new_id,
        tenant_id=tenant_id,
        created_by=user,
        purpose=purpose,
        original_filename=source.original_filename,
        mime_type=source.mime_type,
        byte_size=source.byte_size,
        checksum=source.checksum,
        storage_key=original_key,
        variant_keys=variants,
        status=UploadAssetStatus.READY,
        entity_type=entity_type,
        entity_id=entity_id,
        expires_at=now + timedelta(days=1),
        uploaded_at=now,
        processed_at=now,
    )
