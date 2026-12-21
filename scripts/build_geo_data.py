"""Build geo/data/provinces.tsv and geo/data/cities.tsv.gz from GeoNames dumps.

Download from https://download.geonames.org/export/dump/ into one folder:
  cities1000.zip  admin1CodesASCII.txt  IR.zip  alternateNamesV2.zip
then:  python scripts/build_geo_data.py <that folder>

Cities: every populated place with more than 1000 people (GeoNames cities1000),
plus every province/county/district seat of Iran whatever its size.
Neighbourhoods, abandoned and historical places are left out.
Names: English (preferred English name, else the ASCII name), Persian and
Arabic (preferred names, without words like "شهر" / "شهرستان" in front).
Iran's provinces carry their official Persian names (IRAN_PROVINCES_FA).
"""
from __future__ import annotations

import csv
import gzip
import io
import sys
import zipfile
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from geo.text import keys_for  # noqa: E402

csv.field_size_limit(10_000_000)

SKIP_FEATURES = {"PPLX", "PPLH", "PPLQ", "PPLW", "PPLCH"}
IRAN_SEATS = {"PPLC", "PPLA", "PPLA2", "PPLA3", "PPLA4"}
LANGS = {"fa", "ar", "en"}

# Official Persian names of Iran's 31 provinces, by GeoNames' ASCII name.
IRAN_PROVINCES_BY_EN = {
    "east azerbaijan": "آذربایجان شرقی",
    "west azerbaijan": "آذربایجان غربی",
    "ardabil": "اردبیل",
    "isfahan": "اصفهان",
    "alborz": "البرز",
    "ilam": "ایلام",
    "bushehr": "بوشهر",
    "tehran": "تهران",
    "chaharmahal and bakhtiari": "چهارمحال و بختیاری",
    "south khorasan": "خراسان جنوبی",
    "razavi khorasan": "خراسان رضوی",
    "north khorasan": "خراسان شمالی",
    "khuzestan": "خوزستان",
    "zanjan": "زنجان",
    "semnan": "سمنان",
    "sistan and baluchestan": "سیستان و بلوچستان",
    "fars": "فارس",
    "qazvin": "قزوین",
    "qom": "قم",
    "kordestan": "کردستان",
    "kurdistan": "کردستان",
    "kerman": "کرمان",
    "kermanshah": "کرمانشاه",
    "kohgiluyeh and boyer ahmad": "کهگیلویه و بویراحمد",
    "golestan": "گلستان",
    "gilan": "گیلان",
    "lorestan": "لرستان",
    "mazandaran": "مازندران",
    "markazi": "مرکزی",
    "hormozgan": "هرمزگان",
    "hamadan": "همدان",
    "yazd": "یزد",
}

FA_PREFIXES = ("استان ", "شهرستان ", "بخش ", "دهستان ", "روستای ", "روستا ")

# Iranian cities GeoNames has no (or a wrong) Persian name for, by GeoNames id or English name.
IRAN_FA_BY_EN = {
    "nasimshahr": "نسیم‌شهر", "baghestan": "باغستان", "qasr-e-qand": "قصرقند", "dorcheh piaz": "درچه",
    "pasargad": "پاسارگاد", "arvand kenar": "اروندکنار", "khalil shahr": "خلیل‌شهر", "golshahr": "گلشهر",
    "kujuvar": "کجور", "khush rudpey": "خوش‌رودپی", "deh-e mohsen": "ده‌محسن", "taleb abad": "طالب‌آباد",
    "nosratabad": "نصرت‌آباد", "afus": "افوس", "farahabad": "فرح‌آباد", "dashtchi": "دشتچی",
    "shahr-e kord": "شهرکرد", "shahr-e babak": "شهربابک", "qods": "قدس", "taleqan": "طالقان",
    "shahre jadide andisheh": "شهر جدید اندیشه", "izad shahr": "ایزدشهر", "khomeyni shahr": "خمینی‌شهر",
    "gonbad-e kavus": "گنبد کاووس", "shahrud": "شاهرود", "ilam": "ایلام",
    "parand": "پرند", "mehestan": "مهستان", "qasr-e qand": "قصرقند", "golbahar": "گلبهار", "chamran": "چمران",
    "jalq": "جالق", "parsian": "پارسیان", "beyza": "بیضا", "narmashir": "نرماشیر", "mazhin": "ماژین", "mehr": "مهر",
}

_ARABIC_TO_PERSIAN = str.maketrans({"ي": "ی", "ى": "ی", "ك": "ک", "ە": "ه"})


