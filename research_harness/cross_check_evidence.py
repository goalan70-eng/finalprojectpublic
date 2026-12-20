"""Connect comparisons to verified, re-openable locations, before storing conversation history."""
from dataclasses import asdict, replace
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import re

from .cross_check import Claim, EvidenceRef, compare_claims
from .cross_check_tables import table_lines
from .cross_check_text import (
    compare_views, complete_prefix, metrics, numeric_claims, period_text, sentences, view_claims,
)
from .essential_checks import extract_question_slots
from .reading_text import flat, fold


def _ref(row, i, span, release=""):
    return EvidenceRef(i, row.document_id, row.version, row.evidence_id, row.locator.kind,
                       row.locator.number, span, release)


def _matches(item, row):
    return (row is not None and item.get("document_id") == row.document_id
            and item.get("version") == row.version and item.get("evidence_id") == row.evidence_id
            and item.get("locator", {}).get("number") == row.locator.number)


def _visible_rows(book, rows, plan):
    """Use full reads and up to two other ranked pages in the current permitted scope."""
    selected = set(getattr(plan, "selected", ()) or book.tag_of)
    allowed = {r.evidence_id:r for r in rows if r.document_id in selected
               and r.evidence_id not in getattr(book, "derived_text", ())}
    seen = set()
    for row in book.read.values():
        if row.evidence_id not in allowed or row.document_id not in book.tag_of:
            continue
        delivered = book.delivered.get(row.evidence_id, "")
        if not delivered or not row.text:
            continue
        seen.add(row.evidence_id)
        if delivered.startswith(row.text):
            yield row, row.text
        else:
            prefix = delivered.split("\n…(잘림)")[0]
            if row.text.startswith(prefix):
                yield row, complete_prefix(row.text, len(prefix))
    count = 0
    for ref, _ in getattr(plan, "essential_unread_hints", ()):
        row = book.row(ref)
        if not row or row.evidence_id not in allowed or row.evidence_id in seen or not row.text:
            continue
        seen.add(row.evidence_id)
        yield row, row.text
        count += 1
        if count == 2:
            break


def _new_quote(book, row, text):
    tag = book.tag_of[row.document_id]
    return dict(ref=f"{tag}:p{row.locator.number}", text=text, match="exact", source="program",
                evidence_id=row.evidence_id, document_id=row.document_id, version=row.version, label=book.title(tag),
                locator=dict(kind=row.locator.kind, number=row.locator.number,
                             printed_label=row.locator.printed_label))


def _overlaps(line, text, entries):
    # Some readers quote only a clause, others quote the end of a preceding sentence too.
    if text.count(line) != 1:
        return False
    start = text.index(line)
    for _, item in entries:
        quote = flat(item.get("text", ""))
        if not quote or text.count(quote) != 1:
            continue
        position = text.index(quote)
        if min(start + len(line), position + len(quote)) - max(start, position) >= 12:
            return True
    return False


def _passages(row, text, requested):
    yield from ((line, line, None) for line in sentences(text))
    yield from table_lines(row, text, requested)


def _collect(question, pages, entries, *, reader, allow_held=False):
    requested = metrics(question)
    query = period_text(question)
    qslots = extract_question_slots(query)
    asks_views = bool(re.search("원인|이유|전망|요인|견해|배경", question))
    claims, views = [], []
    cited = set()
    pending = {}
    for row, text in pages:
        if not text or len(pending) >= 24:
            continue
        available = [(i, e) for i, e in enumerate(entries, 1) if _matches(e, row)
                     and (not reader or e.get("match") in {"exact", "spacing"}
                          and not e.get("source"))]
        if not reader and not available:
            continue
        original = flat(row.text)
        for span, (line, statement, cell) in enumerate(_passages(row, text, requested)):
            if len(pending) >= 24:
                break
            if not re.search(r"\d|요인|때문|원인|전망|배경|영향", line):
                continue
            # A preview hit can never supply a claim. Re-bind to the complete stored sentence.
            normalized = period_text(statement)
            if not asks_views and not any(y in normalized for y in qslots.periods.years):
                continue
            snippet = flat(line)
            if snippet not in original:
                continue
            exact = next((i for i, e in available if snippet in flat(e.get("text", ""))), None)
            index = exact or (len(entries)+len(pending)+1 if reader else available[0][0])
            code = sha256(fold(snippet).encode()).hexdigest()[:24]
            ref = _ref(row, index, str(span), code)
            bound = numeric_claims(query, normalized, ref, qslots, requested)
            opinion = view_claims(question, line, ref) if asks_views and not cell else []
            if not bound and not opinion:
                continue
            if reader and not exact:
                pending[index] = (row, line)
            claims.extend(bound)
            views.extend(opinion)
            if not available:
                continue
            if not reader or exact:
                cited_part = True
            elif cell:
                # A shared title, header or neighbouring row does not cite this figure.
                cited_part = original.count(cell) == 1 and any(
                    cell in map(flat, e.get("text", "").splitlines()) for _, e in available)
            else:
                cited_part = _overlaps(snippet, original, available)
            if cited_part:
                cited.update(c.key for c in bound + opinion)
    # Never attach a tangential comparison between two pages the model did not cite.
    verified = tuple(c for c in claims if c.key in cited or allow_held)
    findings = [f for f in compare_claims(verified)
                if f.claims[0].key in cited or f.status == "conflict"]
    findings.extend(compare_views([c for c in views if c.key in cited]))
    return findings, pending, verified


