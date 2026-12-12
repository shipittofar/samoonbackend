"""The default file storage: Arvan S3 with the connection superusers set.

django-storages reads the bucket, endpoint and region once, when the storage
is made. Platform superusers can change them in the console
(platform_settings.services.storage_settings), so this storage checks the
connection in use before it opens a connection or builds a link, and starts
over when it changed. A public base URL (e.g. a CDN), when set, is used for
links to files.
"""
from __future__ import annotations

import threading

from storages.backends.s3 import S3Storage
from storages.utils import clean_name


class PlatformS3Storage(S3Storage):
    def __init__(self, **settings):
        super().__init__(**settings)
        self._applied = None
        self._sync_lock = threading.Lock()

    def _sync(self) -> None:
        from platform_settings.services.storage_secrets import credentials, fingerprint
        from platform_settings.services.storage_settings import connection

        conn = connection()
        signature = (conn["endpointUrl"], conn["bucketName"], conn["region"], fingerprint())
        if signature == self._applied:
            return
        with self._sync_lock:
            if signature == self._applied:
                return
            self.endpoint_url = conn["endpointUrl"] or None
            self.bucket_name = conn["bucketName"]
            self.region_name = conn["region"] or None
            self.access_key, self.secret_key = credentials()
            self._connections = threading.local()
            self._unsigned_connections = threading.local()
            self._bucket = None
            self._applied = signature

    @property
    def connection(self):
        self._sync()
        return super().connection

    @property
    def unsigned_connection(self):
        self._sync()
        return super().unsigned_connection

    @property
    def bucket(self):
        self._sync()
        return super().bucket

    def url(self, name, parameters=None, expire=None, http_method=None):
        from platform_settings.services.storage_settings import public_url

        if not self.querystring_auth and not parameters:
            link = public_url(self._normalize_name(clean_name(name)))
            if link:
                return link
        return super().url(name, parameters=parameters, expire=expire, http_method=http_method)

    def __setstate__(self, state):
        super().__setstate__(state)
        self._applied = None
        self._sync_lock = threading.Lock()

    def __getstate__(self):
        state = super().__getstate__()
        state.pop("_sync_lock", None)
        return state
