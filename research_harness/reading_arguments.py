"""Normalize reader tool arguments and parse answer and document submissions."""

import re

from .reading_prompts import MAX_DOCUMENTS, MAX_DOCUMENT_PAGES, MAX_QUOTES, MAX_REASON, STATUSES
from .reading_text import MAX_SUMMARY, flat


# Arguments a small model sends in place of "not given" (seen in stand-in trials); only for document and page fields.
ABSENT = {"", "null", "none", "nil", "undefined", "n/a", "na", "all", "*", "전체", "없음"}
LOOSE_REF = re.compile(r"(?i)\s*d0*(\d+)\s*(?::\s*|\s+)p?\s*(\d+)\s*(?:[-~–—]\s*p?\s*(\d+))?\s*")
LOOSE_TAG = re.compile(r"(?i)\s*d0*(\d+)\b")


def text_argument(value) -> str:
    """A search text: a list means any of its items (joined with |); a number is its digits; anything else is absent."""
    if isinstance(value, list):
        value = "|".join(str(item) for item in value if isinstance(item, (str, int, float)) and not isinstance(item, bool))
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        value = str(value)
    return value.strip() if isinstance(value, str) else ""


def document_argument(value) -> str:
    """A document tag: absent words mean no document; 'd1', 'D001 ' and 'D001:p7' mean D001; anything else is kept as
    written so that it is refused as an unknown tag."""
    value = value.strip() if isinstance(value, str) else ""
    if value.lower() in ABSENT or re.fullmatch(r"-\d+|0+", value):   # "0", "-1": a filled-in "no document"
        return ""
    found = LOOSE_TAG.match(value)
    return f"D{int(found[1]):03d}" if found else value


def ref_argument(value) -> str:
    """A page reference in its canonical form (D012:p7 or D012:p7-9) when it is written loosely; else as written."""
    value = value.strip() if isinstance(value, str) else ""
    found = LOOSE_REF.fullmatch(value)
    if not found:
        return value
    return f"D{int(found[1]):03d}:p{int(found[2])}" + (f"-{int(found[3])}" if found[3] else "")


def option_argument(value) -> str | None:
    """An optional condition value: absent words (null, 전체 …) and anything but a string mean not given."""
    value = flat(value) if isinstance(value, str) else ""
    return None if value.lower() in ABSENT else value