def is_arabic_script(name: str) -> bool:
    letters = [c for c in name if c.isalpha()]
    return bool(letters) and all("\u0600" <= c <= "\u06ff" or "\u0750" <= c <= "\u077f" or "\ufb50" <= c <= "\ufdff" or "\ufe70" <= c <= "\ufeff" for c in letters)


def clean_fa(name: str) -> str:
    name = "".join(c for c in name if not ("\u064b" <= c <= "\u0652" or c == "\u0670"))
    name = " ".join(name.translate(_ARABIC_TO_PERSIAN).split())
    for p in FA_PREFIXES:
        if name.startswith(p) and len(name) > len(p) + 1:
            name = name[len(p):]
            break
    # Standard Persian spacing: "اسلام آباد" → "اسلام‌آباد".
    for suffix in (" آباد", " شهر"):
        name = name.replace(suffix, "\u200c" + suffix[1:])
    return name


# First sound of a Latin name → Persian letters it can start with.
_FIRST_SOUND = [
    ("kh", "خ"), ("sh", "ش"), ("ch", "چ"), ("zh", "ژ"), ("gh", "قغگ"),
    ("a", "اآعئ"), ("e", "اعئی"), ("i", "ایعئ"), ("o", "اعو"), ("u", "اعو"),
    ("b", "ب"), ("p", "پ"), ("t", "تط"), ("s", "سصثش"), ("j", "ج"), ("h", "حه"),
    ("d", "د"), ("z", "زذضظ"), ("r", "ر"), ("q", "قغک"), ("f", "ف"), ("k", "کق"),
    ("g", "گق"), ("l", "ل"), ("m", "م"), ("n", "ن"), ("v", "وب"), ("w", "و"), ("y", "ی"),
]


def sounds_alike(latin: str, persian: str) -> bool:
    latin = plain_latin(latin).lower().lstrip("'")
    persian = clean_fa(persian).strip()
    if not latin or not persian:
        return True
    for start, letters in _FIRST_SOUND:
        if latin.startswith(start):
            return persian[0] in letters
    return True


def plain_latin(name: str) -> str:
    """"Ahvāz" → "Ahvaz" (Iranian transliterations carry macrons and dots)."""
    import unicodedata

    text = unicodedata.normalize("NFKD", name)
    return "".join(c for c in text if not unicodedata.combining(c)).replace("‘", "'").replace("’", "'")


def clean_en(name: str) -> str:
    name = " ".join(name.split())
    for suffix in (" Province", " city"):
        if name.endswith(suffix) and len(name) > len(suffix) + 1:
            name = name[: -len(suffix)]
    return name


def read_zip_lines(path: Path, member: str):
    with zipfile.ZipFile(path) as z:
        with z.open(member) as fh:
            for line in io.TextIOWrapper(fh, encoding="utf-8"):
                yield line.rstrip("\n").split("\t")


