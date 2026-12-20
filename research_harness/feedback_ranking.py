"""Private retrieval hints. Prior answers, vote counts and feedback text never enter a prompt."""
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
from numbers import Real
import json
import math
import re
import unicodedata

_current = ContextVar("feedback_ranking", default=None)
_PROTECTED = re.compile(r"정정|수정\s*공시|재작성|상충|반대|오류|재공시|correction|erratum|restated|revised|contradict", re.I)
_RELATIVE = re.compile(r"현재|최신|최근|이번|지난|작년|올해|내년|직전|위의|그\s*(?:회사|자료|문서|보고서)|\b(?:latest|current)\b", re.I)


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def query_key(question):
    """Use exact question text outside the narrowly supported financial wording variants."""
    from .essential_checks import extract_known_entities, extract_question_slots
    question = unicodedata.normalize("NFKC", question).strip().casefold()
    exact = " ".join(question.split()).rstrip("?.!？").rstrip()
    if not exact or _RELATIVE.search(question) or re.match(
            r"^(?:그럼|그러면|앞서|그중|첫\s*번째|두\s*번째|이\s*자료|같은\s*조건)", exact):
        return None
    if "전년" in exact:
        # "전년 대비" has a fixed meaning only when a base year is given.
        if not re.search(r"(?<!\d)(?:19|20)\d{2}(?!\d)|\bfy\s*['’]?\d{2}\b", exact):
            return None
        return digest(["source-v2", "exact", exact])
    slots = extract_question_slots(question)
    periods = slots.periods
    if (len(slots.companies) + len(slots.regions) < 1 or len(slots.companies) > 1
            or len(slots.regions) > 1 or len(slots.metrics) != 1 or len(periods.years) != 1
            or len(periods.quarters) + len(periods.halves) > 1):
        return digest(["source-v2", "exact", exact])
    # Ignore formulaic endings and the position of an explicit year. Preserve unrecognized qualifiers.
    subject = re.sub(r"[?.!？\s]+$", "", question)
    subject = re.sub(r"\s*(?:알려\s*주(?:세요|실래요)|알려\s*줘|얼마(?:야|인가요|입니까)|보여\s*줘)$", "", subject).strip()
    subject = re.sub(r"(?:은|는|을|를)$", "", subject)
    # The year is already in periods. Keep fiscal years, dates and year ranges distinct.
    subject = re.sub(r"(?<!\S)(?:19|20)\d{2}년(?:도)?(?=\s|$)", " ", subject)

    def possessive(match):
        name = match.group(1)
        return name if extract_known_entities(name) & (slots.companies | slots.regions) else match.group()

    subject = re.sub(r"(?<!\S)(\w+)의(?=\s)", possessive, subject)
    return digest(["source-v2", sorted(slots.companies), sorted(slots.regions), slots.metrics,
                   sorted(periods.all_tokens), slots.period_grain, slots.basis,
                   slots.actual_vs_forecast, " ".join(subject.split())])


def _document_key(row):
    return digest([row.document_id, row.version])


def page_key(row):
    # Retain the persisted v2 identifier, and only compare complete keys.
    return _document_key(row) + "." + digest([row.evidence_id, row.locator.number])


@contextmanager
def ranking(policy):
    token = _current.set(policy)
    try:
        yield
    finally:
        _current.reset(token)


def source_weights(rows, preferred, demoted):
    """Only the rated citation locations receive a weight, even within the same report."""
    weights = {}
    for key, row in rows.items():
        location = page_key(row)
        weights[key] = 1.2 if location in preferred else .8 if location in demoted else 1.
    return weights


