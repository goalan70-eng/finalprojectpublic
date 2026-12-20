"""Bind amounts to cited years and metrics, and remove unsupported clauses."""

from __future__ import annotations

from decimal import Context, Decimal, ROUND_HALF_UP
import re

_METRIC_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("매출총이익률", ("매출총이익률", "매출 총이익률", "gross margin", "gross profit margin")),
    ("매출총이익", ("매출총이익", "매출 총이익", "gross profit")),
    ("매출원가", ("매출원가", "매출 원가", "cost of sales")),
    ("영업비용", ("영업비용", "영업 비용", "operating expenses", "operating expense")),
    ("연구개발비", ("연구개발비", "연구 개발비", "research and development expenses", "research and development expense")),
    ("부채총계", ("부채총계", "부채 총계", "total liabilities")),
    ("순이익률", ("순이익률", "당기순이익률", "net profit margin")),
    ("영업이익률", ("영업이익률", "영업 이익률", "operating margin", "operating profit margin", "opm")),
    ("영업이익", ("영업이익", "영업 이익", "operating income", "operating profit")),
    ("순이익", ("당기순이익", "순이익", "net income", "net profit")),
    ("매출액", ("매출액", "매출", "sales revenue", "sales revenues", "revenue")),
    ("생산능력", ("생산능력", "생산 능력", "production capacity", "capacity")),
    ("생산량", ("실제 생산량", "생산량", "actual production", "production volume")),
    ("판매량", ("판매대수", "판매량", "출하량", "신차 등록", "sales volume", "shipments", "registrations")),
    ("점유율", ("점유율", "비중", "market share", "share")),
    ("성장률", ("연평균 성장률", "성장률", "증가율", "증감률", "cagr", "growth rate")),
    ("가격", ("평균 가격", "가격", "price")),
)
_COMPILED_METRICS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (
        canon,
        re.compile(
            "|".join(
                rf"(?<![A-Za-z0-9]){re.escape(alias)}(?![A-Za-z0-9])"
                if re.fullmatch(r"[A-Za-z0-9.\- ]+", alias)
                else re.escape(alias)
                for alias in sorted(aliases, key=len, reverse=True)
            ),
            re.I,
        ),
    )
    for canon, aliases in _METRIC_GROUPS
)


def metric_matches(text: str):
    """Match the longest label first so a margin cannot double as an amount."""
    spans = [(m.start(), m.end(), name) for name, pattern in _COMPILED_METRICS
             for m in pattern.finditer(text)]
    end = 0
    for start, stop, name in sorted(spans, key=lambda s: (s[0], -s[1])):
        if start >= end:
            yield start, stop, name
            end = stop


def extract_metrics(text: str | None) -> tuple[str, ...]:
    if not text:
        return ()
    found = {name for _, _, name in metric_matches(str(text))}
    return tuple(name for name, _ in _COMPILED_METRICS if name in found)

CLAUSE_SPLIT_RE = re.compile(
    r"[\n!?。;]|(?<!\d)\.(?!\d)|,\s+(?=[가-힣A-Za-z])|(?<=[가-힣0-9%])(?:이고|이며|이나|지만|반면|한편)\s+"
)

# ---- Year-value bindings (shared structured extraction) --------------------
# One binding is (year -> [(canonical value, unit text), ...]) extracted from prose,
# grouped listings ("2024년과 2025년은 각각 X와 Y"), and markdown tables (header years
# over a value row). Thousands separators never split a value token. This extraction is
# shared by the year-swap check, the unverified-value check, and supplement merging in
# reading.py, instead of per-sentence-shape rules.
_YEAR_TOKEN_RE = re.compile(
    r"(?<![\d.])(?:FY\s*)?((?:19|20)\d{2})(?!\d|\s*(?:%|％|원|엔|달러|유로|억|조원|만\s*대|대(?!비)|톤|명|건|개|퍼센트|시간|[kmgt]?wh))"
    r"|['’‘](\d{2})(?=\s*(?:년|\b|[^\d]))", re.I)
_VALUE_TOKEN_RE = re.compile(r"[+-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|(?<![\w.])\.\d+)")
_LOCATOR_RE = re.compile(
    r"(?<!\w)(?:D\d{1,4}:p|p\.|page|table|fig(?:ure)?\.?|표|그림)\s*\d{1,5}(?!\d|[.,]\d)"
    r"|(?<![\d.,])\d{1,5}\s*(?:페이지|쪽)", re.I)
