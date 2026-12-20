"""Check numeric integrity, table arithmetic, and direction in cited answers."""

from __future__ import annotations

from decimal import Decimal
import re
from typing import Iterable

from .rate_evidence import rate_conflict
from .value_checks import amount_key, CLAUSE_SPLIT_RE, value_tokens, without_calendar_days, year_value_bindings
from .verification_scope import (
    _YOY_HINT_RE,
    canonical_entity,
    compact,
    ConversationSlots,
    extract_periods,
)


_NEG_WORDING_RE = re.compile(
    r"적자|손실|감소|하락|축소|줄었|줄어|낮아|위축|급감|마이너스|음수|부진|영업손실|순손실",
    re.I,
)
_NEG_QUESTION_RE = re.compile(
    r"낮추|낮아|하락폭|감소폭|줄어들|줄어드|축소폭|손실폭|적자폭|떨어지|decline|drop|reduce|decrease|fall",
    re.I,
)
_POS_WORDING_RE = re.compile(
    r"상승|증가|확대|개선|흑자|플러스|늘었|늘어|높아|급증|올랐|올라|오르|상향|반등|회복|호전|상회|"
    r"\b(?:increase[ds]?|increasing|rise[ns]?|rose|rising|grew|grow(?:s|ing|n)?|"
    r"higher|upward|gain(?:ed|s)?|expand(?:ed|s)?|surplus|positive)\b",
    re.I,
)
_CLAUSE_METRIC_RE = re.compile(
    r"영업이익률|순이익률|매출총이익률|영업이익|당기순이익|순이익|영업손실|순손실|매출액|매출|"
    r"성장률|실업률|물가상승률|물가|인플레이션|금리|환율|이익률|마진율?|수익률|점유율|비중|보급률|이용률|"
    r"비용|원가|부채|자산|현금흐름|투자액?|수출액?|수입액?|생산량|판매량|가격|지출|잔액|"
    r"\b(?:operating\s+margin|net\s+margin|gross\s+margin|operating\s+(?:income|profit)|net\s+income|"
    r"revenue|sales|margin|growth|inflation|ebitda?|fcf|capex|eps|roe|roa|share|rate|ratio)\b",
    re.I,
)
_QUESTION_SEG_SPLIT_RE = re.compile(
    r"\s*(?:,|;|및|그리고|\band\b)\s*|(?<=[가-힣A-Za-z0-9])(?:와|과)(?=\s+[가-힣A-Za-z])",
    re.I,
)


def _enclosing_clause_bounds(text: str, start: int, end: int) -> tuple[int, int]:
    """Return `(clause_start, clause_end)` containing `[start, end)` without crossing sentence/clause boundaries."""
    c_start = 0
    for m in CLAUSE_SPLIT_RE.finditer(text[:start]):
        c_start = m.end()
    c_end = len(text)
    m_after = CLAUSE_SPLIT_RE.search(text[end:])
    if m_after:
        c_end = end + m_after.start()
    return c_start, c_end


def _extract_metric_stems(text: str) -> set[str]:
    stems: set[str] = set()
    for m in _CLAUSE_METRIC_RE.finditer(text or ""):
        token = re.sub(r"\s+", " ", m.group(0).strip().lower())
        if token in ("매출액", "매출"):
            token = "매출"
        elif token in ("당기순이익", "순이익"):
            token = "순이익"
        elif token in ("투자액", "투자"):
            token = "투자"
        elif token in ("수출액", "수출"):
            token = "수출"
        elif token in ("수입액", "수입"):
            token = "수입"
        stems.add(token)
    for m in re.finditer(r"([가-힣]{2,8})\s*(?:감소폭|하락폭|축소폭|손실폭|적자폭)", text or ""):
        w = m.group(1)
        if w not in ("얼마", "얼마나", "전년", "올해", "금년", "내년"):
            stems.add("매출" if w == "매출액" else w)
    return stems