def _partial(findings, partial):
    if not partial:
        return findings
    return [replace(f, status="insufficient") if f.status in {"agree", "single_origin", "corrected", "updated"}
            else f for f in findings]


def _safe_summary(claims, blocked):
    keep = {}
    for c in claims:
        if c.key in blocked or c.key in keep or c.approximate or c.local_scope is None or c.kind != "actual":
            continue
        desc = " ".join(filter(None, (c.subject, c.period+"년", c.basis, c.region, c.local_scope, c.metric)))
        keep[c.key] = f"{desc} {c.display}"
    return list(keep.values())[:6]


def _protect(question, body, findings, claims, reader):
    """Discard unsupported conclusions. Keep independent facts, never reuse a rejected calculation."""
    hard = {f.claims[0].key for f in findings if f.status in {"conflict", "uncertain"}}
    corrected = [f for f in findings if f.status == "corrected"]
    separate = [f for f in findings if f.status in ("different_basis", "updated", "different_view")]
    if not hard and not corrected and not separate:
        return
    blocked = {f.claims[0].key for f in findings if f.status not in {"agree", "single_origin"}}
    kept = _safe_summary(claims, blocked)
    for finding in corrected:
        if finding.claims[0].key not in hard:
            correction = next(c for c in finding.claims if c.replaces is not None)
            kept.append(f"{correction.subject} {correction.period}년 {correction.metric} 정정값 {correction.display}")
    messages = []
    asking_conflict = (reader and body["status"] == "answer"
                       and re.search(r"상충|충돌|불일치|엇갈리|disagree|contradict", question, re.I)
                       and not re.search(r"계산|산출|평균|합계|확정해", question)
                       and all(f.status != "uncertain" for f in findings))
    if hard:
        if asking_conflict:
            for finding in findings:
                if finding.status != "conflict":
                    continue
                label = finding.public()["topic"]
                versions = " / ".join(dict.fromkeys(c.display for c in finding.claims))
                messages.append(f"{label} 수치가 상충합니다. {versions} 중 한 값을 확정할 수 없습니다.")
        else:
            names = ", ".join(sorted({key[1] for key in hard}))
            if any(f.status == "conflict" for f in findings):
                messages.append(f"{names} 값이 달라 하나로 확정할 수 없습니다. 아래 근거 비교에서 원문을 확인하세요.")
            else:
                messages.append(f"{names} 수치를 확정하려면 아래 근거 비교에서 원문을 더 확인해야 합니다.")
    if separate:
        for f in separate[:3]:
            first = f.claims[0]
            if first.key in hard:
                continue
            topic = " ".join(filter(None, (first.subject, first.period+"년" if first.period else "", first.metric)))
            if f.status == "updated":
                editions = ", ".join(dict.fromkeys(f"{c.published_at} 발표 {c.display}" for c in f.claims))
                messages.append(f"{topic} 전망은 발표 시점에 따라 달라졌습니다. {editions}")
            elif f.status == "different_view":
                messages.append(f"{topic}에 대해 자료마다 다른 전망을 제시합니다.")
            else:
                messages.append(f"{topic}의 비교 기준이 다릅니다. 아래에서 자료별 조건과 값을 확인하세요.")
    lines = kept + messages
    if reader:
        if body["status"] == "hold":
            return
        if hard and not asking_conflict:
            body["status"] = "partial" if kept else "hold"
        elif separate and body.get("calculated"):
            body["status"] = "partial"
        body.update(summary="\n".join(lines), written_by="program", calculated=False)
    else:
        if body["status"] == "insufficient":
            return
        if hard:
            body["status"] = "partial" if kept else "insufficient"
            body["limitations"].append({"status": "conflict", "note": messages[0]})
        body.update(summary=lines, narrative=None, narrative_status="not_generated", calculations=[],
                    explanations=[], comparison=None)


