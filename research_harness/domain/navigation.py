"""Query-time navigation over authorized D6 records.

Ranks and physical matches are navigation hints. No observation enters the
verified fact ledger, answer selection or the evidence packet.
"""
from collections import defaultdict
from dataclasses import dataclass
from functools import cache
from math import log1p
import re
from time import perf_counter
import unicodedata

from ..retrieval import lexical, tokens
from ..source_observations import NATIVE_KEY
from ..storage import Evidence
from . import displayed_value, registry

LIMIT = 5
CELLS = 10
STOP = frozenset("""보고서 문서 자료 분석 현황 참고 원문 원래 근거
    어디 어디서 관련 여러 각각 찾아 찾고 보고 알려 보여 주세요 줘 있는 확인 설명 해주세요
    표 차트 그래프 추이 기준 대한 통해 함께 내용 발표 부분 숫자 수치 값 무엇 어떤 어떻게
    비교 실적 전망 경우 해당 양쪽 기사 정리 올해 지난해 전년 요약 이게
    the and for with from report results table chart actual forecast slide figure of in to a""".split())
PARTICLE = re.compile(r"(?:에서는|으로는|에게서|에서도|으로|에서|까지|부터|에는|이나|하고|이랑|의|은|는|이|가|을|를|과|와|에|로|도)$")
YEAR = re.compile(r"(?:19|20|21)\d\d")
QUARTER = re.compile(r"(?i)(?<![a-z0-9])(?:([1-4])\s*분기|q\s*([1-4]))(?![a-z0-9])")
YEAR_PREFIX = re.compile(r"(?i)(?<![a-z0-9])(?:fy|cy)\s*((?:19|20|21)\d\d)(?!\d)")
YEAR_SUFFIX = re.compile(r"(?<!\d)((?:19|20|21)\d\d)년")
HEADER_YEAR_SUFFIX = re.compile(r"\b((?:19|20|21)\d\d)[ef]\b", re.IGNORECASE)


@dataclass
class Discovery:
    ranks: dict[str, list[Evidence]]
    cells: list[tuple[Evidence, dict]]
    timings_ms: dict[str, float]


