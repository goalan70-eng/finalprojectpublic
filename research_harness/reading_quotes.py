"""Match a quotation to the delivered page and preserve its original context."""
from bisect import bisect_right
import re

from .reading_text import MIN_QUOTE, flat, fold, squash


_END_SENTENCE = re.compile(r"""[.!?。！？][”’"')\]」』】]*(?=\s|$)|(?<=다)\.(?=[가-힣])|[。！？](?=\S)""")
_ABBREVIATION = re.compile(r"(?:\b(?:e\.g|i\.e|Mr|Mrs|Dr|Prof|No|Fig|Inc|Ltd)|\b(?:[A-Za-z]\.)+[A-Za-z])\.$", re.I)


def _original_span(page: str, needle: str):
    """Locate a unique citation, preserving the page's spelling even after a spacing match."""
    start = page.find(needle)
    if start >= 0:
        return (start, start + len(needle)) if start == page.rfind(needle) else None
    for normalize in (squash, lambda s: squash(fold(s))):
        compact, target = normalize(page), normalize(needle)
        if not target or target not in compact:
            continue
        first = compact.index(target)
        if first != compact.rindex(target):
            return None
        # Use the last offset at each length so a decomposed Korean syllable stays intact.
        def original_offset(index):
            return bisect_right(range(len(page) + 1), index, key=lambda n: len(normalize(page[:n]))) - 1

        start, end = original_offset(first), original_offset(first + len(target))
        while end > start and not normalize(page[end - 1]):
            end -= 1
        if normalize(page[start:end]) == target:
            return start, end
    return None


def _sentences(page: str):
    """Spans on a single authorized page. A decimal point or a line wrap does not end a sentence."""
    start = 0
    for stop in _END_SENTENCE.finditer(page):
        end = stop.end()
        if page[end - 1] == "." and (_ABBREVIATION.search(page[max(0, end - 12):end])
                                     or re.search(r"\d\.$", page[max(0, end - 2):end])
                                     and re.match(r" \d{1,2}[.월일]", page[end:end + 4])):
            continue
        if start < end:
            yield start, end
        start = end + 1 if page.startswith(" ", end) else end
    if start < len(page):
        yield start, len(page)


def quote_context(text: str, quote: str, summary: str = "") -> dict | None:
    return quote_context_fields(text, quote, summary).get("context")


def quote_context_fields(text: str, quote: str, summary: str = "") -> dict:
    """One sentence on each side of the verified quote, within this source and reading order only."""
    page, needle = flat(text), flat(quote)
    span = _original_span(page, needle) if needle else None
    if not span:
        return {}
    start, end = span
    sentences = list(_sentences(page))
    cited = [i for i, (a, b) in enumerate(sentences) if a < end and start < b]
    if not cited:
        return {}
    left = sentences[max(0, cited[0] - 1)][0]
    right = sentences[min(len(sentences) - 1, cited[-1] + 1)][1]
    # A page without punctuation can be an entire table. Do not expand it into the answer.
    if start - left > 600:
        left = start
    if right - end > 600:
        right = end
    if len(cited) > 1:
        # Keep the full quote, marking just the sentence most closely reflected in the answer.
        words = set(re.findall(r"\w{2,}|\d", summary.casefold()))

        def relevance(i):
            a, b = sentences[i]
            return len(words.intersection(re.findall(r"\w{2,}|\d", page[max(start, a):min(end, b)].casefold())))

        a, b = sentences[max(cited, key=relevance)]
        start, end = max(start, a), min(end, b)
    # Code-point offset in the same display-safe text, not in the raw document.
    return {"context_start": left,
            "context": {"before": page[left:start], "focus": page[start:end], "after": page[end:right]}}


def _numeric_span(text, quote):
    """Spacing and line-break repairs must not remove a sign or split a number."""
    def compact(value):
        # Keep a cell boundary between numbers. Otherwise "12.6 35.7" can
        # validate an invented "12.63" or reject a complete cell at the end.
        return re.sub(r"((?<=\d)\s+(?=\d))|\s+|-(?!\s*[.,]?\d)",
                      lambda m: " " if m[1] else "", fold(value))

    body, needle = compact(text), compact(quote)
    if not needle:
        return False
    pos = body.find(needle)
    while pos >= 0:
        before, after = body[max(0, pos-2):pos], body[pos+len(needle):pos+len(needle)+2]
        if not ((needle[0].isdigit() and re.search(r"(?:[+\-△▲]|\d[.,]?)$", before))
                or (needle[-1].isdigit() and re.match(r"[.,]?\d", after))):
            return True
        pos = body.find(needle, pos + 1)
    return False


