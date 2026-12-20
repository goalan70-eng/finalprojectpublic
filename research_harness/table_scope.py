"""Local section headings are ranking and review hints, never evidence of a cell value."""
import re

from .cross_check_scope import local_scope
from .reading_tables import fragmented_series, mentions_label


_LABEL = re.compile(r"^(?:(?:집계|대상)\s*)?(?:지역|권역|범위|지사|지역명|region|area|scope)\s*[:：|]\s*"
                    r"([가-힣A-Za-z][가-힣A-Za-z·-]{1,20})\s*$", re.I)
_BAND = re.compile(r"(?:^|\])\s*[◆◈◇【〈]\s*([가-힣A-Za-z·-]{2,20})\s*[◆◈◇】〉]\s*$")
_VERTICAL = re.compile(r"(?:^|\s)([가-힣])\1?$")
_PAGE = re.compile(r"\d+\s*(?:쪽|페이지)|\b(?:p\.|page)\s*\d+|\b(?:표|table)\s*\d+", re.I)
_PARTICLE = re.compile(r"(?:에서|으로|의|과|와|이|가|은|는|을|를|도|만|랑)$")


def heading(text):
    """Read explicit headers and stacked margin labels, not mentions in body paragraphs."""
    stack = []
    isolated = 0
    for line in text[:500].splitlines()[:5]:
        line = line.strip()
        if match := _LABEL.fullmatch(line) or _BAND.search(line):
            return match[1]
        if match := _VERTICAL.search(line):
            if isolated >= 2 and match.start() != 0:
                break  # Do not append a trailing one-syllable word from the prose below a margin.
            stack.append(match[1])
            isolated += match.start() == 0
        elif stack:
            break
    return "".join(stack) if isolated and len(stack) >= 2 else ""


def prioritize(question, ranked, shelf):
    """Swap only competing, already-ranked pages in the same report with a shared topic."""
    if _PAGE.search(question):
        return ranked
    groups = {}
    for pos, (doc, number) in enumerate(ranked):
        row = shelf.pages.get(doc, {}).get(number)
        if row and (label := heading(row.text)):
            groups.setdefault(doc, []).append((pos, label, row.text.casefold()))
    result = list(ranked)
    for pages in groups.values():
        targets = {label for _, label, _ in pages if mentions_label(question, label)}
        if len(targets) != 1 or pages[0][1] in targets:
            continue
        words = {_PARTICLE.sub("", w) for w in re.findall(r"[가-힣a-z]{2,}", question.casefold())}
        topics = {w for w in words if len(w) >= 2 and w in pages[0][2]}
        candidates = [(pos, sum(w in text for w in topics)) for pos, label, text in pages if label in targets]
        best, overlap = max(candidates, key=lambda pair: pair[1])
        if overlap:
            first = pages[0][0]
            result[first], result[best] = result[best], result[first]
    return result


_REPORT_DATE = re.compile(r"(?<!\d)(?:19|20)\d{2}(?:년)?(?:[. _/-]*(?:[1-4]\s*(?:분기|Q)|Q[1-4]))?(?!\d)", re.I)


def _edition_difference(question, result, shelf, plan):
    """Offer both full tables when a cited row changed between releases of the same report."""
    from .cross_check_text import extract_periods, metrics, period_text
    from .fact_tables import comparison_rows

    if (len(plan.selected) < 2 or plan.requested_reports or
            re.search(r"당시|최초|발표\s*(?:시점|기준)|자료만|보고서만|누적|전망|예측|추정", question)):
        return None
    periods = extract_periods(period_text(question))
    wanted = metrics(question)
    if not wanted or len(periods.years) != 1 or len(periods.quarters) > 1 or periods.halves:
        return None
    period = next(iter(periods.years)), next(iter(periods.quarters), "")
    tables = {}
    for key, row in shelf.read.items():
        if (row.document_id not in plan.selected or key in getattr(shelf, "derived_text", ())
                or not row.text or shelf.delivered.get(key) != row.text):
            continue
        title = shelf.labels.get(row.document_id) or ""
        dates = _REPORT_DATE.findall(title)
        series = _REPORT_DATE.sub(" ", title).strip(" ._-").casefold()
        if len(dates) != 1 or not series:
            continue
        # Two spellings of one release are not two periods. Keep annual and
        # quarterly series apart even when the remaining title is identical.
        issue = extract_periods(period_text(dates[0]))
        if len(issue.years) != 1 or len(issue.quarters) > 1:
            continue
        for metric, context, value, line in comparison_rows(row.text, period, wanted):
            series_key = (series, bool(issue.quarters))
            tables.setdefault((series_key, metric, context), []).append((row, issue, value, line))
    for (_, metric, _), cells in tables.items():
        for row, issue, value, line in cells:
            cited = next((q for q in result.quotes if q.get("evidence_id") == row.evidence_id
                          and line in q["text"]), None)
            if not cited:
                continue
            others = [r for r, date, amount, _ in cells if date != issue and r.version != row.version
                      and r.document_id != row.document_id and amount != value]
            if others:
                plan.review_tables = tuple(dict.fromkeys(r.evidence_id for r in (row, *others)))
                return dict(kind="table_scope", ref=cited["ref"],
                            note=f"같은 기간의 {metric} 수치가 발표 자료마다 다릅니다. 두 표와 주석을 확인해 주세요.")
    return None


def review(question, result, shelf, plan=None):
    """Invite inspection when a numeric citation belongs to a differently labelled section."""
    if not re.search(r"\d", result.summary):
        return None
    for quote in result.quotes:
        if fragmented_series(quote["text"]):
            return dict(kind="table_scope", ref=quote["ref"],
                        note="숫자가 여러 줄에 흩어져 있어 항목과 값이 어긋날 수 있습니다. 해당 쪽에서 직접 확인해 주세요.")
    if _PAGE.search(question):
        return None
    if plan and (issue := _edition_difference(question, result, shelf, plan)):
        return issue
    labels = {q["ref"]: heading(shelf.delivered.get(q.get("evidence_id"), "")) for q in result.quotes}
    labels = {ref: name for ref, name in labels.items() if name}
    if not labels or any(mentions_label(question, name) for name in labels.values()):
        return None
    target = local_scope(question)
    if target == "":
        # A bare noun ending in 권 can also name a product. Require a matching kind of heading
        # and never infer a place from an item that appears in the table row itself.
        groups = set(re.findall(r"(?<!\w)(전국|전사|[가-힣]{2,}권)(?:의|은|는|에서)?(?!\w)", question))
        if len(groups) == 1:
            target = groups.pop()
            if target.endswith("권") and not any(name.endswith("권") or local_scope(name) for name in labels.values()):
                return None
    if (not target or " · " in target or any(mentions_label(q["text"], target) for q in result.quotes)
            or not mentions_label(result.summary, target)):
        return None
    ref, label = next(iter(labels.items()))
    if target == local_scope(label):
        return None
    return dict(kind="table_scope", ref=ref,
                note=f"질문은 ‘{target}’ 기준이고 인용한 쪽에는 ‘{label}’ 표시가 있습니다. 표의 집계 범위를 확인해 주세요.")
