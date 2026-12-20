"""Page-level BM25 over the already authorized candidate list.

Every statistic (document frequency, average length) is computed from the
candidates the caller passes, which are already authorized and current, so no
vocabulary or count from outside the caller's scope can change a ranking.

Optional additions supplement the page score; a weight of 0 turns one off and
gives the plain page BM25 back exactly. BGE-M3 dense fusion (``dense.py``) is on when
its model, library and vectors are there (the word search otherwise), and optional
cross-encoder reranking (``rerank.py``) is off unless configured; never both. Without
fusion or reranking, ``lexical`` is the page BM25 alone.
"""

from collections import Counter
from functools import cache
from importlib import resources
import json
import math
import re
import unicodedata

from . import embedding_search, english_reasons, rerank
from .storage import Evidence

# Korean→English glossary terms added to the question (draft table, pending user approval).
EXPANSION_WEIGHT = 0.5
# Heading and first lines of a page or slide, scored as a separate field.
TITLE_WEIGHT = 1.0
TITLE_LINES = 3
# Table titles and the first row / first column cells of physical tables, scored as a separate field.
HEADER_WEIGHT = 0.5
HEADER_CELL_CHARS = 80
# Leading places given to pages of companies/institutions the question names (see named_first).
NAMED_SLOTS = 3
# Only pages within this many places of the base ranking are moved to the front (2026-12-08: pages from places
# 797 and 800 of the base ranking, covers that hold no question word, were moved into the first six).
NAMED_DEPTH = 50
# Particles commonly glued to a Korean question word ("매출액은", "전망을", "유럽에서"), longest first. The word
# without it also counts in the word score (question_terms).
PARTICLES = ("에서는", "에서도", "으로는", "에서", "으로", "에게", "에는", "에도", "까지", "부터", "보다",
             "은", "는", "이", "가", "을", "를", "의", "에", "과", "와", "도", "로")

HANGUL = re.compile(r"[가-힣]+")
GLOSSARY = "data/ko_en_terms.json"
# Questions for a document by identifier or author (2026-12-09). A DOI, an arXiv number or a person's name has no
# meaning an embedding can match, so dense fusion only pushed the page that holds it exactly below pages near in
# topic (400 papers: word rank 1 -> fused rank 2..7, also on papers never used for tuning). They get the word search.
IDENTIFIER = re.compile(r"\b10\.\d{4,9}/\S+|\barxiv\s*:?\s*\d{4}\.\d{4,5}", re.IGNORECASE)
AUTHOR_CUE = re.compile(r"저자|\bauthors?\b|\bwritten by\b", re.IGNORECASE)


def bibliographic(question: str) -> bool:
    """Whether the question asks for a document by DOI, arXiv number or author."""
    return bool(IDENTIFIER.search(question) or AUTHOR_CUE.search(question))


# Words that say what a bibliographic question asks for, not what the document says: in "X 저자의 논문" they
# scored as much as the name X and put pages that only say "논문" first (2026-12-09).
REQUEST_WORDS = frozenset({"저자", "저자의", "저자가", "저자는", "저자인", "논문", "논문을", "논문은", "쓴", "작성한",
                           "author", "authors", "paper", "papers", "by", "written", "of", "the", "a"})
# A word with an affiliation or footnote mark glued on in PDF text ("Kaka1,3" -> "kaka1"); the page also gets the
# word without it. Two letters or three digits are kept whole ("CO2", "H2", "NMC622").
MARKED = re.compile(r"([^\W\d_]{3,})\d{1,2}")


def page_tokens(text: str) -> list[str]:
    """Tokens of page text for the word score: ``tokens`` plus marked words without their mark."""
    found = tokens(text)
    return found + [marked[1] for word in found if (marked := MARKED.fullmatch(word))]


def score_terms(question: str) -> dict[str, float]:
    """``question_terms`` for the word score; a bibliographic question without its request words (unless that is all)."""
    weights = question_terms(question)
    if bibliographic(question):
        return {term: weight for term, weight in weights.items() if term not in REQUEST_WORDS} or weights
    return weights


