"""For tests of the tenant create endpoint's validation and response shape.

Only platform superusers create a business directly; everyone else files a
business request. Tests about *what* the create endpoint stores (settings,
branding, business types, lifecycle) are not about *who* may call it, so they
lift that rule with this decorator instead of signing in as a superuser
(which would also bypass the tenant permission checks they rely on).
"""
from unittest import mock

allow_direct_create = mock.patch(
    "tenants.services.business_request_bll.may_create_business_directly", new=lambda user: True
)