def check_reading(question, body, book, rows, *, plan=None, partial=False):
    held = body.get("status") == "hold"
    if (body.get("status") not in ("answer", "partial", "hold") or not (body.get("quotes") or held)
            or body.get("visual_read") or not (metrics(question) or re.search("원인|이유|전망|요인|견해|배경", question))):
        return
    entries = body["quotes"]
    pages = _visible_rows(book, rows, plan)
    findings, pending, claims = _collect(question, pages, entries, reader=True, allow_held=held)
    if not findings:
        return
    findings = _partial(findings, partial)
    if held and any(f.status == "conflict" for f in findings):
        body.update(summary="같은 항목에 서로 다른 값이 있어 확정을 보류했습니다. 두 원문을 확인하세요.",
                    written_by="program", calculated=False)
    used = {c.evidence.index for f in findings for c in f.claims}
    # Check even the non-voted, model-omitted pages again and retain them for later revocation.
    needed = {i:pair for i, pair in pending.items() if i in used}
    if needed:
        book.recheck(tuple(row for row, _ in needed.values()))
    indices = {}
    for i, (row, line) in needed.items():
        book.depends[row.evidence_id] = row
        entries.append(_new_quote(book, row, line))
        indices[i] = len(entries)
    public = [f.public() for f in findings]
    for item in public:
        for side in item["sides"]:
            side["source_refs"] = [indices.get(i, i) for i in side["source_refs"]]
    body["cross_check"] = public
    if getattr(plan, "luna_assist", False) and not any(
            f.status in ("conflict", "corrected") for f in findings):
        # Keep ambiguous comparisons visible without replacing the reader's explanation.
        return
    _protect(question, body, findings, [c for c in claims if c.evidence.index in used or c.evidence.index not in pending], True)


def _table_claims(facts, sources, rows):
    """Use the existing typed-cell parser and its exact source marker, including native locators."""
    indices = {s.get("marker"):i for i, s in enumerate(sources, 1)}
    for fact in facts:
        i = indices.get(fact.get("marker"))
        row = rows.get(fact.get("evidence_id"))
        if not i or not _matches(sources[i-1], row) or not _matches(fact, row):
            continue
        if fact.get("fact_id") != sources[i-1].get("fact_id"):
            continue
        try:
            value = Decimal(str(fact["canonical_value"]))
        except (InvalidOperation, KeyError):
            continue
        if not value.is_finite():
            continue
        ref = _ref(row, i, str(fact.get("source_cell_id") or fact.get("fact_id")))
        unit = fact.get("display_unit") or fact.get("raw_unit") or fact.get("unit")
        yield Claim(fact.get("entity") or "", fact.get("label") or fact.get("metric_id"),
                    str(fact.get("period") or ""), fact.get("unit"), value, ref,
                    f"{fact.get('value')} {unit}", basis=" ".join(str(fact[k]) for k in
                    ("period_class", "fiscal_year_end", "qualifier") if fact.get(k)),
                    region=fact.get("region") or "", scenario=fact.get("scenario") or "",
                    kind=fact.get("status") or "unknown")


def _other_sources(question, entries, ranked, reopen, labels):
    """Re-open two authorized originals at most. Search previews and snippets never serve as claims."""
    if not reopen or not re.search(r"비교|대조|교차|일치|상충|정정|차이|compare|conflict|disagree", question, re.I):
        return []
    known = {s["document_id"] for s in entries}
    proposed = []
    requested = metrics(question)
    for row, _ in ranked:
        if row.document_id in known or not requested & metrics(row.text[:12000]):
            continue
        checked = reopen(row)
        known.add(checked.document_id)
        proposed.append(dict(document_id=checked.document_id, version=checked.version,
                             evidence_id=checked.evidence_id, locator=asdict(checked.locator),
                             label=labels.get(checked.document_id, checked.document_id), found_by="cross_check",
                             marker=f"CC{len(proposed)+1}", excerpt=""))
        if len(proposed) == 2:
            break
    return proposed


def check_answer(question, body, rows, *, partial=False, ranked=(), reopen=None, labels=None):
    sources = body.get("sources", ())
    groups = [c["values"] for c in body.get("conflicts", ()) if c.get("values")]
    groups.append(body.get("facts") or [])
    findings = []
    for group in groups:
        findings.extend(compare_claims(tuple(_table_claims(group, sources, rows))))
    if findings:
        body["cross_check"] = [f.public() for f in _partial(findings, partial)]
        return  # The typed engine already withholds unresolved cells and their dependent operations.
    if (not question or any(groups) or body.get("operations") or body.get("conflicts")
            or body.get("question_contract") == "document_discovery" or not metrics(question)):
        return
    additions = _other_sources(question, sources, ranked, reopen, labels or {})
    entries = [*sources, *additions]
    if len(entries) < 2:
        return
    cited = dict.fromkeys(s.get("evidence_id") for s in entries)
    pages = [(rows[key], rows[key].text) for key in cited if key in rows]
    findings, _, claims = _collect(question, pages, entries, reader=False)
    if not findings:
        return
    findings = _partial(findings, partial)
    indices = {}
    for group in findings:
        for c in group.claims:
            i = c.evidence.index
            if i <= len(entries)-len(additions) or i in indices:
                continue
            # Keep the actual bound passage next to each program-added citation.
            source = entries[i-1]
            row = rows[source["evidence_id"]]
            line = list(_passages(row, row.text, metrics(question)))[int(c.evidence.span_or_cell)][0]
            sources.append(dict(source, excerpt=line))
            indices[i] = len(sources)
    body["cross_check"] = [f.public() for f in findings]
    for item in body["cross_check"]:
        for side in item["sides"]:
            side["source_refs"] = [indices.get(i, i) for i in side["source_refs"]]
    _protect(question, body, findings, [c for c in claims if c.evidence.index <= len(entries)-len(additions)], False)