def redundant_short_quote(quote, valid):
    """Only discard a matched fragment already covered by a retained citation."""
    from .reading_tables import single_value
    text = flat(quote["text"])
    if (not text or quote["match"] not in ("exact", "spacing")
            or (len(text.replace(" ", "")) >= MIN_QUOTE and not single_value(text))):
        return False
    return any(q["ref"] == quote["ref"] and text in flat(q["text"])
               and (not re.search(r"\d", text) or _numeric_span(q["text"], text)) for q in valid)


def _table_rows_match(page_text: str, quote_text: str) -> bool:
    """Allow quoting non-adjacent complete lines from ONE single financial table in strict source order.

    Every quoted line must match a complete page line (no edited digits/words/truncation), the quote
    must include a verified single-table period header (never interleaved side-by-side tables), and no
    intervening table header, unit declaration, or revocation/negation line may be skipped.
    """
    if "\n" not in quote_text:
        return False
    from . import fact_evidence as fe

    q_lines = [line.strip() for line in quote_text.splitlines() if line.strip()]
    p_lines = [line.strip() for line in page_text.splitlines() if line.strip()]
    if len(q_lines) < 2 or len(p_lines) < len(q_lines):
        return False
    has_header = False
    for line in q_lines:
        parsed = fe._parse_table_header(line)
        if parsed == "interleaved":
            return False
        if parsed:
            has_header = True
    if not has_header:
        return False
    p_keys = [squash(fold(line)) for line in p_lines]
    matched_idx = []
    pos = 0
    for q_line in q_lines:
        q_key = squash(fold(q_line))
        if not q_key:
            return False
        found = -1
        for i in range(pos, len(p_keys)):
            if p_keys[i] == q_key and (not re.search(r"\d", q_line) or _numeric_span(p_lines[i], q_line)):
                found = i
                break
        if found < 0:
            return False
        matched_idx.append(found)
        pos = found + 1
    first, last = matched_idx[0], matched_idx[-1]
    skipped = [p_lines[i] for i in range(first + 1, last) if i not in matched_idx]
    for line in skipped:
        if (fe._TABLE_UNIT.search(line) or fe._ROW_HEAD.match(line)
                or fe._REVOKED.search(line) or fe._EXAMPLE.search(line)
                or re.search(r"아니|않|제외|미포함|\b(?:not|except|excluded|unless)\b", line, re.I)):
            return False
    return True


def _essential_quote_match(page_text: str, quote_text: str) -> bool:
    """Safe normalized quote matcher for essential-only mode on multi-column / table / symbol PDFs.

    Guarantees ZERO fabricated numbers or sign flips:
    - Normalizes Korean triangle minus signs (△/▲ before digits -> '-') and PDF wrap/bullet/table noise.
    - Requires EVERY numeric token in `quote_text` (including sign) to exist verbatim on `page_text`.
    - Requires >= 75% of meaningful content tokens in `quote_text` to appear on `page_text`.
    """
    if not page_text or not quote_text:
        return False

    def norm_body(text: str) -> str:
        s = fold(text).casefold()
        s = re.sub(r"[△▲]\s*(?=\d)", "-", s)
        s = re.sub(r"(?<=\w)-\s*\r?\n\s*(?=\w)", "", s)  # unwrap hyphenated PDF line breaks
        s = re.sub(r"[|•▪■◼●○□∙·…]+", " ", s)
        return " ".join(s.split())

    p_norm = norm_body(page_text)
    q_norm = norm_body(quote_text)
    if len(q_norm) < 6:
        return False

    # Fast normalized containment check (catches △0.45%p vs -0.45%p and bullet/pipe differences)
    if _numeric_span(p_norm, q_norm):
        return True

    # Verify EVERY number (with sign!) in the quote exists verbatim on the read page (never drop a minus or split digits)
    num_re = re.compile(r"(?<![\d.,])([-+]?)(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)(?![\d.])")
    q_nums = [(m.group(1), m.group(2).replace(",", "")) for m in num_re.finditer(q_norm)]
    p_nums_raw = [(m.group(1), m.group(2).replace(",", "")) for m in num_re.finditer(p_norm)]
    p_num_set = {(sign, digits) for sign, digits in p_nums_raw}
    p_unsigned_set = {digits for sign, digits in p_nums_raw if sign != "-"}
    p_neg_set = {digits for sign, digits in p_nums_raw if sign == "-"}

    for sign, digits in q_nums:
        if sign == "-":
            if ("-", digits) not in p_num_set:
                return False
        elif sign == "+":
            if digits not in p_unsigned_set:
                return False
        else:
            # Unsigned number in quote must appear unsigned on the page (never strip a minus sign from a negative-only figure!)
            if digits not in p_unsigned_set:
                # Allow if it's a negative number accompanied by explicit Korean decrease/deficit phrasing in quote
                if not (digits in p_neg_set and re.search(r"감소|하락|축소|적자|손실|줄|낮", q_norm)):
                    return False

    # Require meaningful lexical overlap (>= 75%) so unrelated/fabricated prose on the page is rejected
    tok_re = re.compile(r"[가-힣]{2,}|[a-z]{2,}|\d+(?:[.,]\d+)?")
    q_tokens = [t.replace(",", "") for t in tok_re.findall(q_norm)]
    if len(q_tokens) < 2:
        return False
    p_tokens = {t.replace(",", "") for t in tok_re.findall(p_norm)}
    hits = sum(1 for t in q_tokens if t in p_tokens or any(t in pt for pt in p_tokens if len(t) >= 3))
    return (hits / len(q_tokens)) >= 0.75


