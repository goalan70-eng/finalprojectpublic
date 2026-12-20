"""Scale, currency, period and numeric evidence checks."""
from decimal import Decimal, InvalidOperation
import re
from typing import Callable, Iterable

from .reading_text import squash

# ---- unit check ---------------------------------------------------------------------------------------------------

SCALE = {"trillion": (1e12, "조"), "billion": (1e9, "십억"), "억": (1e8, "억"), "million": (1e6, "백만"), "thousand": (1e3, "천")}
DECLARED = (("trillion", r"trillions? of|\(\s*trillions?\b|\btrillions?\s*\)|in trillions|\btr?n\b|단위\s*[:：]?\s*조\s*(?:원|엔)|\b단위\s*[:：]?\s*조\b"),
            ("billion", r"billions? of|\(\s*billions?\b|\bbillions?\s*\)|in billions|\bbn\b|단위\s*[:：]?\s*십억\s*(?:원|엔|달러)|\(\s*십억\s*(?:원|엔|달러)\s*\)"),
            ("억", r"단위\s*[:：]?\s*억(?:\s*(?:원|엔|달러))?(?![가-힣])|\(\s*억\s*(?:원|엔|달러)\s*\)"),
            ("million", r"millions? of|\(\s*millions?\b|\bmillions?\s*\)|in millions|\bmn\b|단위\s*[:：]?\s*백만\s*(?:원|엔|달러)|\(\s*백만\s*(?:원|엔|달러)\s*\)"),
            ("thousand", r"thousands? of|\(\s*thousands?\b|\bthousands?\s*\)|in thousands|단위\s*[:：]?\s*천\s*(?:원|엔|대)"))
INLINE = {"trillion": "trillion", "trillions": "trillion", "trn": "trillion", "tn": "trillion", "billion": "billion",
          "billions": "billion", "bn": "billion", "million": "million", "millions": "million", "mn": "million",
          "thousand": "thousand"}
INLINE_KO = {"조": "trillion", "십억": "billion", "억": "억", "백만": "million"}
_NUMBER = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
# A scale word the summary itself denies ("3,900.0억 엔 단위가 아니라 …") is not a claim.
# Also require a valid Korean unit/particle/whitespace boundary after the scale syllable so
# ordinary Hangul words starting with 조/만/천/억 (e.g. "Q1 2026 조정 매출", "2025 조건", "2026 만료")
# are NEVER misparsed as "2026조"!
_KO_UNIT_BOUNDARY = r"(?=$|[\s,.;:?!)\]/~–\-]|(?:원|엔|달러|유로|파운드|위안|대|명|개|톤|주|여|씩|쯤|은|는|이|가|을|를|에|의|로|으|도|과|와|및|입|였|됐))"
_PERIOD_YEAR_PREFIX = re.compile(r"(?:Q[1-4]|[1-4]Q|FYE?|1H|2H|H[12])\s*$", re.I)
KOREAN = re.compile(
    rf"(?<![\d.,])({_NUMBER})\s*(십억|억|조|백만|천만|만|천){_KO_UNIT_BOUNDARY}"
    r"(?!\s*(?:엔|원|달러|유로)?\s*(?:단위)?\s*(?:가|이)?\s*아니)"
)


# "2조 6,770억": one amount written with two scale words. Read as one value, never as "2조" and "6,770억" apart.
COMPOSITE = re.compile(r"(?<![\d.,])(\d{1,3}(?:,\d{3})+|\d+)\s*조\s*(\d{1,3}(?:,\d{3})?|\d{1,4})\s*억")


def _digits(value: float) -> str:
    """The significant digits of an amount: the same for 2,677 billion and 26조 7,700억, whatever their size."""
    return str(int(round(value))).strip("0")


