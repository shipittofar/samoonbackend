from django.core.files.uploadedfile import UploadedFile
from django.db import models

from core.utils.image import process_image_to_webp

# Which upload purpose's rules (console → Upload & storage) a legacy
# multipart ImageField follows: size, file types and picture size.
LEGACY_IMAGE_PURPOSES = {
    ("menu", "MenuItem", "image"): "menu_item",
    ("menu", "MenuCategory", "image"): "menu_category",
    ("tenants", "Tenant", "image"): "tenant_logo",
    ("tenants", "Tenant", "discover_avatar"): "tenant_discover_avatar",
    ("tenants", "Tenant", "discover_cover"): "tenant_discover_cover",
    ("tenants", "Tenant", "hero_image"): "tenant_hero",
    ("tenants", "Branch", "image"): "branch_logo",
    ("tenants", "Branch", "cover_image"): "branch_cover",
    ("tenants", "Branch", "hero_image"): "branch_hero",
}


def _legacy_policy(model, field_name):
    purpose = LEGACY_IMAGE_PURPOSES.get((model._meta.app_label, model.__name__, field_name))
    if not purpose:
        return None
    from uploads.purposes import get_purpose

    return get_purpose(purpose)


def _check_upload(policy, upload: UploadedFile) -> None:
    """The same size and type checks as the upload API, so both paths follow the console."""
    from uploads.services.upload_bll import validate_declared_file

    validate_declared_file(
        policy=policy,
        filename=upload.name or "",
        mime_type=(getattr(upload, "content_type", "") or "").lower(),
        byte_size=upload.size or 0,
    )


class WebPImageMixin(models.Model):
    """
    Convert newly uploaded ImageField files to WebP on save().
    Storage-key assignments from UploadAsset are left untouched.
    """

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        update_fields = kwargs.get("update_fields")
        for field in self._meta.fields:
            if not isinstance(field, models.ImageField):
                continue
            if update_fields is not None and field.name not in update_fields:
                continue
            file = getattr(self, field.name)
            if not file:
                continue
            # FieldFile.file opens storage. Read the already-bound file only.
            # Committed storage keys have no UploadedFile and must not be opened.
            inner = getattr(file, "_file", None)
            if not isinstance(inner, UploadedFile):
                continue
            policy = _legacy_policy(type(self), field.name)
            if policy is not None:
                _check_upload(policy, inner)
                process_image_to_webp(file, max_dimension=policy.max_dimension)
            else:
                process_image_to_webp(file)
        super().save(*args, **kwargs)
