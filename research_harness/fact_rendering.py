"""Render verified facts and calculate differences from comparable observations."""

from collections import defaultdict
from decimal import localcontext
import re

from . import annual_comparison, claim_bindings, claim_causes, guest_figures
from .domain.calc import NotComparable, percent_change
from .fact_sources import Unverified, compact


_QUALIFIED = re.compile(r"목표|예상|전망|잠정|추정|누적|예정|이상|이하|초과|미만|약\s*\d|"
                        r"\b(?:forecast|approximate|target|projected|preliminary)\b", re.I)
_YEAR = re.compile(r"(?<!\d)(?:19|20)\d{2}(?=\s*년)")


_RELATIVE = re.compile(r"성장률|증가율|감소율|증감률|몇\s*(?:%(?!p)|퍼센트(?!\s*포인트))", re.I)
_UNITS = {"KRW": "원", "JPY": "엔", "EUR": "유로", "USD": "미국 달러",
          "%": "%p", "s": "초", "tonne": "톤"}


def _particle(name, consonant, vowel):
    final = ord(name[-1]) - 0xac00
    return consonant if 0 <= final < 11172 and final % 28 else vowel


def _amount(number, unit):
    return f"{number:,f}".rstrip("0").rstrip(".") + unit if number % 1 else f"{int(number):,}{unit}"


def _gap(left, right):
    unit, value = left.quantity
    with localcontext() as ctx:
        ctx.prec = 60
        return _amount(abs(value - right.quantity[1]), _UNITS.get(unit, unit))


def _comparable(rows):
    if (len(rows) < 2 or any(not r.quantity or not r.metric for r in rows)
            or len({(compact(r.metric), r.quantity[0], r.period, r.basis) for r in rows}) != 1
            or any(_QUALIFIED.search(r.sentence) for r in rows)):
        raise Unverified("실적의 지표, 단위, 시점 및 집계 기준이 같아야 합니다. 불분명하면 보류하세요.")
    if any(not r.subject for r in rows) or len({compact(r.subject) for r in rows}) != len(rows):
        raise Unverified("비교할 각 대상의 이름과 값이 함께 나온 문장을 인용하세요.")
    return sorted(rows, key=lambda r: r.quantity[1], reverse=True)


def _field_label(year, part, metric):
    period = part[1:] + ("분기" if part.startswith("Q") else "월") if part else ""
    return " ".join(filter(None, (year + "년" if year else "", period, metric)))


def _rank(question, ordered):
    if claim_bindings._ASCENDING.search(question):
        ordered = ordered[::-1]
    count = claim_bindings._TOP.search(question)
    if count:
        limit = int(count[1]) if count[1].isdigit() else claim_bindings._COUNTS.index(count[1]) + 1
    elif re.search(r"가장|최다|최저|최고|최소", question):
        limit = 1
    else:
        limit = len(ordered)
    if limit > len(ordered):
        raise Unverified("요청한 순위까지 계산할 수 있도록 대상별 값을 모두 인용하세요.")
    ranks = [int(n) for n in re.findall(r"([1-9]\d?)\s*위(?!치)", question)]
    values = [r.quantity[1] for r in ordered]
    places = [values.index(v) + 1 for v in values]
    if not set(ranks) <= set(places):
        raise Unverified("공동 순위를 포함해 요청한 순위를 확정하기 어렵습니다.")
    chosen = [(place, r) for place, r in zip(places, ordered)
              if (place in ranks if ranks else place <= limit)]
    if re.search(r"(?:명|이름|지역|대상|회사)\s*만", question) and len(set(places)) == len(places):
        return ", ".join(r.subject for _, r in chosen)
    return "\n".join(f"{'공동 ' if places.count(place) > 1 else ''}{place}위 {r.subject} · {r.literal}"
                     for place, r in chosen)


def _compare(question, rows, rank):
    ordered = _comparable(rows)
    if rank or len(ordered) > 2:
        return _rank(question, ordered)
    high, low = ordered
    if high.quantity == low.quantity:
        return f"{high.subject}, {low.subject} 모두 {high.literal}입니다."
    smaller = bool(re.search(r"더\s*(?:적|낮|작|짧)", question))
    subject, other = (low, high) if smaller else (high, low)
    gap = _gap(high, low)
    if re.search(r"숫자.*만|이름.*만", question):
        return f"{subject.subject} {gap}"
    unit = high.quantity[0]
    adjectives = {"%": ("높습니다", "낮습니다"), "m": ("깁니다", "짧습니다"),
                  "s": ("깁니다", "짧습니다")}
    word = adjectives.get(unit, ("많습니다", "적습니다"))[smaller]
    winner = subject.subject + _particle(subject.subject, "이", "가")
    if "형식" in question:
        return f"{winner} {gap} 더 {word}."
    return (f"{winner} {other.subject}보다 {gap} 더 {word}.\n"
            f"{high.subject} {high.literal} · {low.subject} {low.literal}")