def korean_amount(value: float) -> str:
    def trim(x):
        return f"{x:,.2f}".rstrip("0").rstrip(".")
    if value >= 1e12:
        jo, rest = int(value // 1e12), (value % 1e12) / 1e8
        return f"{jo:,}조" + (f" {trim(rest)}억" if rest >= 0.005 else "")
    if value >= 1e8:
        return f"{trim(value / 1e8)}억"
    if value >= 1e4:
        return f"{trim(value / 1e4)}만"
    return trim(value)


# Added 2026-12-08 (code review: the check told the model to turn right values into wrong ones).
HUNDRED_MILLION = re.compile(r"(?i)(?<![\d.,])100\s*millions?\b(?:\s+of\b)?")   # "(100 millions of yen)" declares 억
_COUNTED = r"대|명|개|건|톤|주|units?|vehicles?|cars?|customers?|people|persons?|employees?|shares?|tons?|tonnes?|subscribers?|users?|stores?|households?"
COUNT_DECLARED = re.compile(rf"(?i)\s*(?:{_COUNTED})")     # right after a declared scale: it counts things, not money
UNIT_CLAUSE = re.compile(r"단위\s*[:：]?\s*([^)\]\n]{1,40})")   # "(단위: 천대, 억원)": every unit of the list is read
CLAUSE_SCALE = re.compile(r"(조|십억|억|백만|천)\s*(원|엔|달러|대|명|주|톤|개|건)")
# A count word after the summary's number ("1,345만 대"): that number is a count ("대비", "개선" … are not count words).
COUNT_AFTER = re.compile(r"\s*(?:대(?!비)|명(?!목)|개(?!선|월|년)|건(?!설|전|강)|톤|가구|곳)")


def _inline(number: str, text: str) -> set[str]:
    """The scale words this text writes right after the number."""
    found = {INLINE[word.lower()] for word in re.findall(
        rf"(?<![\d.,]){re.escape(number)}[ \t]*(trillions?|billions?|millions?|thousand|trn|tn|bn|mn)\b", text, re.I)}
    found.update(INLINE_KO[word] for word in re.findall(
        rf"(?<![\d.,]){re.escape(number)}[ \t]*(조|십억|억|백만)[ \t]*(?:원|엔|달러)", text))
    return found


def declared(text: str, kind: str = "money") -> set[str]:
    """The scales a page declares for amounts of money (`kind` "money") or for counted things ("count").

    "Thousands of customers" in a sentence and "(단위: 천대, 억원)" declare a scale for counts next to one for money;
    read as one list they either switched the check off or tied a money amount to the count's scale. A declaration
    followed by no count word is taken as money."""
    found = set()
    for match in HUNDRED_MILLION.finditer(text):
        if (kind == "count") == bool(COUNT_DECLARED.match(text, match.end())):
            found.add("억")
    text = HUNDRED_MILLION.sub(" ", text)   # "100 millions of yen" is not "millions of yen"
    for name, pattern in DECLARED:
        for match in re.finditer(pattern, text, re.I):
            counted = match.group(0).endswith("대") or COUNT_DECLARED.match(text, match.end())
            if (kind == "count") == bool(counted):
                found.add(name)
    for clause in UNIT_CLAUSE.findall(text):
        for word, thing in CLAUSE_SCALE.findall(clause):
            if (kind == "count") == (thing not in ("원", "엔", "달러")):
                found.add(INLINE_KO.get(word, "thousand"))
    return found


def scale_of(number: str, text: str, kind: str = "money") -> str | None:
    """The scale a page gives this number: a scale word right after it, else the page's single declared scale."""
    inline = _inline(number, text)
    if inline:  # two different scale words for one number: the page is not clear enough to judge
        return inline.pop() if len(inline) == 1 else None
    found = declared(text, kind)
    return found.pop() if len(found) == 1 else None


_KO_SCALE_DEC = {
    "조": Decimal("1e12"),
    "십억": Decimal("1e9"),
    "억": Decimal("1e8"),
    "천만": Decimal("1e7"),
    "백만": Decimal("1e6"),
    "만": Decimal("1e4"),
    "천": Decimal("1e3"),
}
_EN_SCALE_DEC = {
    "trillion": Decimal("1e12"), "trillions": Decimal("1e12"), "trn": Decimal("1e12"), "tn": Decimal("1e12"),
    "billion": Decimal("1e9"), "billions": Decimal("1e9"), "bn": Decimal("1e9"),
    "million": Decimal("1e6"), "millions": Decimal("1e6"), "mn": Decimal("1e6"), "m": Decimal("1e6"),
    "thousand": Decimal("1e3"), "thousands": Decimal("1e3"),
}
_CURRENCY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("EUR", re.compile(r"€|\beur\b|\beuros?\b|유로", re.I)),
    ("USD", re.compile(r"us\$|\busd\b|\bu\.s\.\s*dollars?\b|\bdollars?\b|미국\s*달러|미\s*달러|달러|\$", re.I)),
    ("JPY", re.compile(r"¥|\bjpy\b|\byen\b|엔(?![가-힣])", re.I)),
    ("KRW", re.compile(r"₩|\bkrw\b|\bwon\b|원(?![가-힣]|가|인|문|래)", re.I)),
    ("GBP", re.compile(r"£|\bgbp\b|\bpounds?\b|파운드", re.I)),
    ("CNY", re.compile(r"\bcny\b|\brmb\b|위안", re.I)),
)
_CURRENCY_LABEL = {"EUR": "EUR(유로)", "USD": "USD(달러)", "JPY": "JPY(엔)", "KRW": "KRW(원)", "GBP": "GBP(파운드)", "CNY": "CNY(위안)"}
_EN_PREFIX_MONEY_RE = re.compile(
    rf"(?P<cur>€|us\$|\$|¥|₩|£|\b(?:eur|usd|jpy|krw|gbp|cny)\b)\s*(?P<num>{_NUMBER})\s*(?P<scale>trillions?|billions?|millions?|thousands?|trn|tn|bn|mn|m)(?![A-Za-z])",
    re.I,
)
_EN_SUFFIX_MONEY_RE = re.compile(
    rf"(?<![\d.,])(?P<num>{_NUMBER})\s*(?P<scale>trillions?|billions?|millions?|thousands?|trn|tn|bn|mn)\s*(?P<cur>euros?|eur|€|us\$|usd|u\.s\.\s*dollars?|dollars?|\$|yen|jpy|¥|won|krw|₩|pounds?|gbp|£|cny|rmb)(?![A-Za-z])",
    re.I,
)


