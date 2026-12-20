"""Check listed documents against served pages and the entities required by the question."""

import re
from typing import TYPE_CHECKING, Iterable

from .domain import companies as directory
from .domain.affiliates import affiliates, without_affiliates
from .reading_prompts import MAX_DOCUMENT_PAGES
from .storage import Evidence
from .verification_scope import _entity_mentions

if TYPE_CHECKING:
    from .reading_shelf import AuthorizedShelf


_GENERIC_DISCOVERY_ACRONYMS = frozenset({
    "PDF", "PPTX", "DOCX", "XLSX", "CSV", "AI", "API", "URL", "ID", "FAQ",
    "KRW", "USD", "EUR", "JPY", "CNY", "FY", "FYE", "Q1", "Q2", "Q3", "Q4", "1H", "2H", "H1", "H2",
    "EU", "US", "USA", "UK", "IR", "PR", "HR", "CEO", "CFO", "ESG", "GDP", "CAGR",
})

_GENERIC_ENTITY_STOPWORDS = frozenset({
    "전기차", "배터리", "전고체", "반도체", "자동차", "시장", "글로벌", "세계", "전세계",
    "국내", "해외", "유럽", "미국", "중국", "일본", "한국", "대한민국", "아시아", "북미", "독일",
    "정부", "산업", "경제", "기술", "정책", "전망", "동향", "분석", "내부", "외부", "관련",
    "최신", "최근", "올해", "지난해", "전년", "작년", "내년", "보고서", "자료", "문서", "리포트",
    "발표", "등록", "기업", "회사", "제조사", "완성차", "충전소", "원가", "매출", "실적", "가격",
    "수출", "수입", "생산", "판매", "판매량", "성장", "추이", "비교", "요약", "핵심", "주요",
    "전체", "모든", "다른", "해당", "특정", "기존", "신규", "앞선", "이전", "전에", "넣었던",
    "등록한", "등록하지", "않은", "없는", "제외", "제외한", "이후", "기준", "관련된", "다룬",
    "포함된", "있는", "보여줘", "찾아줘", "알려줘", "사업", "연차", "분기", "반기", "재무", "공시",
    "global", "world", "annual", "quarterly", "electric", "vehicle", "battery", "market", "report",
    "outlook", "progress", "rating", "automaker", "economic", "energy", "charging", "semiconductor",
    "trade", "internal", "company", "firm", "industry", "analysis", "cost", "solid", "state",
})

_KO_SPECIFIC_ENTITY_DOC_RE = re.compile(
    r"(?:^|[,.]\s*)(?:(?:FY\s*)?(?:19|20)\d{2}\s*년?\s+)?"
    r"(?P<ent>[가-힣][가-힣A-Za-z0-9·&-]{1,18}?)(?:의|에서)?\s+"
    r"(?:(?:FY\s*)?(?:19|20)\d{2}\s*년?\s+)?"
    r"(?:내부|자체|단독|실적|사업|연차|분기|반기|IR|재무|공시|ESG|지속가능경영)\b"
    r"[^\n.?!]{0,40}?(?:보고서|자료|리포트|문서|발표|공시)",
    re.I,
)
_EN_SPECIFIC_ENTITY_DOC_RE = re.compile(
    r"(?:^|[,.]\s*)(?:(?:FY\s*)?(?:19|20)\d{2}\s*년?\s+)?"
    r"(?P<ent>[A-Z][A-Za-z0-9&-]{2,}(?:\s+[A-Z][A-Za-z0-9&-]{2,})?)\s+"
    r"(?:(?:FY\s*)?(?:19|20)\d{2}\s*년?\s+)?"
    r"(?:내부|자체|단독|실적|사업|연차|분기|반기|IR|재무|공시|보고서|자료|리포트|internal|earnings|annual|financial)\b"
    r"[^\n.?!]{0,40}?(?:보고서|자료|리포트|문서|발표|report|filing|update)",
)

