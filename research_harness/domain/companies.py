"""Question -> company, kept apart from stored values and limited to the requester's documents.

Names come from two sources only: the human-approved alias table (``company_aliases.json``) and
the registered label of each visible document. A company is known to a request only when at least
one of its documents is visible to that request, so reasons, candidates and masks never name a
publisher outside the requester's scope. Names the requester typed are echoed back unchanged.
"""

from dataclasses import dataclass, replace
from functools import lru_cache

from .. import workspace_memory
import json
from pathlib import Path
import re

from ..contracts import stable_id
from . import country_names

TABLE = Path(__file__).with_name("company_aliases.json")
_COLLECTIONS = ("domain", "synthetic", "benchmark")
_FORMATS = ("pdf", "pptx", "docx", "xlsx", "csv")
# Generic company-name shapes, used only to name a company the request cannot resolve.
_LATIN_SUFFIX = (r"Motors?|Corporation|Corp\.?|Inc\.?|Ltd\.?|Co\.|Company|Group|Holdings|AG|SE|plc|GmbH|"
                 r"Industries|Robotics|Electronics")
_LATIN_COMPANY = re.compile(rf"(?<![A-Za-z0-9])(?:[A-Z][A-Za-z&\-]*\s+){{1,3}}(?:{_LATIN_SUFFIX})(?![A-Za-z])")
_KOREAN_COMPANY = re.compile(r"(?:㈜|\(주\)|주식회사)\s*(?P<marked>[가-힣A-Za-z][가-힣A-Za-z0-9]{0,15})|"
                             r"(?<![가-힣A-Za-z0-9])(?P<stem>[가-힣A-Za-z]{1,12})(?P<suffix>자동차|모터스|모비스|중공업|홀딩스)"
                             r"(?![가-힣A-Za-z0-9]*(?:산업|시장|업계|부품|판매|생산|수출|수요|보급|기업))")
# Ordinary words before a vehicle suffix describe a kind of vehicle or market, not a company.
_GENERIC_STEMS = frozenset("""전기 친환경 수소 하이브리드 플러그인 승용 상용 자율주행 미래 글로벌 세계 국내 해외 중고 완성 소형 중형
대형 경 신 수입 국산 내연기관 커넥티드 전동 무인 친환경차 일반 차세대 고급 저가 신규 주요 국가별 각국""".split())
# A capitalized word after a known short name makes a different, longer name ("X Seating"),
# unless it is an ordinary word that commonly follows a company name in a question. The same holds for a
# name written all in capitals or all in small letters ("X SEATING", "x seating"): the following word in the
# same case belongs to the name.
_FOLLOWER = re.compile(r"\s+([A-Za-z]{3,})(?![A-Za-z])")
_ORDINARY_FOLLOWERS = frozenset("""
report reports integrated annual financial results result forecast forecasts operating income sales revenue
revenues net profit profits margin briefing business presentation roadshow outlook review quarter quarterly
fiscal first second third fourth consolidated global total vehicle vehicles production share price data
statement statements summary update plan strategy market markets earnings and versus compared
the for from with what how much many was were are has had its this that per unit units target targets
guidance growth cost costs debt cash flow capex opex ebit ebitda dividend dividends export exports
delivery deliveries wholesale retail domestic overseas suv hev bev phev fcev esg usd krw eur jpy yoy qoq
ceo cfo ipo usa gdp
""".split())


def _names_longer(alias, follower):
    """True when the word after a matched short name is written as part of a longer name."""
    if follower.casefold() in _ORDINARY_FOLLOWERS:
        return False
    if follower[0].isupper() and follower[1:].islower():
        return True
    return (alias.isupper() and follower.isupper()) or (alias.islower() and follower.islower())


# Words that only spell out the legal form of the same company in a document label ("X Company report").
_FORM_WORDS = frozenset("motor motors company corporation corp inc ltd co group holdings".split())
# In a label, a capitalized word after the name that is itself followed by a small-letter word ends a proper name
# there: "X Mobis report 2025" names "X Mobis". A label written all in Title Case ("X Synthetic Results 2031") does
# not show where the name ends, so it stays X's label; a longer registered name in it is told apart by the table
# (retrieval.named_groups).
_LABEL_FOLLOWER = re.compile(r"\s+([A-Z][a-z]{2,})\s+[a-z]")


