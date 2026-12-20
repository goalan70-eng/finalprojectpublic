"""Locate delivered source text and verify the status and edition of supporting material."""

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
import re
from typing import Literal
from unicodedata import normalize

from . import annual_comparison, claim_bindings, comparison_evidence, essential_checks, guest_figures
from .reading_text import fold


class Unverified(ValueError):
    """Only constant instructions, never rejected model content, are included in a repair."""


@dataclass(frozen=True)
class Observation:
    document: str
    sentence: str
    subject: str
    metric: str
    period: tuple[str, str]
    literal: str
    quantity: tuple[str, Decimal] | None
    bounded: bool = False
    basis: str = ""
    # Retain the local label even when the reader omitted the subject field.
    prefix: str = ""
    from_table: bool = False


@dataclass(frozen=True)
class Reported:
    """Two linked, cited observations. Other pages may veto but never supply an answer."""
    kind: Literal["transition", "registrations", "leaders", "change_statement", "change_row"]
    rows: tuple[Observation, Observation]
    evidence_id: str
    conflicts: Callable[[str, tuple[Observation, Observation]], bool]
    note: str = ""


_SPLIT = re.compile(r"(?<=[.!?。])\s+|[\r\n]+")
_WRAP = re.compile(r"(?<![.!?。])[ \t]*\r?\n[ \t]*(?=(이|가|을|를|은|는|도|이며|이지만)\s|"
                   r"아니|않|제외|미포함|불가|이다[.!?]|입니다[.!?])")
_DATE_ONLY = re.compile(r"(?:(?:19|20)\d\d\s*년\s*)?(?:(?:[1-4]\s*분기|(?:0?[1-9]|1[0-2])\s*월)\s*)?")
_NUMBER = re.compile(r"(?<![\d.,])[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")
_YEAR = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")
_PARTICLE = r"(?:의|은|는|이|가|을|를|에|와|과|도|으로|만|에서|이다|입니다|이며|이고)"
_BULLET = re.compile(r"^(?:[*•∙·▪]\s+|[□○■ㆍ→※]\s*|[–—]\s+)(?=[^\W\d_])")
_WHEN = re.compile(r"^(?:(?:(?:19|20)\d{2}\s*년(?:도)?(?:과|부터)?|[1-4]\s*분기|(?:0?[1-9]|1[0-2])\s*월|"
                   r"Q[1-4]|최신|최근|전년|작년|올해|지난해|기준(?:으로)?)(?:[,，]\s*|\s+))+", re.I)
_POSSESSIVE = re.compile(r"^([\w-]+(?:\s+[\w-]+){0,2}?)의\s+")
_BOUNDS = re.compile(r"(?<![\d.,+\-])(?:\d+(?:\.\d+)?\s*%\s*[-~]\s*|(?:up to|최대)\s*)"
                     r"\d+(?:\.\d+)?\s*%(?!\s*(?:p\b|포인트))", re.I)


def compact(s):
    return "".join(fold(s).casefold().split())


def _sentences(text):
    # A physical PDF line ending with a comma is not an independent assertion.
    text = re.sub(r"(?<=[,，])[ \t]*\r?\n[ \t]*", " ", text)
    text = _WRAP.sub(lambda m: "" if m[1] else " ", text)
    for sentence in _SPLIT.split(text):
        if sentence.strip():
            yield sentence.strip()


def _key(text):
    return "".join(fold(text).split()).rstrip(".!?。")


def delivered_text(shelf, quote):
    """Only use the text actually shown, in the reading order that matched the citation."""
    body = shelf.delivered.get(quote["evidence_id"], "")
    if "\n…(잘림)" in body:
        # Do not treat the page delivery limit as a natural sentence boundary.
        head, tail = body.split("\n…(잘림)", 1)
        if not head.rstrip().endswith((".", "!", "?", "。")):
            head = "\n".join(_SPLIT.split(head)[:-1])
        body = head + "\n…(잘림)\n" + tail
    if quote.get("source") == "columns":
        row = shelf.read.get(quote["evidence_id"])
        if row and body.startswith(row.text):
            body = next((s for s in shelf.columns(row) if compact(quote["text"]) in compact(s)), "")
    return body