_EOK_REST = re.compile(r"\s*조\s*(\d{1,4}|\d,\d{3})\s*억\s*(원|엔|달러|유로)")
_COUNTERS = ("가구", "세대", "시간", "건", "개", "병")
_COUNTER_PATTERN = "|".join(_COUNTERS)
_COUNT_REST = re.compile(
    rf" ?(천|만|억) ?(\d{{1,3}}(?:,\d{{3}})+|\d+) ?(대|명|톤|{_COUNTER_PATTERN})(?!당|월|분기|비)")
_MINUTE_REST = re.compile(r" ?시간 ?([0-5]?\d) ?분(?!기|야|석|류)")
# Exact SI relationships only. No conversions between different counters,
# weights, volumes or energy, and no guesses about compound units or currencies.
_DIRECT_SI = {
    "kg": ("tonne", -3), "g": ("tonne", -6), "mg": ("tonne", -9),
    "km": ("m", 3), "m": ("m", 0), "cm": ("m", -2), "mm": ("m", -3),
    "m2": ("m²", 0), "m²": ("m²", 0), "㎡": ("m²", 0),
    "ml": ("L", -3), "l": ("L", 0), "리터": ("L", 0),
}
_SI_PATTERN = "|".join(map(re.escape, sorted(_DIRECT_SI, key=len, reverse=True)))
_UNIT_AFTER_RE = re.compile(
    r"\s*(?:"
    r"(?P<point>[%％]\s*(?:p(?![a-z])|포인트)|percentage\s+points?(?![a-z])|퍼센트\s*포인트)"
    r"|(?P<pct>[%％]|percent(?:age)?(?![a-z])|퍼센트)"
    r"|(?P<money_scaled>(?:십억|백만|억|조|만|천)\s*(?:원|엔|달러|유로))"
    r"|(?P<money>(?:원|엔|달러|유로))"
    rf"|(?P<measure>(?:[kmgt]?wh|{_SI_PATTERN})(?![a-z0-9²³/]|[ \t]*/))"
    rf"|(?P<count>(?:(?:십억|천만|백만|십만|억|만|천)\s*)?(?:대|명|톤|{_COUNTER_PATTERN})"
    r"(?![a-z0-9/]|비|상|출|표|칭|설|월|년|일|분기|쪽|페이지|소|사|국)|배(?!터리))"
    r"|(?P<minutes>분(?!기|야|석|류))"
    r"|(?P<scaled>(?:십억|백만|억|조|만))"
    r"|(?P<en>(?:billion|million|trillion|mn|bn)(?:\s+(?:KRW|EUR|USD|JPY|GBP|CNY|yen|euros?|Korean won))?)"
    r")",
    re.I,
)
_CLAUSE_SPLIT_VALUES_RE = re.compile(r"[\r\n]+|(?<!\d),|,(?!\d)|[;|]|(?:\s+(?:및|반면|whereas|while)\s+)")


_KOREAN_DAY = re.compile(
    r"(?<!\d)(?:((?:19|20)\d{2})\s*년\s*)?(0?[1-9]|1[012])\s*월\s*(0?[1-9]|[12]\d|3[01])\s*일(?!간|째|치)"
)
_NUMERIC_DATE = re.compile(
    r"(?<![\d.])((?:19|20)\d{2})([-./])(0?[1-9]|1[012])\2(0?[1-9]|[12]\d|3[01])(?!\d|[.,]\d|[%％])"
)


def calendar_text(text):
    return _NUMERIC_DATE.sub(r"\1년 \3월 \4일", text)


def without_calendar_days(summary, *, context=None):
    """Keep the year. When checking an answer, only ignore days supplied in its context."""
    summary = calendar_text(summary)
    if "월" not in summary:
        return summary
    dates = {(m[1], int(m[2]), int(m[3])) for m in _KOREAN_DAY.finditer(calendar_text(context or ""))}

    def replace(m):
        if context is None or (m[1], int(m[2]), int(m[3])) in dates or (
                not m[1] and any((int(m[2]), int(m[3])) == d[1:] for d in dates)):
            return m[0][:m.start(3) - m.start()] + " "
        return m[0]

    return _KOREAN_DAY.sub(replace, summary)