def main(src: Path) -> None:
    out = ROOT / "geo" / "data"
    out.mkdir(parents=True, exist_ok=True)

    # --- places ---
    places: dict[int, list[str]] = {}
    for r in read_zip_lines(src / "cities1000.zip", "cities1000.txt"):
        if r[7] in SKIP_FEATURES:
            continue
        places[int(r[0])] = r
    for r in read_zip_lines(src / "IR.zip", "IR.txt"):
        if r[6] == "P" and r[7] in IRAN_SEATS and int(r[0]) not in places:
            places[int(r[0])] = r

    # --- provinces ---
    admin1: dict[str, tuple[str, str, int]] = {}
    with open(src / "admin1CodesASCII.txt", encoding="utf-8") as fh:
        for r in csv.reader(fh, delimiter="\t", quoting=csv.QUOTE_NONE):
            admin1[r[0]] = (r[1], r[2], int(r[3]) if r[3] else 0)

    # --- alternate names ---
    wanted = set(places) | {g for (_, _, g) in admin1.values() if g}
    alts: dict[int, dict[str, list[tuple[int, str]]]] = defaultdict(lambda: defaultdict(list))
    with zipfile.ZipFile(src / "alternateNamesV2.zip") as z:
        with z.open("alternateNamesV2.txt") as fh:
            for line in io.TextIOWrapper(fh, encoding="utf-8"):
                r = line.rstrip("\n").split("\t")
                if len(r) < 8 or r[2] not in LANGS:
                    continue
                gid = int(r[1])
                if gid not in wanted or r[6] == "1" or r[7] == "1":  # colloquial / historic
                    continue
                name = r[3].strip()
                if not name or (r[2] in ("fa", "ar") and not is_arabic_script(name)):
                    continue
                # Lower score = better: preferred, then short name, then not prefixed.
                prefixed = name.startswith(("شهر ", "شهرستان ", "استان ", "شهرک ", "شهرك ", "بندر ", "City of ")) or name.endswith((" City", " County"))
                # Vowel marks (سِنَّ) mean an old or poetic spelling, not the everyday name.
                marked = any("\u064b" <= c <= "\u0652" for c in name)
                score = (0 if r[4] == "1" else 2) + (0 if r[5] == "1" else 1) + (3 if prefixed else 0) + (4 if marked else 0)
                alts[gid][r[2]].append((score, len(name), name))

    def best(gid: int, lang: str, latin: str = "") -> str:
        cands = alts.get(gid, {}).get(lang, [])
        if latin and lang == "fa":
            # A Persian name that can't be this place's name (Jahrom → «دو») loses to one that can.
            cands = [((sc if sounds_alike(latin, n) else sc + 6), ln, n) for sc, ln, n in cands]
            if cands and all(sc >= 6 for sc, _, _ in cands) and not any(sounds_alike(latin, n) for _, _, n in cands):
                return ""
        cands = sorted(cands)
        if not cands:
            return ""
        name = cands[0][2]
        return clean_fa(name) if lang == "fa" else name

    province_rows = []
    for code, (name, ascii_name, gid) in sorted(admin1.items()):
        country = code.split(".")[0]
        en = clean_en(best(gid, "en") or ascii_name or name)
        fa = best(gid, "fa")
        if country == "IR":
            fa = IRAN_PROVINCES_BY_EN.get(ascii_name.lower().replace(" province", "").replace("-", " "), fa)
        province_rows.append((code, country, en, fa, best(gid, "ar")))

    city_rows = []
    for gid, r in places.items():
        country = r[8]
        code = f"{country}.{r[10]}" if r[10] else ""
        # Iran: GeoNames' ASCII name ("Khomeyni Shahr"); English alternate names there are often translations.
        en = clean_en(plain_latin(r[2] or r[1]) if country == "IR" else (best(gid, "en") or r[2] or r[1]))
        fa = best(gid, "fa", plain_latin(r[2] or r[1]) if country == "IR" else "")
        if country == "IR":
            fa = IRAN_FA_BY_EN.get(en.lower(), fa)
        ar = best(gid, "ar")
        names = [r[1], r[2], en, fa, ar] + [n for lang in LANGS for _, _, n in alts.get(gid, {}).get(lang, [])]
        keys: set[str] = set()
        for n in names:
            keys |= keys_for(n)
        search = "|" + "|".join(sorted(k.replace("|", " ") for k in keys)) + "|"
        city_rows.append((
            gid, country, code if code in admin1 else "", en, fa, ar, r[17], int(r[14] or 0),
            r[4], r[5], search,
        ))
    # The same town listed twice (e.g. as a county seat and as a town): keep the larger.
    city_rows.sort(key=lambda t: (t[1], -t[7]))
    kept: dict[tuple[str, str, str], list[tuple[float, float]]] = defaultdict(list)
    unique = []
    seen_pop: set[tuple[str, str, int]] = set()
    for row in city_rows:
        if row[7] >= 50000 and (row[1], row[3].lower(), row[7]) in seen_pop:
            continue  # a copy with the same population elsewhere (GeoNames error)
        seen_pop.add((row[1], row[3].lower(), row[7]))
        key = (row[1], row[2], row[3].lower())
        lat, lng = float(row[8] or 0), float(row[9] or 0)
        if any(abs(lat - a) < 0.15 and abs(lng - b) < 0.15 for a, b in kept[key]):
            continue
        kept[key].append((lat, lng))
        unique.append(row)
    city_rows = unique

    def line(row) -> str:
        return "\t".join(" ".join(str(v).split()) for v in row) + "\n"

    with open(out / "provinces.tsv", "w", encoding="utf-8", newline="") as fh:
        fh.writelines(line(r) for r in province_rows)
    with gzip.open(out / "cities.tsv.gz", "wt", encoding="utf-8", newline="", compresslevel=9) as fh:
        fh.writelines(line(r) for r in city_rows)

    ir = [c for c in city_rows if c[1] == "IR"]
    print(f"{len(province_rows)} provinces, {len(city_rows)} cities ({len(ir)} in Iran, "
          f"{sum(1 for c in ir if c[4])} with Persian names)")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
