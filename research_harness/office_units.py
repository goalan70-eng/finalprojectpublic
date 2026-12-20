"""Explicit unit, scale and note declarations in Office source text.

The rules only recognize a declaration whose wording states that it is one
("Unit: ...", "(단위: ...)", "All figures in ...") or a short value-axis title.
They never decide which table a declaration belongs to; callers establish
ownership from the native document structure.
"""

import re

_SPACE = re.compile(r"\s+")
_LABELLED = re.compile(
    r"^[(\[]?\s*(?:units?|unit of measure|measurement unit|단위|측정\s*단위)\s*[:：]\s*"
    r"(?P<unit>[^()\[\];]+?)\s*[)\]]?\s*[.。]?$", re.I)
_LABELLED_INSIDE = re.compile(
    r"[(\[]\s*(?:units?|단위)\s*[:：]\s*(?P<unit>[^()\[\];]+?)\s*[)\]]", re.I)
_UNIVERSAL = re.compile(
    r"^(?:all|all\s+(?:figures|values|amounts|numbers|data))(?:\s+(?:are|is))?"
    r"(?:\s+(?:shown|expressed|stated|reported|presented|given))?\s+in\s+(?P<unit>[^.;]+?)\s*[.]?$", re.I)
_PLAIN_IN = re.compile(
    r"^(?:figures|values|amounts|numbers|data)(?:\s+(?:are|is))?"
    r"(?:\s+(?:shown|expressed|stated|reported|presented|given))?\s+in\s+(?P<unit>[^.;]+?)\s*[.]?$", re.I)
_TRAILING_PARENS = re.compile(r"^(?P<head>.*\S)\s*[(（](?P<unit>[^()（）]{1,40})[)）]\s*$")
_TITLE_SEPARATORS = re.compile(r"\s+[-–—|]\s+|\s*\|\s*")
_NOTE = re.compile(
    r"^(?P<marker>\*{1,3}|[†‡§※]|(?:note|notes|source|sources|주석|주|자료|출처|비고))\s*[:：.)]?\s*(?P<body>\S.*)$",
    re.I | re.S)
_SYMBOL_MARKER = re.compile(r"^(?:\*{1,3}|[†‡§])$")

# Generic unit vocabulary used only to classify a declaration and to detect a
# contradiction. It never supplies a unit the source did not write.
_CLASSES = (
    ("percentage_points", re.compile(
        r"(?:percentage[ -]points?|%\s*points?|\bpp\b|%p\b|퍼센트\s*포인트|%\s*포인트)", re.I)),
    ("percent", re.compile(r"(?:%|\bper\s*cent\b|\bpercent(?:age)?\b|퍼센트|백분율)", re.I)),
    ("currency", re.compile(
        r"(?:\b(?:USD|KRW|EUR|JPY|CNY|RMB|GBP|CHF|CAD|AUD|INR)\b|[$€£¥₩]|"
        r"\b(?:dollars?|euros?|yen|won|yuan|pounds? sterling)\b|원|달러|엔|위안|유로)", re.I)),
    ("scale", re.compile(
        r"(?:\b(?:thousands?|millions?|billions?|trillions?|hundreds?|bn|mn|mil)\b|"
        r"(?<![가-힣])(?:천|만|백만|천만|억|조)(?![가-힣]))", re.I)),
    ("count", re.compile(
        r"(?:\b(?:units?|pieces?|items?|people|persons?|vehicles?|cars?|count|number)\b|"
        r"(?<![가-힣])(?:대|명|개|건|가구|척|톤)(?![가-힣]))", re.I)),
    ("measure", re.compile(
        r"\b(?:tonnes?|tons?|kg|kilograms?|metres?|meters?|km|kwh|mwh|gwh|twh|mw|gw|litres?|liters?|"
        r"barrels?|bbl|cubic|square|hectares?)\b", re.I)),
)


def norm(text):
    return _SPACE.sub(" ", text or "").strip().casefold()


def classes(text):
    """Every generic unit class mentioned by a declaration's text."""
    found = set()
    remaining = text or ""
    for name, pattern in _CLASSES:
        if pattern.search(remaining):
            found.add(name)
            if name == "percentage_points":
                remaining = pattern.sub(" ", remaining)
    return found


def unit_like(text):
    return bool(classes(text))


def compatible(texts):
    """False when the declared texts name contradictory units or scales."""
    seen = [classes(text) for text in texts if text]
    union = set().union(*seen) if seen else set()
    ratio = union & {"percent", "percentage_points"}
    if len(ratio) > 1:
        return False
    if ratio and union - ratio:
        return False
    currencies = {match.group(0).casefold() for text in texts if text
                  for match in _CLASSES[2][1].finditer(text)}
    canonical = {"$": "usd", "dollar": "usd", "dollars": "usd", "달러": "usd", "₩": "krw", "won": "krw",
                 "원": "krw", "€": "eur", "euro": "eur", "euros": "eur", "유로": "eur", "¥": "jpy_or_cny",
                 "yen": "jpy", "엔": "jpy", "yuan": "cny", "rmb": "cny", "위안": "cny"}
    if len({canonical.get(code, code) for code in currencies}) > 1:
        return False
    scales = {match.group(0).casefold().rstrip("s") for text in texts if text
              for match in _CLASSES[3][1].finditer(text)}
    return len(scales) <= 1


def explicit_unit(text):
    """(unit text, universal) when the text explicitly declares a unit."""
    for sentence in re.split(r"(?<=[.。])\s+|\n+", (text or "").strip()):
        sentence = sentence.strip()
        if not sentence:
            continue
        if match := _LABELLED.match(sentence):
            return match["unit"].strip().rstrip(".").strip(), False
        if match := _UNIVERSAL.match(sentence):
            return match["unit"].strip(), True
        if match := _PLAIN_IN.match(sentence):
            return match["unit"].strip(), False
    if match := _LABELLED_INSIDE.search(text or ""):
        return match["unit"].strip(), False
    return None


def title_unit(text):
    """A trailing unit-shaped segment of a title, e.g. "Sales | KRW bn" or "Sales (%)".

    The segment is a candidate only. Callers either corroborate it with an
    explicit declaration or require that it is unit-like.
    """
    text = " ".join((text or "").split())
    if not text:
        return None
    if labelled := _LABELLED_INSIDE.search(text):
        return labelled["unit"].strip()
    if match := _TRAILING_PARENS.match(text):
        return match["unit"].strip()
    parts = [part for part in _TITLE_SEPARATORS.split(text) if part.strip()]
    return parts[-1].strip() if len(parts) > 1 else None


def header_unit(label):
    """A unit written inside a column or row header, e.g. "Revenue (KRW bn)"."""
    if not label:
        return None
    if labelled := _LABELLED_INSIDE.search(label):
        return labelled["unit"].strip()
    match = _TRAILING_PARENS.match(" ".join(label.split()))
    if match and unit_like(match["unit"]) and len(match["unit"]) <= 24:
        return match["unit"].strip()
    return None


def note(text):
    """(marker, body) when a paragraph is written as a table note or source line."""
    match = _NOTE.match((text or "").strip())
    if not match:
        return None
    return match["marker"], match["body"].strip()


def symbol_marker(marker):
    return bool(_SYMBOL_MARKER.match(marker or ""))


def is_caption(text, style=""):
    if re.search(r"caption|캡션", style or "", re.I):
        return True
    return bool(re.match(r"^(?:table|tab\.|표)\s*[0-9IVXivx]+(?:[.\-:：]|\s|$)", (text or "").strip(), re.I))