def _wrapped_english(body, text, question):
    """A line break inside a complete prose sentence is not a claim boundary."""
    text = " ".join(text.split())
    if (not re.fullmatch(r"[A-Z][A-Za-z ,’'()-]+[.!?]", text)
            or not re.search(r"[a-z]\s+[a-z]", text)):
        return None
    # Across languages, require the question to explicitly name the source topic.
    topic = re.match(r"[A-Za-z]+ [A-Za-z]+", text)
    if not topic or not re.search(r"(?<![a-z])" + re.escape(topic[0]) + r"(?![a-z])", question, re.I):
        return None
    # Require a whole source sentence, including its final punctuation. Keep
    # punctuation and word boundaries exact and reject ambiguous repetitions.
    pattern = r"(?:\A\s*|(?<=[.!?])\s+)(" + r"\s+".join(map(re.escape, text.split())) + r")(?=\s|$)"
    matches = re.findall(pattern, body)
    if len(matches) == 1 and "\n" in matches[0]:
        return " ".join(matches[0].split())
    return None


_CONTINUATION = re.compile(r"^(?:[a-z]|(?i:except|unless|but not|not applicable)\b|(?:\(\s*)?(?:단,|다만[, ]|예외[: ]))")
_UNFINISHED = re.compile(r"(?:[,，;:]|\b(?:and|or|of|in|the|a|an|at|by|for|from|to|with|was|were|than|that|whether|estimated))$")


def _prose(text):
    """Join soft wraps in prose, leaving headings, independent rows and lists separate."""
    lines = []
    for raw in text.splitlines():
        line = raw.strip()
        previous = lines[-1] if lines else ""
        if (previous and line and len(previous) < 4000 and not previous.endswith((".", "!", "?", "。", "…(잘림)"))
                and not line.startswith(("□", "○", "•", "∙", "* ", "- ", "…(잘림)"))
                and (previous.count("(") > previous.count(")") or _CONTINUATION.match(line)
                     or _UNFINISHED.search(previous) and re.search(r"[A-Za-z]", previous))):
            lines[-1] += " " + line
        else:
            lines.append(line)
    return "\n".join(lines)


def _quoted(shelf, quote, question=""):
    """Use actual source text. A clipped quote cannot remove an exception, qualifier or negation."""
    body = delivered_text(shelf, quote)
    text = quote["text"]
    row = shelf.read.get(quote["evidence_id"])
    if row and row.locator.kind == "page":
        if wrapped := _wrapped_english(body, text, question):
            return [wrapped]
        body, text = _prose(body), _prose(text)
    originals = {_key(s): s for s in _sentences(body)}
    selected = []
    for line in _sentences(text):
        sentence = originals.get(_key(line))
        if not sentence:
            # Preserve the original marker. A minus sign or a qualifying word
            # is never a marker, even when followed by a space.
            marked = [s for s in originals.values() if _BULLET.match(s) and _key(_BULLET.sub("", s)) == _key(line)]
            if len(marked) == 1:
                sentence, = marked
        if not sentence and not selected and row and row.locator.kind in ("page", "slide"):
            # Retain the source's short section or chart label when it shares the
            # first line with the quoted prose. Never discard a qualifier.
            headings = [s for s in originals.values() if re.match(
                r"^(?:[A-Z][A-Za-z &,-]{1,55}|(?:Chart|Figure|Fig\.?|Table|Slide|Box)\s+\d+(?:\.\d+)?)\s*:\s+[A-Z]",
                s) and _key(re.split(r":\s+", s, maxsplit=1)[1]) == _key(line)]
            if (len(headings) == 1 and not re.search(
                    r"\b(?:not|except|example|forecast|excluded|withdrawn|invalid|preliminary)\b",
                    headings[0].partition(":")[0], re.I)):
                sentence, = headings
        if not sentence:
            raise Unverified("대상과 조건, 문장 끝까지 포함한 원문 한 문장이나 표의 한 행을 그대로 인용하세요.")
        selected.append(sentence)
    return selected