def _to_decimal_safe(raw: str) -> Decimal | None:
    try:
        return Decimal(raw.replace(",", ""))
    except (InvalidOperation, ValueError):
        return None


def _sig_digits_dec(amount: Decimal) -> str:
    q = amount.copy_abs().normalize()
    s = format(q, "f").replace(".", "").strip("0")
    return s


def _is_power_of_10_mismatch(a: Decimal, b: Decimal) -> bool:
    if a <= 0 or b <= 0:
        return False
    big, small = (a, b) if a > b else (b, a)
    if (big - small) <= max(Decimal("1"), small * Decimal("0.005")):
        return False
    ratio = big / small
    for p in (10, 100, 1000, 10000, 100000, 1000000):
        target = Decimal(p)
        if abs(ratio - target) <= target * Decimal("0.005"):
            return True
    return False


def _detect_currencies(text: str | None) -> set[str]:
    if not text:
        return set()
    return {code for code, pat in _CURRENCY_PATTERNS if pat.search(text)}


def _extract_source_canonical_amounts(quote_text: str, page_text: str, kind: str) -> list[tuple[str, str, Decimal, str | None]]:
    """Return list of `(src_num, scale_name, canonical_amount, currency_or_None)` from cited page."""
    out: list[tuple[str, str, Decimal, str | None]] = []
    seen_pairs: set[tuple[str, str]] = set()
    page_curs = _detect_currencies(page_text)
    single_page_cur = next(iter(page_curs)) if len(page_curs) == 1 else None
    num_pat = re.compile(rf"(?<![\d.,])({_NUMBER})(?![\d,]|\.\d)")

    def add_from(text_blob: str, *, require_distinctive: bool) -> None:
        for m in num_pat.finditer(text_blob):
            n_str = m.group(1)
            distinctive = "." in n_str or len(re.sub(r"\D", "", n_str)) >= 4
            inline_scales = _inline(n_str, text_blob)
            if require_distinctive and not distinctive and not inline_scales:
                continue
            sc = scale_of(n_str, page_text, kind)
            if not sc or sc not in SCALE:
                continue
            if (n_str, sc) in seen_pairs:
                continue
            val = _to_decimal_safe(n_str)
            if val is None or val <= 0:
                continue
            seen_pairs.add((n_str, sc))
            local_ctx = text_blob[max(0, m.start() - 12):min(len(text_blob), m.end() + 24)]
            local_curs = _detect_currencies(local_ctx)
            cur = next(iter(local_curs)) if len(local_curs) == 1 else single_page_cur
            out.append((n_str, sc, val * Decimal(str(int(SCALE[sc][0]))), cur))

    add_from(quote_text, require_distinctive=False)
    add_from(page_text, require_distinctive=True)
    return out


