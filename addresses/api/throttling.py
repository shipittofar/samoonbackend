from rest_framework.throttling import SimpleRateThrottle, UserRateThrottle


class AddressCreateThrottle(UserRateThrottle):
    scope = "address_create"


class AddressUpdateThrottle(UserRateThrottle):
    scope = "address_update"


class AddressDeleteThrottle(UserRateThrottle):
    scope = "address_delete"


class AddressReadThrottle(UserRateThrottle):
    scope = "address_read"


class AddressGeocodeThrottle(SimpleRateThrottle):
    """Per signed-in user, or per client IP for visitors (the location label works signed out)."""

    scope = "address_geocode"

    def get_cache_key(self, request, view):
        user = getattr(request, "user", None)
        ident = f"user:{user.pk}" if user is not None and user.is_authenticated else f"ip:{self.get_ident(request)}"
        return self.cache_format % {"scope": self.scope, "ident": ident}