def names_label(pattern, label):
    """Whole-name occurrences in a registered label. The front of a longer name does not count, in Hangul or,
    where the label shows it, in Latin letters: "X Mobis report 2025" is not X's document (2026-12-08)."""
    for match in pattern.finditer(label or ""):
        if longer_name(label, *match.span()) is not None:
            continue
        follower = _LABEL_FOLLOWER.match(label, match.end())
        if (follower and re.search(r"[A-Za-z]$", match[0]) and follower[1].casefold() not in _FORM_WORDS
                and _names_longer(match[0], follower[1])):
            continue
        return True
    return False


def load_table(path=TABLE):
    return json.loads(Path(path).read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _default_table():
    return load_table()


def _documents_of(digests):
    return {stable_id("doc", collection, fmt, digest) for digest in digests
            for collection in _COLLECTIONS for fmt in _FORMATS}


# Particles that may follow a name written in or joined to Hangul. Any other Hangul run after a name
# makes a longer, different name ("X통상" is not "X").
_PARTICLE = re.compile(r"(?:에서는|에서도|에서의|에서|에게서|에게|에는|에도|에의|에|으로는|으로서|으로|로는|로서|로|"
                       r"와의|과의|와는|과는|와도|과도|와|과|이랑|랑|하고|보다는|보다|부터|까지|처럼|만의|만|"
                       r"이나|나|이며|이고|이라는|이다|입니다|의|은|는|이|가|을|를|도)")


def _spaced(name):
    """The name with spacing that may differ: a space may be left out, and Korean syllables may be spaced."""
    parts = []
    for index, char in enumerate(name):
        if char.isspace():
            if parts and parts[-1] != r"\s*":
                parts.append(r"\s*")
            continue
        if parts and parts[-1] != r"\s*" and re.fullmatch("[가-힣]", char) and re.fullmatch("[가-힣]", name[index - 1]):
            parts.append(r"\s?")
        parts.append(re.escape(char))
    return "".join(parts)


@lru_cache(maxsize=4096)  # one compiled pattern per name, not one per name and request (2026-12-08); a name is a
def _pattern(name):       # string and the compiled pattern is immutable, so nothing of a request is kept or shared
    left = r"(?<![A-Za-z0-9])" if re.match(r"[A-Za-z0-9]", name) else r"(?<![가-힣A-Za-z0-9])"
    right = r"(?![A-Za-z0-9])" if re.search(r"[A-Za-z0-9.]$", name) else ""
    return re.compile(left + _spaced(name) + right, re.IGNORECASE if not name.isupper() else 0)


# A document word written straight after a name names that company's document ("IEA보고서에서"), not a
# longer company name.
_DOCUMENT_WORD = re.compile(rf"(?:보고서|자료|리포트|문서|원본|발표자료|발표|공시)(?:{_PARTICLE.pattern})?")


def longer_name(text, start, end):
    """The longer name a match is the front of, or None when only a particle (or nothing) follows."""
    tail = re.match(r"[가-힣]+", text[end:])
    if tail is None or _PARTICLE.fullmatch(tail[0]) or _DOCUMENT_WORD.fullmatch(tail[0]):
        return None
    stem = tail[0]
    for size in range(len(stem) - 1, 0, -1):  # "X통상의" -> "X통상": drop a trailing particle only
        if _PARTICLE.fullmatch(stem[size:]):
            stem = stem[:size]
            break
    return text[start:end] + stem


def names_in(pattern, text):
    """Whole-name occurrences: a match that is the front of a longer name does not count."""
    return any(longer_name(text, *match.span()) is None for match in pattern.finditer(text or ""))


# A phrase after a name that makes it the document to read ("X 보고서에서", "X 자료 기준"), not the subject.
_SOURCE_TAIL = re.compile(r"(?:의|가|이|에서)?\s*(?:[^\s.?!,]+\s+){0,3}?[^\s.?!,]*?"
                          r"(?:보고서|자료|리포트|문서|원본|공시|간행물)\s*"
                          r"(?:에서는|에서도|에서|에\s*따르면|기준(?:으로)?(?![가-힣])|상(?![가-힣])|에\s*(?:나온|실린|있는|따른))")
_JOINER = re.compile(r"\s*(?:와|과|및|,|、|·|ㆍ|그리고)\s*")


@dataclass(frozen=True)
class Span:
    start: int
    end: int
    text: str
    names: frozenset[str]          # casefolded names of the resolved company; empty when unresolved
    role: str = "target"           # "source" when the question names it as the document to read
    company: str | None = None


@dataclass(frozen=True)
class Resolution:
    companies: tuple[str, ...] = ()
    documents: frozenset[str] = frozenset()
    unregistered: tuple[str, ...] = ()
    ambiguous: tuple[tuple[str, tuple[str, ...]], ...] = ()
    spans: tuple[Span, ...] = ()
    sources: tuple[str, ...] = ()           # companies named as the document to read
    unsourced: tuple[str, ...] = ()         # source names, as typed, with no visible document
    owned: tuple[tuple[str, frozenset[str], frozenset[str]], ...] = ()  # (company, visible documents, names)

    @property
    def issue(self):
        reasons = [f"질문의 '{alias}'는 여러 기업({', '.join(names)})에 해당합니다. 기업을 하나만 지정해 주세요."
                   for alias, names in self.ambiguous]
        if self.unregistered:
            quoted = ", ".join(f"'{name}'" for name in self.unregistered)
            # The name is not among the registered names and aliases; a document may still be registered under
            # another spelling, so this says the name is unknown, not that no document exists. The visible
            # publishers are listed beside the answer (answer.unknown_company_choices), not in this reason.
            reasons.append(f"질문의 기업 이름 {quoted}을(를) 등록된 기업 이름·별칭에서 찾지 못했습니다.")
        if self.unsourced:
            quoted = ", ".join(f"'{name}'" for name in self.unsourced)
            reasons.append(f"질문이 출처로 지정한 {quoted}의 자료를 이용 가능한 범위에서 찾지 못했습니다.")
        return " ".join(reasons) or None

    @property
    def targets(self):
        return tuple(company for company in self.companies if company not in self.sources)

    def known_as(self, entities):
        """Drop unresolved names that a visible stored fact already names as its entity."""
        known = {entity.casefold() for entity in entities if entity}
        keep = tuple(name for name in self.unregistered if name.casefold() not in known)
        spans = tuple(span for span in self.spans if span.names or span.text.strip().casefold() not in known)
        return replace(self, unregistered=keep, spans=spans)

    def resolved_spans(self):
        return [span for span in self.spans if span.names]

    def narrowing(self, named=frozenset()):
        """(documents to read, casefolded entity names facts must carry) for this question.

        A company named as a source, or a title the question names, decides the documents; a subject
        company then narrows nothing and is required as the entity of a value instead. Without a source,
        a subject company narrows to its own visible documents; a company that publishes nothing visible
        is required as the entity.
        """
        published = {company: documents for company, documents, _ in self.owned}
        names = {company: company_names for company, _, company_names in self.owned}
        targets = self.targets
        if self.sources or named:
            source = frozenset(named)
            if self.sources:
                cited = frozenset().union(*(published[c] for c in self.sources))
                source = source & cited if source else cited
            own = [c for c in targets if published[c] & source]
            documents = source & frozenset().union(*(published[c] for c in own)) if own else source
            others = [c for c in targets if c not in own]
        else:
            publishers = [c for c in targets if published[c]]
            documents = frozenset().union(*(published[c] for c in publishers)) if publishers else frozenset()
            others = [c for c in targets if not published[c]]
        return documents, frozenset().union(*(names[c] for c in others)) if others else frozenset()


def _alias_patterns(companies):
    aliases = {}
    for company, (names, _) in companies.items():
        for name in names:
            aliases.setdefault(name.casefold(), {}).setdefault(company, []).append(name)
    # Upper-case acronyms match only as written; other names ignore case.
    return [(_pattern(next((n for ns in owners.values() for n in ns if not n.isupper()),
                           next(iter(owners.values()))[0])), owners)
            for _, owners in sorted(aliases.items(), key=lambda item: -len(item[0]))]


def _entry_names(entry):
    return list(dict.fromkeys([entry["name"], *entry.get("aliases", ()), *entry.get("common_usage_aliases", ()),
                               *(item["name"] for item in entry.get("wikidata_aliases", ())),
                               # Spellings written directly and approved one by one by the lead (with the source).
                               *(item["name"] for item in entry.get("approved_direct_aliases", ()))]))


def _entries(table):
    return (*table["companies"], *table.get("mentioned_companies", ()))


@lru_cache(maxsize=1)
def _registered_patterns():
    return _alias_patterns({i: (_entry_names(entry), ()) for i, entry in enumerate(_entries(_default_table()))})


def other_issuer_prefixes(value, aliases):
    """Only check potentially longer names when a known short name matches."""
    owners = named_issuers(value)
    if not owners:
        return ()
    starts = tuple(name.casefold() for name in aliases)
    return tuple(pattern for pattern, candidates in _registered_patterns()
                 if owners.isdisjoint(candidates) and any(
                     alias.casefold().startswith(starts) for names in candidates.values() for alias in names))


def named_issuers(text):
    """Match only the given question or visible label, never retrieve documents.

    The longest registered name consumes its short prefix. The cache stores
    dictionary patterns only, not the input text or any user data.
    """
    matched, occupied = set(), set()
    for pattern, owners in _registered_patterns():
        for hit in pattern.finditer(text):
            if hit.start() in occupied or longer_name(text, *hit.span()):
                continue
            occupied.update(range(*hit.span()))
            if len(owners) == 1:
                matched.update(owners)
    return matched


def _entries_in(table, label) -> frozenset[int]:
    """Positions (in ``_entries``) of the table entries one of whose names a label names (``names_label``)."""
    if not label:
        return frozenset()
    return frozenset(position for position, entry in enumerate(_entries(table))
                     if any(names_label(_pattern(name), label) for name in _entry_names(entry)))


def _match_label(label) -> frozenset[int]:
    return _entries_in(_default_table(), label)


_LABEL_ENTRIES = lru_cache(maxsize=16384)(_match_label)


def _label_entries(label) -> frozenset[int]:
    cached = workspace_memory.store("document_company_labels", _LABEL_ENTRIES,
                                    lambda: lru_cache(maxsize=16384)(_match_label))
    return cached(label)


class Resolver:
    """Company dictionary for one request: only companies with a visible document or visible mention.

    A publisher is known when one of its documents is visible. A company that publishes nothing visible
    is known only when the question names it and one of its names appears in the text of a visible
    document (``bodies``); otherwise it is treated exactly as a company outside the table.
    """

    def __init__(self, scope, labels, *, table=None, bodies=None):
        default = table is None
        table = table or _default_table()
        scope = set(scope)
        # Entry position -> visible documents whose label names it: from labels matched once per process for the
        # default table (2026-12-09: 7 resolvers a question matched every name with every label again, 3 s of a
        # question on 400 papers); the same predicate, computed directly for any other table.
        matched = {}
        for doc in scope:
            label = labels.get(doc)
            for position in (_label_entries(label) if default else _entries_in(table, label)):
                matched.setdefault(position, set()).add(doc)
        self.companies = {}
        self._mentions = []
        self._names = {}
        published = {}
        # Publishers that are not companies reporting on themselves: public bodies (kind "institution") and
        # third-party research publishers (kind "research_publisher"); both follow the same citation rule.
        self.institutions = frozenset(entry["name"] for entry in table["companies"]
                                      if entry.get("kind") in ("institution", "research_publisher"))
        for position, entry in enumerate(_entries(table)):
            names = _entry_names(entry)
            self._names[entry["name"]] = tuple(names)
            documents = _documents_of(entry.get("publisher_of", ())) & scope
            for document in documents:
                published.setdefault(document, set()).add(entry["name"])
            documents |= matched.get(position, set())
            if documents:
                self.companies[entry["name"]] = (names, frozenset(documents))
            else:
                self._mentions.append((entry["name"], names))
        self._labels = {doc: label for doc, label in labels.items() if doc in scope}
        # A visible document listed as published by exactly one company (publisher_of only, not a title match).
        self.publishers = {doc: next(iter(names)) for doc, names in published.items() if len(names) == 1}
        self._bodies = bodies
        self._texts = None
        self._seen = {}
        self._aliases = _alias_patterns(self.companies)

    def _mentioned(self, company, names):
        if company not in self._seen:
            if self._texts is None:
                self._texts = [text for text in (self._bodies() if callable(self._bodies) else self._bodies or ())
                               if text]
            self._seen[company] = any(names_in(_pattern(name), text) for name in names for text in self._texts)
        return self._seen[company]

    def names_of(self, company):
        """The table names of a company, as written in the table."""
        return self._names.get(company, ())

    def unseen(self, question):
        """Table names in the question for companies with no visible document and no mention in visible text.

        `resolve` treats such a company as unknown (no span, no reason). Names are returned as typed and
        never overlap a resolved name. The answer is the same whether or not the company has documents
        outside the requester's scope.
        """
        question = question or ""
        taken = [(span.start, span.end) for span in self.resolve(question).spans if span.company]
        found = []
        for company, names in self._mentions:
            typed = None
            for name in sorted(names, key=len, reverse=True):
                for match in _pattern(name).finditer(question):
                    start, end = match.span()
                    if longer_name(question, start, end) is None and all(end <= a or b <= start for a, b in taken):
                        typed = match[0]
                        break
                if typed:
                    break
            if typed and not self._mentioned(company, names):
                found.append(typed)
        return tuple(dict.fromkeys(found))

    def _known(self, question):
        folded = question.casefold()
        mentioned = {company: (names, frozenset()) for company, names in self._mentions
                     if company not in self.companies and any(name.casefold() in folded for name in names)
                     and self._mentioned(company, names)}
        if not mentioned:
            return self.companies, self._aliases
        known = {**self.companies, **mentioned}
        return known, _alias_patterns(known)

    def resolve(self, question):
        question = question or ""
        known, alias_patterns = self._known(question)
        taken, spans, companies, ambiguous, unregistered = [], [], [], [], []

        def free(start, end):
            return all(end <= a or b <= start for a, b in taken)

        for pattern, owners in alias_patterns:
            for match in pattern.finditer(question):
                start, end = match.span()
                if not free(start, end):
                    continue
                if longer := longer_name(question, start, end):
                    taken.append((start, start + len(longer)))
                    spans.append(Span(start, start + len(longer), longer, frozenset()))
                    unregistered.append(longer)
                    continue
                follower = _FOLLOWER.match(question, end)
                if follower and re.search(r"[A-Za-z]$", match[0]) and _names_longer(match[0], follower[1]):
                    longer = question[start:follower.end()]
                    taken.append((start, follower.end()))
                    spans.append(Span(start, follower.end(), longer, frozenset()))
                    unregistered.append(longer)
                    continue
                taken.append((start, end))
                if len(owners) > 1:
                    ambiguous.append((match[0], tuple(sorted(owners))))
                    spans.append(Span(start, end, match[0], frozenset()))
                    continue
                company, = owners
                spans.append(Span(start, end, match[0], frozenset(name.casefold() for name in known[company][0]),
                                  company=company))
        for pattern in (_LATIN_COMPANY, _KOREAN_COMPANY):
            for match in pattern.finditer(question):
                start, end = match.span()
                if pattern is _KOREAN_COMPANY and match["stem"] and (
                        match["stem"] in _GENERIC_STEMS or country_names._matcher("$^").fullmatch(match["stem"])):
                    continue
                if free(start, end):
                    taken.append((start, end))
                    spans.append(Span(start, end, match[0], frozenset()))
                    unregistered.append(match[0].strip())
        spans = _roles(question, sorted(spans, key=lambda span: span.start))
        for span in spans:
            if span.company and span.company not in companies:
                companies.append(span.company)
        sources = tuple(dict.fromkeys(span.company for span in spans if span.company and span.role == "source"))
        unsourced = tuple(dict.fromkeys(span.text for span in spans
                                        if span.company in sources and not known[span.company][1]))
        owned = tuple((company, known[company][1], frozenset(name.casefold() for name in known[company][0]))
                      for company in companies)
        resolution = Resolution(tuple(companies) if not ambiguous else (), frozenset(),
                                tuple(dict.fromkeys(unregistered)), tuple(dict.fromkeys(ambiguous)), tuple(spans),
                                sources if not ambiguous else (), unsourced, owned if not ambiguous else ())
        if ambiguous or unregistered or unsourced:
            return resolution
        return replace(resolution, documents=resolution.narrowing()[0])


def _roles(question, spans):
    """Mark names followed by a source phrase, and names listed with them, as the document to read."""
    roles = ["target"] * len(spans)
    for index in range(len(spans) - 1, -1, -1):
        span = spans[index]
        end = spans[index + 1].start if index + 1 < len(spans) else len(question)
        segment = question[span.end:end]
        if _SOURCE_TAIL.match(segment):
            roles[index] = "source"
        elif index + 1 < len(spans) and roles[index + 1] == "source" and _JOINER.fullmatch(segment):
            roles[index] = "source"
    return [replace(span, role=role) if span.company else span for span, role in zip(spans, roles)]


def resolve(question, scope, labels, *, table=None, bodies=None):
    return Resolver(scope, labels, table=table, bodies=bodies).resolve(question)


def strip(question, resolution):
    """Remove resolved company names, as named source titles are removed before reading a request."""
    for span in sorted(resolution.resolved_spans(), key=lambda span: -span.start):
        question = question[:span.start] + " " + question[span.end:]
    return question