def unit_flags(summary: str, quotes: list[dict], page_text: Callable[[str], str | None]) -> list[dict]:
    """Numbers the summary gives a scale or currency that the cited page's own unit contradicts.

    Checks both direct scale-word contradictions AND canonical `(currency, amount)` normalization
    across EUR/USD/JPY/KRW/GBP/CNY and Korean/English scales (e.g. `€4,404mn == 4,404백만 유로 == 44.04억 유로`,
    while `4,404억 유로`, `440.4억 유로`, `€4,404bn`, and `4,404백만 달러` are caught).
    """
    flags, seen = [], set()
    summary = summary or ""
    for amount in COMPOSITE.finditer(summary):
        whole = " ".join(amount.group(0).split())
        value = float(amount.group(1).replace(",", "")) * 1e12 + float(amount.group(2).replace(",", "")) * 1e8
        for quote in quotes:
            text = page_text(quote["ref"])
            if text is None or whole in seen or squash(whole) in squash(text):
                continue
            for number in re.findall(rf"(?<![\d.,])(?:{_NUMBER})(?![\d,]|\.\d)", quote["text"]):
                scale = scale_of(number, text)
                source = float(number.replace(",", "")) * SCALE[scale][0] if scale else None
                if source and _digits(source) == _digits(value) and round(source) != round(value):
                    seen.add(whole)
                    right = korean_amount(source)
                    flags.append({"kind": "unit", "ref": quote["ref"].strip(), "note": (
                        f"요약의 '{whole}'는 {quote['ref'].strip()} 쪽의 숫자 {number}을 옮긴 것인데, 그 쪽의 단위는 {scale}입니다. "
                        f"{number} {scale} = {right}이므로 '{whole}'는 틀립니다. '{right}'로 고치세요.")})
                    break
    body = COMPOSITE.sub(lambda amount: " " * len(amount.group(0)), summary)
    for claim in KOREAN.finditer(body):
        number, unit = claim.group(1), claim.group(2)
        if re.fullmatch(r"(?:19|20)\d{2}", number) and _PERIOD_YEAR_PREFIX.search(body[max(0, claim.start() - 8):claim.start()]):
            continue
        kind = "count" if COUNT_AFTER.match(body, claim.end()) else "money"
        distinctive = "." in number or len(re.sub(r"\D", "", number)) >= 4
        present = re.compile(rf"(?<![\d.,]){re.escape(number)}(?![\d,]|\.\d)")
        for quote in quotes:
            text = page_text(quote["ref"])
            if text is None or (number, unit) in seen:
                continue
            if squash(number + unit) in squash(text):  # the page itself writes it this way
                continue
            if distinctive:
                scale = scale_of(number, text, kind) if present.search(quote["text"]) or present.search(text) else None
            else:
                own = _inline(number, quote["text"])
                scale = own.pop() if len(own) == 1 else None
            if scale and SCALE[scale][1] != unit:
                seen.add((number, unit))
                right = korean_amount(float(number.replace(",", "")) * SCALE[scale][0])
                exact_same = f"{number}{SCALE[scale][1]}"
                fix = f"'{right}'" if right == exact_same else f"'{right}' 또는 '{exact_same}'"
                flags.append({"kind": "unit", "ref": quote["ref"].strip(), "note": (
                    f"요약의 '{number}{unit}'는 {quote['ref'].strip()} 쪽의 숫자 {number}을 옮긴 것인데, 그 쪽의 단위는 {scale}입니다. "
                    f"{number} {scale} = {right}이므로 '{number}{unit}'는 틀립니다. {fix}로 고치세요.")})

    # Canonical (currency, normalized_amount) pass: catches converted 10x/100x scale errors
    # (e.g. '440.4억 유로', '4.404억 유로', '€4,404bn') and currency swaps ('4,404백만 달러' vs EUR),
    # while accepting all mathematically equivalent expressions ('€4,404mn == 4,404백만 유로 == 44.04억 유로').
    canonical_claims: list[tuple[str, str, Decimal, str | None, str, tuple]] = []
    for claim in KOREAN.finditer(body):
        num_s, unit_s = claim.group(1), claim.group(2)
        if re.fullmatch(r"(?:19|20)\d{2}", num_s) and _PERIOD_YEAR_PREFIX.search(body[max(0, claim.start() - 8):claim.start()]):
            continue
        if (num_s, unit_s) in seen:
            continue
        kind = "count" if COUNT_AFTER.match(body, claim.end()) else "money"
        val = _to_decimal_safe(num_s)
        mult = _KO_SCALE_DEC.get(unit_s)
        if val is None or mult is None or val <= 0:
            continue
        after_ctx = body[claim.end():min(len(body), claim.end() + 14)]
        curs = _detect_currencies(after_ctx)
        cur = next(iter(curs)) if len(curs) == 1 else None
        raw_span = (claim.group(0) + (after_ctx.split()[0] if cur and after_ctx.split() else "")).strip("., ")
        canonical_claims.append((raw_span, num_s, val * mult, cur, kind, (num_s, unit_s)))
    for pat in (_EN_PREFIX_MONEY_RE, _EN_SUFFIX_MONEY_RE):
        for m in pat.finditer(body):
            num_s = m.group("num")
            sc_s = m.group("scale").lower()
            val = _to_decimal_safe(num_s)
            mult = _EN_SCALE_DEC.get(sc_s)
            if val is None or mult is None or val <= 0:
                continue
            curs = _detect_currencies(m.group("cur"))
            cur = next(iter(curs)) if len(curs) == 1 else None
            canonical_claims.append((m.group(0).strip(), num_s, val * mult, cur, "money", (num_s, sc_s)))

    for raw_span, num_s, claim_amt, claim_cur, kind, dedup_key in canonical_claims:
        if dedup_key in seen:
            continue
        claim_sig = _sig_digits_dec(claim_amt)
        if len(claim_sig) < 3:
            continue  # Never tie short whole numbers ('3조 원대', '5만 대') to unrelated digits
        for quote in quotes:
            text = page_text(quote["ref"])
            if text is None or dedup_key in seen:
                continue
            if squash(raw_span) in squash(text):
                continue
            sources = _extract_source_canonical_amounts(quote["text"], text, kind)
            if not sources:
                continue
            # 1. Check whether ANY source amount matches `claim_amt` within 0.5% rounding tolerance
            exact_matches = [
                src for src in sources
                if abs(claim_amt - src[2]) <= max(Decimal("1"), src[2] * Decimal("0.005"))
            ]
            if exact_matches:
                # Scale matches! Verify currency consistency when summary & page each declare one unambiguous currency
                if kind == "money" and claim_cur is not None:
                    page_curs = _detect_currencies(text)
                    src_curs = {s[3] for s in exact_matches if s[3]}
                    if len(src_curs) == 1 and claim_cur not in src_curs and claim_cur not in page_curs:
                        src_cur = next(iter(src_curs))
                        seen.add(dedup_key)
                        flags.append({"kind": "unit", "ref": quote["ref"].strip(), "note": (
                            f"요약의 '{raw_span}' 통화({_CURRENCY_LABEL.get(claim_cur, claim_cur)})가 "
                            f"{quote['ref'].strip()} 원문 통화({_CURRENCY_LABEL.get(src_cur, src_cur)})와 다릅니다. "
                            "원문 통화 그대로 표기하세요.")})
                continue
            # 2. No source amount matched: detect converted power-of-10 scale errors (10x, 100x, 1000x...)
            if re.search(rf"(?<![\d.,]){re.escape(num_s)}(?![\d,]|\.\d)", text):
                # Same literal number exists on the page; if it's an English scaled claim (e.g. €4,404bn), still check!
                if dedup_key[1] in _KO_SCALE_DEC:
                    continue
            for src_num, src_sc, src_amt, src_cur in sources:
                src_sig = _sig_digits_dec(src_amt)
                if len(src_sig) < 3 or src_sig != claim_sig:
                    continue
                if _is_power_of_10_mismatch(claim_amt, src_amt):
                    seen.add(dedup_key)
                    right = korean_amount(float(src_amt))
                    cur_txt = f" {_CURRENCY_LABEL.get(src_cur, src_cur)}" if src_cur else ""
                    flags.append({"kind": "unit", "ref": quote["ref"].strip(), "note": (
                        f"요약의 '{raw_span}'(정규화 {int(claim_amt):,})는 {quote['ref'].strip()} 원문 "
                        f"{src_num} {src_sc}{cur_txt}(정규화 {int(src_amt):,} = {right})과 배율이 다릅니다. "
                        f"'{right}' 또는 원문 단위로 고치세요.")})
                    break
    return flags