_EXCLUDED_NAME = re.compile(
    r"(?<!\w)([\w·&-]+?)(?:을|를|은|는)?\s+(?:제외한|제외하고|빼고|뺀)(?!\w)")
_SUMMARY_NOT_FOUND_RE = re.compile(
    r"(?:보고서|자료|문서|리포트|공시)(?:는|가|를|을)?\s*(?:등록된\s*자료에서\s*)?"
    r"(?:확인되지\s*않|찾을\s*수\s*없|없습니다|존재하지\s*않|포함되어\s*있지\s*않)",
    re.I,
)
_SUMMARY_REF_ONLY_RE = re.compile(
    r"참고\s*자료|유사\s*(?:자료|보고서|후보)|관련\s*참고|대신\s*(?:제시|추천|안내)",
    re.I,
)


def _clean_entity_candidate(raw: str) -> str:
    cleaned = re.sub(r"(?:의|은|는|이|가|을|를|에서)$", "", (raw or "").strip())
    return cleaned.strip(" '\"()[]")


def _is_meaningful_entity_term(term: str) -> bool:
    if not term or len(term) < 2:
        return False
    low = term.casefold()
    if low in _GENERIC_ENTITY_STOPWORDS:
        return False
    if re.fullmatch(r"(?:19|20)\d{2}년?|\d+[가-힣]?", term):
        return False
    # Reject multi-word phrases composed solely of generic words
    parts = [p for p in re.split(r"[\s·\-_/]+", low) if p]
    if parts and all(p in _GENERIC_ENTITY_STOPWORDS for p in parts):
        return False
    return True


def _extract_required_discovery_constraints(
    question: str,
    ai_entities: Iterable[str] = (),
) -> tuple[set[str], set[str], list[str]]:
    """Extract required companies, technical acronyms, and specific entity names (AI-declared + generic fallback)."""
    from . import essential_checks
    companies: set[str] = set()
    acronyms: set[str] = set()
    named = affiliates(question)
    custom_entities: list[str] = []
    seen_custom: set[str] = set()

    def add_custom(raw_ent: str) -> None:
        cleaned = " ".join(str(raw_ent or "").split()).strip()
        if not cleaned:
            return
        # A model-suggested translation must not turn an unrelated name into
        # an alias. The title matcher can resolve registered translations.
        variants = [
            _clean_entity_candidate(v)
            for v in re.split(r"\s*\|\s*|\s*\(([^)]+)\)\s*", cleaned)
            if v and _clean_entity_candidate(v)
        ]
        valid_variants = [v for v in variants if _is_meaningful_entity_term(v)]
        if not valid_variants:
            return
        literal = [v for v in valid_variants if v.casefold() in question.casefold()]
        valid_variants = literal or valid_variants[:1]
        if affiliates(cleaned):
            if not named:
                custom_entities.extend(sorted(affiliates(valid_variants[0])))
            return
        keys = {essential_checks.compact(v) for v in valid_variants}
        known_hits = {canon for canon, aliases in essential_checks._ENTITY_GROUPS
                      if canon in essential_checks._COMPANY_CANONS and any(
                          essential_checks.compact(alias) in keys for alias in aliases)}
        if known_hits:
            companies.update(known_hits)
            return

        spec = "|".join(dict.fromkeys(valid_variants))
        key = essential_checks.compact(valid_variants[0])
        if key and key not in seen_custom:
            seen_custom.add(key)
            custom_entities.append(spec)

    # Check the model's proposed constraints against the user's words.
    for ent in ai_entities or ():
        add_custom(ent)

    if question:
        ents = essential_checks.extract_known_entities(question)
        companies |= set(ents & essential_checks._COMPANY_CANONS)
        if named:
            # A comparison may use a different report for each company. Keep
            # all issuer alternatives in one group, separate from product terms.
            other_names = {m[0] for key, m in _entity_mentions(without_affiliates(question))
                           if key in companies}
            custom_entities.append("|".join(sorted(named | other_names)))
        acronyms = {
            tok.upper()
            for tok in re.findall(r"(?<![가-힣A-Za-z0-9])[A-Z][A-Z0-9]{1,5}(?![A-Za-z0-9])", question)
            if tok.upper() not in _GENERIC_DISCOVERY_ACRONYMS
            and not essential_checks.extract_known_entities(tok) & companies
            and not any(tok.lower() in name.lower() for name in named)
        }
        # Keep an explicit name even if the model omits it.
        title = re.match(r"^([가-힣]{3,})\s+(?:보고서|리포트|자료|문서)(?![가-힣]{3,})", question)
        if title and not named and any(
                title[1].startswith(alias) or title[1].endswith(alias)
                for canon, aliases in essential_checks._ENTITY_GROUPS
                if canon in essential_checks._COMPANY_CANONS for alias in aliases):
            add_custom(title[1])
        for pat in (_KO_SPECIFIC_ENTITY_DOC_RE, _EN_SPECIFIC_ENTITY_DOC_RE):
            for m in pat.finditer(question):
                cand = _clean_entity_candidate(m.group("ent"))
                # Skip negated exclusions like '중국을 제외한 ...'
                if re.search(rf"{re.escape(cand)}[^\n]{{0,8}}제외", question):
                    continue
                if _is_meaningful_entity_term(cand):
                    add_custom(cand)

    return companies, acronyms, custom_entities