def _decline_magnitude_applies(question: str, clause: str) -> bool:
    """Allow an unsigned decline magnitude ONLY when the question asks for this metric's reduction unambiguously."""
    if not question or not _NEG_QUESTION_RE.search(question):
        return False
    segs = [s.strip() for s in _QUESTION_SEG_SPLIT_RE.split(question) if s and s.strip()]
    decline_metrics: set[str] = set()
    other_metrics: set[str] = set()
    for seg in segs:
        seg_metrics = _extract_metric_stems(seg)
        if _NEG_QUESTION_RE.search(seg):
            decline_metrics |= seg_metrics
        else:
            other_metrics |= seg_metrics
    other_metrics -= decline_metrics
    clause_metrics = _extract_metric_stems(clause)
    if other_metrics:
        # Multi-metric question where at least one metric is NOT decline-framed:
        # require this clause to identify a decline-asked metric and never a non-decline metric.
        if clause_metrics & other_metrics:
            return False
        if not decline_metrics or not (clause_metrics & decline_metrics):
            return False
        return True
    # Single-metric (or all-decline) question: block only if the clause clearly names an unrelated metric.
    if decline_metrics and clause_metrics and not (clause_metrics & decline_metrics):
        return False
    return True


def number_integrity_flags(summary: str, quotes: list[dict], page_text=None, *, question: str = "") -> list[dict]:
    """Block omitted negative signs and swapped year-number bindings (Plan Step 1 Row 5)."""
    if not summary or not quotes:
        return []
    ref = quotes[0].get("ref", "").strip()
    summary = without_calendar_days(summary)
    quote_texts = [without_calendar_days(q["text"]) for q in quotes if isinstance(q, dict) and q.get("text")]
    if not quote_texts:
        return []

    conflict = rate_conflict(question, summary, quote_texts)
    if conflict:
        kind, note = conflict
        return [dict(kind=kind, ref=ref, detail=note, note=note)]

    # Use the same amount and unit normalization as the evidence check.
    # Preserve the original clause offsets for explicit signs and decline wording.
    negative, positive = set(), set()
    for text in quote_texts:
        for start, _, token, unit in value_tokens(text, for_sign=True):
            minus = token.startswith("-") or re.search(r"[-−△▲]\s*$", text[max(0, start - 8):start])
            target = negative if minus else positive
            target.add(amount_key(token, unit))
            # Tables may declare the unit separately from the quoted row.
            target.add(amount_key(token, ""))
    strictly_neg = negative - positive
    for start, end, token, unit in (value_tokens(summary, for_sign=True) if strictly_neg else ()):
        if amount_key(token, unit) not in strictly_neg and amount_key(token, "") not in strictly_neg:
            continue
        start += int(summary[start] in "+-")
        mag = token.lstrip("+-")
        c_start, c_end = _enclosing_clause_bounds(summary, start, end)
        clause = summary[c_start:c_end]
        prefix = summary[max(c_start, start - 18):start]
        suffix = summary[end:min(c_end, end + 24)]
        # First: an explicit '+' sign directly on a strictly negative source value is ALWAYS a sign reversal.
        if re.search(r"[+＋]\s*$", prefix):
            return [{
                "kind": "direction",
                "ref": ref,
                "detail": f"원문의 음수 수치(-{mag})가 양수 부호(+{mag})로 반전되었습니다.",
                "note": f"원문은 음수(-{mag})입니다. 양수(+)로 표기하지 말고 원문의 부호와 방향을 그대로 적으세요.",
            }]
        # Explicit negative sign (-, −, △, ▲) immediately precedes the number.
        if re.search(r"[-−△▲]\s*$", prefix):
            continue
        # Contradictory upward/positive wording in the same clause blocks BEFORE any decline exception.
        if _POS_WORDING_RE.search(clause):
            return [{
                "kind": "direction",
                "ref": ref,
                "detail": f"원문의 음수 수치(-{mag})가 상승·증가 방향으로 반전되었습니다.",
                "note": f"원문은 음수(-{mag})입니다. 상승·증가 표현을 쓰지 말고 원문의 부호와 하락 방향을 그대로 적으세요.",
            }]
        # Local negative wording within the SAME clause (never leaking across sentence boundaries).
        if _NEG_WORDING_RE.search(prefix + " " + suffix):
            continue
        # Metric-local decline-magnitude exception: only when this clause unambiguously answers a decline magnitude.
        if _decline_magnitude_applies(question, clause):
            continue
        return [{
            "kind": "direction",
            "ref": ref,
            "detail": f"원문의 음수 수치(-{mag})에서 음수 부호가 누락되었습니다.",
            "note": f"원문은 음수(-{mag})입니다. 부호(-)를 누락하지 말고 원문 그대로 표기하세요.",
        }]

    # 2. Year-number swap check (e.g., quote says 2023->800, 2024->920; summary writes 2023->920 or 2024->800)
    # Bindings come from the shared year-value extraction (comma-safe, grouped listings,
    # tables) and are compared as normalized amounts, so a unit-converted swap still fires.
    q_pairs: dict[str, set[str]] = {}
    for qt in quote_texts:
        for yr, vals in year_value_bindings(qt).items():
            keys = q_pairs.setdefault(yr, set())
            for canon, u in vals:
                # Both representations own the year: the normalized amount (unit-converted
                # swaps) and the raw digit string (same-unit swaps), amount checked first.
                keys.add(amount_key(canon, u))
                keys.add("raw:" + canon.lstrip("-"))
    if len(q_pairs) >= 2:
        # Build exclusive value -> year map for values uniquely owned by one year in quotes
        val_owners: dict[str, set[str]] = {}
        for yr, keys in q_pairs.items():
            for key in keys:
                val_owners.setdefault(key, set()).add(yr)
        unique_owner = {key: next(iter(yrs)) for key, yrs in val_owners.items() if len(yrs) == 1}
        for s_yr, s_vals in year_value_bindings(summary).items():
            for s_canon, s_unit in s_vals:
                owner = None
                for cand_key in (amount_key(s_canon, s_unit), "raw:" + s_canon.lstrip("-")):
                    owner = unique_owner.get(cand_key)
                    if owner:
                        break
                if owner and owner != s_yr and s_yr in q_pairs:
                    shown = f"{s_canon}{s_unit}"
                    return [{
                        "kind": "period",
                        "ref": ref,
                        "detail": f"연도와 수치가 서로 바뀌었습니다(원문은 {owner}년 금액인데 {s_yr}년으로 {shown}를 표기).",
                        "note": f"{shown}은(는) 원문에서 {owner}년 수치입니다. {s_yr}년과 {owner}년 수치를 뒤바꾸지 말고 원문대로 고치세요.",
                    }]
    return []