def _label(label, context):
    """Resolve display labels from the source, never from the proposed spelling."""
    if not label:
        return ""
    words = re.split(r"\s+", fold(label))
    pattern = r"(?<!\w)" + r"\s*".join(map(re.escape, words)) + rf"(?={_PARTICLE}?(?:\W|$))"
    match = re.search(pattern, fold(context), re.I)
    return match[0] if match else None


def possessive(question):
    entity = _POSSESSIVE.match(_WHEN.sub("", question.strip()))
    if (entity and entity[1] not in ("위", "앞", "아래", "다음")
            and not re.search(r"보고서|문서|자료|결과|이전|각각|올해|작년|\d년", entity[1])
            and not re.fullmatch(r"(?:이|그|해당|두)\s*(?:회사|기업|기관|지역|사업|장학금)", entity[1])):
        return entity
    return None


def names_subject(row, name):
    """The subject must govern this particular value, not just occur on the same line."""
    if row.subject and compact(row.subject) == compact(name):
        return True
    return bool(_label(name, row.prefix or row.sentence))


def names_another_subject(name, statement):
    """An omitted subject is uncertain. A distinct possessive identifies another series."""
    return bool(name and re.search(r"[\w-]+의\s+", statement) and not _label(name, statement))


_INITIALS = dict(zip("ᄀᄂᄃᄅᄆᄇᄉᄋᄌᄎᄏᄐᄑᄒ", ("g", "n", "d", "l", "m", "b", "s", "", "j", "ch", "k", "t", "p", "h")))


def quoted_english_series(shelf, name, rows):
    """Keep a single English population series explicitly conditional on the original name.

    A spelling resemblance can rule out an unrelated series, but cannot establish
    an alias. Never use it for a financial subject or to combine different sources.
    """
    if (len(rows) != 2 or not re.fullmatch(r"[가-힣]{3,}", name)
            or any(not r.quantity or r.quantity[0] != "명" for r in rows)
            or len({(r.document, r.subject, r.sentence) for r in rows}) != 1):
        return ""
    row = rows[0]
    series = guest_figures._FROM_TO.fullmatch(row.sentence.rstrip(".!?"))
    if (not series or not re.fullmatch(r"[A-Z][a-z]+(?: [A-Z][a-z]+)*", row.subject)
            or series["label"].strip() != f"{row.subject} {row.metric}"):
        return ""
    # Keep consonants in order. The doubled ㄹ across a syllable boundary
    # represents one l. Unknown final consonants prevent a match.
    jamo = normalize("NFD", name).replace("ᆯᄅ", "ᄅ")
    initials = "".join(_INITIALS.get(c, c) for c in jamo if not "ᅡ" <= c <= "ᅵ")
    english = re.sub(r"(?<=[aeiou])r(?=[^aeiou ])", "", row.subject.lower())
    consonants = re.sub(r"[aeiou ]", "", english).replace("r", "l")
    if len(initials) < 4 or initials != consonants:
        return ""
    # A phonetic hint cannot select one of several possible bindings.
    for page in shelf.pages[row.document].values():
        for line in _sentences(page.text):
            other = guest_figures._FROM_TO.fullmatch(line.rstrip(".!?"))
            if other and compact(other["label"]) != compact(series["label"]):
                return ""
    return row.subject


def bases(text):
    return essential_checks.extract_accounting_basis(text)


def _measure(label, prefix):
    metric = _label(label, prefix)
    if metric is None and label.endswith(" 수"):
        # A question can ask for '방문객 수' where the source says '방문객은 42명'.
        # Keep the exact noun from the source and never relax a subject or a unit.
        metric = _label(label[:-2].strip(), prefix)
    return metric


