"""Bind requested facts to prose, excerpts, and conditional statements."""

from dataclasses import replace
from decimal import Decimal
import re

from . import annual_comparison, claim_bindings, guest_figures
from .fact_sources import (
    _BOUNDS,
    _BULLET,
    _DATE_ONLY,
    _fits,
    _key,
    _label,
    _measure,
    _NUMBER,
    _period,
    _quoted,
    _sentences,
    _YEAR,
    bases,
    compact,
    Observation,
    Reported,
    Unverified,
)
from .reading_text import fold
from .source_observations import NATIVE_KEY


def _numeric(item, sentence, doc):
    """Resolve the value, scale, date and labels in the same observation, not anywhere on the page."""
    text = fold(sentence)
    bounds = list(_BOUNDS.finditer(text))
    for span in bounds:
        if item.unit != "%" or compact(item.value) != compact(span[0]):
            continue
        prefix = text[:span.start()]
        name, metric = _label(item.subject, prefix), _label(item.metric, prefix)
        period = _period(prefix)
        if (name is not None and metric is not None and _fits(item.period, period)
                and len(bounds) == 1 and not guest_figures.mentions(prefix)):
            # Preserve both endpoints, the source wording and any qualification.
            # An interval has no scalar quantity usable for arithmetic or ranking.
            yield Observation(doc, sentence, name, metric, period, span[0], None, bounded=True, prefix=prefix)
    mentions = guest_figures.mentions(text)
    # In English "from X in YEAR to Y in YEAR" attaches years to the left.
    # Reuse the directional, unit and shared-subject proof, including its rejection cases.
    clause = text.rstrip(".!?")
    if guest_figures._FROM_TO.fullmatch(clause):
        dated = guest_figures._paired_change(clause, doc)
        if not dated or len(mentions) != 2:
            return
        for point, (left, right, quantity) in zip(dated, mentions):
            literal = text[left:right]
            number = _NUMBER.search(literal)
            period = (point.year, "")
            name, metric = _label(item.subject, point.label), _label(item.metric, point.label)
            if (name is not None and metric is not None and _fits(item.period, period) and number
                    and compact(item.unit) == compact(literal[number.end():])
                    and compact(item.value).replace(",", "") in
                    (number[0].replace(",", ""), compact(literal).replace(",", ""))):
                yield Observation(doc, sentence, name, metric, period, literal, quantity, prefix=point.label)
        return
    facts = list(claim_bindings.quote_facts([dict(document_id=doc, text=text)]))
    if len(mentions) != len(facts):
        return
    start = 0
    subject = ""
    previous_prefix = ""
    for idx, ((left, right, quantity), fact) in enumerate(zip(mentions, facts)):
        prefix = text[start:left].strip(" ,;")
        start = right
        next_left = mentions[idx + 1][0] if idx + 1 < len(mentions) else len(text)
        if prefix and _DATE_ONLY.fullmatch(prefix):
            # '유료 이용자는 2024년 374명, 2025년 222명' has one governing label.
            prefix = previous_prefix
        else:
            previous_prefix = prefix if not previous_prefix else previous_prefix
            if not re.match(r"^(?:in|for|by|during|as of|since)\s+[^,;.]+\s+and\s+", prefix, re.I):
                previous_prefix = prefix
        if named := re.match(r"^(?:이며\s+|이고\s+)?([\w-]+(?:\s+[\w-]+){0,3}?)(?:의|은|는)\s+", prefix):
            if not subject or "의 " in prefix or compact(named[1]) != compact(fact.metric):
                subject = named[1]
        literal = text[left:right]
        number = _NUMBER.search(literal)
        if not number or any(m.start() < right and m.end() > left for m in bounds):
            continue
        if (compact(item.value).replace(",", "") != number[0].replace(",", "")
                and compact(item.value) != compact(literal)):
            continue
        unit = literal[:number.start()] + literal[number.end():]
        en_count = guest_figures._EN_COUNT.search(unit.strip())
        if en_count:
            if not item.unit or compact(item.unit) not in (compact(unit), compact(en_count[1]), quantity[0]):
                continue
        elif not item.unit or compact(unit) != compact(item.unit):
            continue
        period = (fact.year, fact.period)
        # In English prose, a governing date/quarter/month often follows the value ("5% in 2027 Q2", "3.5% in September").
        suffix_raw = text[right:next_left]
        suffix_clause = re.split(r"[;,.]|\b(?:and|while|whereas|but)\b", suffix_raw, maxsplit=1, flags=re.I)[0]
        if tail_match := re.match(r"^\s*(?:in|for|by|during|as of|since)\s+(?:FY\s*)?(.+)$", suffix_clause, re.I):
            tail_year, tail_part = _period(tail_match[1])
            if tail_year or tail_part:
                period = (tail_year, tail_part) if (tail_year and tail_part) else (tail_year or fact.year, tail_part)
        if not _fits(item.period, period):
            continue
        name = _label(item.subject, prefix)
        if name is None and compact(item.subject) == compact(subject) and compact(item.metric) != compact(subject):
            name = subject
        metric = _measure(item.metric, prefix)
        if metric is None and en_count:
            metric = _measure(item.metric, literal)
        if metric is None and previous_prefix and previous_prefix != prefix and re.match(
                r"^(?:in|for|by|during|as of|since)\s+[^,;.]+\s+and\s+(?:is|was|are|were)?\s*"
                r"(?:projected|expected|forecast|estimated|rose|fell|reached|to)\b", prefix, re.I):
            metric = _measure(item.metric, previous_prefix)
        if name is None or metric is None:
            continue
        if fact.metric and metric and compact(fact.metric) != compact(metric):
            if fact.metric not in annual_comparison.metrics(metric) and not compact(metric).endswith(compact(fact.metric)):
                continue
        scopes = bases(prefix)
        if len(scopes) > 1:
            continue
        yield Observation(doc, sentence, name, metric, period, literal, quantity,
                          basis=next(iter(scopes), ""), prefix=prefix)