_TRIPLE_ROW_RE = re.compile(
    r"(?P<v1>[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s+"
    r"(?P<v2>[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s+"
    r"(?P<delta>[+\-−△▲]\s*(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
)


def _num_in_text(raw_num: str, text: str) -> bool:
    mag = raw_num.lstrip("+").replace(",", "")
    if "." in mag:
        whole, frac = mag.split(".", 1)
        with_c = f"{int(whole):,}.{frac}" if whole.lstrip("-").isdigit() and len(whole.lstrip("-")) >= 4 else mag
    else:
        with_c = f"{int(mag):,}" if mag.lstrip("-").isdigit() and len(mag.lstrip("-")) >= 4 else mag
    pats = {re.escape(mag), re.escape(with_c)}
    return bool(re.search(rf"(?<![\d.,])(?:{'|'.join(pats)})(?![\d.])", text))


def table_column_arithmetic_flags(
    question: str,
    summary: str,
    quotes: list[dict],
    page_text=None,
    slots: ConversationSlots | None = None,
) -> list[dict]:
    """Deterministic F8 guard: detect prior-year vs current-year column swap on `(prev, curr, change)` rows.

    When a cited financial table row satisfies `val1 + delta == val2` (e.g. `4,795.5 + (-1,029.3) == 3,766.2`),
    `val1` is mathematically guaranteed to be the prior period and `val2` the current (later) period,
    even if PDF text extraction wrapped column headers out of visual left-to-right order.
    """
    if not summary or not quotes:
        return []
    eff_q = slots.effective_question if slots is not None else question
    if _YOY_HINT_RE.search(eff_q):
        return []
    q_per = slots.periods if (slots is not None and not slots.periods.empty) else extract_periods(question, strip_editions=True)
    if len(q_per.years) != 1:
        return []
    wanted_year = next(iter(q_per.years))

    for q in quotes:
        ref = (q.get("ref") or "").strip()
        qtext = (q.get("text") or "").strip()
        if not qtext:
            continue
        page = (page_text(ref) or "") if page_text is not None else ""
        # Identify distinct fiscal/calendar column years on the quote or table header (e.g. 2024.4-2025.3 vs 2025.4-2026.3)
        header_blob = qtext + "\n" + page[:800]
        # Extract end-years of fiscal ranges like 2024.4-2025.3 -> 2025, 2025.4-2026.3 -> 2026
        fy_ends = [m.group(1) for m in re.finditer(r"(?:19|20)\d{2}\.\d{1,2}\s*[-~–]\s*((?:19|20)\d{2})\.\d{1,2}", header_blob)]
        col_years = sorted(set(fy_ends))
        if len(col_years) < 2:
            col_years = sorted(extract_periods(qtext).years)
        if len(col_years) != 2:
            continue
        prior_yr, curr_yr = col_years[0], col_years[1]
        if wanted_year not in (prior_yr, curr_yr):
            continue

        for line in qtext.splitlines():
            for m in _TRIPLE_ROW_RE.finditer(line):
                v1_raw = m.group("v1")
                v2_raw = m.group("v2")
                d_raw = m.group("delta").replace(" ", "").replace("−", "-").replace("△", "-").replace("▲", "-")
                d1, d2, dd = _to_dec(v1_raw), _to_dec(v2_raw), _to_dec(d_raw)
                if d1 is None or d2 is None or dd is None or dd == 0 or d1 == d2:
                    continue
                # Tolerance 0.15 covers single-decimal rounding in billions/millions tables
                if abs((d1 + dd) - d2) > Decimal("0.15"):
                    continue
                # Confirmed mathematically: v1 = prior_yr, v2 = curr_yr!
                has_v1 = _num_in_text(v1_raw, summary)
                has_v2 = _num_in_text(v2_raw, summary)
                if wanted_year == curr_yr and has_v1 and not has_v2:
                    return [{
                        "kind": "period",
                        "ref": ref,
                        "detail": f"표의 산술 관계({v1_raw} + {d_raw} = {v2_raw})상 {v1_raw}은 전년도({prior_yr}) 열이며, 요청한 {curr_yr}년 수치는 {v2_raw}입니다.",
                        "note": f"인용한 표 행에서 {v1_raw} + ({d_raw}) = {v2_raw}이므로 {v1_raw}은 전기({prior_yr}) 수치이고 당기({curr_yr}) 수치는 {v2_raw}입니다. 당기 열 수치({v2_raw})로 바로잡아 제출하세요.",
                    }]
                if wanted_year == prior_yr and has_v2 and not has_v1:
                    return [{
                        "kind": "period",
                        "ref": ref,
                        "detail": f"표의 산술 관계({v1_raw} + {d_raw} = {v2_raw})상 {v2_raw}은 당기({curr_yr}) 열이며, 요청한 {prior_yr}년 수치는 {v1_raw}입니다.",
                        "note": f"인용한 표 행에서 {v1_raw}은 전기({prior_yr}) 수치이고 {v2_raw}은 당기({curr_yr}) 수치입니다. 요청한 {prior_yr}년 수치({v1_raw})로 바로잡아 제출하세요.",
                    }]
    return []