def _normal(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def tokens(text: str) -> list[str]:
    return re.findall(r"\w+", _normal(text))


@cache
def glossary() -> tuple[tuple[str, frozenset[str]], ...]:
    data = json.loads(resources.files(__package__).joinpath(GLOSSARY).read_text(encoding="utf-8"))
    merged: dict[str, frozenset[str]] = {}
    for entry in data["entries"]:
        english = frozenset(term for phrase in entry["en"] for term in tokens(phrase))
        for key in entry["ko"]:
            key = _normal(key)
            if not HANGUL.fullmatch(key) or len(key) < 2 or not english:
                raise ValueError(f"Glossary entry needs a Hangul key of two or more syllables: {key!r}")
            merged[key] = merged.get(key, frozenset()) | english
    return tuple(sorted(merged.items()))


def expansion(question: str) -> set[str]:
    """Glossary and causal search terms, excluding words already in the question."""
    words = [word for word in tokens(question) if HANGUL.search(word)]
    found = english_reasons.search_terms(question)
    for key, english in glossary():
        # The particle in 이유 + 로 creates an accidental currency substring.
        if key == "유로" and not any(key in word.replace("이유로", "") for word in words):
            continue
        if any(key in word for word in words):
            found |= english
    return found - set(tokens(question))


def stems(question: str) -> list[str]:
    """Question tokens without a glued particle; a token is never cut to one syllable (2026-12-08)."""
    found = []
    for word in tokens(question):
        for particle in PARTICLES:
            stem = word[:-len(particle)]
            if word.endswith(particle) and len(stem) >= 2 and HANGUL.search(word):
                found.append(stem)
                break
    return list(dict.fromkeys(found))


def question_terms(question: str) -> dict[str, float]:
    """Weighted terms of the word score: the question's tokens, their particle-free forms and glossary terms.

    A page that writes a word exactly as asked still matches that token; the particle-free form is one more term,
    so "매출액은" also finds pages that write "매출액". A question without a glued particle has the terms it had.
    """
    weights = dict.fromkeys(tokens(question), 1.0)
    for stem in stems(question):
        weights.setdefault(stem, 1.0)
    if EXPANSION_WEIGHT:
        for term in expansion(question):
            weights.setdefault(term, EXPANSION_WEIGHT)
    return weights


def _text(value) -> str:
    return value if isinstance(value, str) else ""


def title_text(row: Evidence) -> str:
    native = row.native or {}
    lines = [line.strip() for line in row.text.splitlines() if line.strip()][:TITLE_LINES]
    return "\n".join([_text(native.get("heading")), *lines])


def header_text(row: Evidence) -> str:
    native = row.native or {}
    parts = []
    for key in ("items", "pptx_artifacts", "structured_tables"):
        for item in native.get(key) or ():
            if isinstance(item, dict):
                parts.append(_text(item.get("title") or item.get("caption") or item.get("heading")))
    for table in native.get("pdf_physical_tables") or ():
        if not isinstance(table, dict) or (table.get("rows") or 0) < 2 or (table.get("columns") or 0) < 2:
            continue
        for cell in table.get("cells") or ():
            raw = _text(cell.get("raw")) if isinstance(cell, dict) else ""
            if raw and len(raw) <= HEADER_CELL_CHARS and (cell.get("row") == 1 or cell.get("column") == 1):
                parts.append(raw)
    return "\n".join(parts)


def _bm25(bags: list[Counter], weights: dict[str, float]) -> list[float]:
    lengths = [sum(bag.values()) for bag in bags]
    if not any(lengths) or not weights:
        return [0.0] * len(bags)
    average = sum(lengths) / len(lengths)
    document_frequency = Counter(term for bag in bags for term in weights.keys() & bag.keys())
    scores = []
    for bag, length in zip(bags, lengths, strict=True):
        normalizer = 1.2 * (0.25 + 0.75 * length / average)
        scores.append(math.fsum(
            weights[term]
            * math.log1p((len(bags) - document_frequency[term] + 0.5) / (document_frequency[term] + 0.5))
            * (2.2 * bag[term] / (bag[term] + normalizer))
            for term in sorted(weights.keys() & bag.keys())
        ))
    return scores


def lexical(candidates: list[Evidence], question: str, limit: int, *,
            labels: dict[str, str] | None = None, bm25_only: bool = False, status: dict | None = None) -> list[tuple[Evidence, float]]:
    """Page ranking of ``candidates`` (already authorized and current).

    With ``labels`` (document ID -> registered label), pages of a company or institution the
    question names come first (``named_first``); without it, or without a resolved name, the
    ranking is exactly the one before.
    """
    def rank(rows, query, depth):
        if bm25_only:
            return page_bm25(rows, query, depth)
        return _ranking(rows, query, depth, status)

    groups = named_groups(candidates, question, labels) if labels is not None else []
    if not groups:
        return rank(candidates, question, limit)
    return named_first(rank(candidates, question, len(candidates)), groups, depth=NAMED_DEPTH)[:limit]


def _ranking(candidates, question, limit, status=None):
    if status is not None:
        status["mode"] = "bm25"
    fusion, reranker = embedding_search.fusion(), rerank.active()
    if fusion is None and reranker is None:
        return page_bm25(candidates, question, limit)
    if fusion is not None and reranker is not None:
        raise ValueError("reranking and dense fusion cannot both be on")
    if not candidates:
        return []
    pages = page_bm25(candidates, question, len(candidates))
    if fusion is not None:
        if bibliographic(question):
            return pages[:limit]
        fused = fusion.fuse(candidates, question, pages, limit)
        if status is not None:
            if fused is None:
                status["fallback"] = "semantic_unavailable"
            else:
                status["mode"] = "bge_m3_bm25"
        return pages[:limit] if fused is None else fused
    if status is not None:
        status["mode"] = "rerank"
    return reranker.rerank(pages, question, limit)


_QUARTER_WORD = re.compile(r"q([1-4])|([1-4])q|([1-4])분기")
_YEAR_WORD = re.compile(r"((?:19|20)\d\d)년?")


def _edition_forms(word: str) -> tuple[str, ...]:
    """A label word and the other ways a question writes the same quarter or year ("q2", "2q", "2분기")."""
    if quarter := _QUARTER_WORD.fullmatch(word):
        number = next(filter(None, quarter.groups()))
        return f"q{number}", f"{number}q", f"{number}분기"
    if year := _YEAR_WORD.fullmatch(word):
        return year[1], year[1] + "년"
    return (word,)


def _edition_match(token: str, question: str) -> bool:
    return any(re.search(rf"(?<!\w){re.escape(form)}(?![0-9a-z])", question) is not None
               for form in _edition_forms(token))


def named_groups(candidates: list[Evidence], question: str, labels: dict[str, str]) -> list[frozenset[str]]:
    """Document groups of the companies/institutions the question names, in question order.

    Only the candidates' documents and their labels are read, so a document outside the caller's
    scope can neither be named nor change anything. Names come from the existing resolver
    (``domain/companies.py``: approved aliases, publisher digests, visible labels). A document whose
    label itself names other registered companies only ("Toyota Boshoku ..." for "Toyota") is left
    out. When a company has several documents and the question names words that only some of their
    labels carry (an edition such as "5월", "11월", "FY2027"), each document that carries the most of those
    words is its own group: "2024년 2분기" is the "2024 Q2" document, not every 2024 or every Q2 one
    (2026-12-08; a quarter is the same word as "Q2" or "2분기").
    """
    scope = {row.document_id for row in candidates}
    if not scope:
        return []
    from .domain import companies  # only when labels are given; keeps the plain path import-light
    labels = {doc: label for doc, label in labels.items() if doc in scope and label}
    resolver = companies.Resolver(scope, labels)
    owned = resolver.resolve(question).owned
    if not owned:
        return []
    def inside_other_name(company, label):
        # Every mention of the company in the label is part of another registered company's name.
        # Only the other company's names that contain one of this company's names are removed
        # ("Toyota Boshoku" for Toyota); a shorter name inside this company's own name ("Toyota"
        # in "Toyota Boshoku") is not, or the company's own mention would go with it.
        names, _ = resolver.companies[company]
        patterns = [companies._pattern(name) for name in names]
        if not any(companies.names_in(pattern, label) for pattern in patterns):
            return False
        mine = {name.casefold() for name in names}
        for other, (other_names, _) in resolver.companies.items():
            if other != company:
                for name in sorted(other_names, key=len, reverse=True):
                    if name.casefold() not in mine and any(pattern.search(name) for pattern in patterns):
                        label = companies._pattern(name).sub(" ", label)
        return not any(companies.names_in(pattern, label) for pattern in patterns)

    asked = _normal(question)
    groups = []
    for company, documents, _ in owned:
        own = sorted(doc for doc in documents if not inside_other_name(company, labels.get(doc, "")))
        if not own:
            continue
        named = {word for name in resolver.companies[company][0] for word in tokens(name)}
        words = {doc: {word for word in tokens(labels.get(doc, "")) if len(word) > 1} - named for doc in own}
        shared = set.intersection(*words.values())
        matched = {doc: len({_edition_forms(word) for word in words[doc] - shared if _edition_match(word, asked)})
                   for doc in own}
        most = max(matched.values())
        editions = [doc for doc in own if most and matched[doc] == most]
        if 1 < len(own) and editions and len(editions) < len(own):
            groups += [frozenset([doc]) for doc in editions]
        else:
            groups.append(frozenset(own))
    return list(dict.fromkeys(groups))


def named_first(ranking: list[tuple[Evidence, float]], groups: list[frozenset[str]],
                slots: int | None = None, depth: int | None = None) -> list[tuple[Evidence, float]]:
    """Move up to ``slots`` ranked pages of the named groups to the front, taking turns between groups.

    Each turn takes every group's best remaining page, in ranking order. Only pages already in the
    ranking move, and only from its first ``depth`` places (None: any place); the other pages keep their
    order after them, so nothing is dropped. The places never exceed ``slots``, however many groups there are.
    """
    slots = NAMED_SLOTS if slots is None else slots
    queues = [[i for i, (row, _) in enumerate(ranking[:depth]) if row.document_id in group] for group in groups]
    chosen = []
    while len(chosen) < slots and any(queues):
        heads = sorted({queue[0] for queue in queues if queue})
        for index in heads[:slots - len(chosen)]:
            chosen.append(index)
        taken = set(chosen)
        queues = [[i for i in queue if i not in taken] for queue in queues]
    taken = set(chosen)
    return [ranking[i] for i in chosen] + [pair for i, pair in enumerate(ranking) if i not in taken]


def page_bm25(candidates: list[Evidence], question: str, limit: int) -> list[tuple[Evidence, float]]:
    """The page BM25 of ``candidates``: from word counts kept between questions (``term_index``), the same pages,
    scores and order as ``page_bm25_direct``."""
    from .term_index import current_index  # term_index imports this module
    return current_index().page_bm25(candidates, question, limit)


def page_bm25_direct(candidates: list[Evidence], question: str, limit: int) -> list[tuple[Evidence, float]]:
    """The page BM25 made from the candidates' text on every call (as before 2026-12-09)."""
    counts = [Counter(page_tokens(row.text)) for row in candidates]
    if not any(sum(bag.values()) for bag in counts):
        return []
    weights = score_terms(question)
    totals = _bm25(counts, weights)
    for weight, field in ((TITLE_WEIGHT, title_text), (HEADER_WEIGHT, header_text)):
        if weight:
            extra = _bm25([Counter(page_tokens(field(row))) for row in candidates], weights)
            totals = [total + weight * score for total, score in zip(totals, extra, strict=True)]
    ranked = [(row, score) for row, score in zip(candidates, totals, strict=True) if score > 0]
    return sorted(ranked, key=lambda pair: (-pair[1], pair[0].document_id,
                                            pair[0].locator.number, pair[0].evidence_id))[:limit]