def _exchangeable(first, second, scores, rows, weights, crossing):
    high, low = rows[first], rows[second]
    if (high.document_id == low.document_id and high.version != low.version
            or _PROTECTED.search(high.text) or _PROTECTED.search(low.text)):
        return False
    if crossing and re.search(r"\d", high.text):
        return False  # Keep an existing numerical counterexample in view.
    a, b = scores.get(first), scores.get(second)
    return (isinstance(a, Real) and isinstance(b, Real)
            and math.isfinite(a) and math.isfinite(b) and min(a, b) > 0
            and b * weights[second] > a * weights[first])


def adjust_order(ranked, scores, rows, weights, *, protected=(), limit=6, validate=None):
    """Prefer closer matches to the vote. Do not add evidence, alter raw scores or filter a source."""
    if len(ranked) < 2 or limit < 1:
        return ranked
    pinned = set(protected)
    original = {key: i for i, key in enumerate(ranked)}
    order = list(ranked)
    # Bounded adjacent moves, including at the last visible position. Every candidate
    # retains its original rank within two places, or one within the same document.
    for _ in range(2):
        for i in range(min(len(order) - 1, limit + 1)):
            a, b = order[i:i+2]
            if a in pinned or b in pinned or a not in rows or b not in rows or weights[a] >= weights[b]:
                continue
            distance = 1 if rows[a].document_id == rows[b].document_id else 2
            if i + 1 - original[a] > distance or original[b] - i > distance:
                continue
            if not _exchangeable(a, b, scores, rows, weights, i + 1 == limit):
                continue
            order[i:i+2] = [b, a]
    if order[:limit] == ranked[:limit]:
        return ranked
    if validate and not validate(order):
        # An essential slot cannot be displaced. Retain safe changes inside the original set.
        if set(order[:limit]) != set(ranked[:limit]):
            prefix = adjust_order(ranked[:limit], scores, rows, weights, protected=pinned, limit=limit)
            order = list(prefix) + list(ranked[limit:])
            if order != ranked and validate(order):
                return order
        return ranked
    return order


def compare(ranked, scores, rows, *, limit, protected=(), validate=None):
    policy = _current.get()
    if not policy or not (policy.hints or policy.demoted):
        return ranked
    weights = source_weights(rows, policy.hints, policy.demoted)
    if all(weight == 1.0 for weight in weights.values()):
        return ranked
    proposed = adjust_order(ranked, scores, rows, weights, limit=limit, protected=protected, validate=validate)
    return policy.choose(ranked, proposed, limit)


def reorder_hits(hits, limit, backup=()):
    """Rank only authorized hits. Keep the server's original score attached to its source."""
    policy = _current.get()
    if not policy or not (policy.hints or policy.demoted) or len(hits) < 2:
        return hits
    pool = hits[:limit+2]
    keys = list(range(len(pool)))
    pinned = {row.evidence_id for row, _ in backup}
    order = compare(keys, {i: pair[1] for i, pair in enumerate(pool)},
                    {i: pair[0] for i, pair in enumerate(pool)}, limit=limit,
                    protected={i for i, (row, _) in enumerate(pool) if row.evidence_id in pinned})
    return hits if order is keys else [hits[i] for i in order] + hits[len(pool):]


def compare_guest(chosen, ranked, scores, candidates, limit, secure):
    """Preserve required comparison slots and representation of already selected documents."""
    policy = _current.get()
    if not policy or not (policy.hints or policy.demoted) or not chosen:
        return chosen
    from itertools import islice
    selected = set(chosen)
    extra = islice((k for k in ranked if k not in selected), 2)
    pool = [*chosen, *extra] if len(chosen) == limit else list(chosen)
    keys = set(pool)
    rows = {(row.document_id, row.locator.number): row for row in candidates
            if (row.document_id, row.locator.number) in keys}

    def safe(proposal):
        delivery = proposal[:limit]
        if not {k[0] for k in chosen} <= {k[0] for k in delivery}:
            return False
        checked = list(delivery)
        secure(checked)
        return checked == delivery

    result = compare(pool, scores, rows, limit=limit, validate=safe)
    return chosen if result is pool else result[:limit]