def _canonical_value(token: str) -> str:
    """Canonical numeric string: commas removed, trailing decimal zeros normalized."""
    t = str(token).replace(",", "").lstrip("+")
    try:
        d = Decimal(t)
    except Exception:
        return t
    return "0" if d == 0 else format(d.normalize(), "f")


def following_unit(text: str, start: int) -> str:
    m = _UNIT_AFTER_RE.match(text, start)
    if not m:
        return ""
    if m.lastgroup in ("point", "pct"):
        return "%p" if m.lastgroup == "point" else "%"
    return " ".join(m.group(0).split())


def without_locators(text):
    """Exclude page and table labels on both sides, preserving character offsets."""
    def blank(m):
        if m[0][-1].isdigit() and following_unit(text, m.end()):
            return m[0]
        return " " * len(m[0])
    return _LOCATOR_RE.sub(blank, text)


def value_tokens(text: str, *, for_sign=False) -> list[tuple[int, int, str, str]]:
    """Value tokens `(start, end, token, unit)` with year tokens blanked out.

    Tiny bare integers (months, page/ordinal numbers) and plain calendar years are not
    values unless a unit or % follows them.
    """
    blanked = list(without_locators(text or ""))
    for m in _YEAR_TOKEN_RE.finditer(text or ""):
        suffix = _UNIT_AFTER_RE.match(text, m.end())
        if suffix and suffix.lastgroup in ("measure", "count"):
            continue
        for i in range(m.start(), m.end()):
            blanked[i] = " "
    blanked = "".join(blanked)
    out: list[tuple[int, int, str, str]] = []
    consumed = 0
    for m in _VALUE_TOKEN_RE.finditer(blanked):
        if m.start() < consumed:
            continue
        tok = m.group(0)
        # Masking a year must not turn the month in YYYY.MM into a decimal cell.
        if tok.startswith(".") and m.start() and text[m.start() - 1].isdigit():
            continue
        # Quarter markers (Q2, 2Q) are period tokens, never performance values.
        if m.start() > 0 and text[m.start() - 1] in "Qq":
            continue
        # A single Korean money amount such as 1조 2,000억원 has two numeric parts.
        if "." not in tok and (rest := _EOK_REST.match(blanked, m.end())):
            amount = int(tok.replace(",", "").lstrip("+-")) * 10000 + int(rest[1].replace(",", ""))
            out.append((m.start(), rest.end(), str(-amount if tok.startswith("-") else amount), "억" + rest[2]))
            consumed = rest.end()
            continue
        # Only combine explicit smaller components. A boundary between
        # columns, another scale or an invalid remainder stays uncombined.
        if "." not in tok and (rest := _MINUTE_REST.match(text, m.end()) or _COUNT_REST.match(text, m.end())):
            duration = rest.re is _MINUTE_REST
            scale = 60 if duration else {"천": 1000, "만": 10000, "억": 100000000}[rest[1]]
            remainder = int(rest[1] if duration else rest[2].replace(",", ""))
            if remainder < scale:
                amount = int(tok.replace(",", "").lstrip("+-")) * scale + remainder
                out.append((m.start(), rest.end(), str(-amount if tok.startswith("-") else amount),
                            "분" if duration else rest[3]))
                consumed = rest.end()
                continue
        # A masked locator between columns must not join a value to a later unit.
        unit = following_unit(text, m.end())
        bare = tok.lstrip("+-")
        if "." not in tok and bare.isdigit():
            n = int(bare)
            # Retain bare table figures such as -10 for the sign check, but not
            # months, quarters, or list indices in an otherwise unrelated answer.
            if n <= 12 and not unit and (not for_sign or n < 10 or re.match(r"\s*(월|일|분기|번)", text[m.end():])):
                continue
            if 1900 <= n <= 2099 and not unit:
                continue
        out.append((m.start(), m.end(), tok, unit))
    return out


