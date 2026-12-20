"""Short, source-derived explanations for unresolvable single-document lookups."""
import re

from . import annual_comparison, guest_figures
from .reading_quotes import checked_quote
from .reading_text import MIN_QUOTE, fold, squash
from .source_observations import NATIVE_KEY


_SENTENCES = re.compile(r"(?<=[.!?])\s+|[\n;]+")
_CORRECTION = re.compile(r"정정|바로잡|수정\s*공시|\b(?:erratum|correction|revised|replaces|supersedes)\b", re.I)
_COUNT = {
    "건": r"건수|몇\s*건|건으로",
    "대": r"차량|대수|몇\s*대|vehicles?",
    "명": r"인원|인구|몇\s*명|people",
}


def _statements(shelf):
    """No retrieval here. Never build a quote from a preview or the unread tail of a page."""
    for row in shelf.read.values():
        if not row.text or not shelf.delivered.get(row.evidence_id, "").startswith(row.text):
            continue
        ref = f"{shelf.tag_of[row.document_id]}:p{row.locator.number}"
        for line in _SENTENCES.split(row.text):
            line = line.strip()
            if MIN_QUOTE <= len(squash(line)) and len(line) <= 400:
                yield {"ref": ref, "text": line}


def _conflict(statements, question, year, metric):
    """Require the same dated assertion apart from one measured value, including the unit."""
    groups = {}
    for quote in statements:
        text = fold(quote["text"]).rstrip(".")
        mentions = guest_figures.mentions(text)
        if len(mentions) != 1:
            continue
        start, end, (unit, value) = mentions[0]
        context = text[:start] + " " + text[end:]
        if re.findall(r"(?<!\d)(?:19|20)\d{2}(?!\d)", context) != [str(year)]:
            continue
        if metric:
            if annual_comparison.metrics(text) != {metric}:
                continue
        elif unit not in _COUNT or not re.search(_COUNT[unit], question, re.I):
            continue
        key = (" ".join(context.casefold().split()), unit)
        display = text[start:end]
        if unit in ("대", "명") and re.fullmatch(r"[\d,.]+\s+(?:vehicles?|people)", display, re.I):
            display = f"{value:,f}{unit}"
        groups.setdefault(key, {}).setdefault(value, (display, quote))
    # If a second subject could also satisfy the requested year and unit,
    # do not generalise one pair of conflicting records to the whole page.
    if len(groups) != 1:
        return None
    values, = groups.values()
    if len(values) != 2:
        return None
    (left, a), (right, b) = values.values()
    return ("clarify", f"같은 항목의 기록이 서로 다릅니다({left}, {right}). 하나로 확정할 수 없습니다. "
            "어느 기록을 기준으로 볼까요?", [a, b])


def _undisclosed(statements, year, metric):
    label = annual_comparison._METRICS[metric]
    absent = rf"(?:{label})(?:은|는|을|를)?\s*(?:아직\s*)?(?:미공시(?:입니다|다)?|공시하지 않았(?:다|습니다))"
    for index, quote in enumerate(statements):
        line = quote["text"].rstrip(".")
        if annual_comparison.metrics(line) != {metric}:
            continue
        if index and re.fullmatch(rf"해당\s*연도\s*{absent}", line):
            previous = statements[index-1]
            lead = previous["text"]
            if (previous["ref"] != quote["ref"] or not re.match(rf"{year}년\s", lead)
                    or re.findall(r"(?<!\d)(?:19|20)\d{2}(?!\d)", lead) != [str(year)]
                    or not annual_comparison.metrics(lead) or metric in annual_comparison.metrics(lead)):
                continue
            # The combined quote is matched against the actual delivered span below.
            quote = dict(quote, text=lead + " " + quote["text"])
        elif not re.fullmatch(rf"(?:(?:the\s+)?(?:{label})\s+for\s+{year}\s+"
                              rf"(?:has not been|is not|was not)\s+disclosed|{year}년\s*{absent})", line, re.I):
            continue
        return "partial", f"원문에 따르면 {year}년 {metric}은 미공시 상태라 금액을 확정할 수 없습니다.", [quote]
    return None


def _other_value(statements, year, metric):
    """A disclosure notice must not hide a later statement of the actual amount."""
    for q in statements:
        text = q["text"]
        if metric in annual_comparison.metrics(text) and annual_comparison.amounts(text):
            years = re.findall(r"(?<!\d)(?:19|20)\d{2}(?!\d)", text)
            if not years or str(year) in years:
                return True
    return False


def explain(shelf, question, output):
    """Never forward model-supplied reasons for discrepancies or invent disclosure status."""
    if len(shelf.tag_of) != 1 or shelf.looked:
        return False
    # The short notice is an annual assertion with no accounting basis.
    # Never use it to settle a narrower reporting scope, including after a model hold.
    if re.search(r"연결|별도|분기|반기|개월|\d\s*월|\bQ[1-4]\b", question, re.I):
        return False
    years = annual_comparison.periods(question)
    targets = annual_comparison.metrics(question)
    if len(years) != 1 or len(targets) > 1:
        return False
    metric = next(iter(targets), None)
    if any(_CORRECTION.search(text) for text in shelf.delivered.values()):
        return False
    statements = list(_statements(shelf))
    notice = _conflict(statements, question, years[0], metric)
    if (not notice and metric and output["status"] in ("hold", "clarify", "partial")
            and not _other_value(statements, years[0], metric)):
        notice = _undisclosed(statements, years[0], metric)
    if not notice:
        return False
    status, summary, quotes = notice
    if not all(checked_quote(shelf, q)["match"] == "exact" for q in quotes):
        return False
    output.update(status=status, summary=summary, quotes=quotes, program_summary=True)
    return True


def is_plain_text(row):
    if not row.native:
        return True
    if row.locator.kind != "section" or not row.native.get("paragraphs"):
        return False
    structures = ("structured_tables", "office_table_sources", "office_chart_sources", "office_image_parts")
    return (not any(row.native.get(k) for k in structures)
            and not (row.native.get(NATIVE_KEY) or {}).get("cells"))


def resolved_limit(shelf, plan):
    """Only a complete, short, unambiguous set of texts can settle a limit without another call."""
    question = plan.question
    if (plan.action not in ("answer", "compare") or plan.results or plan.skipped or plan.reply
            or len(plan.selected) > 2 or len(annual_comparison.periods(question)) != 1
            or re.search(r"전망|예상|분기|반기|개월|\d\s*월|원인|이유|분석|해석|설명|요약|추이|정정|전년|대비", question)
            or any(not is_plain_text(row) or len(row.text) > 400 or _CORRECTION.search(row.text)
                   for row in shelf.read.values())):
        return None
    output = dict(status="hold", summary="", quotes=[], limits=[])
    if plan.review:
        if (plan.review.calculation or not annual_comparison.requests_math(question)
                or len(shelf.read) != 2 or len(plan.selected) != 2):
            return None
        # Offer each statement as its own exact quote. The comparison checker must
        # independently bind both companies, periods, units and requested metric.
        quotes = list(_statements(shelf))
        relevant = [q for q in quotes if annual_comparison.metrics(q["text"]) == annual_comparison.metrics(question)]
        if len(relevant) != 2:
            return None
        valid = [checked_quote(shelf, q) for q in relevant]
        if any(q["match"] != "exact" for q in valid) or not plan.review.explain_limit(shelf, output, valid):
            return None
        output["quotes"] = relevant
    elif (plan.action != "answer" or len(shelf.read) > 3
          or not explain(shelf, question, output)):
        return None
    return output if not shelf.source_flags(output) else None
