from __future__ import annotations

from typing import Any

from addresses.domain.address_type import display_label
from geo.address_format import format_postal_address
from geo.services import city_name, city_province_code, province_name


class AddressFormatter:
    """Build canonical formatted_address strings for API responses."""

    @staticmethod
    def format_from_dict(data: dict[str, Any], language: str | None = "fa") -> str:
        """One line in ``language``. Stored lines use Persian, like the stored city names."""
        return format_postal_address(data, language)

    @classmethod
    def format_address(cls, address, language: str | None = "fa") -> str:
        """Address book entry or order address; its city and province named in ``language``."""
        city_id = getattr(address, "geo_city_id", None)
        province_code = city_province_code(city_id)
        return cls.format_from_dict({
            "street": address.street,
            "building_number": address.building_number,
            "unit": address.unit,
            "floor": getattr(address, "floor", ""),
            "district": address.district,
            "city": city_name(city_id, address.city, language),
            "province": province_name(province_code, address.province, language),
            "postal_code": address.postal_code,
            "country": address.country,
        }, language)

    @staticmethod
    def format_title(address) -> str:
        return display_label(
            getattr(address, "address_type", None) or getattr(address, "label", "other"),
            getattr(address, "custom_label", ""),
        ) or getattr(address, "title", "Address")