def _clause_bindings(clause: str, requested: set[str] | None) -> list[tuple[str, str, str]]:
    """`(year, token, unit)` bindings inside one clause (interleaved or grouped listing)."""
    years: list[tuple[int, int, str]] = []
    for m in _YEAR_TOKEN_RE.finditer(clause or ""):
        if m.group(1):
            y = m.group(1)
        else:
            yy = int(m.group(2))
            if not 0 <= yy <= 39:
                continue
            y = f"20{yy:02d}"
        if requested and y not in requested:
            continue
        years.append((m.start(), m.end(), y))
    if not years:
        return []
    values = value_tokens(clause)
    pairs: list[tuple[str, str, str]] = []
    used: set[int] = set()
    first_value = values[0][0] if values else len(clause)
    lead = [t for t in years if t[0] < first_value]
    rest = years
    if len(lead) >= 2:
        # Grouped listing ("2024년과 2025년은 각각 X와 Y"): zip years to values in order.
        for (_ys, _ye, y), (vi, v) in zip(lead, enumerate(values)):
            pairs.append((y, v[2], v[3]))
            used.add(vi)
        rest = years[len(lead):]
    for i, (_ys, ye, y) in enumerate(rest):
        limit = rest[i + 1][0] if i + 1 < len(rest) else len(clause)
        for vi, v in enumerate(values):
            if vi not in used and ye <= v[0] < limit:
                pairs.append((y, v[2], v[3]))
                used.add(vi)
                break
    if len({y for _s, _e, y in years}) == 1:
        # Secondary values bind only after the year token: a comparative parenthetical
        # ("... to €2,840 mn (Q2 2025: €2,610 mn)") must not capture preceding values.
        y0 = years[0][2]
        for vi, v in enumerate(values):
            if vi not in used and v[0] >= years[0][1]:
                pairs.append((y0, v[2], v[3]))
                used.add(vi)
    return pairs


def year_value_bindings(text: str, requested=None) -> dict[str, list[tuple[str, str]]]:
    """Ordered `(canonical value, unit)` bindings per year from prose or a markdown table."""
    bound: dict[str, list[tuple[str, str]]] = {}
    if not text:
        return bound
    req = set(requested) if requested else None

    def add(y: str, tok: str, unit: str) -> None:
        item = (_canonical_value(tok), unit)
        lst = bound.setdefault(y, [])
        if item not in lst:
            lst.append(item)

    for clause in _CLAUSE_SPLIT_VALUES_RE.split(text):
        for y, tok, unit in _clause_bindings(clause, req):
            add(y, tok, unit)
    lines = [ln.strip() for ln in text.splitlines()
             if ln.strip() and not set(ln.strip()) <= set("|-: ")]
    for i, line in enumerate(lines):
        header: list[str] = []
        for cell in line.split("|"):
            for m in _YEAR_TOKEN_RE.finditer(cell):
                y = m.group(1) or (f"20{int(m.group(2)):02d}" if m.group(2) and int(m.group(2)) <= 39 else "")
                if y and (req is None or y in req) and y not in header:
                    header.append(y)
        if len(header) < 2:
            continue
        for row in lines[i + 1:i + 10]:
            if not row.strip() or set(row.strip()) <= set("|-: "):
                continue
            cells = row.split("|")
            vals: list[tuple[str, str]] = []
            for cell in cells:
                toks = value_tokens(cell)
                if toks:
                    vals.append((toks[0][2], toks[0][3]))
            row_years = {y for cell in cells
                         for y in (m.group(1) or (f"20{int(m.group(2)):02d}" if m.group(2) and int(m.group(2)) <= 39 else "")
                                   for m in _YEAR_TOKEN_RE.finditer(cell)) if y and (req is None or y in req)}
            if len(row_years) >= 2 and len(vals) < 2:
                break  # next table's header; the outer loop binds that table separately
            if len(vals) >= len(header):
                for y, (tok, unit) in zip(header, vals):
                    add(y, tok, unit)
            elif "|" not in row:
                break  # prose after the table
    return bound


def _all_value_numbers(text: str) -> list[tuple[str, str]]:
    """Every value token `(canonical, unit)` in a text, with year tokens blanked out."""
    return [(_canonical_value(tok), unit) for _s, _e, tok, unit in value_tokens(text or "")]


