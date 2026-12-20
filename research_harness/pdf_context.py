"""Resolve explicit table references within one PDF's original bytes."""

from collections import Counter, defaultdict
import re

# The separator distinguishes an address from a numbered title or narrative.
_ADDRESS = re.compile(
    r"^(?:table\s+|표\s*)([a-z]?\d+[a-z]?)\s*\|\s*"
    r"(entity|region|metric|period|basis|fiscal year end|unit|default unit|status|scenario|scope|"
    r"기업|지역|지표|기간|기간 기준|회계연도 마감일|단위|기본 단위|분류|시나리오|집계 범위)\s*:\s*(\S.*)$", re.I,
)
_TITLE = re.compile(r"^(?:table\s+|표\s*)([a-z]?\d+[a-z]?)\s*[.:–—]\s*\S", re.I)
_FIELDS = {"기업": "entity", "지역": "region", "지표": "metric", "기간": "period", "기간 기준": "basis",
           "회계연도 마감일": "fiscal year end", "단위": "unit", "기본 단위": "default unit",
           "분류": "status", "시나리오": "scenario", "집계 범위": "scope"}


def table_title(text):
    """Return the literal numbered-table identity; never infer it from order."""
    match = _TITLE.match(" ".join(text.split()))
    return match[1].casefold() if match else None


def _proofs(page, get_rendered, visible_page, number):
    """Isolate the optional geometry pass from text-layer registration."""
    if (page.rotation or page.bbox != (0, 0, page.width, page.height)
            or len(page.chars) > 20000 or len(page.edges) > 1500):
        return []
    other_tables = tuple(table.bbox for table in page.find_tables())
    rendered = get_rendered()[number - 1]
    try:
        if any(abs(a - b) > .01 for a, b in zip(rendered.get_size(), (page.width, page.height))):
            return []
        seen = visible_page(page, rendered)
    finally:
        rendered.close()
    records = []
    for line in page.extract_text_lines(return_chars=False):
        raw = " ".join(line["text"].split())
        if not (match := _ADDRESS.fullmatch(raw)):
            continue
        title, field, text = match.groups()
        label = _FIELDS.get(field.casefold(), field.casefold())
        box = tuple(line[key] for key in ("x0", "top", "x1", "bottom"))
        overlaps = any(max(box[0], bounds[0]) < min(box[2], bounds[2])
                       and max(box[1], bounds[1]) < min(box[3], bounds[3]) for bounds in other_tables)
        proof = seen.verify(box, raw) if not overlaps else None
        records.append((title.casefold(), dict(
            label=label, text=text, raw=raw, page=number, bbox=box, glyph_bbox=proof,
            placement="named table declaration", scope={"kind": "table", "reference": title.casefold()},
            relationship="explicit_table_reference",
            verification="STRUCTURALLY_INHERITED" if proof else "UNRESOLVED",
        )))
    return records


def collect_context(pdf, texts, get_rendered, visible_page):
    """Collect explicit source references and preserve failed proofs as blockers."""
    title_counts = Counter()
    declarations = defaultdict(list)
    for number, text in enumerate(texts, 1):
        raw_lines = [" ".join(line.split()) for line in text.splitlines()]
        title_counts.update(title for line in raw_lines if (title := table_title(line)))
        detected = Counter(line for line in raw_lines if _ADDRESS.fullmatch(line))
        if not detected:
            continue
        page = pdf.pages[number - 1]
        try:
            proved = _proofs(page, get_rendered, visible_page, number)
        except Exception:
            # The named scopes stay unresolved. Existing text is still registered.
            proved = []
        finally:
            page.close()
        for title, item in proved:
            declarations[title].append(item)
            detected[item["raw"]] -= 1
        for raw, count in detected.items():
            if count > 0:
                title = _ADDRESS.fullmatch(raw)[1].casefold()
                declarations[title].append(dict(page=number, raw=raw, verification="UNRESOLVED"))
    return (title_counts, declarations) if declarations else None