def _doc_matches_discovery_constraints(
    title: str,
    rows: list[Evidence],
    req_companies: set[str],
    req_acronyms: set[str],
    req_entities: Iterable[str] = (),
) -> list[str]:
    """Return list of missing required constraint labels if the document does not match them."""
    req_ent_list = list(req_entities or ())
    if not req_companies and not req_acronyms and not req_ent_list:
        return []
    from . import essential_checks
    haystack = title + "\n" + "\n".join(row.text or "" for row in rows)
    present_firms = affiliates(title) or affiliates(haystack)
    title_issuers = directory.named_issuers(title) if req_ent_list else set()

    doc_ents = essential_checks.extract_known_entities(haystack)
    missing: list[str] = []
    if req_companies:
        if not any(essential_checks._entities_compatible(rc, de) for rc in req_companies for de in doc_ents):
            missing.extend(essential_checks._CANON_KO_LABEL.get(c, c) for c in sorted(req_companies))
    if req_acronyms:
        matched_acr = [
            acr for acr in sorted(req_acronyms)
            if re.search(rf"(?<![A-Za-z0-9]){re.escape(acr)}(?![A-Za-z0-9])", haystack, re.I)
        ]
        if not matched_acr:
            missing.extend(sorted(req_acronyms))
    for spec in req_ent_list:
        variants = [v.strip() for v in spec.split("|") if v.strip()]
        if not variants:
            continue
        matched = False
        for v in variants:
            registered = directory.named_issuers(v)
            if registered and title_issuers:
                if registered & title_issuers:
                    matched = True
                    break
                continue
            names = affiliates(v)
            if names:
                if names & present_firms:
                    matched = True
                    break
                continue
            # An approximate match can explain a suggestion, never confirmation.
            term = r"[\s·_-]+".join(map(re.escape, v.split()))
            if re.search(r"(?<![가-힣a-z0-9])" + term +
                         r"(?:에서는|에서|으로|와|과|의|은|는|가|이|을|를|입니다|이다)?(?![가-힣a-z0-9])",
                         haystack, re.I):
                matched = True
                break

        if not matched:
            missing.append(variants[0])
    return list(dict.fromkeys(missing))


