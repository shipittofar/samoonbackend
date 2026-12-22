from dataclasses import dataclass, replace


IMAGE_MIME_TYPES = frozenset({
    "image/jpeg",
    "image/png",
    "image/webp",
    "image/gif",
})

IMAGE_EXTENSIONS = frozenset({"jpg", "jpeg", "png", "webp", "gif"})

DEFAULT_MAX_BYTES = 10 * 1024 * 1024
DEFAULT_MAX_DIMENSION = 1600
THUMBNAIL_MAX = 400
MEDIUM_MAX = 800


@dataclass(frozen=True)
class PurposePolicy:
    purpose: str
    allowed_mime_types: frozenset[str]
    allowed_extensions: frozenset[str]
    max_bytes: int
    require_image: bool
    variant_profile: str
    max_dimension: int
    allow_multiple: bool
    tenant_required: bool
    permission_slug: str | None
    # "self" | "tenant_settings" | "branch_settings" | "menu" | "floor_plan" | "platform"
    authz: str
    # Storefront images are fetched anonymously by Next.js. Private purposes must set this False.
    public_object: bool = True


_IMAGE_POLICY = dict(
    allowed_mime_types=IMAGE_MIME_TYPES,
    allowed_extensions=IMAGE_EXTENSIONS,
    max_bytes=DEFAULT_MAX_BYTES,
    require_image=True,
    variant_profile="image",
    max_dimension=DEFAULT_MAX_DIMENSION,
    allow_multiple=False,
)

PURPOSE_REGISTRY: dict[str, PurposePolicy] = {
    "user_avatar": PurposePolicy(
        purpose="user_avatar",
        tenant_required=False,
        permission_slug=None,
        authz="self",
        **_IMAGE_POLICY,
    ),
    # A customer's photo on their review: their own upload (no tenant), up to 5 MB.
    "review_photo": PurposePolicy(
        purpose="review_photo",
        tenant_required=False,
        permission_slug=None,
        authz="self",
        **{**_IMAGE_POLICY, "max_bytes": 5 * 1024 * 1024},
    ),
    "tenant_logo": PurposePolicy(
        purpose="tenant_logo",
        tenant_required=True,
        permission_slug="settings.edit",
        authz="tenant_settings",
        **_IMAGE_POLICY,
    ),
    "tenant_discover_avatar": PurposePolicy(
        purpose="tenant_discover_avatar",
        tenant_required=True,
        permission_slug="settings.edit",
        authz="tenant_settings",
        **_IMAGE_POLICY,
    ),
    "tenant_discover_cover": PurposePolicy(
        purpose="tenant_discover_cover",
        tenant_required=True,
        permission_slug="settings.edit",
        authz="tenant_settings",
        **_IMAGE_POLICY,
    ),
    "tenant_hero": PurposePolicy(
        purpose="tenant_hero",
        tenant_required=True,
        permission_slug="settings.edit",
        authz="tenant_settings",
        **_IMAGE_POLICY,
    ),
    "branch_logo": PurposePolicy(
        purpose="branch_logo",
        tenant_required=True,
        permission_slug="settings.edit",
        authz="branch_settings",
        **_IMAGE_POLICY,
    ),
    "branch_cover": PurposePolicy(
        purpose="branch_cover",
        tenant_required=True,
        permission_slug="settings.edit",
        authz="branch_settings",
        **_IMAGE_POLICY,
    ),
    "branch_hero": PurposePolicy(
        purpose="branch_hero",
        tenant_required=True,
        permission_slug="settings.edit",
        authz="branch_settings",
        **_IMAGE_POLICY,
    ),
    "menu_item": PurposePolicy(
        purpose="menu_item",
        tenant_required=True,
        permission_slug="menu.manage",
        authz="menu",
        **_IMAGE_POLICY,
    ),
    "menu_category": PurposePolicy(
        purpose="menu_category",
        tenant_required=True,
        permission_slug="menu.manage",
        authz="menu",
        **_IMAGE_POLICY,
    ),
    "menu_tag": PurposePolicy(
        purpose="menu_tag",
        tenant_required=True,
        permission_slug="menu.manage",
        authz="menu",
        **_IMAGE_POLICY,
    ),
    # Platform menu catalog pictures (superusers only, no tenant). Owners get
    # their own copy when they add an entry (uploads.services.copy).
    "catalog_image": PurposePolicy(
        purpose="catalog_image",
        tenant_required=False,
        permission_slug=None,
        authz="platform",
        **_IMAGE_POLICY,
    ),
    # Photos of a printed menu for an AI menu scan (menu.models.MenuImport).
    # Private platform records: never public, kept for good. The "optimized"
    # variant (up to 2400px) is what gets sent to the AI provider.
    "menu_scan": PurposePolicy(
        purpose="menu_scan",
        tenant_required=True,
        permission_slug="menu.manage",
        authz="menu",
        allowed_mime_types=frozenset({"image/jpeg", "image/png", "image/webp"}),
        allowed_extensions=frozenset({"jpg", "jpeg", "png", "webp"}),
        max_bytes=20 * 1024 * 1024,
        require_image=True,
        variant_profile="image",
        max_dimension=2400,
        allow_multiple=True,
        public_object=False,
    ),
    # A menu as a file for an AI menu scan: PDF, Excel or a voice recording.
    # Private like menu_scan photos; the content is checked when it is read.
    "menu_source": PurposePolicy(
        purpose="menu_source",
        tenant_required=True,
        permission_slug="menu.manage",
        authz="menu",
        allowed_mime_types=frozenset({
            "application/pdf",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "audio/webm", "audio/ogg", "audio/mpeg", "audio/mp4", "audio/x-m4a", "audio/m4a",
            "audio/wav", "audio/x-wav", "audio/aac",
        }),
        allowed_extensions=frozenset({"pdf", "xlsx", "webm", "ogg", "oga", "opus", "mp3", "m4a", "mp4", "wav", "aac"}),
        max_bytes=25 * 1024 * 1024,
        require_image=False,
        variant_profile="none",
        max_dimension=0,
        allow_multiple=False,
        public_object=False,
    ),
    # A picture under a floor of a branch's floor plan (floorplans.Floor.background):
    # whoever edits the plan. Large, so a drawn plan stays readable.
    "floor_plan_background": PurposePolicy(
        purpose="floor_plan_background",
        tenant_required=True,
        permission_slug=None,
        authz="floor_plan",
        allowed_mime_types=frozenset({"image/jpeg", "image/png", "image/webp"}),
        allowed_extensions=frozenset({"jpg", "jpeg", "png", "webp"}),
        max_bytes=DEFAULT_MAX_BYTES,
        require_image=True,
        variant_profile="image",
        max_dimension=2400,
        allow_multiple=False,
    ),
    "website_media": PurposePolicy(
        purpose="website_media",
        # Tenant-scoped usage still requires tenant_id + settings.edit.
        # Platform homepage exception: entity_type=platform, entity_id=homepage,
        # no tenant_id, authorized as platform CMS (platform superusers only).
        tenant_required=True,
        permission_slug="settings.edit",
        authz="tenant_settings",
        allowed_mime_types=IMAGE_MIME_TYPES,
        allowed_extensions=IMAGE_EXTENSIONS,
        max_bytes=DEFAULT_MAX_BYTES,
        require_image=True,
        variant_profile="image",
        # Full-screen pictures: 1600 looked blurry on phones and wide screens.
        max_dimension=2560,
        allow_multiple=True,
    ),
}