def _amount_key(value_token: str, unit_text: str) -> tuple[object, Decimal | None]:
    """`(canonical unit, absolute amount)` for a bound value; bare scales get a pseudo-unit."""
    raw = str(value_token).replace(",", "").lstrip("+")
    unit = " ".join((unit_text or "").split())
    if unit:
        from . import measurements

        q = measurements.normalize_quantity(raw, default_unit=unit)
        if q is not None:
            return (q.unit, abs(q.amount))
        # Counts are not interchangeable (e.g. cases vs items). Use the
        # existing scale normalizer, retaining the actual unit as the key.
        if normalized := _DIRECT_SI.get(unit.casefold()):
            dimension, power = normalized
            return dimension, abs(Decimal(raw).scaleb(power))
        if unit in {"시간", "분"}:
            return "분", abs(Decimal(raw)) * (60 if unit == "시간" else 1)
        if unit.endswith(_COUNTERS):
            counter = next(s for s in _COUNTERS if unit.endswith(s))
            q = measurements.normalize_quantity(raw, default_unit=unit.removesuffix(counter) + " units")
            if q is not None:
                return (counter, abs(q.amount))
        if re.fullmatch(r"(십억|백만|억|조|만|천)", unit):
            q = measurements.normalize_quantity(raw, default_unit=unit + " 원")
            if q is not None:
                return (q.unit, abs(q.amount))
        for word, power in (("million", 6), ("mn", 6), ("billion", 9), ("bn", 9), ("trillion", 12)):
            if re.fullmatch(word, unit, re.I):
                try:
                    return (f"scale{power}", abs(Decimal(raw) * (Decimal(10) ** power)))
                except Exception:
                    return (f"scale{power}", None)
        return (unit.casefold(), None)
    try:
        return (None, abs(Decimal(raw)))
    except Exception:
        return (None, None)


def _units_compatible(a, b) -> bool:
    """Canonical units that may verify each other (same unit or one side unspecified/scale-only)."""
    if a is None or b is None or a == b:
        return True
    sa, sb = str(a), str(b)
    if sa.startswith("scale") or sb.startswith("scale"):
        return True
    return False


def amount_key(value_token: str, unit_text: str) -> str:
    unit, amt = _amount_key(value_token, unit_text)
    if amt is None:
        return "raw:" + str(value_token).lstrip("-")
    return f"{unit}:{format(amt.normalize(), 'f') if amt != 0 else '0'}"


def _value_verified(pair: tuple[str, str], candidates: list[tuple[str, str]]) -> bool:
    """True when a bound value matches a source value directly or after unit normalization.

    Sign is ignored here (direction/sign guards own it): a signed delta column in the
    source (`-1,029.3`) verifies the summary's unsigned magnitude mention. Amounts must
    also be unit-compatible, so the same digits in another currency do not verify.
    """
    if pair in candidates:
        return True
    p_unit, p_amt = _amount_key(pair[0], pair[1])
    for cand in candidates:
        c_unit, c_amt = _amount_key(cand[0], cand[1])
        if p_amt is not None and c_amt is not None and p_amt == c_amt and _units_compatible(p_unit, c_unit):
            return True
        if cand[0].lstrip("-") == pair[0].lstrip("-"):
            if p_amt is None and c_amt is None and p_unit == c_unit:
                return True
            if p_unit is None or c_unit is None:
                return True
    return False


_PLACES = {"첫째": 1, "한": 1, "둘째": 2, "두": 2, "셋째": 3, "세": 3, "넷째": 4, "네": 4}
_PRECISION = re.compile(r"소수점?\s*(?:이하\s*)?(\d|첫째|둘째|셋째|넷째|한|두|세|네)\s*자리|"
                        r"\b(\d)\s+decimal places?\b", re.I)


def requested_places(question):
    tokens = (m[1] or m[2] for m in _PRECISION.finditer(question))
    places = {int(t) if t.isdigit() else _PLACES[t] for t in tokens}
    return places.pop() if len(places) == 1 else None


def _rounded_match(pair, candidates, places):
    """Rounding is not a free pass for unrelated values or units."""
    value, unit = pair
    quantum = Decimal(1).scaleb(-places)
    context = Context(prec=34, rounding=ROUND_HALF_UP)
    return any(u == unit and len(n) <= 24 and context.quantize(Decimal(n), quantum) == Decimal(value)
               for n, u in candidates)


