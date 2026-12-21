"""Load geo/data into the Province and City tables (data migration and ``manage.py load_geo``).

Files (built from GeoNames by scripts/build_geo_data.py):
  provinces.tsv    code, country, name_en, name_fa, name_ar
  cities.tsv.gz    id, country, province, name_en, name_fa, name_ar, zone, population, lat, lng, search
Re-running updates rows in place; ids never change, so stored references stay valid.
"""
from __future__ import annotations

import gzip
import io
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent / "data"
BATCH = 5000


def _rows(name: str):
    path = DATA_DIR / name
    opener = gzip.open if name.endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8", newline="") as fh:
        for line in fh:
            line = line.rstrip("\r\n")
            if line:
                yield line.split("\t")


def load(Province=None, City=None, stdout: io.TextIOBase | None = None) -> tuple[int, int]:
    if Province is None or City is None:
        from geo.models import City as CityModel, Province as ProvinceModel

        Province, City = ProvinceModel, CityModel

    provinces = [
        Province(code=r[0], country_code=r[1], name_en=r[2], name_fa=r[3], name_ar=r[4])
        for r in _rows("provinces.tsv")
    ]
    Province.objects.bulk_create(
        provinces, batch_size=BATCH, update_conflicts=True,
        unique_fields=["code"], update_fields=["country_code", "name_en", "name_fa", "name_ar"],
    )
    known = {p.code for p in provinces}

    count = 0
    batch: list = []
    fields = ["country_code", "province", "name_en", "name_fa", "name_ar", "search", "time_zone", "population", "latitude", "longitude"]

    def flush():
        City.objects.bulk_create(batch, batch_size=BATCH, update_conflicts=True, unique_fields=["id"], update_fields=fields)
        batch.clear()

    for r in _rows("cities.tsv.gz"):
        batch.append(City(
            id=int(r[0]), country_code=r[1], province_id=r[2] if r[2] in known else None,
            name_en=r[3], name_fa=r[4], name_ar=r[5], time_zone=r[6], population=int(r[7] or 0),
            latitude=float(r[8]) if r[8] else None, longitude=float(r[9]) if r[9] else None, search=r[10],
        ))
        count += 1
        if len(batch) >= BATCH:
            flush()
            if stdout:
                stdout.write(f"  {count} cities…\n")
    if batch:
        flush()
    try:
        from geo.services import clear_caches

        clear_caches()
    except Exception:  # noqa: BLE001 — inside a migration the app may not be importable yet
        pass
    return len(provinces), count