BASE_PURPOSE_REGISTRY = PURPOSE_REGISTRY

# MIME type -> extensions, for narrowing a picture purpose's allowed types.
_TYPE_EXTENSIONS = {
    "image/jpeg": ("jpg", "jpeg"),
    "image/png": ("png",),
    "image/webp": ("webp",),
    "image/gif": ("gif",),
}


def _with_overrides(policy: PurposePolicy) -> PurposePolicy:
    """Apply the superuser's upload settings (platform_settings
    storage_settings) to a built-in policy. Types can only be narrowed."""
    from platform_settings.services import storage_settings

    rules = storage_settings.purpose_overrides(policy.purpose)
    if not rules:
        return policy
    changes = {}
    max_mb = rules.get("maxMb")
    if isinstance(max_mb, int) and max_mb > 0:
        changes["max_bytes"] = max_mb * 1024 * 1024
    types = rules.get("types")
    if policy.require_image and isinstance(types, list) and types:
        mimes = frozenset(t for t in types if t in policy.allowed_mime_types)
        if mimes:
            changes["allowed_mime_types"] = mimes
            changes["allowed_extensions"] = frozenset(
                ext for mime in mimes for ext in _TYPE_EXTENSIONS.get(mime, ())
                if ext in policy.allowed_extensions
            )
    dimension = rules.get("maxDimension")
    if policy.require_image and isinstance(dimension, int) and dimension > 0:
        changes["max_dimension"] = dimension
    return replace(policy, **changes) if changes else policy


def get_purpose(purpose: str) -> PurposePolicy:
    policy = PURPOSE_REGISTRY.get(purpose)
    if policy is None:
        from core.exceptions.uploads import UploadValidationException

        raise UploadValidationException(f"Unknown upload purpose: {purpose}")
    return _with_overrides(policy)