# ---- Rule 5: Increase / Decrease direction strict contradiction blocking ----

_NUM_PAT = r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_UP_WORDS = r"증가|상승|확대|늘었|늘어|높아|증대|반등|급증|신장"
_DOWN_WORDS = r"감소|하락|축소|줄었|줄어|낮아|위축|급감|하향"
_LOSS_CONTEXT_RE = re.compile(r"(?:적자|손실|결손|부채|비용|원가|재고|결함|사고|오류)\s*(?:이|가|은|는|을|를)?\s*$")

_TRANSITION_DIR_RE = re.compile(
    rf"(?P<prefix>[^\n.!?]{{0,30}}?)"
    rf"(?P<n1>{_NUM_PAT})\s*(?P<u1>%|%p|조\s*원|억\s*원|십억\s*엔|십억\s*원|백만\s*원|원|엔|유로|달러|만\s*대|대|명|개|건|점)?\s*"
    rf"(?:에서|→|->)\s*"
    rf"(?P<n2>{_NUM_PAT})\s*(?P<u2>%|%p|조\s*원|억\s*원|십억\s*엔|십억\s*원|백만\s*원|원|엔|유로|달러|만\s*대|대|명|개|건|점)?\s*"
    rf"(?:으로|로|까지)?\s*(?:약\s*)?(?:{_NUM_PAT}\s*(?:%|%p|조\s*원|억\s*원|십억\s*엔|십억\s*원|원|엔|유로|달러|대|명|개|건|점)?\s*)?"
    rf"(?P<dir>{_UP_WORDS}|{_DOWN_WORDS})",
)