def year_argument(value) -> int | None:
    """A year bound: a whole number, or four digits written as text; anything else is not given."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int) or (isinstance(value, float) and value.is_integer()):
        return int(value)
    return int(value) if isinstance(value, str) and re.fullmatch(r"\s*\d{4}\s*", value) else None


def values_argument(value) -> list[str]:
    """An exclude list: one string counts as a list of one; absent values are dropped, repeats kept once."""
    items = value if isinstance(value, list) else [value]
    return list(dict.fromkeys(kept for item in items if (kept := option_argument(item))))


def needle(text: str) -> str:
    return re.sub(r"\s+", "", text).lower()


def parse_answer(payload, cut: bool = False, *, quote_limit=MAX_QUOTES) -> dict | None:
    """The submitted answer, or None when it is malformed. Status case and spacing, absent quotes (null) and loosely
    written page references are normalized; nothing else is repaired.

    Limits (2026-12-08): a summary longer than MAX_SUMMARY is cut, and with `cut` (no further reply can come) so are
    quotes past the requested limit, which are otherwise malformed; `limits` holds a line for each."""
    if not isinstance(payload, dict):
        return None
    status = payload.get("status").strip().lower() if isinstance(payload.get("status"), str) else None
    if status not in STATUSES:
        return None
    quotes = [] if payload.get("quotes") is None else payload.get("quotes")
    if not isinstance(quotes, list) or (len(quotes) > quote_limit and not cut) or not all(
            isinstance(q, dict) and isinstance(q.get("ref"), str) and isinstance(q.get("text"), str) for q in quotes):
        return None
    if "claims" in payload:
        from .answer_claims import parse
        claims = parse(payload["claims"], status, len(quotes), MAX_SUMMARY)
        if not claims or "summary" in payload or len(quotes) > quote_limit:
            return None
        return {"status": status, "claims": claims, "summary": "\n".join(c.text for c in claims),
                "limits": [], "quotes": [{"ref": ref_argument(q["ref"]), "text": q["text"]} for q in quotes]}
    if not isinstance(payload.get("summary"), str):
        return None
    limits, summary = [], payload["summary"]
    if len(quotes) > quote_limit:
        limits.append({"kind": "quotes_cut", "note": f"AI가 인용을 {len(quotes)}개 냈습니다. 한 답의 인용은 {quote_limit}개까지여서 "
                                                     f"앞의 {quote_limit}개만 받았습니다."})
    if len(summary) > MAX_SUMMARY:
        limits.append({"kind": "summary_cut", "note": f"AI가 쓴 요약이 길어({len(summary):,}자) 앞의 {MAX_SUMMARY:,}자만 받았습니다. "
                                                      "잘린 뒷부분은 프로그램이 점검하지 않았습니다."})
        summary = summary[:MAX_SUMMARY] + "…"
    return {"status": status, "summary": summary, "limits": limits,
            "quotes": [{"ref": ref_argument(q["ref"]), "text": q["text"]} for q in quotes[:quote_limit]]}


def parse_documents(payload, cut: bool = False) -> dict | None:
    """The submitted document list, or None when it is malformed. Document and page references are read in their
    canonical form and one page given as a string counts as a list of one; nothing else is repaired.

    A reason past MAX_REASON and a summary past MAX_SUMMARY are cut, with a line kept on the answer; with `cut` (no
    further reply can come) so are documents past MAX_DOCUMENTS and pages past MAX_DOCUMENT_PAGES."""
    if not isinstance(payload, dict) or not isinstance(payload.get("summary"), str):
        return None
    documents = payload.get("documents")
    if not isinstance(documents, list) or not documents or (len(documents) > MAX_DOCUMENTS and not cut):
        return None
    items, limits = [], []
    for item in documents[:MAX_DOCUMENTS]:
        if not isinstance(item, dict) or not isinstance(item.get("ref"), str) or not isinstance(item.get("reason"), str):
            return None
        pages = [item["pages"]] if isinstance(item.get("pages"), str) else item.get("pages")
        if not isinstance(pages, list) or not pages or not all(isinstance(page, str) for page in pages) \
                or (len(pages) > MAX_DOCUMENT_PAGES and not cut):
            return None
        reason = item["reason"].strip()
        if len(reason) > MAX_REASON:
            reason = reason[:MAX_REASON] + "…"
            if not any(line["kind"] == "reason_cut" for line in limits):
                limits.append({"kind": "reason_cut", "note": f"AI가 쓴 자료 이유가 길어 앞의 {MAX_REASON}자만 받았습니다."})
        items.append({"ref": document_argument(item["ref"]), "reason": reason,
                      "pages": [ref_argument(page) for page in pages[:MAX_DOCUMENT_PAGES]]})
    if len(documents) > MAX_DOCUMENTS:
        limits.append({"kind": "documents_cut", "note": f"AI가 자료를 {len(documents)}건 냈습니다. 한 목록은 {MAX_DOCUMENTS}건까지여서 "
                                                        f"앞의 {MAX_DOCUMENTS}건만 받았습니다."})
    summary = payload["summary"]
    if len(summary) > MAX_SUMMARY:
        limits.append({"kind": "summary_cut", "note": f"AI가 쓴 요약이 길어({len(summary):,}자) 앞의 {MAX_SUMMARY:,}자만 받았습니다."})
        summary = summary[:MAX_SUMMARY] + "…"
    raw_req_entities = payload.get("requested_entities")
    requested_entities: list[str] = []
    if isinstance(raw_req_entities, list):
        for entry in raw_req_entities[:6]:
            if isinstance(entry, str):
                cleaned = " ".join(entry.split()).strip()[:60]
                if cleaned and cleaned not in requested_entities:
                    requested_entities.append(cleaned)
    return {"summary": summary, "limits": limits, "documents": items, "requested_entities": requested_entities}


def parse_submission(arguments, plan, quote_limit, *, last):
    from . import fact_inputs

    essential_operands = (plan is not None and getattr(plan, "essential_only", False)
                          and isinstance(arguments, dict) and "operands" in arguments and "summary" not in arguments)
    typed = (plan is not None and (plan.require_operands or essential_operands) and plan.action != "discover")
    output = (fact_inputs.parse(arguments, quote_limit) if typed else
              parse_answer(arguments, cut=last, quote_limit=quote_limit))
    if (not typed and output is None and plan is not None and plan.review and arguments.get("status") == "partial"
            and "claims" in arguments):
        # A lone, unlinked limit can only decline. Discard its prose and let the
        # comparison checker independently prove the limitation from both quotes.
        decline = parse_answer(dict(arguments, status="hold"), quote_limit=quote_limit)
        if decline and len(decline["quotes"]) >= 2:
            output = dict(decline, summary="계산을 보류합니다.", limit_only=True)
    if output is None and (typed or (plan is not None and plan.require_claims and plan.action != "discover")):
        # An invalid claim map gets the same single repair as an invalid quote.
        # Retain neither the rejected text nor its potentially misnumbered quotes.
        output = {"status": "hold", "summary": "", "limits": [], "quotes": []}
        if typed:
            output["parse_hint"] = fact_inputs.parse_error(arguments, quote_limit)
    return output, typed