def _period(text):
    text = annual_comparison.without_filing_dates(text)
    years = set(_YEAR.findall(text))
    parts = set(claim_bindings.period_labels(text))
    return (next(iter(years)) if len(years) == 1 else "", next(iter(parts)) if len(parts) == 1 else "")


def _fits(proposed, observed):
    if not proposed:
        return True
    if len(set(_YEAR.findall(proposed))) > 1 or len(set(claim_bindings.period_labels(proposed))) > 1:
        return False
    year, part = _period(proposed)
    return bool(year or part) and (not year or year == observed[0]) and (not part or part == observed[1])


def _same_series(row, statement, fact):
    labels = annual_comparison.metrics(row.metric)
    if labels:
        if fact.metric not in labels:
            return False
    elif not row.metric or not _measure(row.metric, statement) or fact.value[0] != row.quantity[0]:
        return False
    # A later observation with no subject may block a stale answer but cannot
    # supply the replacement, which still needs the explicit name check.
    if names_another_subject(row.subject, statement):
        return False
    scope = bases(statement)
    return not scope or not row.basis or row.basis in scope


def _later(current, other):
    year, part = current
    next_year, next_part = other
    if not next_year or part[:1] != next_part[:1]:
        return False
    return (next_year, int(next_part[1:] or 0)) > (year, int(part[1:] or 0))


_INVALID = r"\b(?:withdrawn|retracted|superseded|invalid(?:ated)?|void|must not be used|do not use)\b|" \
           r"철회|폐기(?!물|업)|무효|사용\s*금지|적용할 수 없"
_REVOKED = re.compile(_INVALID + r"|\b(?:erratum|correction|corrected|revision|revised)\b|정정", re.I)
_EXAMPLE = re.compile(r"\b(?:illustrative|hypothetical|for illustration|example only)\b|예시(?:용|로|일|입| 자료)", re.I)


def _check_notices(text, cited, first, last):
    if not (_REVOKED.search(text) or cited and _EXAMPLE.search(text)):
        return
    year, part = first.period
    years = {year, *_YEAR.findall(last.basis)}
    for sentence in _sentences(text):
        revoked = _REVOKED.search(sentence)
        if not (revoked or cited and _EXAMPLE.search(sentence)):
            continue
        dates = set(_YEAR.findall(sentence))
        if year and dates and not dates & years:
            continue
        if part and (parts := set(claim_bindings.period_labels(sentence))) and part not in parts:
            continue
        named = any(key and compact(key) in compact(sentence) for key in (first.subject, first.metric))
        # An undated notice on another page must identify the series or
        # explicitly refer back to the published results.
        if not (cited or named or year and dates) and not re.search(
                r"위\s*(수치|자료|결과)|앞\s*쪽|전\s*페이지|\b(previous|above|these|all)\b", sentence, re.I):
            continue
        raise Unverified("정정·철회 또는 예시 표시가 있습니다. 유효한 근거를 확인한 뒤 인용하세요.")


def _check_report_page(report, text, cited):
    if report.conflicts(text, report.rows):
        raise Unverified("같은 대상과 기준에 서로 다른 기록이 있습니다. 확정 근거를 확인하거나 보류하세요.")
    _check_notices(text, cited, *report.rows)


def check_excerpt(shelf, quotes, items):
    """An unqualified excerpt cannot establish which revision is current."""
    for quote in quotes:
        body = delivered_text(shelf, quote)
        if not body or _EXAMPLE.search(body) or re.search(_INVALID, body, re.I):
            raise Unverified("예시·정정·철회 표시가 없는 자료에서 확인하세요.")
    names = {compact(label) for item in items for label in (item.subject, item.metric) if label}
    for doc in {q["document_id"] for q in quotes}:
        for page in shelf.pages[doc].values():
            if not _REVOKED.search(page.text):
                continue
            for sentence in _sentences(page.text):
                if _REVOKED.search(sentence) and (
                        re.search(_INVALID, sentence, re.I) or any(key in compact(sentence) for key in names)
                        or re.search(r"정정|\b(?:corrected|correction|erratum|above|these)\b", sentence, re.I)):
                    raise Unverified("정정·철회 기록이 있어 원문을 다시 확인해야 합니다.")


