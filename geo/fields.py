"""Serializer fields that show a stored city/province in the request's language."""
from __future__ import annotations

from rest_framework import serializers

from geo.middleware import current_language
from geo.services import city_name, province_name


class LocalizedCityField(serializers.Field):
    """Reads ``city`` + ``geo_city_id`` of the object; the name in the viewer's language."""

    def __init__(self, **kwargs):
        kwargs.setdefault("source", "*")
        kwargs.setdefault("read_only", True)
        super().__init__(**kwargs)

    def to_representation(self, obj) -> str:
        return city_name(getattr(obj, "geo_city_id", None), getattr(obj, "city", "") or "", current_language())


class LocalizedProvinceField(serializers.Field):
    """The province of ``geo_city_id`` in the viewer's language, else the stored text."""

    def __init__(self, **kwargs):
        kwargs.setdefault("source", "*")
        kwargs.setdefault("read_only", True)
        super().__init__(**kwargs)

    def to_representation(self, obj) -> str:
        from geo.services import city_province_code

        stored = getattr(obj, "province", "") or ""
        code = city_province_code(getattr(obj, "geo_city_id", None))
        return province_name(code, stored, current_language()) if code else stored


class BranchDisplayAddressField(serializers.Field):
    """Street and city of a branch, written the way the viewer's language writes them.

    For showing only: forms edit ``address``, the owner's own text.
    """

    def __init__(self, **kwargs):
        kwargs.setdefault("source", "*")
        kwargs.setdefault("read_only", True)
        super().__init__(**kwargs)

    def to_representation(self, obj) -> str:
        from tenants.services.branch_address import display_address

        return display_address(obj, current_language())


class FormattedAddressField(serializers.Field):
    """An address book entry or order address as one line in the viewer's language."""

    def __init__(self, **kwargs):
        kwargs.setdefault("source", "*")
        kwargs.setdefault("read_only", True)
        super().__init__(**kwargs)

    def to_representation(self, obj) -> str:
        from addresses.domain.formatter import AddressFormatter

        return AddressFormatter.format_address(obj, current_language())