def _change(question, rows):
    if (len(rows) != 2 or any(not r.quantity or not r.metric or not any(r.period) for r in rows)
            or len({(r.document, r.subject, r.metric, r.quantity[0], r.basis) for r in rows}) != 1
            or any(_QUALIFIED.search(r.sentence) for r in rows)):
        raise Unverified("같은 대상과 지표의 두 시점 원문을 인용하세요.")
    def time(row):
        y, p = row.period
        return int(y or 0), int(p[1:] or 0)
    a, b = sorted(rows, key=time)
    y1, p1 = a.period
    y2, p2 = b.period
    if (time(a) == time(b) or bool(y1) != bool(y2) or p1[:1] != p2[:1]
            or ("전년" in question and (not y1 or int(y1)+1 != int(y2) or p1 != p2))):
        raise Unverified("두 값의 기준 시점과 비교 간격을 확인하세요.")
    if re.search(r"전년|전월|(?:직전|전)\s*분기", question):
        years, parts = set(_YEAR.findall(question)), set(claim_bindings.period_labels(question))
        if (years and y2 not in years) or (parts and p2 not in parts):
            raise Unverified("질문에 나온 시점을 기준으로 그 직전 값을 함께 인용하세요.")
    for pattern, key, scale in ((r"전월", "M", 12), (r"(?:직전|전)\s*분기", "Q", 4)):
        if re.search(pattern, question):
            if not p1.startswith(key) or (int(y2 or 0)-int(y1 or 0))*scale + int(p2[1:])-int(p1[1:]) != 1:
                raise Unverified("서로 연속된 두 시점의 값을 인용하세요.")
    gap = _gap(a, b)
    if _RELATIVE.search(question):
        if a.quantity[1] <= 0:
            raise Unverified("기준값이 0 이하라 증감률을 확정할 수 없습니다.")
        try:
            with localcontext() as ctx:
                ctx.prec = 60
                rate = percent_change(abs(b.quantity[1] - a.quantity[1]), a.quantity[1], 2)
        except NotComparable as exc:
            raise Unverified("증감률 계산에 사용할 수 없는 수치입니다.") from exc
        gap = _amount(rate, "%") if rate or a.quantity == b.quantity else "0.01% 미만"
    first, last = (r.literal if r.quantity[0] != "명" else _amount(r.quantity[1], "명") for r in (a, b))
    if a.quantity == b.quantity:
        return f"두 시점 모두 {first}입니다. 변동이 없습니다."
    direction = "증가" if b.quantity[1] > a.quantity[1] else "감소"
    particle = _particle(last, "으로", "로")
    return f"{first}에서 {last}{particle} {gap} {direction}했습니다."


def _format_gap(unit, diff):
    if unit == "KRW":
        from decimal import Decimal
        for scale, label in ((Decimal("1000000000000"), "조원"), (Decimal("100000000"), "억원"),
                             (Decimal("1000000000"), "십억원")):
            if diff >= scale and diff % scale == 0:
                return _amount(diff / scale, label)
        if diff >= Decimal("100000000"):
            with localcontext() as ctx:
                ctx.prec = 60
                return _amount((diff / Decimal("100000000")).quantize(Decimal("0.01")), "억원")
    return _amount(diff, _UNITS.get(unit, unit))


def _compare_periods(question, rows):
    """Compare two distinct periods of the same subject/basis/currency across one or more metrics."""
    if (len(rows) < 2 or any(not r.quantity or not r.metric or not any(r.period) for r in rows)
            or any(_QUALIFIED.search(r.sentence) for r in rows)):
        raise Unverified("비교할 기간·항목·단위가 모두 확인되는 원문을 인용하세요.")
    groups = defaultdict(list)
    for row in rows:
        labels = annual_comparison.metrics(row.metric)
        key = next(iter(labels)) if len(labels) == 1 else compact(row.metric)
        groups[key].append(row)
    lines = []
    for name, pair in groups.items():
        if (len(pair) != 2
                or len({(compact(r.subject), r.basis, r.quantity[0]) for r in pair}) != 1
                or len({r.period for r in pair}) != 2):
            raise Unverified("실적의 지표, 단위, 시점 및 집계 기준이 같아야 합니다. 불분명하면 보류하세요.")
        def time_key(r):
            y, p = r.period
            return int(y or 0), int(p[1:] or 0)
        a, b = sorted(pair, key=time_key)
        p_a = _field_label(*a.period, "")
        p_b = _field_label(*b.period, "")
        label = a.metric if len(groups) == 1 else name
        if a.quantity == b.quantity:
            lines.append(f"{label} · {p_a} {a.literal}, {p_b} {b.literal}으로 변동이 없습니다.")
            continue
        with localcontext() as ctx:
            ctx.prec = 60
            diff = abs(b.quantity[1] - a.quantity[1])
        gap = _format_gap(a.quantity[0], diff)
        direction = "증가" if b.quantity[1] > a.quantity[1] else "감소"
        particle = _particle(b.literal, "으로", "로")
        lines.append(f"{label} · {p_a} {a.literal}에서 {p_b} {b.literal}{particle} {gap} {direction}했습니다.")
    return "\n".join(lines)