def check_precedence(shelf, question, rows, report=None):
    """Other pages can require another read. They can never contribute an uncited value."""
    latest = re.search(r"최신|최근|\blatest\b", question, re.I)
    historical = re.search(r"정정\s*(?:하기\s*)?전|최초\s*공시", question)
    targets = {}
    all_docs = set()
    for row in rows:
        all_docs.add(row.document)
        if row.quantity and row.metric:
            targets.setdefault(row.document, []).append(row)
    # Rule 6: strictly block revoked/withdrawn/invalid documents even for non-scalar lookups
    if not historical and not re.search(r"폐기\s*(?:사유|이유|여부)|철회\s*(?:사유|이유|여부)", question):
        for doc in all_docs:
            for page in shelf.pages.get(doc, {}).values():
                if re.search(_INVALID, page.text, re.I):
                    raise Unverified("폐기·철회·무효 표시가 있는 자료는 근거로 사용할 수 없습니다.")
    for doc, selected in targets.items():
        # A prior-year operand is expected when the user asks about the latest change.
        end_dates = {}
        for row in selected:
            key = row.subject, row.metric, row.basis
            if key not in end_dates or _later(end_dates[key], row.period):
                end_dates[key] = row.period
        # The shelf is already restricted. Scan each authorized page at most once.
        for number, page in shelf.pages[doc].items():
            if report:
                cited = page.evidence_id == report.evidence_id
                _check_report_page(report, page.text, cited)
                # A PDF may have been quoted in verified column order. Reuse
                # only the readings already obtained, without parsing more pages.
                if cited:
                    for (eid, _), body in shelf.column_text.items():
                        if eid == page.evidence_id and body and body != page.text:
                            _check_report_page(report, body, True)
            if not latest and not comparison_evidence._REVISION.search(page.text):
                continue
            heading = False
            for sentence in _sentences(page.text):
                revised = heading or comparison_evidence._REVISION.search(sentence)
                heading = bool(comparison_evidence._REVISION.fullmatch(
                    re.sub(r"\s+", "", sentence.strip("[]【】#*：:."))))
                if not revised and not latest:
                    continue
                facts = list(claim_bindings.quote_facts([dict(text=sentence)]))
                for fact in facts:
                    period = (fact.year, fact.period) if fact.year else _period(sentence)
                    for row in selected:
                        if not _same_series(row, sentence, fact):
                            continue
                        if historical and revised and sentence == row.sentence:
                            raise Unverified("정정 후 금액 대신 정정 전 원문을 직접 인용하세요.")
                        replaced = (revised and not historical and period == row.period
                                    and (fact.value != row.quantity or sentence != row.sentence or len(facts) != 1))
                        end = end_dates[row.subject, row.metric, row.basis]
                        stale = (latest and _later(end, period)
                                 and not re.search(r"전망|예상|목표|추정|계획|forecast|target|projected|estimated", sentence, re.I))
                        if not (replaced or stale):
                            continue
                        if not shelf.delivered.get(page.evidence_id, "").startswith(page.text):
                            ref = f"{shelf.tag_of[doc]}:p{number}"
                            raise Unverified(f"{ref}에서 정정 또는 최신 자료를 확인한 뒤 인용하세요.")
                        if replaced:
                            raise Unverified("정정 기록이 있습니다. 적용할 정정 수치를 직접 인용하거나 보류하세요.")
                        raise Unverified("같은 항목에 더 최근의 기록이 있습니다. 최신 시점의 값을 인용하세요.")