def _textual(item, sentence, doc, heading_year=""):
    # Qualitative findings retain the full original proposition, including any restrictions.
    decisions = {sign for family, _, sign in guest_figures._states(sentence) if family == "approval"}
    normalized = {"승인": True, "미승인": False}
    value = item.value.rstrip(".")
    if (guest_figures.mentions(value)
            or (_NUMBER.fullmatch(value) and guest_figures.mentions(sentence))):
        # A quantity with a missing unit must go back through numeric validation.
        return
    if item.unit:
        # Some readers split a category off the end of a name. Treat the
        # entire phrase as text only if both parts occur together, in order.
        if (not re.fullmatch(r"[^\W\d_]+(?: [^\W\d_]+)*", value)
                or not re.fullmatch(r"[가-힣]{2,}", item.unit)
                or not _label(f"{value} {item.unit}", sentence)):
            return
    elif decisions and value in normalized:
        if decisions != {normalized[value]}:
            return
    elif not _key(item.value) or _key(item.value) not in _key(sentence):
        # Korean nominal endings may be omitted directly before a quoted
        # restriction. The entire restriction must still occur in order.
        if not _key(item.value) or _key(item.value) not in _key(re.sub(r"임(?=\s*\(단,)", "", sentence)):
            return
    name, metric = _label(item.subject, sentence), _label(item.metric, sentence)
    if name and metric is None:
        # A compound label can share its first noun with the named subject.
        stem, _, head = item.metric.partition(" ")
        if head and len(stem) >= 2 and len(head) >= 2 and name.endswith(stem):
            metric = _label(head, sentence)
    if metric is None and decisions and compact(item.metric) in {"승인여부", "승인상태", "승인"}:
        metric = "승인"
    if metric is None and any(family == item.metric for family, _, _ in guest_figures._states(sentence)):
        metric = item.metric
    period = _period(sentence)
    if heading_year and not any(period) and not _YEAR.search(sentence):
        period = (heading_year, "")
    if name is None or metric is None or not _fits(item.period, period):
        return
    # Distinguish multiple components of one definition. Rendering still uses
    # the complete source statement once, including all exclusions.
    yield Observation(doc, sentence, name, metric, period, _key(value), None)


