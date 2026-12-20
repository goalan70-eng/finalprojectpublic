"""Local checks for named claims in verified excerpts. Never use titles as numerical evidence."""
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal, localcontext
import re

from .annual_comparison import metrics
from .guest_figures import mentions, quantities
from .reading_text import fold


_SENTENCE = re.compile(r"[;\n]|[.!?](?:\s+|$)")
_PARTICLE = re.compile(r"(?:입니다|이다|에서는|에서도|보다|에서|으로|에는|에도|와|과|의|은|는|이|가|을|를|도)$")
_HIGH = r"많|높|크|큽|커|길|깁|앞서|앞섰"
_LOW = r"적|낮|작|짧|뒤처"
_DIRECTION = re.compile(rf"(?:더\s*)?({_HIGH}|{_LOW})(?:았|었)?(?:습니다|다|아요|어요|음|은|으며|고|니다|요|$)")
_GAP = re.compile(r"차이|격차|차액|보다|더\s*(?:많|높|크|큽|적|낮|작)|앞섰")
_YEAR = re.compile(r"(?<!\d)(?:19|20)\d{2}(?=\s*년)")
_PUBLICATION = re.compile(r"(?<!\d)((?:19|20)\d{2})\s*년\s*0?([1-9]|1[0-2])\s*월\s*(?:발표|발간|발행)")
_PERIOD = re.compile(r"(?<!\d)(?:0?([1-4])\s*분기|([1-4])Q\b|Q([1-4])\b|(0?[1-9]|1[0-2])\s*월)", re.I)
_EN_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6,
    "jul": 7, "july": 7, "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
_EN_MONTH = re.compile(
    r"\b(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
    r"Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\b\.?")
_PAIR = re.compile(r"([가-힣a-zA-Z]{2,32})\s*(?:과|와|및|·|,)\s*([가-힣a-zA-Z]{2,32})(?:\s+[가-힣]{1,24}){0,3}\s+각각")
_SUBJECT = re.compile(r"^\s*([가-힣a-zA-Z]{2,32})(?:의|은|는)\s+(?=\S)")
_BASELINE = re.compile(r"([가-힣a-zA-Z]{2,32})(?:의\s+[\d,.]+\s*[가-힣%]+|\s*\([^()]{1,30}\))?\s*"
                       r"(?:보다|에\s*비해)")


def _words(text, known=()):
    # A bare name can itself end in a particle, e.g. '솔마을' from '솔마을보다'.
    words = (_PARTICLE.sub("", word) if len(word) > 2 and word not in known else word
             for word in re.findall(r"[가-힣a-z]{2,}", text.casefold()))
    return [w for w in words if len(w) >= 2 and w not in {"보고서", "문서", "입니다", "이다", "이고", "이며", "에서"}]


@dataclass(frozen=True)
class Fact:
    value: tuple[str, Decimal]
    keys: frozenset[str]
    year: str
    metric: str
    document: str
    period: str = ""


def period_labels(text):
    """Read quarter and month labels in textual order, excluding publication dates."""
    cleaned = _PUBLICATION.sub(" ", text)
    found = [(m.start(), f"M{int(m[4])}" if m[4] else "Q" + (m[1] or m[2] or m[3]))
             for m in _PERIOD.finditer(cleaned)]
    for m in _EN_MONTH.finditer(cleaned):
        key = m[0].rstrip(".").lower()
        found.append((m.start(), f"M{_EN_MONTHS[key]}"))
    found.sort(key=lambda pair: pair[0])
    return [value for _, value in found]


def _labeled_values(sentence):
    """Keep 'A와 B 각각 x, y' ordered on both the source and the answer side."""
    found = mentions(sentence)
    pair = _PAIR.search(sentence[:found[0][0]]) if len(found) == 2 else None
    end = 0
    for i, (start, stop, value) in enumerate(found):
        prefix = sentence[end:start]
        if pair:
            prefix = pair[i + 1]
        yield prefix, stop, value
        end = stop


