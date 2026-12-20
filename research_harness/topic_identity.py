"""Conservative whole-name matching shared by writing, retrieval and discovery."""
import hashlib
import json
from pathlib import Path
import re
import unicodedata


# Only the extractive dictionary can trigger phrase generation or replace the
# original display name. Other equivalents affect identity after extraction.
DATA = Path(__file__).parent / "data"
ALIAS_DATA = (DATA / "topic_equivalents.json").read_bytes()
IDENTITY_DATA = (DATA / "topic_identities.json").read_bytes()
rules = json.loads(IDENTITY_DATA)
EQUIVALENTS = rules["equivalents"]
# Only an explicitly listed final noun inflects. Never strip an arbitrary trailing s.
SINGULAR = {noun + "s": noun for noun in rules["regular_heads"]}
SINGULAR.update(rules["irregular_heads"])
REVISION = "identity-4-" + hashlib.sha256(ALIAS_DATA + IDENTITY_DATA).hexdigest()


def fold(name):
    text = " ".join(unicodedata.normalize("NFKC", name).casefold().split())
    if "-" in text or "‐" in text or "‑" in text:
        text = re.sub(r"(?<=[a-z])[-‐‑](?=[a-z])", " ", text)
    if " " in text and not text.isascii():
        text = re.sub(r"(?<=[가-힣]) (?=[가-힣])", "", text)
    return text


def _noun(text):
    prefix, space, last = text.rpartition(" ")
    return prefix + space + SINGULAR.get(last, last)


ALIASES = {}
FORMS = {}
_KEYS = {}
for _extract, _mapping in ((True, json.loads(ALIAS_DATA)), (False, EQUIVALENTS)):
    for _label, _variants in _mapping.items():
        for _variant in (_label, *_variants):
            _word = fold(_variant)
            if _KEYS.setdefault(_noun(_word), fold(_label)) != fold(_label):
                raise ValueError("Ambiguous topic equivalent")
            FORMS.setdefault(fold(_label), set()).add(_word)
            if _extract:
                ALIASES[_word] = _label


_UNIT = re.compile(r"(?<=\d)\s*([A-Za-z]{1,2}|[kKmMgGtT](?:[hH]z|[wW]h|[bB]ps))(?![A-Za-z])")


def key(name):
    text = _noun(fold(name))
    if text in _KEYS:
        return _KEYS[text]
    # Case can change the meaning of a short symbol (MW/mW, CO/Co).
    raw = unicodedata.normalize("NFKC", name).strip()
    if re.fullmatch(r"[A-Za-z]{1,2}", raw):
        return raw
    # Preserve symbols following numbers while folding the surrounding words.
    units = list(_UNIT.finditer(raw))
    if units:
        parts, pos = [], 0
        for unit in units:
            parts.extend((fold(raw[pos:unit.start()]), unit[1]))
            pos = unit.end()
        return " ".join(filter(None, [*parts, fold(raw[pos:])]))
    return text


def incompatible(left, right):
    """Do not collapse case-sensitive symbols or conflicting numeric qualifiers."""
    a, b = (unicodedata.normalize("NFKC", text).strip() for text in (left, right))
    if a == b:
        return False
    if a.casefold().replace(" ", "") == b.casefold().replace(" ", ""):
        for x, y in zip(re.findall("[A-Za-z]+", a), re.findall("[A-Za-z]+", b)):
            if x != y and (len(x) <= 2 or re.fullmatch(r"[kKmMgGtT]([hH]z|[wW]h|[bB]ps)", x)):
                return True
    if re.search(r"[0-9]", a) and re.search(r"[0-9]", b):
        return re.findall(r"[0-9]+(?:\.[0-9]+)*", a) != re.findall(r"[0-9]+(?:\.[0-9]+)*", b)
    return False