# ---- period check -------------------------------------------------------------------------------------------------

# Years written relative to the report's own date. "전년" is left out: it mostly appears in "전년 대비/동기", a comparison
# basis rather than a year the reader has to place.
RELATIVE_YEAR = re.compile(r"금년|올해|내년|작년|지난해|내후년|명년|익년|(?i:\b(?:this|next|last)\s+year\b)")
# A four-digit year in the summary; a number followed by an amount or count word is not a year.
YEAR = re.compile(r"(?<![\d.,])((?:19|20)\d{2})(?![\d,]|\.\d|\s*(?:억|조|만|천|백|원|엔|달러|대|%|명|개|건|톤|배))")


def period_flags(summary: str, quotes: list[dict], page_text: Callable[[str], str | None],
                 also: Iterable[str] = ()) -> list[dict]:
    """A year in the summary that turns a quote's relative year (금년, 내년, next year …) into a calendar year that
    neither the quotes nor the cited pages write.

    Development question DEV-EXP-017: the page gives "금년과 내년 각각 △0.45%p, △0.60%p" and no forecast year; an
    answer that says 2025e and 2026e states a period the report does not. A year any quote or cited page writes is
    left alone (the report may date itself there); so is every summary when no quote holds a relative year.
    `also` holds other text whose years count as written: the titles of the cited reports and the question
    (2026-12-08: "2026년 3분기 실적" in the title and "2026년 전망은?" in the question, and a correct answer kept the flag).
    """
    relative = [quote for quote in quotes if RELATIVE_YEAR.search(quote["text"])]
    if not relative:
        return []
    written = " ".join([quote["text"] for quote in quotes] + [page_text(quote["ref"]) or "" for quote in quotes] + list(also))
    unsupported = sorted(set(YEAR.findall(summary or "")) - set(re.findall(r"(?<!\d)((?:19|20)\d{2})(?!\d)", written)))
    if not unsupported:
        return []
    words = sorted({word for quote in relative for word in RELATIVE_YEAR.findall(quote["text"])})
    where = ", ".join(sorted({quote["ref"].strip() for quote in relative}))
    return [{"kind": "period", "ref": where, "note": (
        f"인용한 {where}의 원문은 기간을 '{'·'.join(words)}'처럼 보고서 시점 기준으로 적었고, 요약의 "
        f"{', '.join(unsupported)}년은 인용문과 인용한 쪽 어디에도 없습니다. 원문에 없는 연도로 바꾸지 말고 원문 표현을 그대로 "
        "쓰세요. 연도를 밝히려면 그 연도가 적힌 쪽(발행일 등)을 읽고 인용하세요.")}]


