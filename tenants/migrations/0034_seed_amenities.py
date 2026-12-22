"""Seed the branch amenities the site offered before, and store keys on branches.

Branch values that match a seeded amenity ("WiFi", "Outdoor Seating", "وای‌فای")
become its key; anything else stays as written.
"""
from django.db import migrations

FOOD = ["restaurant", "cafe", "bar", "food_truck", "food_court", "mobile_cafe"]
ALL = FOOD + ["gym", "beauty_salon", "clinic"]

AMENITIES = [
    ("wifi", "wifi", ALL, {"fa": "وای‌فای", "en": "Wi-Fi", "ar": "واي فاي"}, ["WiFi", "Wi Fi", "Wireless"]),
    ("parking", "parking", ALL, {"fa": "پارکینگ", "en": "Parking", "ar": "موقف سيارات"}, []),
    ("outdoor_seating", "outdoor", ["restaurant", "cafe", "bar", "food_truck", "food_court", "mobile_cafe"],
     {"fa": "فضای باز", "en": "Outdoor Seating", "ar": "جلسات خارجية"}, ["Outdoor"]),
    ("accessible", "accessible", ALL,
     {"fa": "دسترسی برای معلولان", "en": "Accessible", "ar": "مناسب لذوي الإعاقة"}, ["Wheelchair Accessible"]),
    ("pet_friendly", "pet", ["restaurant", "cafe", "bar", "food_truck", "food_court", "mobile_cafe"],
     {"fa": "ورود حیوان خانگی آزاد", "en": "Pet Friendly", "ar": "يسمح بالحيوانات الأليفة"}, []),
    ("family_area", "family", ["restaurant", "cafe", "food_court"],
     {"fa": "فضای خانوادگی", "en": "Family Area", "ar": "قسم العائلات"}, []),
]


def _fold(text):
    return "".join(ch for ch in str(text).casefold() if ch.isalnum())


def forwards(apps, schema_editor):
    Amenity = apps.get_model("tenants", "Amenity")
    Branch = apps.get_model("tenants", "Branch")
    lookup = {}
    for order, (key, icon, types, names, aliases) in enumerate(AMENITIES):
        Amenity.objects.get_or_create(
            key=key, defaults={"icon": icon, "business_types": types, "names": names, "sort_order": order},
        )
        for text in [key, *names.values(), *aliases]:
            lookup[_fold(text)] = key

    changed = []
    for branch in Branch.objects.exclude(amenities=[]).only("id", "amenities").iterator():
        values = branch.amenities if isinstance(branch.amenities, list) else []
        out = []
        for value in values:
            if not isinstance(value, str) or not value.strip():
                continue
            value = lookup.get(_fold(value), value.strip())
            if value not in out:
                out.append(value)
        if out != values:
            branch.amenities = out
            changed.append(branch)
    if changed:
        Branch.objects.bulk_update(changed, ["amenities"], batch_size=500)


class Migration(migrations.Migration):
    dependencies = [("tenants", "0033_amenity")]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