def _quoted_count(item, sentence, doc):
    """Keep a qualified English count verbatim. It is not a scalar for arithmetic."""
    if (item.subject or item.metric or item.period or guest_figures.mentions(sentence)
            or not re.fullmatch(r"(?:approximately|about|nearly|over|under) \d+(?:,\d{3})*", item.value, re.I)
            or not re.fullmatch(r"[a-zA-Z]+(?: [a-zA-Z]+){0,3}", item.unit)
            or re.search(r"\b(?:dollars?|euros?|million|billion|percent|points?|thousand|trillion)\b", item.unit, re.I)):
        return
    match = _label(f"{item.value} {item.unit}", sentence)
    if match:
        yield Observation(doc, sentence, "", "", ("", ""), match, None, bounded=True)


_BASES = {
    "전월": ("전월", "지난달", "직전월"),
    "전분기": ("전분기", "직전분기", "지난분기"),
    "전년": ("전년", "전년도", "작년", "지난해"),
    "전년동기": ("전년동기", "전년도동기", "작년동기", "지난해동기", "작년같은분기", "지난해같은분기"),
}
_BASE_KEY = {value: key for key, variants in _BASES.items() for value in variants}
_UNCHANGED = re.compile(
    r"(?P<company>[\w&.-]+(?: [\w&.-]+){0,3}?)(?:의)?\s+"
    r"(?P<metric>[가-힣]+)(?:이|가)\s+"
    r"(?P<base>[가-힣 ]+?)\s*(?:수준(?:(?:에|으로)\s*(?:머물렀|유지되었|유지됐)다고|이라고)"
    r"|(?:과|와)\s*(?:같|같았|동일하|동일했)다고)"
)
_ASSUMPTION = re.compile(r"(?<=다고)\s*(?:가정\s*(?:하면|할\s*때|한\s*경우)|보면)\s*[,，]?\s*")
_TRANSITION = re.compile(
    r"(?P<target>[^%?!]+?)(?:은|는|이|가)\s*(?P<start>\d+(?:\.\d+)?)\s*%\s*에서\s*"
    r"(?P<end>\d+(?:\.\d+)?)\s*%\s*(?:수준\s*)?(?:으로|로)\s*"
    r"(?P<direction>(?:하락|감소|상승|증가)(?:한다|했다|함)?|(?:낮아|높아)(?:진다|졌다|짐))\.?"
)
_DOWN = re.compile(r"하락|감소|낮아|줄었|줄어|떨어")
_UP = re.compile(r"상승|증가|높아|늘었|늘어|올라")


def _unchanged(text):
    match = _UNCHANGED.fullmatch(" ".join(fold(text).split()))
    if not match or not (base := _BASE_KEY.get(compact(match["base"]))):
        return None
    return dict(company=match["company"].removesuffix("의"), metric=compact(match["metric"]), base=base)


def _unchanged_premise(premise, stated, version):
    """Check a paraphrase of an unchanged baseline. Alias hints are never a source for a value."""
    from .domain import companies
    left, right = _unchanged(premise), _unchanged(stated)
    if not left or not right or any(left[k] != right[k] for k in ("metric", "base")):
        return None
    if compact(left["company"]) == compact(right["company"]):
        return ""
    # Only use an unambiguous spelling in this document's own company record,
    # quoting the original name conditionally rather than asserting an alias.
    entries = companies._entries(companies._default_table())

    def matches(value):
        return [e for e in entries if compact(value) in {compact(n) for n in companies._entry_names(e)}]

    candidates = matches(left["company"])
    if len(candidates) != 1 or matches(right["company"]) != candidates:
        return None
    entry, = candidates
    if version not in (*entry.get("seen_in", ()), *entry.get("publisher_of", ())):
        return None
    return f"원문의 ‘{right['company']}’를 뜻하신 경우입니다. "