def quote_facts(quotes):
    """Yield each measured claim with the labels and period attached to its sentence."""
    for quote in quotes:
        for sentence in _SENTENCE.split(fold(quote["text"])):
            year = subject = period = ""
            for prefix, _, value in _labeled_values(sentence):
                prefix = re.sub(r"^\s*(?:이고|이며|으로)?\s*,?\s*", "", prefix)
                if named := _SUBJECT.match(prefix):
                    subject = named[1].casefold()
                dates = _YEAR.findall(_PUBLICATION.sub(" ", prefix))
                if dates:
                    year = dates[-1]
                    period = ""
                if periods := period_labels(prefix):
                    period = periods[-1]
                words = _words(prefix)
                labels = metrics(prefix)
                if subject and (labels or dates or len(words) != 1):
                    words.append(subject)
                # Only an explicit grammatical label can disqualify a pair as different measures.
                noun = re.search(r"([가-힣]{2,32}(?:\s+수)?)(?:은|는|이|가)\s*(?:총\s*)?$", prefix)
                metric = next(iter(labels)) if len(labels) == 1 else ""
                if not metric and noun and len(set(words)) > 1:
                    metric = re.sub(r"\s+", "", noun[1])
                yield Fact(value, frozenset(words) | labels, year, metric, quote.get("document_id", ""), period)


def _named(prefix, facts):
    """Bind each explicit constraint to the same fact. Common words cannot identify an operand."""
    candidates = facts
    known = {key for fact in facts for key in fact.keys}
    for key in reversed(_words(prefix, known)):
        matching = [fact for fact in facts if key in fact.keys]
        if not matching and len(key) > 2 and key.endswith("시"):
            matching = [fact for fact in facts if key[:-1] in fact.keys]
        if matching and len(matching) < len(facts):
            candidates = [fact for fact in candidates if fact in matching]
            if len(candidates) == 1:
                break
    return candidates


_RANK = re.compile(r"(?<!\d)([1-9]\d?)\s*(?:위(?!치)|등(?!급))|최다|최고|선두|최소|최저|꼴찌|최하위")
_LOW_RANK = {"최소", "최저", "꼴찌", "최하위"}
_DIFF = re.compile(r"차이|차액|격차")
_MORE = re.compile(r"더\s*(?:많|높|크|큰|적|낮|작)|어디가\s*(?:많|높|적|낮)")


def _focus(question, sentence, facts):
    """Select a comparable measure before resolving names or ranking the operands."""
    pool = facts
    for text in (sentence, question):
        years = set(_YEAR.findall(_PUBLICATION.sub(" ", text)))
        if len(years) == 1 and any(f.year for f in pool):
            pool = [f for f in pool if f.year in years]
            break
    for text in (sentence, question):
        parts = set(period_labels(text))
        if len(parts) == 1 and any(f.period for f in pool):
            pool = [f for f in pool if f.period in parts]
            break
    for text in (sentence, question):
        keys = set(_words(text)) | metrics(text)
        named = {f.metric for f in pool if f.metric and (f.metric in keys or f.metric in text.replace(" ", ""))}
        if len(named) == 1:
            pool = [f for f in pool if f.metric in named]
            break
    return pool


def _comparable(pool, facts):
    return (len(pool) >= 2 and len({f.value[0] for f in pool}) == 1
            and len({f.metric for f in pool if f.metric}) <= 1
            and {f.document for f in pool} == {f.document for f in facts}
            and (len({f.document for f in pool}) == 1 or len({(f.year, f.period) for f in pool}) == 1))


_ORDER = re.compile(r"상위|하위|순위|순서대로|내림차순|오름차순|최다|최소|최고|최저|[1-9]\d?\s*위(?!치)"
                    r"|(?:가장|제일|더)\s*(?:많|높|크|큰|적|낮|작|길|긴|짧)")
