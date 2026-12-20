"""Word counts of pages kept between questions, and the page BM25 computed from them (2026-12-09).

Before, every question turned the text, title lines and table headers of every page it could see into word counts
and scored all of them: 4-5 s of a 6-7 s question on the 400-paper catalog (6,416 pages), growing with every page
registered. Here a page's counts are made once and kept, and a question scores only the pages that hold one of its
words. The scores are the same numbers: the same tokens, the same formula, computed over the same candidate list
(the caller's authorized pages), the same summation order (``math.fsum`` over the terms in sorted order) and the same
tie order. ``retrieval.page_bm25_direct`` is the computation as it was; tests compare the two.

A page is kept under its evidence ID and a fingerprint of what the counts are made from (the text, the heading and
the table header text), so a page whose text a caller changed (``adjudication.visible_evidence``) gets its own
counts. Nothing here decides what anyone may see: statistics are computed from the candidates passed in.

Kept in the catalog too (``page_terms``): the counts of registered pages are written by ``warm`` (at server start in
the background, and after a registration) and read back on the next start instead of being made again. A row holds
word counts only, keyed by the evidence ID, and is removed with its document.
"""

from array import array
from collections import Counter
import hashlib
import json
import math
import sqlite3
from threading import Lock

from . import retrieval, workspace_memory

# Changes when the tokens or the fields change: rows of another method are made again.
# terms-v2 (2026-12-09 merge): page words also counted without a glued affiliation mark (retrieval.page_tokens).
METHOD = (f"terms-v2/title{retrieval.TITLE_LINES}/header{retrieval.HEADER_CELL_CHARS}"
          f"/expansion{retrieval.EXPANSION_WEIGHT}")
FIELDS = ("body", "title", "header")
# A posting is one integer: the page slot shifted left by COUNT_BITS, then the count. A count that does not fit is
# kept in ``TermIndex.overflow`` (2026-12-09: the packed lists took 53 MB and 2.6 s to build for the 400 papers, the
# same lists as two arrays per term 4.8 s, per-page dictionaries 71-141 MB).
COUNT_BITS = 16
COUNT_MASK = (1 << COUNT_BITS) - 1


def fingerprint(row) -> str:
    """What the counts of ``row`` are made from: its text, its heading and its table header text."""
    native = row.native or {}
    digest = hashlib.blake2b(digest_size=16)
    for part in (row.text, retrieval._text(native.get("heading")), retrieval.header_text(row)):
        digest.update(part.encode("utf-8", "surrogatepass"))
        digest.update(b"\0")
    return digest.hexdigest()


def counts(row) -> tuple[Counter, Counter, Counter]:
    """The word counts of the three scored fields of a page (as ``retrieval.page_bm25_direct`` makes them)."""
    return (Counter(retrieval.page_tokens(row.text)), Counter(retrieval.page_tokens(retrieval.title_text(row))),
            Counter(retrieval.page_tokens(retrieval.header_text(row))))


