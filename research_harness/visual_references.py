"""Recover native prose that explicitly refers to a uniquely captioned PDF region."""
from collections import defaultdict
import re

from .visual_context import CAPTION_PREFIX, REFERENCE_LABEL, chunk, in_area

# Tables in research papers often use Roman numbers. Do not equate IV and 4.
REFERENCE = re.compile(
    rf"(?<![A-Za-z0-9가-힣])(?P<label>{REFERENCE_LABEL})\s*"
    r"(?P<number>[A-Z]?\d+(?:[.-]\d+)*|(?=[IVX])X{0,3}(?:IX|IV|V?I{0,3}))"
    r"(?![A-Za-z0-9]|[.-]\d)", re.I)
_LABEL = re.compile(rf"(?<![A-Za-z0-9가-힣])(?:{REFERENCE_LABEL})(?![A-Za-z])", re.I)
_LIST = re.compile(r"\s*(?:[,/&~–—-]|및|와|과|and|to|through)\s*(?:\d|[IVX]+\b)", re.I)
_PREDICATE = re.compile(
    r"[\s>\])]*(?:\([a-z]\)\s*)?(?:은|는|에|의|을|를|이|가|와|과|로|처럼|에서|"
    r"shows?|compares?|depicts?|illustrates?|reports?|lists?|summari[sz]es?|presents?|gives?)", re.I)


def _native_rows(lines, areas):
    # Group by baseline, then split at column gaps. Work only on native PDF
    # text outside the figures. OCR and untrusted text never provide geometry.
    fragments = [line for line in lines if line.get("source", "native") == "native"
                 and line["text"].strip() and len(line["text"]) <= 600
                 and not any(in_area(line["bbox"], box) >= .22 for box in areas)]
    band = []
    for line in sorted(fragments, key=lambda l: sum(l["bbox"][1::2])):
        _, top, _, bottom = line["bbox"]
        if band and min(bottom, high) - max(top, low) < .6 * max(bottom-top, high-low):
            yield from _split_columns(band)
            band = []
        if not band:
            low, high = top, bottom
        band.append(line)
    if band:
        yield from _split_columns(band)


def _split_columns(band):
    row = []
    for part in sorted(band, key=lambda l: l["bbox"][0]):
        x, y, right, bottom = part["bbox"]
        if row:
            gap = x - row[-1]["bbox"][2]
            if gap > min(.017, 1.25 * (bottom-y)) or gap < -.004:
                yield row
                row = []
        row.append(part)
    if row:
        yield row


def link_native(contexts, details, lines, boxes, page, key_for):
    owners = defaultdict(list)
    caption_areas = []
    for i, (_, parts) in enumerate(contexts):
        captions = [p for p in parts if p["kind"] == "caption" and p["source"] == "native"]
        if i in details:
            captions.append(details[i].provenance())
        for caption in captions:
            caption_areas.append(caption["bbox"])
        keys = {key_for(m) for c in captions
                if (m := REFERENCE.match(c["text"].lstrip(CAPTION_PREFIX)))}
        for key in keys:
            owners[key].append(parts if len(keys) == 1 else None)
    only = {k: v[0] for k, v in owners.items() if len(v) == 1 and v[0] is not None}
    if not only or not any(_LABEL.search(l["text"]) for l in lines):
        return
    counts = defaultdict(int)
    for words in _native_rows(lines, boxes + caption_areas):
        text = " ".join(w["text"].strip() for w in words)
        if len(text) > 600:
            continue
        matches = list(REFERENCE.finditer(text))
        if len(matches) != 1:
            continue
        match = matches[0]
        key = key_for(match)
        parts = only.get(key)
        if parts is None or counts[key] >= 2:
            continue
        before, after = text[:match.start()].strip(" \t<(["), text[match.end():]
        if _LIST.match(after) or (not before and not _PREDICATE.match(after)):
            continue
        if len(re.findall(r"[가-힣A-Za-z]", before + after)) < 5:
            continue
        if any(text in p["text"] for p in parts):
            continue
        body = chunk("body", words, page)
        body["text"] = text
        if len(words) <= 8:
            body["spans"] = [{"bbox": w["bbox"], "source": "native"} for w in words]
        parts.append(body)
        counts[key] += 1
