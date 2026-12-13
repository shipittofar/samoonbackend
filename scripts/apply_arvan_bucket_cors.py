#!/usr/bin/env python
"""
Apply S3-compatible CORS on the Arvan Object Storage bucket used for direct browser PUTs.

The console does this by itself when the bucket or keys are saved (Upload &
storage page, "Set up CORS"); this script is for doing it from the server.

This is storage-bucket CORS, not Django django-cors-headers.
Bucket-level APIs must use the regional endpoint
  https://s3.<region>.arvanstorage.ir
not the virtual-host object endpoint (bucket.s3.region...).

Usage (from repo root / container /app):
  python scripts/apply_arvan_bucket_cors.py
  python scripts/apply_arvan_bucket_cors.py --dry-run
"""
from __future__ import annotations

import argparse
import json
import os
import sys


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show the bucket's CORS state without changing it.",
    )
    parser.add_argument(
        "--endpoint",
        default="",
        help="Regional S3 endpoint for bucket APIs (default: the endpoint set in the console, "
        "without a leading '<bucket>.'), "
        "e.g. https://hot.ir-central1.arvanstorage.ir for a bucket at stsamoon.hot.ir-central1.arvanstorage.ir.",
    )
    parser.add_argument(
        "--bucket",
        default="",
        help="Bucket name (default: the one in use, as set in the console or .env).",
    )
    args = parser.parse_args()

    # Allow `python scripts/apply_arvan_bucket_cors.py` from /app or repo root.
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    if root not in sys.path:
        sys.path.insert(0, root)

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "SmartRestaurant.settings")
    import django

    django.setup()

    from platform_settings.services import storage_settings

    conn = storage_settings.connection()
    if args.bucket:
        conn["bucketName"] = args.bucket
    if args.endpoint:
        conn["endpointUrl"] = storage_settings.regional_endpoint(args.endpoint.rstrip("/"))

    print("bucket:", conn["bucketName"])
    print("endpoint:", conn["endpointUrl"])
    print("website origins:", ", ".join(storage_settings.site_origins()))
    if args.dry_run:
        print("cors now:", json.dumps(storage_settings.cors_status(conn), indent=2))
        return 0

    result = storage_settings.apply_cors(conn=conn)
    print(json.dumps(result, indent=2))
    if not result["ok"]:
        return 1
    print("OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