def _literal_claims(question, summary, places, quotations, candidates):
    """Limit checks to direct claims, leaving corrections and inferred calculations to the reader."""
    context = question + " " + summary
    if places is None and re.search(r"반올림|약\s*\d|대략|\b(?:about|approximately|rounded)\b", context, re.I):
        return []
    if re.search(r"차이|차액|격차|합계|총합|합하|합한|합하면|합산|더하|계산|환산|"
                 r"[=÷×]|\b(?:difference|sum|total of)\b", context, re.I):
        return []
    if re.search(r"평균|\baverage\b", context, re.I):
        # A single explicitly reported average is a published measurement.
        if (sum(bool(u) for _, u in candidates) != 1
                or not any(re.search(r"평균|\baverage\b", s, re.I) for s in quotations)):
            return []
    stated = [v for v in _all_value_numbers(summary) if v[1]]
    if not stated:
        return []
    change = re.search(r"증감|변화|대비|\bchange\b", context, re.I)
    if len(stated) == 1:
        return [] if change else stated
    if re.search(r"아니라|아닙니다|확인되지|확인할 수 없|미확인", summary):
        return []
    if re.search(r"출처|인용|앞선 답|이전 답", question):
        return []
    if change or re.search(r"증가|감소|상승|하락|성장률|변동액|\b(?:growth|increase|decrease)\b", context, re.I):
        # Only check the reported endpoints of a change if two years explicitly
        # identify the amounts. A second amount can itself be the difference.
        bound = year_value_bindings(summary)
        amounts = [(y,p) for y, pairs in bound.items() for p in pairs if p[1] and p[1] not in ("%", "%p")]
        if len(amounts) != 2 or amounts[0][0] == amounts[1][0]:
            return []
        return [p for _, p in amounts]
    if len(stated) >= 3 and re.search(r"비중|비율|\bratio\b", context, re.I):
        return [p for p in stated if p[1] not in ("%", "%p")]
    return stated


_DIRECT_UNITS = frozenset({"%", "KRW", "USD", "JPY", "EUR", "GBP", "CNY",
                           "명", "대", *_COUNTERS, "분", "tonne", "kWh", "m", "m²", "L"})


def _wrong_labelled_unit(unit, labels, evidence):
    """A dimension change is certain only when the same field has one explicit unit."""
    if len(labels) != 1 or unit not in _DIRECT_UNITS:
        return False
    original = {_amount_key(*p)[0] for p in evidence.get(next(iter(labels)), ())}
    return len(original) == 1 and original <= _DIRECT_UNITS and unit not in original


def unsupported_direct_values(question, summary, quotations):
    """Locate literal amounts only when the citation actually supplies comparable units."""
    places = requested_places(question)
    candidates = [v for text in quotations for v in _all_value_numbers(text)]
    stated = _literal_claims(question, summary, places, quotations, candidates)
    if not stated:
        return []
    units = {_amount_key(n, u)[0] for n, u in candidates if u}
    comparable = units & _DIRECT_UNITS
    labels, evidence = {}, {}
    for text in quotations:
        for label, source in _metric_amounts(text, adjacent_only=True):
            evidence.setdefault(label, []).append(source)
    if evidence:
        for label, pair in _metric_amounts(summary, adjacent_only=True):
            labels.setdefault(pair, set()).add(label)
    missing = set()
    for pair in set(stated):
        unit, amount = _amount_key(*pair)
        if _wrong_labelled_unit(unit, labels.get(pair, ()), evidence):
            missing.add(pair)
            continue
        if unit not in comparable or amount is None:
            continue
        if _metric_conflict(pair, labels.get(pair, ()), evidence):
            missing.add(pair)
        elif not _value_verified(pair, candidates):
            if places is None or not _rounded_match(pair, candidates, places):
                missing.add(pair)
    if not missing:
        return []
    # A gap can be stated alone or alongside the two quoted endpoints.
    # For a gap alone require precisely two comparable operands in the citations.
    if len(stated) in (1, 3) and len(missing) == 1 and re.search(
            r"얼마나|비교|우위|앞서|앞섭|더\s*(?:높|낮|크|작|많|적)|\b(?:higher|lower|more|less|gap)\b",
            question + " " + summary, re.I):
        unit, result = _amount_key(*next(iter(missing)))
        operands = [_amount_key(*pair) for pair in stated if pair not in missing]
        if len(stated) == 1 and re.search(r"더\s*(?:높|낮|크|작|많|적)|\b(?:higher|lower|more|less)\b", summary, re.I):
            operands = [_amount_key(n, u) for n, u in candidates if u and not n.startswith("-")]
        if len(operands) == 2 and all(u == unit and n is not None for u, n in operands):
            a, b = (n for _, n in operands)
            if result == abs(a - b):
                return []
    # Retain year coordinates for the existing cell/claim-level partial-answer recovery.
    bound = [(y, pair) for y, pairs in year_value_bindings(summary).items() for pair in pairs if pair in missing]
    unbound = missing - {pair for _, pair in bound}
    return [dict(year=y, value=n, unit=u) for y, (n, u) in bound + [("", pair) for pair in sorted(unbound)]]