def _condition(text):
    parts = _ASSUMPTION.split(_BULLET.sub("", fold(text).strip()), maxsplit=1)
    return parts if len(parts) == 2 else ("", "")


def _target(asked):
    parts = re.split(r"(?:은|는|이|가)(?=\s|[?？]|$)", asked, maxsplit=1)
    label, detail = parts if len(parts) == 2 else (asked, "")
    if re.search(r"그리고|(?:또|또한)\s|(?:은|는|이|가)\s+(?:어떻게|얼마)|\d+\s*%", detail):
        return ""
    return label.strip()


def _transitions(text, premise):
    """Use the same condition key for ambiguity and for contradiction checks."""
    if "%" not in text:
        return
    expected = _unchanged(premise)
    for sentence in _sentences(text):
        stated, result = _condition(sentence)
        if not stated or (compact(stated) != compact(premise) and not (expected and expected == _unchanged(stated))):
            continue
        if pair := _TRANSITION.fullmatch(result):
            yield pair


def scenario_targets(question, delivered):
    """Resolve a bare measure against delivered statements only. Never present a reader's suggestions."""
    premise, asked = _condition(question)
    if not premise or not (label := _target(asked)) or len(label.split()) != 1:
        return ()
    candidates = {}
    for body in delivered:
        for pair in _transitions(body, premise):
            name = " ".join(pair["target"].split())
            if (re.fullmatch(r"[가-힣]{1,12}(?: [가-힣]{1,12}){1,2}", name)
                    and name.split()[-1] == label):
                candidates[compact(name)] = name
    return tuple(candidates.values())


def _scenario_conflicts(text, rows):
    first, last = rows
    for pair in _transitions(text, first.basis):
        target = compact(pair["target"])
        if target != compact(first.metric):
            # A broad question is ambiguous when two populations share the head noun.
            if compact(first.prefix) != compact(first.metric) and target.endswith(compact(first.prefix)):
                return True
            continue
        start, end = Decimal(pair["start"]), Decimal(pair["end"])
        if ((start, end) != (first.quantity[1], last.quantity[1])
                or (start > end) != bool(_DOWN.search(pair["direction"]))):
            return True
    return False


def has_scenario_claim(quotes) -> bool:
    """Whether any quote carries a conditional assumption with two percentage endpoints."""
    return any(_ASSUMPTION.search(fold(q.get("text", ""))) and q.get("text", "").count("%") >= 2 for q in quotes)