def check_documents(shelf: "AuthorizedShelf", output: dict, question: str = "") -> tuple[list[dict], list[dict], list[dict]]:
    """The listed documents the program can stand behind, dropped lines, and unconfirmed similar candidates.

    A document is kept when it is on this shelf, at least one of its given pages was shown in this request
    (`served`), and when the question (or AI's `requested_entities`) names a specific company/product, that
    constraint is corroborated by the document's title or served pages (otherwise it is separated into
    `similar` and excluded from `kept`). Also demotes reference-only cards when AI's own summary explicitly
    declares the requested report was not found.
    """
    merged: dict[str, dict] = {}
    for item in output["documents"]:
        entry = merged.setdefault(item["ref"], {"reason": item["reason"], "pages": []})
        entry["pages"] += [page for page in item["pages"] if page not in entry["pages"]]
    omitted = _EXCLUDED_NAME.findall(question)
    question = _EXCLUDED_NAME.sub(" ", question).strip()
    req_companies, req_acronyms, req_entities = _extract_required_discovery_constraints(
        question, (e for e in output.get("requested_entities") or () if e not in omitted)
    )
    issuers = directory.named_issuers(question) if req_companies else set()
    kept, dropped, similar = [], [], []
    for ref, entry in merged.items():
        doc = shelf.tags.get(ref)
        rows: list[Evidence] = []
        for page in entry["pages"] if doc is not None else ():
            row = shelf.row(page)
            if row is not None and row.document_id == doc and row.evidence_id in shelf.served \
                    and all(row.evidence_id != seen.evidence_id for seen in rows):
                rows.append(row)
        if doc is None:
            dropped.append({"kind": "document_dropped", "ref": ref,
                            "note": "AI가 이번 요청에서 읽을 수 없는 자료 표시를 목록에 넣어 뺐습니다."})
            continue
        if not rows:
            dropped.append({"kind": "document_dropped", "ref": ref, "note": (
                f"‘{shelf.title(ref)}’는 AI가 근거로 든 쪽 가운데 이번 요청에서 본 그 자료의 쪽이 없어 목록에서 뺐습니다.")})
            continue
        card = {"document_id": doc, "tag": ref, "label": shelf.title(ref), "reason": entry["reason"],
                "pages": [{"ref": f"{ref}:p{row.locator.number}", "evidence_id": row.evidence_id,
                           "version": row.version,
                           "locator": {"kind": row.locator.kind, "number": row.locator.number,
                                       "printed_label": row.locator.printed_label}}
                          for row in rows[:MAX_DOCUMENT_PAGES]]}
        missing = _doc_matches_discovery_constraints(shelf.title(ref), rows, req_companies, req_acronyms, req_entities)
        if issuers and (titles := directory.named_issuers(shelf.title(ref))) and not issuers & titles:
            missing.append("요청한 회사명")
        for name in omitted:
            if (affiliates(name) & affiliates(shelf.title(ref))
                    or directory.named_issuers(name) & directory.named_issuers(shelf.title(ref))):
                missing.append("제외 요청한 회사")
        if missing:
            dropped.append({"kind": "document_dropped", "ref": ref, "note": (
                f"‘{shelf.title(ref)}’는 요청한 핵심 조건({', '.join(missing)})이 제목과 열람 본문에서 확인되지 않아 확정 추천에서 제외했습니다.")})
            similar.append(card)
            continue
        kept.append(card)
    # Guard against AI self-contradiction: summary explicitly states requested report was NOT found and lists mere reference docs
    summary_text = output.get("summary") or ""
    if kept and _SUMMARY_NOT_FOUND_RE.search(summary_text) and _SUMMARY_REF_ONLY_RE.search(summary_text):
        for card in kept:
            dropped.append({"kind": "document_dropped", "ref": card["tag"], "note": (
                f"‘{card['label']}’는 요청한 보고서가 확인되지 않은 상태에서 참고 자료로만 제시되어 확정 추천에서 제외했습니다.")})
            similar.append(card)
        kept = []
    return kept, dropped, similar