_ASCENDING = re.compile(r"하위|최소|최저|오름차순|(?:적|낮|작|짧)은\s*순|(?:가장|제일|더)\s*(?:적|낮|작|짧)")
_TOP = re.compile(r"(?:상위|하위)\s*([1-9]\d?|한|두|세|네|다섯|여섯|일곱|여덟|아홉|열)")
_COUNTS = "한 두 세 네 다섯 여섯 일곱 여덟 아홉 열".split()
_EQUALITY = re.compile(r"같(?:습니다|다|아요)|동일(?:합니다|하다|해요)|동률|똑같|다릅|다르다|같지\s*않|차이(?:가|는)?\s*없")


def _short_order(question, summary, facts):
    """Resolve a name or ordered list from the question even without rank words in the reply."""
    if not _ORDER.search(question) or _DIRECTION.search(summary):
        return True
    if re.search(r"보류|확인할 수 없|알 수 없|동률|공동", summary):
        return True
    count = _TOP.search(question)
    required = (int(count[1]) if count[1].isdigit() else _COUNTS.index(count[1]) + 1) if count else None
    if _RANK.search(summary):
        return required is None or set(range(1, required + 1)) <= {
            int(m[1]) for m in _RANK.finditer(summary) if m[1]}
    pool = _focus(question, summary, facts)
    if not _comparable(pool, facts):
        return False
    parts = [s for s in re.split(r",(?!(?:\d{3})(?!\d))|[，、·>\n]|(?:와|과|및)\s+", summary.strip()) if s.strip()]
    if required is not None and len(parts) != required:
        return False
    ordered = sorted(pool, key=lambda f: f.value[1], reverse=not _ASCENDING.search(question))
    ranks = [int(n) for n in re.findall(r"([1-9]\d?)\s*위", question)]
    if not ranks:
        ranks = list(range(1, len(parts) + 1))
    if len(ranks) != len(parts):
        return False
    for part, rank in zip(parts, ranks):
        if rank > len(ordered):
            return False
        expected = ordered[rank - 1]
        if _named(part, pool) != [expected] or sum(f.value == expected.value for f in pool) > 1:
            return False
    return True


def _period_values(question, summary, quotes, facts):
    """Bind subannual dates to the value in that period, including inherited years."""
    # A release date can be supported by a separate heading. It cannot date a measurement.
    releases = set(_PUBLICATION.findall(summary))
    if releases and not releases <= {d for q in quotes for d in _PUBLICATION.findall(q["text"])}:
        return False
    requested = set(period_labels(question))
    asserted = set(period_labels(summary))
    if not (requested or asserted):
        return True
    if asserted and not asserted <= {p for q in quotes for p in period_labels(q["text"])}:
        return False
    if len(requested) == 1 and len(asserted) == 1 and requested != asserted:
        return False
    for claim in quote_facts([{"text": summary}]):
        target = {claim.period} if claim.period else requested
        if len(target) != 1:
            continue
        matching = [f for f in facts if f.value == claim.value]
        if matching and not any(f.period in target and (not claim.year or claim.year == f.year) for f in matching):
            return False
    return True


def _rank_valid(clause, rank, pool):
    if len(pool) < 2:
        return False
    before = clause[:rank.start()]
    after = re.sub(r"^(?:는|은|가|이|인)?\s*", "", clause[rank.end():])
    subject = _named(before, pool)
    if len(subject) != 1:
        subject = _named(after, pool)
    if len(subject) != 1:
        return False
    descending = sorted((f.value[1] for f in pool), reverse=True)
    place = int(rank[1]) if rank[1] else len(pool) if rank[0] in _LOW_RANK else 1
    # A tie cannot prove an unqualified single winner.
    amount = subject[0].value[1]
    return (place == descending.index(amount) + 1
            and (descending.count(amount) == 1 or "공동" in clause))


_SUBTRACTION = re.compile(r"\(\s*([\d.,]+[ \t]*[가-힣%p]+)\s*-\s*([\d.,]+[ \t]*[가-힣%p]+)\s*\)")