def reported_scenario(shelf, question, request, quotes):
    """Bind a conditional claim as an ordered pair. Never convert it into a measured change."""
    if not has_scenario_claim(quotes):
        return None
    if (request.operation not in ("lookup", "change") or len(quotes) != 1 or len(request.operands) not in (1, 2)
            or re.search(r"차이|격차|계산|원인|이유|비교|실적|퍼센트\s*포인트|%p|실제|제외|예외", question, re.I)):
        raise Unverified("가정에 따른 두 값을 조건과 함께 인용하세요. 실제 수치나 계산 결과로 사용할 수 없습니다.")
    statements = _quoted(shelf, quotes[0])
    if len(statements) != 1:
        raise Unverified("가정과 변화가 함께 나오는 하나의 원문 문장을 인용하세요.")
    sentence, = statements
    stated, result = _condition(sentence)
    original, _, clarification = question.partition("\n(보충: ")
    premise, asked = _condition(original)
    pair = _TRANSITION.fullmatch(result)
    if not premise or not pair or "%" in stated:
        raise Unverified("가정과 두 수치, 변화 방향을 확인할 수 있는 문장을 인용하세요.")
    note = "" if compact(premise) == compact(stated) else _unchanged_premise(premise, stated, quotes[0]["version"])
    if note is None:
        raise Unverified("가정의 대상과 기준이 질문과 같은 문장을 인용하세요.")
    start, end = pair["start"], pair["end"]
    down = Decimal(start) > Decimal(end)
    if (Decimal(start) == Decimal(end) or down != bool(_DOWN.search(pair["direction"]))
            or (_UP if down else _DOWN).search(asked) or re.search(r"아니|않|반대", asked)):
        raise Unverified("두 수치와 원문 및 질문의 증감 방향을 확인하세요.")
    # Require the complete requested noun phrase. A bare metric may omit its
    # population only if that population remains explicit in the quoted answer.
    target = pair["target"].strip()
    label = _target(asked)
    if not label or not target or compact(label) not in (compact(target), compact(target.split()[-1])):
        raise Unverified("질문에서 요청한 대상과 지표가 일치하는 문장을 인용하세요.")
    if clarification:
        reply = compact(clarification.removesuffix(")"))
        if not reply or compact(target) not in (reply, reply + compact(label)):
            raise Unverified("추가로 선택한 대상의 원문 문장을 인용하세요.")
        label = target
    values = ([(f"{start}%에서{end}%",)] if len(request.operands) == 1
              else [(n, n + "%") for n in (start, end)])
    condition = _unchanged(stated)
    for item, options in zip(request.operands, values, strict=True):
        company = condition and compact(item.subject) == compact(condition["company"])
        if (item.unit != "%" or compact(item.value) not in options or not item.metric
                or compact(item.metric) not in compact(label) or _label(item.metric, target) is None
                or (not company and _label(item.subject, target) is None)
                or _period(item.period) != ("", "")
                or (item.period and compact(item.period) not in compact(stated)
                    and not (condition and compact(item.period) == condition["base"] + "수준유지가정"))):
            raise Unverified("같은 가정 아래의 시작값과 끝값을 원문 순서로 제출하세요.")

    def endpoint(n):
        return Observation(quotes[0]["document_id"], _BULLET.sub("", sentence) if note else sentence,
                           condition["company"] if condition else "", target, ("", ""), n + "%",
                           ("%", Decimal(n)), basis=stated, prefix=label)
    return Reported("transition", (endpoint(start), endpoint(end)), quotes[0]["evidence_id"], _scenario_conflicts, note)


def _slide_row(shelf, quote, lines):
    """Join a quoted label and its adjacent descriptive cell only on a verified native row."""
    row = shelf.read.get(quote["evidence_id"])
    if not row or row.locator.kind != "slide" or len(lines) < 2 or quote.get("source"):
        return None
    cells = ((row.native or {}).get(NATIVE_KEY) or {}).get("cells", ())
    label, detail = lines[0], "\n".join(lines[1:])
    if guest_figures.mentions(label) or not _BOUNDS.search(fold(detail)):
        return None
    def verified(cell):
        return (cell.get("state") == "grounded" and cell.get("shape") and cell.get("row")
                and not any(cell.get(k) for k in ("merged_owner", "limitations", "footnotes", "exceptions")))
    labels = [(c["shape"], c["row"]) for c in cells if verified(c)
              and c.get("column") == 1 and c.get("raw") == label]
    values = [(c["shape"], c["row"]) for c in cells if verified(c)
              and c.get("column") == 2 and c.get("row_path") == [label] and c.get("raw") == detail]
    if len(labels) == 1 and labels == values:
        return label + "\n" + detail
    return None


def heading_year(body, sentence):
    """A single dated section on this page may qualify a local definition.

    Never use the upload label, report filename or a publication date.
    """
    if body.count(sentence) != 1:
        return ""
    before = body.partition(sentence)[0]
    lines = before.strip().splitlines()
    for index, line in enumerate(reversed(lines[-6:])):
        if not _YEAR.search(line):
            continue
        title = re.fullmatch(r"\s*(?:[□○■]\s*)?((?:19|20)\d{2})년(?:도)?\s+"
                             r"[^.!?\d]{1,60}(?:결과|현황|실적|통계|개요|요약)(?:\s*[(<][^0-9]{1,10}[)>])*\s*", line)
        if title and not any(re.search(r"전년도|지난해|작년|정정|수정|전망|추정치", s)
                             for s in lines[len(lines)-index:]):
            return title[1]
        break
    return ""


