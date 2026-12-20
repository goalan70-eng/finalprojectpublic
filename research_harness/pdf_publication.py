"""Small, non-textual hints from the active PDF Info dictionary and catalog XMP."""
from datetime import date
from hashlib import sha256
import re
import unicodedata
import zlib

KEY = "pdf_publication_v1"
_LIMIT = 256 * 1024
_DC = "{http://purl.org/dc/elements/1.1/}"
_TERMS = "{http://purl.org/dc/terms/}"
_XMP = "{http://ns.adobe.com/xap/1.0/}"
_RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
_NAMES = {_DC+"title": "title", _DC+"type": "title", _DC+"subject": "keywords",
          "{http://ns.adobe.com/pdf/1.3/}Keywords": "keywords",
          _TERMS+"issued": "issued", _XMP+"CreateDate": "created"}


def fingerprint(name):
    text = unicodedata.normalize("NFKC", name).casefold()
    text = re.sub(r"^(?:copyright\s*)?©\s*(?:\d{4}\s*)?", "", text.strip())
    return sha256(" ".join(text.split()).strip(" .").encode()).hexdigest()


def _xmp(doc):
    from defusedxml.ElementTree import fromstring
    from pdfminer.pdftypes import resolve1, PDFStream

    stream = resolve1(doc.catalog.get("Metadata"))
    if not isinstance(stream, PDFStream):
        return
    raw = stream.get_rawdata()
    if not raw or len(raw) > _LIMIT:
        return
    filters = stream.get_filters()
    if filters:
        if len(filters) != 1 or filters[0][0].name not in ("FlateDecode", "Fl"):
            return
        decoder = zlib.decompressobj()
        raw = decoder.decompress(raw, _LIMIT + 1)
        if not decoder.eof or len(raw) > _LIMIT:
            return
    root = fromstring(raw, forbid_dtd=True)
    for desc in root.iter(_RDF+"Description"):
        if desc.get(_RDF+"about", ""):
            continue
        for key, value in desc.attrib.items():
            if key in _NAMES:
                yield _NAMES[key], value
        for child in desc:
            if child.tag in _NAMES:
                for node in [child, *child.iter(_RDF+"li")]:
                    if node.text and node.text.strip():
                        yield _NAMES[child.tag], node.text.strip()


def keyword_hash(term):
    text = " ".join(unicodedata.normalize("NFKC", term).casefold().split())
    return sha256(text.encode()).hexdigest()


def extract(pdf):
    """Use an open pdfplumber document. Never retain author text, arbitrary XML or software names."""
    values = {}

    def add(key, value):
        if not isinstance(value, str) or len(value) > 2048:
            return
        if key == "keywords":
            for word in re.split(r"[,;|，；\n]", value):
                word = word.strip()
                if 3 <= len(word) <= 64 and not re.search(r"[@<>:/\\]", word):
                    values.setdefault("keywords", set()).add(keyword_hash(word))
            return
        if key == "title":
            from .tag_rules import metadata_types
            if len(value) <= 256:
                values.setdefault("types", set()).update(metadata_types(value))
            return
        if not 2 <= len(value.strip()) <= 128:
            return
        value = value.strip()
        if key in ("issued", "created"):
            match = re.fullmatch(r"(?:D:)?(199\d|20[0-2]\d|203[0-5])(?:[-/]?(\d\d)(?:[-/]?(\d\d))?)?"
                                 r"(?:[T ]?\d{2}:?\d{2}(?::?\d{2})?(?:\.\d+)?(?:Z|[+-]\d\d[':]?\d\d'?)?)?", value)
            if not match:
                return
            try:
                date(*(int(part or 1) for part in match.groups()))
            except ValueError:
                return
            value = "-".join(part for part in match.groups() if part)
        else:
            return
        values.setdefault(key, set()).add(value)

    add("title", pdf.metadata.get("Title"))
    add("keywords", pdf.metadata.get("Keywords"))
    add("created", pdf.metadata.get("CreationDate"))
    try:
        for key, value in _xmp(pdf.doc):
            add(key, value)
    except Exception:
        # Optional, malformed or unsupported XMP must not break page extraction.
        pass
    return {k: sorted(v)[:24 if k == "keywords" else 3] for k, v in values.items() if v}


def from_rows(rows):
    if rows and getattr(getattr(rows[0], "locator", None), "kind", None) == "page":
        value = (getattr(rows[0], "native", None) or {}).get(KEY)
        if isinstance(value, dict) and all(isinstance(items, list) and len(items) <= (24 if k == "keywords" else 3) and
                all(isinstance(v, str) and len(v) <= 64 for v in items) for k, items in value.items()):
            return value
    return {}