_NEG_UP_RE = re.compile(
    rf"(?<![\dA-Za-z])(?:-|△|▲)\s*(?P<num>\d+(?:,\d{{3}})*(?:\.\d+)?)\s*(?P<unit>%p?|조\s*원|억\s*원|십억\s*엔|십억\s*원|만\s*대|대|명|개)?\s*(?P<dir>{_UP_WORDS})"
)
_POS_DOWN_RE = re.compile(
    rf"(?<![\dA-Za-z])\+\s*(?P<num>\d+(?:,\d{{3}})*(?:\.\d+)?)\s*(?P<unit>%p?|조\s*원|억\s*원|십억\s*엔|십억\s*원|만\s*대|대|명|개)?\s*(?P<dir>{_DOWN_WORDS})"
)
_PCT_DIR_RE = re.compile(
    rf"(?<![\d.,+-])(?P<num>\d+(?:,\d{{3}})*(?:\.\d+)?)\s*(?P<unit>%p?)\s*(?P<dir>{_UP_WORDS}|{_DOWN_WORDS})"
)


def _to_dec(raw: str) -> Decimal | None:
    try:
        return Decimal(raw.replace(",", ""))
    except Exception:
        return None


def _is_up(word: str) -> bool:
    return bool(re.fullmatch(_UP_WORDS, word))