def has_retained_literal(cleaned, missing):
    """A partially redacted table may retain a value but no longer have a full year row."""
    from .reading_text import fold
    remaining = {pair for pair in _all_value_numbers(fold(cleaned)) if pair[1]}
    return bool(remaining) and not any((v["value"], v["unit"]) in remaining for v in missing)


def _summary_segments(summary: str) -> list[str]:
    """Summary segments keeping their trailing separators, for clause-level removal/merge."""
    text = summary or ""
    segs: list[str] = []
    last = 0
    for m in CLAUSE_SPLIT_RE.finditer(text):
        segs.append(text[last:m.end()])
        last = m.end()
    if last < len(text):
        segs.append(text[last:])
    return [s for s in segs if s.strip()]


def year_binding_clauses(summary: str, years) -> dict[str, str]:
    """First summary segment binding each requested year (verbatim, for supplement merging)."""
    req = set(years)
    out: dict[str, str] = {}
    for seg in _summary_segments(summary):
        for y in year_value_bindings(seg, req):
            if y not in out:
                out[y] = seg.strip()
    return out


def _replace_unverified_table_cells(summary: str, bad: set[tuple[str, str, str]], req) -> str:
    """Replace unverified comparison-table value cells with `확인되지 않음`, keeping verified cells."""
    lines = (summary or "").splitlines()
    header_idx = -1
    header_cols: list[tuple[int, str]] = []
    for idx, line in enumerate(lines):
        if "|" not in line:
            continue
        cols: list[tuple[int, str]] = []
        for ci, cell in enumerate(line.split("|")):
            yrs = set()
            for m in _YEAR_TOKEN_RE.finditer(cell):
                if m.group(1):
                    yrs.add(m.group(1))
                elif m.group(2) and int(m.group(2)) <= 39:
                    yrs.add(f"20{int(m.group(2)):02d}")
            yrs &= req if req else yrs
            if len(yrs) == 1:
                cols.append((ci, next(iter(yrs))))
        if len(cols) >= 2:
            header_idx, header_cols = idx, cols
            break
    if header_idx < 0:
        return summary or ""
    out = list(lines)
    header_width = len(lines[header_idx].split("|"))
    for ri in range(header_idx + 1, min(len(lines), header_idx + 10)):
        row = lines[ri]
        if not row.strip() or set(row.strip()) <= set("|-: "):
            continue
        cells = row.split("|")
        numeric_cols = [ci for ci, c in enumerate(cells) if value_tokens(c)]
        changed = False
        for order, (hci, year) in enumerate(header_cols):
            if len(cells) == header_width and hci < len(cells):
                ci = hci
            elif order < len(numeric_cols):
                ci = numeric_cols[order]
            else:
                continue
            toks = value_tokens(cells[ci])
            if not toks:
                continue
            if (year, _canonical_value(toks[0][2]), toks[0][3]) in bad:
                cells[ci] = " 확인되지 않음 "
                changed = True
        if changed:
            out[ri] = "|".join(cells)
    return "\n".join(out)