class TermIndex:
    """Pages' word counts as postings: field -> term -> packed (page slot, count) integers, with each page's field
    lengths."""

    def __init__(self):
        self.lock = Lock()
        self.slots: dict[tuple[str, str], int] = {}
        self.lengths = tuple(array("q") for _ in FIELDS)
        self.postings: tuple[dict[str, list[int]], ...] = tuple({} for _ in FIELDS)
        self.overflow: dict[tuple[int, int, str], int] = {}

    def __len__(self):
        return len(self.slots)

    def add(self, key: tuple[str, str], bags) -> int:
        """Keep one page's counts under ``key`` (evidence ID, fingerprint); the slot it has, if already kept."""
        with self.lock:
            return self._add(key, bags)

    def _add(self, key, bags) -> int:
        slot = self.slots.get(key)
        if slot is not None:
            return slot
        slot = len(self.lengths[0])   # not len(self.slots): forgotten pages keep their slots unused
        base = slot << COUNT_BITS
        for field, bag in enumerate(bags):
            self.lengths[field].append(sum(bag.values()))
            postings = self.postings[field]
            for term, count in bag.items():
                if count >= COUNT_MASK:
                    self.overflow[(field, slot, term)] = count
                    count = COUNT_MASK
                found = postings.get(term)
                if found is None:
                    postings[term] = [base | count]
                else:
                    found.append(base | count)
        self.slots[key] = slot
        return slot

    def forget(self, evidence_ids) -> int:
        """Drop the counts kept for these pages (withdrawn while this process runs): their slots leave the postings
        and their lengths become 0. A slot is never reused. Returns the count of pages dropped."""
        evidence_ids = set(evidence_ids)
        with self.lock:
            gone = {slot for key, slot in self.slots.items() if key[0] in evidence_ids}
            if not gone:
                return 0
            self.slots = {key: slot for key, slot in self.slots.items() if slot not in gone}
            for field, postings in enumerate(self.postings):
                for slot in gone:
                    self.lengths[field][slot] = 0
                for term in list(postings):
                    kept = [packed for packed in postings[term] if packed >> COUNT_BITS not in gone]
                    if kept:
                        postings[term] = kept
                    else:
                        del postings[term]
            self.overflow = {key: count for key, count in self.overflow.items() if key[1] not in gone}
            return len(gone)

    def kept_pages(self) -> set[str]:
        with self.lock:
            return {key[0] for key in self.slots}

    def slots_of(self, rows) -> list[int]:
        """The slot of each row, making the counts of a page not kept yet."""
        keys = [(row.evidence_id, fingerprint(row)) for row in rows]
        missing = {key: row for key, row in zip(keys, rows) if key not in self.slots}
        made = {key: counts(row) for key, row in missing.items()}
        with self.lock:
            for key, bags in made.items():
                self._add(key, bags)
            return [self.slots[key] for key in keys]

    def page_bm25(self, candidates, question: str, limit: int):
        """``retrieval.page_bm25_direct`` from kept counts: the same pages, scores and order."""
        if not candidates:
            return []
        slots = self.slots_of(candidates)
        if len(set(slots)) != len(slots):
            # A page passed twice counts twice in the statistics; the direct computation keeps that exactly.
            return retrieval.page_bm25_direct(candidates, question, limit)
        weights = retrieval.score_terms(question)
        with self.lock:
            body = [self.lengths[0][slot] for slot in slots]
            if not any(body):
                return []
            position = {slot: index for index, slot in enumerate(slots)}
            fields = []
            for field, weight in ((0, 1.0), (1, retrieval.TITLE_WEIGHT), (2, retrieval.HEADER_WEIGHT)):
                if weight:
                    fields.append((weight, self._scores(field, slots, position, weights)))
        totals: dict[int, float] = {}
        for index, score in fields[0][1].items():
            totals[index] = score
        for weight, scores in fields[1:]:
            for index in set(totals) | set(scores):
                totals[index] = totals.get(index, 0.0) + weight * scores.get(index, 0.0)
        ranked = [(candidates[index], score) for index, score in totals.items() if score > 0]
        return sorted(ranked, key=lambda pair: (-pair[1], pair[0].document_id,
                                                pair[0].locator.number, pair[0].evidence_id))[:limit]

    def _scores(self, field, slots, position, weights) -> dict[int, float]:
        """Candidate index -> the field's BM25 (``retrieval._bm25``) for candidates holding a question term."""
        lengths = [self.lengths[field][slot] for slot in slots]
        if not any(lengths) or not weights:
            return {}
        average = sum(lengths) / len(lengths)
        hits: dict[str, list[tuple[int, int]]] = {}
        for term in weights:
            found = self.postings[field].get(term)
            if found is None:
                continue
            inside = []
            for packed in found:
                index = position.get(packed >> COUNT_BITS)
                if index is not None:
                    count = packed & COUNT_MASK
                    if count == COUNT_MASK:
                        count = self.overflow[(field, packed >> COUNT_BITS, term)]
                    inside.append((index, count))
            if inside:
                hits[term] = inside
        parts: dict[int, list[tuple[str, float]]] = {}
        total = len(slots)
        for term, inside in hits.items():
            frequency = len(inside)
            rarity = math.log1p((total - frequency + 0.5) / (frequency + 0.5))
            for index, count in inside:
                normalizer = 1.2 * (0.25 + 0.75 * lengths[index] / average)
                parts.setdefault(index, []).append(
                    (term, weights[term] * rarity * (2.2 * count / (count + normalizer))))
        return {index: math.fsum(value for _, value in sorted(terms)) for index, terms in parts.items()}

    # ---- kept in the catalog -------------------------------------------------------------------------------------

    def load(self, kept) -> int:
        """Add kept (evidence ID, fingerprint, (body, title, header) JSON) rows; the number added."""
        added = 0
        for evidence_id, print_, bags in kept:
            if (evidence_id, print_) not in self.slots:
                self.add((evidence_id, print_), tuple(json.loads(bag) for bag in bags))
                added += 1
        return added