# ---- numbers the read text does not hold --------------------------------------------------------------------------

MAX_UNMATCHED = 12
_PAGE_MARK = re.compile(r"\bD\d{1,4}\s*:\s*p\s*\d+(?:\s*[-–~]\s*\d+)?")
_SUMMARY_NUMBER = re.compile(rf"(?<![\d.,A-Za-z])({_NUMBER})(?![\d,]|\.\d)(\s*%p?)?")
_PLAIN_YEAR = re.compile(r"(?:19|20)\d{2}")
# Dates that read like numbers (2026-12-08): "2026.12" (year and month, unless a unit follows) and "'26.2Q".
_DATE = re.compile(r"(?<![\d.,])(?:19|20)\d{2}\.(?:0?[1-9]|1[0-2])(?![\d,])(?!\s*(?:%|조|억|만|천|원|엔|달러|배|p))"
                   r"|['’‘]\d{2}(?:\.\d{1,2})?(?![\d,])")
# One amount written in parts: "2조 6,770억", "12만 3,400", "123억 4,500만". Read as one value when it has two or more
# parts ("3,400" of "12만 3,400대" was named as a number of its own).
_PART = r"\d{1,3}(?:,\d{3})+|\d+"
AMOUNT = re.compile(rf"(?<![\d.,])(?:({_PART})\s*조\s*)?(?:({_PART})\s*억\s*)?"
                    rf"(?:({_PART})\s*만\s*(?:({_PART})(?![\d,]|\.\d)(?!\s*(?:년|월|일|분기|천|백|십|조|억|만|%)))?)?")