def check_direction_contradictions(
    text: str | None,
    *,
    quotes: Iterable[dict] = (),
    observations: Iterable[dict] = (),
) -> list[str]:
    """Return list of Korean contradiction reasons for any increase/decrease sign flip."""
    if not text:
        return []
    reasons: list[str] = []

    # 1. Explicit numeric transition direction inside `text` ("4,795.5에서 3,766.2로 증가")
    for m in _TRANSITION_DIR_RE.finditer(text):
        u1 = compact(m.group("u1"))
        u2 = compact(m.group("u2"))
        # Skip if units clearly differ (e.g. "1조원에서 5,000억원으로 감소")
        if u1 and u2 and u1 != u2:
            continue
        if _LOSS_CONTEXT_RE.search(m.group("prefix") or ""):
            continue
        d1, d2 = _to_dec(m.group("n1")), _to_dec(m.group("n2"))
        if d1 is None or d2 is None or d1 == d2:
            continue
        says_up = _is_up(m.group("dir"))
        if d2 < d1 and says_up:
            reasons.append(f"수치가 {m.group('n1')}에서 {m.group('n2')}로 줄어들었는데 '{m.group('dir')}'로 반대 표기했습니다.")
        elif d2 > d1 and not says_up:
            reasons.append(f"수치가 {m.group('n1')}에서 {m.group('n2')}로 늘어났는데 '{m.group('dir')}'로 반대 표기했습니다.")

    # 2. Signed number + opposite direction word ("-14.4% 증가", "△0.45%p 상승", "+13.8% 감소")
    for m in _NEG_UP_RE.finditer(text):
        reasons.append(f"음수 변화(-{m.group('num')}{m.group('unit') or ''})에 '{m.group('dir')}'로 반대 방향을 표기했습니다.")
    for m in _POS_DOWN_RE.finditer(text):
        reasons.append(f"양수 변화(+{m.group('num')}{m.group('unit') or ''})에 '{m.group('dir')}'로 반대 방향을 표기했습니다.")

    # 3. Quote polarity vs summary polarity on matching % / %p magnitude
    quote_texts = [q.get("text", "") for q in quotes if isinstance(q, dict) and q.get("text")]
    if quote_texts:
        for m in _PCT_DIR_RE.finditer(text):
            num = m.group("num")
            unit = m.group("unit")
            says_up = _is_up(m.group("dir"))
            esc = re.escape(num)
            esc_u = re.escape(unit)
            neg_hits = 0
            pos_hits = 0
            for qt in quote_texts:
                if not re.search(rf"(?<![\d.,]){esc}(?![\d.])", qt):
                    continue
                is_neg = bool(re.search(
                    rf"(?:(?:-|−|△|▲)\s*{esc}\s*{esc_u}"
                    rf"|{esc}\s*{esc_u}\s*(?:{_DOWN_WORDS})"
                    rf"|\b(?:fell|declined|decreased|dropped|down|shrank|contracted|slipped|plunged)\s+(?:by\s+)?{esc}\s*{esc_u}"
                    rf"|{esc}\s*{esc_u}\s*(?:decrease|decline|drop|fall|lower))",
                    qt,
                    re.I,
                ))
                is_pos = bool(re.search(
                    rf"(?:\+\s*{esc}\s*{esc_u}"
                    rf"|{esc}\s*{esc_u}\s*(?:{_UP_WORDS})"
                    rf"|\b(?:rose|increased|grew|up|surged|expanded|gained|climbed)\s+(?:by\s+)?{esc}\s*{esc_u}"
                    rf"|{esc}\s*{esc_u}\s*(?:increase|growth|rise|higher|gain))",
                    qt,
                    re.I,
                ))
                if is_neg and not is_pos:
                    neg_hits += 1
                elif is_pos and not is_neg:
                    pos_hits += 1
            if says_up and neg_hits > 0 and pos_hits == 0:
                reasons.append(f"원문은 -{num}{unit}(감소·하락)인데 '{num}{unit} {m.group('dir')}'로 반대 표기했습니다.")
            elif not says_up and pos_hits > 0 and neg_hits == 0:
                reasons.append(f"원문은 +{num}{unit}(증가·상승)인데 '{num}{unit} {m.group('dir')}'로 반대 표기했습니다.")

    # 4. Visual interpretation text vs referenced numeric observations
    obs_list = [o for o in observations if isinstance(o, dict) and o.get("value_text")]
    if obs_list:
        has_up = bool(re.search(_UP_WORDS, text))
        has_down = bool(re.search(_DOWN_WORDS, text))
        if has_up != has_down:  # Unidirectional claim in interpretation
            # Check chronological trend across same-series observations
            grouped: dict[tuple[str, str], list[tuple[tuple[str, str], Decimal]]] = {}
            signed_changes: list[Decimal] = []
            for o in obs_list:
                val_raw = str(o.get("value_text") or "").strip()
                dec = _to_dec(re.search(_NUM_PAT, val_raw).group(0)) if re.search(_NUM_PAT, val_raw) else None
                if dec is None:
                    continue
                if val_raw.startswith(("-", "−", "△", "+")):
                    signed_changes.append(dec)
                per = extract_periods(o.get("period"))
                yr = sorted(per.years)[0] if per.years else ""
                qt = sorted(per.quarters)[0] if per.quarters else (sorted(per.halves)[0] if per.halves else "")
                if yr:
                    key = (compact(o.get("field") or o.get("series")), canonical_entity(o.get("subject")))
                    grouped.setdefault(key, []).append(((yr, qt), dec))

            trends = []
            for pts in grouped.values():
                uniq = sorted({p[0]: p[1] for p in pts}.items())
                if len(uniq) >= 2:
                    delta = uniq[-1][1] - uniq[0][1]
                    if delta != 0:
                        trends.append(delta)

            if trends:
                if has_up and all(d < 0 for d in trends):
                    reasons.append("관측된 시계열 수치는 감소했는데 해석이 증가·상승 방향으로 반대 기술되었습니다.")
                elif has_down and all(d > 0 for d in trends):
                    reasons.append("관측된 시계열 수치는 증가했는데 해석이 감소·하락 방향으로 반대 기술되었습니다.")
            elif signed_changes:
                if has_up and all(d < 0 for d in signed_changes):
                    reasons.append("관측된 증감 수치가 모두 음수(-)인데 해석이 증가·상승 방향으로 반대 기술되었습니다.")
                elif has_down and all(d > 0 for d in signed_changes):
                    reasons.append("관측된 증감 수치가 모두 양수(+)인데 해석이 감소·하락 방향으로 반대 기술되었습니다.")

    return list(dict.fromkeys(reasons))


def direction_flags(summary: str, quotes: list[dict]) -> list[dict]:
    """Free-text path guard: block increase/decrease direction contradictions."""
    reasons = check_direction_contradictions(summary, quotes=quotes)
    if not reasons:
        return []
    ref = quotes[0].get("ref", "").strip() if quotes else ""
    return [{
        "kind": "direction",
        "ref": ref,
        "detail": reasons[0],
        "note": f"증가·감소 방향이 원문 수치와 반대입니다({reasons[0]}). 원문 부호와 수치를 다시 확인해 고치세요.",
    }]