def _lookup(question, rows, op):
    if op == "cause" and not all(claim_causes.supports_outcome(question, r.sentence) for r in rows):
        raise Unverified("질문한 대상과 원인의 관계가 명시된 한 문장을 인용하거나 보류하세요.")
    if rows and all(r.from_table and r.quantity for r in rows):
        parts = []
        for r in rows:
            head = _field_label(*r.period, r.metric)
            subj = f"{r.subject} " if r.subject and compact(r.subject) != compact(r.metric) else ""
            parts.append(f"{subj}{head}{_particle(head, '은', '는')} {r.literal}")
        return ", ".join(parts) + "입니다."
    if len(rows) == 1:
        row = rows[0]
        if row.basis and row.basis in question and not _QUALIFIED.search(row.sentence):
            return f"{row.basis} 기준 {row.literal}입니다."
        if row.quantity and not _QUALIFIED.search(row.sentence) and re.search(r"숫자.*만|단위만", question):
            return row.literal
        identifier = re.fullmatch(r"(?:The )?(product code|project name|project) is (?:called )?([\w-]+)\.?",
                                  row.sentence, re.I)
        if identifier:
            label = "상품 코드" if identifier[1].lower() == "product code" else "프로젝트 이름"
            return f"{label}{_particle(label, '은', '는')} {identifier[2]}입니다."
        if "승인" in question and "미승인" in question:
            target = re.search(r"([\w-]+(?:\s+[\w-]+)?)\s*(?:은|는|이|가)\s+승인", question)
            if target and compact(target[1]) not in compact(row.sentence):
                raise Unverified("승인 여부를 물어본 대상이 명시된 문장을 인용하세요.")
            states = {sign for family, _, sign in guest_figures._states(row.sentence) if family == "approval"}
            if states in ({True}, {False}):
                return "승인" if True in states else "미승인"
    return _statements(rows)


def _statements(rows, shelf=None):
    # Return complete statements, never an isolated substring that can drop an exception.
    grouped = defaultdict(list)
    for row in rows:
        if row.sentence not in grouped[row.document]:
            grouped[row.document].append(row.sentence)
    lines = []
    for doc, sentences in grouped.items():
        label = f"【{shelf.title(shelf.tag_of[doc])}】 " if shelf else ""
        lines.append(label + " ".join(sentences))
    return "\n".join(lines)


def _reported_summary(report):
    first, last = report.rows
    if report.kind == "transition":
        return report.note + first.sentence
    if report.kind == "change_statement":
        return first.sentence
    if report.kind == "change_row":
        unit, delta = last.quantity
        name = re.sub(r"^[A-Z][.)]\s*", "", first.subject)
        return (f"{report.note}{first.period[0]}년 {name} {first.metric}{_particle(first.metric, '은', '는')} "
                f"{first.literal}{unit}입니다. "
                f"전년보다 {abs(delta):,}{unit} {'감소' if delta < 0 else '증가'}했습니다.")
    year, quarter = first.period
    prefix = f"{year}년 {quarter[1:]}분기 {first.subject}의 신규"
    if report.kind == "registrations":
        direction = "감소" if last.quantity[1] < 0 else "증가"
        return (f"{prefix} 등록 차량은 {first.literal}대입니다. "
                f"전년 동기보다 {last.literal}% {direction}했습니다.")
    if report.kind == "leaders":
        return (f"{prefix} 승용차 등록 1위 차종은 {first.literal}입니다. "
                f"{last.basis} 1위 제조사는 {last.literal}이며, 비중은 {last.quantity[1]}%입니다.")
    raise Unverified("원문에 표시된 항목을 다시 확인하세요.")