def _words(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    text = YEAR_PREFIX.sub(r" fy \1 ", text)
    text = YEAR_SUFFIX.sub(r" \1 ", text)
    text = QUARTER.sub(lambda m: " q" + (m[1] or m[2]) + " ", text)
    result = set()
    for term in tokens(text):
        if term.isdecimal() and not YEAR.fullmatch(term):
            continue
        reduced = PARTICLE.sub("", term) if re.fullmatch(r"[가-힣]{3,}", term) else term
        for word in (term, reduced):
            if len(word) >= 2 and word not in STOP:
                result.add(word)
    return frozenset(result)


def _period(word):
    return bool(YEAR.fullmatch(word) or re.fullmatch(r"q[1-4]", word) or word in {"fy", "cy"})


def _text(value):
    return value if isinstance(value, str) else ""


def _titles(row):
    native = row.native or {}
    yield _text(native.get("heading"))
    # Ordinary page/section text may carry its heading on the first few lines.
    for line in row.text.splitlines()[:4]:
        if 3 <= len(line.strip()) <= 100:
            yield line
    for key in ("items", "pptx_artifacts", "pdf_tables", "pdf_physical_tables", "structured_tables"):
        for item in native.get(key) or ():
            if isinstance(item, dict):
                yield _text(item.get("title") or item.get("caption") or item.get("heading"))


def _place(row):
    return row.document_id, row.version, row.locator.kind, row.locator.number


def _order(row):
    return _place(row) + (row.evidence_id,)


def _diverse(ranked, limit):
    documents = {row.document_id for row in ranked}
    cap = 2 if len(documents) > 1 else limit
    counts = defaultdict(int)
    used = set()
    output = []
    for row in ranked:
        key = _place(row)
        if counts[row.document_id] >= cap or key in used:
            continue
        counts[row.document_id] += 1
        used.add(key)
        output.append(row)
        if len(output) == limit:
            break
    return output


def _classifications(text):
    words = set(tokens(text))
    status = set()
    if words & {"actual", "actuals", "실적", "실적값", "확정", "확정치"}:
        status.add("actual")
    if words & {"forecast", "forecasts", "projected", "전망", "전망치", "예측"}:
        status.add("forecast")
    return status


def _axis_score(question, row, header, *, allow_prior):
    left, right = question & row, question & header
    distinct = {word for word in left | right if not _period(word)}
    if not left or not right or not distinct or len(left | right) < 2:
        return 0
    asked_years = {word for word in question if YEAR.fullmatch(word)}
    labeled_years = {word for word in row | header if YEAR.fullmatch(word)}
    if asked_years and labeled_years and not asked_years & labeled_years and not allow_prior:
        return 0
    return 2 * len(distinct) + len(left) + len(right)


def _label_tokens(path, words):
    return words(" / ".join(map(_text, path)))


def _header_tokens(text, words):
    # A marked year can locate a column without interpreting its status.
    return words(text) | set(HEADER_YEAR_SUFFIX.findall(unicodedata.normalize("NFKC", text)))


def analyze(allowed, question, labels):
    """A–D diagnostic ranks; caller supplies only authorized/current records."""
    started = perf_counter()
    base = lexical(allowed, question, len(allowed))
    lexical_done = perf_counter()
    base_scores = {row.evidence_id: score for row, score in base}
    local_words = cache(_words)
    header_words = cache(lambda text: _header_tokens(text, local_words))
    wanted = set(local_words(question))
    for aliases in registry.GEOGRAPHY_TERMS.values():
        # Whole labels and existing project vocabulary only. A bare 'us' is
        # ambiguous in English text, so do not promote it to a location match.
        variants = [local_words(term) for term in aliases if term.casefold() not in {"us", "u.s."}]
        if any(variant and variant <= wanted for variant in variants):
            wanted.update(word for variant in variants for word in variant)
    for metric in registry.match(question):
        for group in metric["question_terms"]:
            if any(registry.has(question, term) for term in group):
                wanted.update(word for term in group for word in local_words(term))
    strong = {word for word in wanted if not _period(word)}
    allow_prior = any(term in question for term in ("전년", "전분기", "동기", "이전"))
    document_scores = {}
    local_scores = {}
    scores = {}
    positions = defaultdict(list)
    for row in allowed:
        positions[_place(row)].append(row)
        if row.document_id not in document_scores:
            document_scores[row.document_id] = len(strong & local_words(labels.get(row.document_id, "")))
        nearby = local_words(" ".join(_titles(row)))
        location_hits = len(nearby & strong)
        local = log1p(base_scores.get(row.evidence_id, 0)) + 1.4 * location_hits
        title = document_scores[row.document_id]
        if local or title >= 2:
            local_scores[row.evidence_id] = local
            scores[row.evidence_id] = local + 0.65 * min(4, title)

    candidates = [row for row in allowed if row.evidence_id in scores]
    metadata = sorted(candidates, key=lambda row: (-scores[row.evidence_id], _order(row)))
    best_by_doc = defaultdict(float)
    for row in metadata:
        best_by_doc[row.document_id] = max(best_by_doc[row.document_id], local_scores[row.evidence_id])
    hierarchy = sorted(metadata, key=lambda row: (
        -(local_scores[row.evidence_id] + 0.45 * best_by_doc[row.document_id]
          + 0.65 * min(4, document_scores[row.document_id])), _order(row)))
    metadata_done = perf_counter()

    matches = []
    marked_matches = []
    requested_classes = _classifications(question)
    if strong:
        for place, rows in positions.items():
            indexed = [(row.native or {}).get(NATIVE_KEY) for row in rows]
            # Fast negative filter for D6 batches. Older native records fall
            # through to the existing display adapter for that physical place.
            if all(batch is not None for batch in indexed) and not any(
                cell.get("state") == "grounded" and _axis_score(
                    wanted, _label_tokens(cell.get("row_path", ()), local_words),
                    _label_tokens(cell.get("column_path", ()), header_words), allow_prior=allow_prior)
                for batch in indexed for cell in batch.get("cells", ())
            ):
                continue
            doc, _, kind, number = place
            for row, cell in displayed_value.discover(rows, doc, number, kind):
                row_words = local_words(cell["row_label"])
                rank = _axis_score(wanted, row_words, local_words(cell["header"]), allow_prior=allow_prior)
                marked_rank = rank or _axis_score(wanted, row_words, header_words(cell["header"]),
                                                  allow_prior=allow_prior)
                labeled_classes = _classifications(cell["row_label"] + " " + cell["header"])
                if marked_rank and (not requested_classes or not labeled_classes or requested_classes & labeled_classes):
                    target = {key: cell[key] for key in ("source_cell_id", "table", "row", "column",
                                                        "shape", "series", "category", "row_label") if key in cell}
                    target["column_header"] = cell["header"]
                    (matches if rank else marked_matches).append((marked_rank, row, target))
    for lane in (matches, marked_matches):
        lane.sort(key=lambda match: (-match[0], -scores.get(match[1].evidence_id, 0),
                                     _order(match[1]), match[2]["source_cell_id"]))
    # Marked-year matches can use spare slots without displacing established results.
    destination = _diverse([row for _, row, _ in matches] + hierarchy
                           + [row for _, row, _ in marked_matches], LIMIT)
    chosen = {_place(row) for row in destination}
    cells = []
    counts = defaultdict(int)
    for _, row, cell in [*matches, *marked_matches]:
        key = _place(row)
        if key in chosen and counts[key] < 4:
            cells.append((row, cell))
            counts[key] += 1
        if len(cells) == CELLS:
            break
    return Discovery(
        {"A": [row for row, _ in base[:LIMIT]], "B": metadata[:LIMIT],
         "C": _diverse(hierarchy, LIMIT), "D": destination}, cells,
        {"lexical": (lexical_done - started) * 1000, "metadata": (metadata_done - lexical_done) * 1000,
         "observations": (perf_counter() - metadata_done) * 1000})