INDEX = TermIndex()


def current_index():
    return workspace_memory.store("terms", INDEX, TermIndex)


def prune(catalog) -> int:
    """Drop from ``INDEX`` the pages no longer in ``catalog``; never raises (returns 0 on a catalog error)."""
    try:
        index = current_index()
        kept = index.kept_pages()
        return index.forget(kept - catalog.existing_evidence(kept))
    except sqlite3.Error:
        return 0


def warm(catalog, rows, *, write: bool = True) -> dict:
    """Keep the counts of ``rows`` (registered pages): read from the catalog, made for the rest and, with ``write``,
    written to the catalog for the next start. Never raises for a write the catalog refuses (read-only file)."""
    index = current_index()
    kept = catalog.page_terms(METHOD, [row.evidence_id for row in rows])
    loaded = index.load(kept)
    in_catalog = {(evidence_id, print_) for evidence_id, print_, _ in kept}
    made = []
    for row in rows:
        key = (row.evidence_id, fingerprint(row))
        if key not in in_catalog:
            # Counted from the page even when memory holds it (the same page registered in another catalog).
            bags = counts(row)
            index.add(key, bags)
            made.append((row.evidence_id, key[1], bags))
    written = 0
    if write and made:
        try:
            written = catalog.keep_page_terms(METHOD, [(evidence_id, print_, tuple(json.dumps(bag, ensure_ascii=False)
                                                                                 for bag in bags))
                                                       for evidence_id, print_, bags in made])
        except Exception:  # noqa: BLE001 - the counts stay in memory; the next start makes them again
            written = 0
    return {"pages": len(rows), "loaded": loaded, "made": len(made), "written": written, "kept": len(index)}


def warm_catalog(catalog) -> dict:
    """At start: every kept count of this method, read back without reading the pages, then ``warm`` for registered
    pages that have none (registered before the counts were kept, or by an older method). A kept count whose
    fingerprint no longer matches the page as the search passes it is not used; that page is counted when a
    question first needs it."""
    index = current_index()
    loaded = index.load(catalog.page_terms(METHOD))
    missing = catalog.pages_without_terms(METHOD)
    report = warm(catalog, registered_pages(catalog, missing)) if missing else {"made": 0, "written": 0}
    return {"loaded": loaded, "made": report["made"], "written": report["written"], "kept": len(index)}


def registered_pages(catalog, document_ids=None) -> list:
    """Registered pages as the search path passes them (``visible_evidence``), for ``warm``."""
    from .domain.adjudication import visible_evidence
    return [visible_evidence(row) for row in catalog.ready_evidence(document_ids, native=True)]


def warm_documents(catalog, document_ids=None) -> dict:
    """``warm`` the pages of ``document_ids`` (``warm_catalog`` with None). Never raises: on any failure the counts
    are made when a question first needs them."""
    try:
        if document_ids is None:
            return warm_catalog(catalog)
        return warm(catalog, registered_pages(catalog, document_ids))
    except Exception as error:  # noqa: BLE001
        return {"failed": type(error).__name__}