def checked_prose(question, summary, quotes):
    """A minus between two cited operands in a parenthesis is not a negative source amount."""
    text = fold(summary)
    if not _SUBTRACTION.search(text):
        return summary
    facts = list(dict.fromkeys(quote_facts(quotes)))
    for match in reversed(list(_SUBTRACTION.finditer(text))):
        prefix = _SENTENCE.split(text[:match.start()])[-1]
        pool = _focus(question, prefix, facts)
        if len(pool) != 2:
            return None
        larger, smaller = sorted((f.value for f in pool), reverse=True)
        for operand, expected in zip(match.groups(), (larger, smaller)):
            if mentions(operand) != [(0, len(operand), expected)]:
                return None
        if larger[0] != smaller[0] or not _comparison(question, prefix, facts):
            return None
        text = text[:match.start()] + text[match.end():]
    return text


def _comparison(question, sentence, facts):
    """Return the spans of verified differences, or None for a contradictory comparison."""
    amounts = mentions(sentence)
    direction = _DIRECTION.search(sentence)
    ranks = list(_RANK.finditer(sentence))
    short = (not direction and _DIFF.search(question) and _MORE.search(question)
             and len(amounts) == 1 and not sentence[amounts[0][1]:].strip(" *"))
    gap_spans = [(start, end, value) for start, end, value in amounts
                 if short or re.search(r"(?:차이|격차|차액)(?:는|가|은|이)?\s*$", sentence[:start])
                 or re.match(r"\s*(?:차이|앞섰)", sentence[end:])
                 or (direction and _GAP.search(sentence)
                     and re.match(r"\s*(?:더\s*)?(?:많|적|높|낮|크|작|큽)", sentence[end:]))]
    equality = _EQUALITY.search(sentence)
    if not (direction or ranks or gap_spans or equality):
        return []
    pool = _focus(question, sentence, facts)
    # Each operand must come from the same metric, unit and period. Do not silently lose a document.
    if not _comparable(pool, facts):
        return None
    if equality:
        same = len({f.value for f in pool}) == 1
        if same == bool(re.match(r"다릅|다르|같지", equality[0])):
            return None
    if ranks:
        for clause in re.split(r",\s+|(?:이고|이며|이고요)\s+", sentence):
            for rank in _RANK.finditer(clause):
                if not _rank_valid(clause, rank, pool):
                    return None
    if direction or short:
        prefix = sentence[:direction.start() if direction else amounts[0][0]]
        baseline = _BASELINE.search(prefix)
        subject = _named(_BASELINE.sub(" ", prefix), pool)
        if baseline:
            compared = _named(baseline[1], pool)
            if len(compared) != 1 or subject == compared:
                return None
            if len(subject) == 1:
                pool = [subject[0], compared[0]]
            elif len(pool) == 2:
                subject = [fact for fact in pool if fact not in compared]
        if len(subject) == 1:
            higher = bool(re.fullmatch(_HIGH, direction[1])) if direction else not re.search(r"더\s*(적|낮|작)", question)
            value = subject[0].value[1]
            others = [f.value[1] for f in pool if f != subject[0]]
            if not others or (value <= max(others) if higher else value >= min(others)):
                return None
        elif short or _GAP.search(sentence) or "가장" in sentence:
            return None
    if gap_spans:
        if len(pool) != 2:
            return None
        unit, a = pool[0].value
        with localcontext() as ctx:
            ctx.prec = 60
            gap = ("%p" if unit == "%" else unit, abs(a - pool[1].value[1]))
        if any(value != gap for _, _, value in gap_spans):
            return None
    return gap_spans


def _clauses(summary):
    """A conjunction can join independent comparisons with different subjects."""
    for sentence in _SENTENCE.split(fold(summary)):
        directions = list(_DIRECTION.finditer(sentence))
        start = 0
        for direction in directions[:-1]:
            yield sentence[start:direction.end()]
            start = direction.end()
        yield sentence[start:]


