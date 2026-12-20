"""Two deterministic views over the same authorized evidence and measurements."""

MODES = ("executive", "detailed")


def presentation_view(mode, hits, sources, answer):
    detailed = mode == "detailed"
    entries = []
    for hit, source in zip(hits, sources, strict=True):
        entry = {key: hit[key] for key in ("evidence_id", "document_id", "version", "locator", "citation_url")}
        if notice := hit.get("excerpt_notice"):
            entry["excerpt_notice"] = notice
        entry["measurements"] = [
            {key: item[key] for key in ("definition", "unit", "scope", "rows", "locator")}
            for item in (source or {}).get("items", []) if item["kind"] == "chart"
        ]
        if detailed:
            entry["context"] = hit["text"]
        entries.append(entry)
    return {"mode": mode, "title": "근거와 원문 문맥" if detailed else "핵심 지표와 출처", "entries": entries,
            "answer": {"status": answer["status"], "summary": answer["summary"], "sources": [
                {key: source[key] for key in ("marker", "evidence_id", "document_id", "version", "locator", "citation_url")}
                for source in answer["sources"]]}}


SOURCE_KEYS = ("evidence_id", "document_id", "version", "locator", "citation_url", "label")


def reading_view(mode, read):
    """The two views over one AI reading answer (R8): only what is shown and stressed differs.

    Both modes carry the same status, summary, checks and the same quoted sources; the detailed one adds each quote's
    text with the program's comparison against the stored page. Nothing is rewritten and no model is called.
    """
    detailed = mode == "detailed"
    entries = []
    for quote in read.get("quotes") or ():
        if not quote.get("evidence_id"):
            continue
        entry = {key: quote[key] for key in SOURCE_KEYS if key in quote}
        if detailed:
            entry |= {"quote": quote["text"], "match": quote["match"]}
        entries.append(entry)
    title = "관련 도표" if read["status"] == "candidates" else ("AI 답과 인용 원문" if detailed else "AI 답 요약과 출처")
    return {"mode": mode, "title": title, "entries": entries,
            "answer": {"status": read["status"], "summary": read.get("summary") or "",
                       "checks": list(read.get("checks") or ()),
                       "sources": [{key: entry[key] for key in SOURCE_KEYS if key in entry} for entry in entries]}}