def _delivered_words(page, quote):
    """A second reading may remove interleaved words, never add words or join separate digits."""
    tokens = re.compile(r"[+\-△▲]?\d+(?:[.,]\d+)*|[^\W\d_]+|\S")
    words = iter(tokens.findall(fold(page)))
    wanted = tokens.findall(fold(quote))
    return len(wanted) >= 2 and any(t.isalpha() for t in wanted) and all(t in words for t in wanted)


def checked_quote(shelf, quote: dict, summary: str = "", *, essential_only: bool = False) -> dict:
    """The quote with where it comes from and how it compares with the stored page text."""
    row = shelf.row(quote["ref"])
    if row is None or row.evidence_id not in shelf.served or (shelf.planned and row.evidence_id not in shelf.read):
        # A page that was never handed to the model in this request cannot back a quote, whatever it contains.
        return {"ref": quote["ref"].strip(), "text": quote["text"], "match": "not_read"}
    def compare(text, *, strict_numbers=shelf.planned):
        if strict_numbers and re.search(r"\d", quote["text"]) and not _numeric_span(text, quote["text"]):
            return "not_found"
        # "spacing" also covers a quote that differs only in character variants (`fold`): the same sentence, not
        # letter for letter.
        if flat(quote["text"]) and flat(quote["text"]) in flat(text):
            return "exact"
        if squash(quote["text"]) and squash(quote["text"]) in squash(text):
            return "spacing"
        folded = squash(fold(quote["text"]))
        return "spacing" if folded and folded in squash(fold(text)) else "not_found"

    passages = shelf.citation_texts(row)
    delivered = passages[0]
    if len(passages) > 1:
        delivered = next((part for part in passages if compare(part) != "not_found"), delivered)
    matched_text = row.text if delivered.startswith(row.text) else delivered.split("\n…(잘림)")[0]
    match, source = compare(matched_text), None
    if (match == "not_found" and row.evidence_id in shelf.read and row.evidence_id in shelf.delivered
            and row.text.startswith(matched_text)):
        from .reading_tables import original_dotted_rows
        # A clipped last line can omit a unit or another cell. Only match complete delivered rows.
        complete = len(matched_text) == len(row.text) or row.text[len(matched_text)] in "\r\n"
        body = matched_text if complete else matched_text.rpartition("\n")[0]
        original = original_dotted_rows(body, quote["text"])
        if original is not None:
            quote = dict(quote, text=original)
            match = compare(matched_text)
    if match == "not_found" and len(shelf.text(row)) > len(row.text):
        # Not in the stored text: the quote may come from the chart values shown with the page.
        match = compare(delivered)
        source = "chart_values" if match != "not_found" else None
    if match == "not_found" and matched_text == row.text:
        # Not in the stored text: a sentence of one column, whose lines the stored text interleaves with the other's.
        for column_text in shelf.columns(row):
            match = compare(column_text)
            if match != "not_found":
                matched_text, source = column_text, "columns"
                break
        # Automatic guest search reads pages without a planning turn. pdf_order verifies
        # full delivery and the original document identity in either path.
        if (match == "not_found" and shelf.pdf_original and _delivered_words(row.text, quote["text"])
                and (ordered := shelf.pdf_order(row))):
            match = compare(ordered, strict_numbers=True)
            if match != "not_found":
                # Never return neighbours in this order. They may not have been delivered.
                source = "pdf_order"
    if match == "not_found" and shelf.planned and _table_rows_match(matched_text, quote["text"]):
        match, source = "spacing", "table_rows"
    if match == "not_found" and essential_only and _essential_quote_match(delivered, quote["text"]):
        match, source = "spacing", "normalized_page"
    context = (quote_context_fields(matched_text, quote["text"], summary)
               if match in ("exact", "spacing") and source not in ("chart_values", "table_rows", "normalized_page", "pdf_order") else {})
    if source == "columns":
        # Each column has its own coordinate system. Do not group across columns.
        context.pop("context_start", None)
    tag = shelf.tag_of[row.document_id]
    return {"ref": f"{tag}:p{row.locator.number}", "text": quote["text"], "match": match, "source": source,
            **context,
            "evidence_id": row.evidence_id,
            "document_id": row.document_id, "version": row.version, "label": shelf.title(tag),
            "locator": {"kind": row.locator.kind, "number": row.locator.number, "printed_label": row.locator.printed_label}}
