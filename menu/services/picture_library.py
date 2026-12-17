"""Ready-made pictures suggested for a menu item.

Superusers fill the picture bank (MenuPicture) per business type; the pictures
of the menu library's items and categories count too. Suggestions come, best
first, from:

* ``name``     — the item is called exactly what the picture shows;
* ``similar``  — one name contains the other ("پیتزا پپرونی ویژه" / "پیتزا پپرونی");
* ``category`` — the picture suits the item's category.

A picture is never shared: whoever picks one gets their own copy.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from rest_framework.exceptions import ValidationError

from menu.models import CatalogCategory, CatalogItem, MenuPicture
from menu.utils.text import NAME_MAX, clean_text, name_key

PURPOSE = "catalog_image"
_WORDS = re.compile(r"[^\W_]+")
# Words that say nothing about what is in the picture.
_IGNORED = {"ها", "های", "هایی", "ی", "و", "با", "از", "در", "the", "a", "an", "and", "with", "of", "مع", "من"}
_NAME, _SIMILAR, _CATEGORY = 100, 50, 10


def words(value) -> frozenset[str]:
    """The meaningful words of a name, plural endings dropped."""
    found = set()
    for word in _WORDS.findall(clean_text(value, NAME_MAX).lower()):
        if word in _IGNORED:
            continue
        for ending in ("های", "ها"):
            if word.endswith(ending) and len(word) > len(ending) + 1:
                word = word[: -len(ending)]
                break
        else:
            if word.isascii() and word.endswith("s") and not word.endswith("ss") and len(word) > 3:
                word = word[:-1]
        found.add(word)
    return frozenset(found)


def _closeness(a: frozenset, b: frozenset) -> float:
    """0 when the names differ; up to 1 when one contains the other."""
    if not a or not b or not (a <= b or b <= a):
        return 0.0
    return len(a & b) / len(a | b)


@dataclass(frozen=True)
class Picture:
    asset_id: str
    name: str
    names: tuple[str, ...]
    category_names: tuple[str, ...]


class PictureLibrary:
    """Every picture offered to one business, ready to be matched many times."""

    def __init__(self, business_types):
        self.pictures: list[Picture] = []
        self._by_key: dict[str, set[int]] = {}
        self._by_word: dict[str, set[int]] = {}
        self._by_category_word: dict[str, set[int]] = {}
        self._names: list[list[frozenset]] = []
        self._categories: list[list[frozenset]] = []
        taken: set[str] = set()
        for entry, names, categories in self._entries():
            asset_id = str(entry.image_asset_id)
            if asset_id in taken or not entry.offered_to(business_types):
                continue
            taken.add(asset_id)
            self._add(Picture(asset_id, entry.name, tuple(names), tuple(categories)))

    @staticmethod
    def _entries():
        from uploads.state import UploadAssetStatus

        usable = {"is_active": True, "image_asset__status__in": (UploadAssetStatus.READY, UploadAssetStatus.ATTACHED)}
        for entry in MenuPicture.objects.filter(**usable):
            yield entry, [*entry.all_names(), *entry.keywords], entry.category_words
        for entry in CatalogItem.objects.filter(**usable).select_related("category"):
            yield entry, entry.all_names(), entry.category.all_names()
        for entry in CatalogCategory.objects.filter(**usable):
            yield entry, [], entry.all_names()

    def _add(self, picture: Picture) -> None:
        index = len(self.pictures)
        self.pictures.append(picture)
        self._names.append([w for w in map(words, picture.names) if w])
        # "پیتزا پپرونی" also suits a category simply called "پیتزا".
        self._categories.append([w for w in map(words, (*picture.category_names, *picture.names)) if w])
        for name in picture.names:
            if name_key(name):
                self._by_key.setdefault(name_key(name), set()).add(index)
        for name in self._names[index]:
            for word in name:
                self._by_word.setdefault(word, set()).add(index)
        for name in self._categories[index]:
            for word in name:
                self._by_category_word.setdefault(word, set()).add(index)

    def suggest(self, name="", category_names=(), limit: int = 8) -> list[dict]:
        """[{asset, name, reason}] for an item, best first."""
        scores: dict[int, tuple[float, str]] = {}

        def offer(index: int, score: float, reason: str) -> None:
            if index not in scores or score > scores[index][0]:
                scores[index] = (score, reason)

        item_words = words(name)
        key = name_key(name)
        if key:
            for index in self._by_key.get(key, ()):
                offer(index, _NAME, "name")
        for index in {i for word in item_words for i in self._by_word.get(word, ())}:
            closeness = max((_closeness(item_words, n) for n in self._names[index]), default=0)
            if closeness:
                offer(index, _SIMILAR + 10 * closeness, "similar")
        in_category: dict[int, float] = {}
        for category in category_names:
            wanted = words(category)
            for index in {i for word in wanted for i in self._by_category_word.get(word, ())}:
                closeness = max((_closeness(wanted, n) for n in self._categories[index]), default=0)
                if closeness:
                    in_category[index] = max(in_category.get(index, 0), closeness)
        for index, closeness in in_category.items():
            if index in scores:  # same name and same category: the better of two
                scores[index] = (scores[index][0] + 5 * closeness, scores[index][1])
            else:
                offer(index, _CATEGORY + 5 * closeness, "category")
        ranked = sorted(scores.items(), key=lambda row: (-row[1][0], row[0]))[:limit]
        return [{"asset": self.pictures[i].asset_id, "name": self.pictures[i].name, "reason": reason}
                for i, (_, reason) in ranked]

    def search(self, text: str, limit: int = 60) -> list[dict]:
        """Every picture whose names or categories contain ``text`` (all when empty)."""
        needle = name_key(text)
        found = [p for p in self.pictures
                 if not needle or any(needle in name_key(n) for n in (p.name, *p.names, *p.category_names))]
        return [{"asset": p.asset_id, "name": p.name, "reason": "search"} for p in found[:limit]]


def library_for(branch) -> PictureLibrary:
    return PictureLibrary(getattr(branch.tenant, "business_types", None) or [])


def with_links(rows: list[dict]) -> list[dict]:
    from uploads.models import UploadAsset

    assets = {str(a.id): a for a in UploadAsset.objects.filter(pk__in=[r["asset"] for r in rows])}
    return [{**row, "image_url": assets[row["asset"]].public_url()} for row in rows if row["asset"] in assets]


def copy_for_item(*, branch, asset_id, user):
    """The business's own copy of a suggested picture, ready to be sent as a
    menu item's ``image_asset_id``. Unused copies expire like unused uploads."""
    from uploads.models import UploadAsset
    from uploads.services.copy import copy_asset_for_tenant

    if str(asset_id) not in {p.asset_id for p in library_for(branch).pictures}:
        raise ValidationError({"asset": "This picture is no longer available; choose another one."})
    source = UploadAsset.objects.get(pk=asset_id, purpose=PURPOSE)
    return copy_asset_for_tenant(source=source, tenant_id=branch.tenant_id, user=user, purpose="menu_item",
                                 entity_type="branch", entity_id=str(branch.id))
