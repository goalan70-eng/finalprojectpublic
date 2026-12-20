"""Match full country names across languages without rewriting source labels."""
from functools import lru_cache
import re

from babel import Locale
from babel.core import get_global
import pycountry


@lru_cache(maxsize=1)
def _territories():
    """Casefolded Korean and English place name -> territory code, macroregions included ("세계", "World" -> 001)."""
    names = {}
    for lang in ("ko", "en"):
        for code, name in Locale.parse(lang).territories.items():
            names.setdefault(name.casefold(), set()).add(code)
    return {n: next(iter(ids)) for n, ids in names.items() if len(ids) == 1}


@lru_cache(maxsize=1)
def _index():
    codes = {c.alpha_2 for c in pycountry.countries}
    # Include macroregions in longest-match detection, never as countries.
    names = _territories()
    pattern = "|".join(map(re.escape, sorted(names, key=len, reverse=True)))
    return {n: k for n, k in names.items() if k in codes}, pattern


def same_place(first, second):
    """True when two names are the same place, in either language ("세계" and "World")."""
    names = _territories()
    first, second = (first or "").casefold(), (second or "").casefold()
    return bool(first) and (first == second or names.get(first, first) == names.get(second, second))


@lru_cache(maxsize=1)
def _country_labels():
    names, _ = _index()
    translations = [Locale.parse(lang).territories for lang in ("ko", "en")]
    return {code: tuple(dict.fromkeys(t[code] for t in translations if code in t)) for code in set(names.values())}


def country_labels(name):
    """Canonical display names, only for a complete unambiguous country name."""
    names, _ = _index()
    return _country_labels().get(names.get(name.casefold()), ())


def country_mentions(text):
    """Yield source spans and canonical country labels, including Korean particles."""
    for match in _matcher("에서는|에서|의|와|과|에|은|는|이|가|을|를").finditer(text):
        names = country_labels(match[0])
        if names:
            yield match, names


def title_country(name, label):
    """Match an explicit report jurisdiction against the title, including short codes."""
    code = _territories().get(name.casefold())
    if not code:
        return False
    aliases = get_global("territory_aliases")
    return (any(same_place(name, m[0]) for m in _matcher("").finditer(label))
            or any(tag == code or aliases.get(tag) == [code] for tag in re.findall(r"\b[A-Z]{2}\b", label)))


def place_labels(question, labels, particles, *, excluded=None):
    """Labels that are the place a question names in the other language: a row called "World" for "세계"
    (2026-12-08). Only a whole place name counts ("세계은행", "세계경제" name no place)."""
    names = _territories()
    asked = {names.get(m[0].casefold()) for m in _matcher(particles).finditer(question)
             if not excluded or not excluded.match(question[m.end():])} - {None}
    return {label for label in labels if label and names.get(label.casefold()) in asked}


@lru_cache(maxsize=2)
def _matcher(particles):
    return re.compile(rf"(?<!\w)({_index()[1]})(?=$|[^\w]|(?:{particles})(?!\w))", re.I)


def region_hits(question, labels, literal_hits, particles, *, excluded=None):
    names, _ = _index()
    matches = {m[0].casefold() for m in _matcher(particles).finditer(question)
               if not excluded or not excluded.match(question[m.end():])}
    if not matches:
        return literal_hits
    codes = {names.get(m, m) for m in matches}
    # Do not silently choose the sole available country in a multi-country request.
    if len(codes) != 1:
        return set()
    code = next(iter(codes))
    return {label for label in labels if label and (
        names.get(label.casefold()) == code or
        (label in literal_hits and label.casefold() not in names))}