def _significant(number: str) -> str:
    return re.sub(r"\D", "", number).strip("0")


def _held(digits: str, written: set[str]) -> bool:
    """The page writes these digits, or a longer number that is cut or rounded to them (35,680,793 for 3,568만)."""
    if digits in written:
        return True
    size = len(digits)
    for longer in written:
        if len(longer) <= size:
            continue
        if longer.startswith(digits):
            return True
        if str(int(longer[:size]) + (longer[size] >= "5")).rstrip("0") == digits:
            return True
    return False


def numbers_not_in(summary: str, texts: list[str]) -> list[str]:
    """Numbers of the summary that none of these page texts holds, as the summary writes them and in its order.

    Used when a page was looked at as a picture: such a number was read off the picture or worked out by the model,
    and the program has no stored text to compare it with. Digits are compared without separators, decimal point and
    scale ("2조 6,770억" holds 2,677; 3,568만 holds 35,680,793), so a number is named only when no page writes its
    digits at all. Short whole numbers (counts, quarters, months), plain years and page marks are left alone: they
    repeat on every page and say nothing either way. A percentage is always looked up.
    """
    written = {digits for text in texts for number in re.findall(_NUMBER, text or "") if (digits := _significant(number))}
    blank = lambda match: " " * len(match.group(0))
    body = _DATE.sub(blank, _PAGE_MARK.sub(blank, summary or ""))
    found = []

    def whole(amount):
        """An amount of two or more parts: named as one when no page holds its digits, and taken out of the text."""
        parts = [float(part.replace(",", "")) if part else None for part in amount.groups()]
        if sum(part is not None for part in parts) < 2:
            return amount.group(0)
        value = sum(part * size for part, size in zip(parts, (1e12, 1e8, 1e4, 1)) if part is not None)
        if not _held(_digits(value), written):
            found.append((amount.start(), " ".join(amount.group(0).split())))
        return blank(amount)

    for match in _SUMMARY_NUMBER.finditer(AMOUNT.sub(whole, body)):
        number, percent = match.group(1), "".join((match.group(2) or "").split())
        digits = _significant(number)
        distinctive = "." in number or len(re.sub(r"\D", "", number)) >= 3 or bool(percent)
        if not digits or not distinctive or (not percent and _PLAIN_YEAR.fullmatch(number)):
            continue
        if not _held(digits, written):
            found.append((match.start(), number + percent))
    return list(dict.fromkeys(label for _, label in sorted(found)))[:MAX_UNMATCHED]