def unsupported_prose(question, summary, quotes, kind):
    """Conservative checks for stored claim replays and plain readers without operands."""
    text = fold(summary).strip().rstrip(".!?")
    excerpts = [fold(q["text"]) for q in quotes]
    if any(text in excerpt for excerpt in excerpts):
        return False
    if kind == "comparison" or (kind is None and "비교" in question and len(quotes) > 1
                                and not re.search(r"확인할 수 없|보류|미공시|근거가 부족", text)):
        if (not mentions(text) and not _DIRECTION.search(text) and not _RANK.search(text)
                and not _EQUALITY.search(text) and not _ORDER.search(question)
                and sum(len(mentions(line)) for line in excerpts) >= 2):
            return True
    if kind in (None, "fact") and (match := re.fullmatch(r"([가-힣a-zA-Z]{2,}?)(?:입니다|이다)", text)):
        from .guest_figures import _states
        return not any(_states(text)) and not any(match[1] in line for line in excerpts)
    return False


def check_values(question, summary, quotes, *, whole=True):
    """Verify each occurrence separately, including when a gap repeats a literal value."""
    facts = list(dict.fromkeys(quote_facts(quotes)))
    if not _period_values(question, summary, quotes, facts):
        return None
    quoted_docs = {q.get("document_id") for q in quotes}
    if (len(quoted_docs) > 1 and (_RANK.search(summary) or _ORDER.search(question) or _ORDER.search(summary))
            and {f.document for f in facts} != quoted_docs):
        return None
    if len(facts) < 2:
        return set()
    if whole and not _short_order(question, summary, facts):
        return None
    verified, literals = set(), set()
    for sentence in _clauses(summary):
        gaps = _comparison(question, sentence, facts)
        if gaps is None:
            return None
        verified.update(value for _, _, value in gaps)
        for prefix, end, value in _labeled_values(sentence):
            if any(end == stop for _, stop, _ in gaps):
                continue
            literals.add(value)
            same_unit = [fact for fact in facts if fact.value[0] == value[0]]
            if not any(fact.value == value for fact in same_unit):
                continue  # Other derivations are checked separately.
            relevant = _named(prefix, same_unit)
            if not any(fact.value == value for fact in relevant):
                return None
    return verified - literals


def wrong_source(text, excerpts, all_quotes):
    """Even equal values cannot justify swapping the source for an explicitly named subject."""
    if len(excerpts) == len(all_quotes):
        return False
    all_facts = list(quote_facts(all_quotes))
    linked = set(quote_facts(excerpts))
    for sentence in _clauses(text):
        for prefix, _, value in _labeled_values(sentence):
            matches = [f for f in all_facts if f.value == value]
            if matches and not linked.intersection(_named(prefix, matches)):
                return True
    return False


def omitted_documents(question, summary, quotes, labels):
    """Check for one-sided summaries using only identifiers distinctive within this selection."""
    def markers(text):
        return set(_words(text)) | quantities(text)

    by_doc = {doc: set(_words(title)) for doc, title in labels.items()}
    for q in quotes:
        by_doc[q["document_id"]].update(markers(q["text"]))
    counts = Counter(marker for keys in by_doc.values() for marker in keys)
    mentioned = markers(summary)
    distinctive = {doc: {key for key in keys if counts[key] == 1} for doc, keys in by_doc.items()}
    omitted = {doc for doc, keys in distinctive.items() if keys and not keys & mentioned}
    # Naming a document is not sufficient when the question requests its figures.
    asked = re.sub(r"\s+", "", question)
    years = set(_YEAR.findall(question))
    facts = list(quote_facts(quotes))
    assigned = set()
    for sentence in _SENTENCE.split(fold(summary)):
        for prefix, _, value in _labeled_values(sentence):
            matches = [f for f in facts if f.value == value]
            candidates = _named(prefix, matches)
            if re.search(r"모두|공통|동일|두\s*곳\s*다", prefix):
                assigned.update((f.document, value) for f in matches)
            elif len({f.document for f in matches}) == 1 or len({f.document for f in candidates}) == 1:
                assigned.update((f.document, value) for f in candidates)
    for fact in facts:
        if years and fact.year and fact.year not in years:
            continue
        if (fact.metric and fact.metric in asked and (fact.document, fact.value) not in assigned
                and (re.search(r"각각|별로|문서별|보고서별|포함|수치|몇", asked) or fact.metric + "수" in asked)):
            omitted.add(fact.document)
    return [doc for doc in labels if doc in omitted]