def _shared_modifier(items, sentence):
    """Match 'X의 A와 B를 V' only when both operands quote that entire phrase."""
    left, right = items
    if (left.unit or right.unit or left.period or right.period or left.metric != right.metric
            or left.value != right.value or sentence.count(left.value) != 1):
        return items
    pair = re.fullmatch(r"([가-힣]+의) ([가-힣]+)[과와] ([가-힣]+)[을를] ([가-힣]+)", left.value)
    if (pair and pair[2] != pair[3] and left.metric == pair[4]
            and left.subject == f"{pair[1]} {pair[2]}" and right.subject == f"{pair[1]} {pair[3]}"
            and not re.search(r"아니|않|제외|미포함|없", sentence)):
        metric = left.metric
        if not _label(metric, sentence):
            verb = re.search(rf"(?<!\w){re.escape(left.value)}(하여|하고|했다|한다)(?=\W|$)", sentence)
            if not verb:
                return items
            metric += verb[1]
        return replace(left, metric=metric), replace(right, subject=pair[3], metric=metric)
    return items


def _range_label(item, sentence):
    """A named subject, direction and measure must account for the whole range prefix."""
    if item.unit != "%" or item.period or not item.subject:
        return item
    label = re.fullmatch(r"([A-Za-z]+(?: [A-Za-z]+){0,5}) (improved|increased|decreased|reduced)", item.metric)
    if label and (span := _BOUNDS.search(fold(sentence))):
        prefix = f"{item.subject} {label[2]} {label[1]} by "
        if fold(sentence)[:span.start()] == prefix:
            return replace(item, metric=f"{label[2]} {label[1]}")
    return item


def _paired_lookup(items, evidence):
    """Bind two unitless readings in an explicit 'A와 B는 각각 metric x, y' clause."""
    if len(items) != 2 or items[0].source != items[1].source:
        return items
    left, right = items
    lines = evidence[left.source]
    if len(lines) != 1:
        return items
    if left.unit == "%" and not right.unit and right.subject == left.subject:
        return _range_label(left, lines[0]), right
    if left.value == right.value and not re.search(r"\d", left.value):
        return _shared_modifier(items, lines[0])
    if (lines[0].count("각각") != 1
            or any(i.unit or i.period or not re.fullmatch(r"\d+(?:\.\d+)?", i.value) for i in items)):
        return items
    head, _, tail = lines[0].partition("각각")
    error = "각각에 앞선 두 대상과 뒤따르는 항목, 두 값의 순서를 원문과 대조하세요."
    parts = re.split(r"[과와]\s+", head.strip())
    if (len(parts) != 2 or not left.metric or left.metric != right.metric
            or compact(left.subject) == compact(right.subject)
            or _NUMBER.findall(tail) != [left.value, right.value]
            or not re.match(rf"\s*{re.escape(left.metric)}\s+{re.escape(left.value)},\s*"
                            rf"{re.escape(right.value)}(?=(?:을|를|이|가|로|으로|이다)?(?:\s|[.。]?$))", tail)
            or re.search(r"아니|않|제외|미포함", lines[0])):
        raise Unverified(error)

    def bind(item, phrase, ending):
        # Allow PDF gaps inside Korean words only at the verified subject position.
        words = [re.sub(r"(?<=[가-힣])(?=[가-힣])", lambda _: r"[ \t]*", re.escape(w))
                 for w in item.subject.split()]
        label = r"\s+".join(words)
        match = re.search(rf"(?<!\w)({label}){ending}$", phrase, re.I)
        if not label or not match:
            raise Unverified(error)
        return replace(item, subject=match[1])

    return bind(left, parts[0], ""), bind(right, parts[1], "[은는이가]")