def remove_unverified_clauses(summary: str, unverified: list[dict], years) -> str:
    """Drop summary segments with an unverified year, value and unit combination.

    Comparison-table cells are replaced with `확인되지 않음` instead of dropping the row.
    """
    req = set(years) if years else None
    bad = {(str(u.get("year")), str(u.get("value")), u.get("unit", "")) for u in unverified}
    if not bad:
        return (summary or "").strip()
    summary = _replace_unverified_table_cells(summary or "", bad, req)
    unbound = {(u["value"], u["unit"]) for u in unverified if not u["year"]}
    kept: list[str] = []
    for seg in _summary_segments(summary):
        if unbound.intersection(_all_value_numbers(seg)):
            continue
        bindings = year_value_bindings(calendar_text(seg), req)
        if any((y, canon, unit) in bad for y, vals in bindings.items() for canon, unit in vals):
            continue
        kept.append(seg)
    cleaned = "".join(kept).strip()
    cleaned = re.sub(r"(?:이고|이며|이나|지만|반면|한편)\s*$", "", cleaned).strip()
    if cleaned and cleaned[-1] not in ".!?…|":
        cleaned += "."
    return cleaned

def _metric_amounts(text, *, adjacent_only=False):
    """Use explicit prose labels only. A grouped table header cannot identify one amount."""
    for segment in _summary_segments(text):
        previous = 0
        for start, end, token, unit in value_tokens(segment):
            prefix = segment[previous:start]
            previous = end
            if adjacent_only:
                matches = list(metric_matches(prefix))
                if not unit or len(matches) != 1:
                    continue
                _, stop, label = matches[0]
                if re.fullmatch(r"\s*(?:은|는|이|가|[:：]|is|was)?\s*", prefix[stop:], re.I):
                    yield label, (_canonical_value(token), unit)
                continue
            labels = extract_metrics(prefix)
            if len(labels) == 1:
                yield labels[0], (_canonical_value(token), unit)


def _metric_conflict(pair, labels, evidence):
    # Only reject an explicit swap. Unlabelled cells and ambiguous aliases
    # are handled by the ordinary unit, year and table checks.
    if len(labels) != 1:
        return False
    metric = next(iter(labels))
    if metric not in evidence or _value_verified(pair, evidence[metric]):
        return False
    return any(_value_verified(pair, vals) for name, vals in evidence.items() if name != metric)


def unverified_values(summary, quotations, requested, *, derived_change, direct):
    """Check year-bound values plus explicit unit-bearing amounts in short answers."""
    # Typed, calculation and comparison plans have their own checks for
    # derived amounts. Only direct free-text claims need the unbound pass.
    if not direct and not requested:
        return []
    bindings = year_value_bindings(summary, requested or None)
    bound = {pair for vals in bindings.values() for pair in vals}
    unbound = [pair for pair in _all_value_numbers(summary) if pair[1] and pair not in bound]
    if direct and unbound:
        bindings[""] = list(dict.fromkeys(unbound))
    if not bindings:
        return []

    candidates = []
    owners = {}
    by_metric = {}
    for text in quotations:
        candidates.extend(_all_value_numbers(text))
        for year, values in year_value_bindings(text, requested or None).items():
            for pair in values:
                owners.setdefault(amount_key(*pair), set()).add(year)
        for metric, pair in _metric_amounts(text):
            by_metric.setdefault(metric, []).append(pair)
    labels = {}
    for metric, pair in _metric_amounts(summary):
        labels.setdefault(pair, set()).add(metric)

    source_rates = [p for p in candidates if p[1] in ("%", "%p")]
    has_amounts = any(u not in ("", "%", "%p") for _, u in candidates)
    missing = []
    for year, values in bindings.items():
        for i, pair in enumerate(values):
            canon, unit = pair
            # A relative growth rate may use monetary/count operands. A comparison
            # cue alone never proves an arbitrary rate or a percentage-point delta.
            if derived_change and unit == "%" and (not source_rates or has_amounts and len(source_rates) == 1):
                continue
            if not year and unit in ("대", "개", "명", "건", "배", "톤") and not labels.get(pair):
                # Enumerated items, report counts and explanatory prose.
                continue
            years = owners.get(amount_key(*pair), set())
            swapped = year and i == 0 and years and year not in years
            # A bare cell on the same page cannot turn a percent into a point difference.
            comparable = source_rates if unit == "%p" and source_rates else candidates
            if (swapped or not _value_verified(pair, comparable)
                    or (direct and _metric_conflict(pair, labels.get(pair, ()), by_metric))):
                missing.append({"year": year, "value": canon, "unit": unit})
    return missing
