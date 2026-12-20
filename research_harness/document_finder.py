"""Rank eligible documents by content, text and topics."""
from dataclasses import dataclass
import math
import re

from . import dense, essential_checks
from .content_tags import LANGUAGE_NAMES, UNKNOWN, UNKNOWN_FACETS, unknown_facet
from .domain.adjudication import visible_evidence
from .domain.affiliates import affiliate_pattern, affiliates
from .domain.companies import other_issuer_prefixes
from .domain.country_names import country_labels
from .retrieval import PARTICLES, page_bm25, stems, tokens
from .storage import Evidence
from .verification_scope import valid_entity_mention

WEIGHTS = {"meaning": 0.6, "words": 0.3, "tags": 0.1}
# None: AI exclusions are confirmed by words only (lead decision 2026-12-09; no measured threshold met the exclusion
# Retrieval settings.
CONFIRM_SIMILARITY = None
LIMIT = 10
PAGES = 2
EXCERPT_CHARS = 150
EXCLUDE_MAX = 5
EXCLUDED_SHOWN = 10
DOCUMENT_PAGES = 5           # first pages with text averaged into a document vector
CONFIRM_PAGES = 2            # pages that must hold an excluded word (1 for a one-page document)
# Which tag sources a remove condition trusts on each axis; other sources only boost.
TRUSTED = {"language": frozenset({"rule", "manual"}), "topic": frozenset({"manual"}),
           "doc_type": frozenset({"manual"})}
DIRECT = frozenset({"rule", "manual"})     # exclusion sources that need no content check
# A joined topic or type name ("수전해·연료전지") also matches one of its parts (lead decision 2026-12-09: an AI list
# named one topic with two words, and a single word a person typed then matched no tag).
NAME_SEPARATORS = re.compile(r"[·/,]")
PART_AXES = frozenset({"topic", "doc_type"})
INCLUDE = ("language", "doc_type", "topic", "year")
EXCLUDE = (("exclude_topics", "topic"), ("exclude_doc_types", "doc_type"))


@dataclass(frozen=True)
class Conditions:
    text: str
    year_from: int | None = None
    year_to: int | None = None
    language: str | None = None
    doc_type: str | None = None
    topic: str | None = None
    exclude_topics: tuple[str, ...] = ()
    exclude_doc_types: tuple[str, ...] = ()
    year: str | None = None  # Numeric ranges use year_from/year_to.

    def __post_init__(self):
        if self.year is not None and (self.year != UNKNOWN or self.year_from is not None or self.year_to is not None):
            raise ValueError("Invalid publication year filter")
        for name, _ in EXCLUDE:
            if len(getattr(self, name)) > EXCLUDE_MAX:
                raise ValueError(f"{name} holds more than {EXCLUDE_MAX} values")


@dataclass(frozen=True)
class Page:
    row: Evidence
    excerpt: str


@dataclass(frozen=True)
class Hit:
    document_id: str
    score: float
    signals: dict[str, float]
    matched: tuple[str, ...]
    pages: tuple[Page, ...]


@dataclass(frozen=True)
class Excluded:
    document_id: str
    names: tuple[str, ...]
    pages: tuple[Page, ...]


@dataclass
class Found:
    hits: list[Hit]
    removed: int
    kept_untagged: int
    excluded: list[Excluded]
    excluded_counts: dict[str, int]      # excluded tag name -> documents excluded for it (before the cut to 10)
    doubtful: dict[str, tuple[str, ...]]
    unknown: list[str]
    meaning: bool


def _fold(value: str) -> str:
    return value.strip().casefold()


def _squeeze(text: str) -> str:
    return re.sub(r"\s+", "", text).casefold()


def _excerpt(row: Evidence) -> str:
    return " ".join(row.text.split())[:EXCERPT_CHARS]


def _name_parts(name: str) -> list[str]:
    """The parts of a joined display name ("수전해·연료전지"); empty unless it has two or more."""
    parts = [part.strip() for part in NAME_SEPARATORS.split(name)]
    parts = [part for part in parts if part]
    return parts if len(parts) >= 2 else []


def _part_match(axis: str, entry: dict, value: str) -> bool:
    """Whether ``value`` equals one part of a topic or type name (spaces removed, casefolded)."""
    wanted = _squeeze(value)
    return axis in PART_AXES and bool(wanted) and any(_squeeze(part) == wanted for part in _name_parts(entry["name"]))


def _matches(axis: str, entry: dict, value: str) -> bool:
    return _whole_match(axis, entry, value) or _part_match(axis, entry, value)


def _whole_match(axis: str, entry: dict, value: str) -> bool:
    # spaces removed, casefolded: "연료 전지" names the same tag as "연료전지"
    squeezed = _squeeze(value)
    if squeezed and squeezed in (_squeeze(entry["value"]), _squeeze(entry["name"])):
        return True
    if axis == "language":
        codes = _language_codes(value)
        # a mixed document holds both Korean and English
        return entry["value"] in codes or (entry["value"] == "mixed" and bool(codes & {"ko", "en"}))
    return False


def _language_codes(value: str) -> set[str]:
    wanted = _fold(value)
    return {code for code, name in LANGUAGE_NAMES.items() if wanted in (code, name.casefold())}


def _given(value: str | None) -> bool:
    return value is not None and bool(value.strip())


def _unit_mean(vectors) -> list[float] | None:
    if not vectors:
        return None
    mean = [math.fsum(column) / len(vectors) for column in zip(*vectors, strict=True)]
    norm = math.sqrt(math.sumprod(mean, mean))
    return [value / norm for value in mean] if norm else None


def _unique_rows(rows) -> list[Evidence]:
    """Rows without repeats, first occurrence first. By evidence id: rows hold `native` dicts and cannot be hashed."""
    seen: dict[str, Evidence] = {}
    for row in rows:
        seen.setdefault(row.evidence_id, row)
    return list(seen.values())


def _scaled(values: dict[str, float]) -> dict[str, float]:
    top = max(values.values(), default=0.0)
    return {doc: (value / top if top > 0 else 0.0) for doc, value in values.items()}


_EXTRA_TOPIC_ALIASES: tuple[tuple[str, ...], ...] = (
    ("중국", "중국산", "대중국", "china", "chinese"),
    ("미국", "대미", "united states", "u.s.", "usa", "american"),
    ("유럽", "유럽연합", "europe", "european", "eu"),
    ("일본", "japan", "japanese"),
    ("한국", "대한민국", "south korea", "korea", "korean"),
    ("독일", "germany", "german"),
    ("전기차", "배터리 전기차", "순수전기차", "electric vehicle", "electric vehicles", "ev", "bev"),
    ("배터리", "이차전지", "2차전지", "battery", "batteries"),
    ("반도체", "semiconductor", "semiconductors"),
    ("수소", "hydrogen"),
    ("태양광", "solar"),
    ("원자력", "원전", "nuclear"),
)


def _topic_exclude_aliases(value: str) -> list[str]:
    """Expand an unregistered exclude_topics value into bilingual aliases (Korean <-> English)."""
    raw = value.strip()
    folded = _squeeze(raw)
    if not folded:
        return []
    aliases: list[str] = [raw, *country_labels(raw)]
    # Explicit parenthetical translations only. Related search terms are
    # intentionally too broad to remove documents.
    supplied = re.fullmatch(r"([가-힣][가-힣 ·-]+?)\s*\(([A-Za-z][A-Za-z &-]+)\)", raw)
    if supplied:
        aliases.extend(s.strip() for s in supplied.groups() if len(s.strip()) > 1)
    for group in _EXTRA_TOPIC_ALIASES:
        if any(_squeeze(item) == folded for item in group):
            aliases.extend(group)
    if not affiliates(raw):
        for _canon, group in essential_checks._ENTITY_GROUPS:
            if any(_squeeze(item) == folded for item in group):
                aliases.extend(group)
    # Deduplicate preserving order
    seen: set[str] = set()
    out: list[str] = []
    for item in aliases:
        k = _squeeze(item)
        if k and k not in seen:
            seen.add(k)
            out.append(item)
    return out


def _compile_alias_pattern(aliases: list[str]) -> re.Pattern[str]:
    parts = []
    for alias in sorted(aliases, key=len, reverse=True):
        esc = re.escape(alias)
        if re.fullmatch(r"[A-Za-z0-9.\- ]+", alias):
            # Allow English possessive/plural suffix (e.g., "China's", "Chinas") and '_' separators in filenames
            parts.append(rf"(?<![A-Za-z0-9]){esc}(?:'?s)?(?![A-Za-z0-9])")
        else:
            # Keep noun compounds such as 전기차산업, but not an unrelated
            # word ending in the requested company or topic.
            parts.append(r"(?<![가-힣A-Za-z0-9])" + esc)
    return re.compile("|".join(parts), re.I)


def _negated_topic(pat):
    """Remove explicit exclusions before deciding whether a topic dominates a report."""
    return re.compile(
        rf"(?:(?:non|ex)[\s\-_]*(?:{pat})|"
        rf"(?:excluding|except|without)\s+(?:the\s+)?(?:{pat})|"
        rf"비\s*(?:{pat})|非\s*(?:{pat})|"
        rf"(?:{pat})(?:을|를|은|는|이|가)?\s*(?:제외(?:한|하고|된)?|뺀|빼고|외(?:의|에)?))",
        re.I,
    )


class _TopicExclusion:
    """Compile a user's exclusion once per request, not once per page or document."""

    def __init__(self, value):
        aliases = _topic_exclude_aliases(value)
        firms = affiliates(value)
        self.pattern = affiliate_pattern(firms) if firms else _compile_alias_pattern(aliases)
        self.negative = _negated_topic(self.pattern.pattern)
        keys = essential_checks.extract_known_entities(value)
        self.regions = keys & essential_checks._REGION_CANONS
        self.entity = next(iter(keys)) if len(keys) == 1 and not firms else None
        self.longer = (other_issuer_prefixes(value, aliases)
                       if self.entity in essential_checks._COMPANY_CANONS else ())

    def hits(self, text):
        if not self.entity:
            return len(self.pattern.findall(text))
        return sum(1 for hit in self.pattern.finditer(text)
                   if valid_entity_mention(self.entity, text, hit)
                   and not any(other.match(text, hit.start()) for other in self.longer))


def _central_topic_pages(group: list[Evidence], title: str, topic: _TopicExclusion) -> list[Evidence]:
    """Require a title match or repeated evidence of a central topic."""
    clean_title = topic.negative.sub(" ", title.replace("_", " "))
    title_hit = bool(clean_title and topic.hits(clean_title))

    matched_pages: list[Evidence] = []
    total_hits = 0
    opening_hit = False
    all_cleaned: list[str] = []
    for idx, row in enumerate(group):
        text = row.text or ""
        if not topic.pattern.search(text):
            all_cleaned.append(text)
            continue
        cleaned = topic.negative.sub(" ", text)
        all_cleaned.append(cleaned)
        hits = topic.hits(cleaned)
        if idx == 0 and hits and topic.hits(cleaned[:220]):
            opening_hit = True
        if hits:
            matched_pages.append(row)
            total_hits += hits
            if (title_hit or opening_hit) and len(matched_pages) >= PAGES:
                return matched_pages

    n_pages = len(group)
    if title_hit:
        return matched_pages[:PAGES] or group[:1]
    if opening_hit and (len(matched_pages) >= min(2, n_pages) or total_hits >= 2):
        return matched_pages[:PAGES]
    if n_pages == 1:
        return matched_pages[:1] if total_hits >= 3 else []
    if n_pages == 2:
        return matched_pages[:PAGES] if len(matched_pages) == 2 and total_hits >= 4 else []

    # Multi-page document without topic in title/cover: require strong dominance across pages,
    # and when excluding a region/country, require it to be the primary region (not outranked by EU/US/Korea etc.).
    needed_pages = max(3, math.ceil(0.65 * n_pages))
    if len(matched_pages) < needed_pages or total_hits < max(8, math.ceil(2.5 * n_pages)):
        return []
    target_regions = topic.regions
    if target_regions:
        joined = "\n".join(all_cleaned)
        for canon, r_pat in essential_checks._COMPILED_ENTITIES:
            if canon not in essential_checks._REGION_CANONS or canon in target_regions:
                continue
            if len(r_pat.findall(joined)) > total_hits:
                return []
    return matched_pages[:PAGES]


class _FacetMatcher:
    """Resolve topic aliases only within the documents visible for this request."""

    def __init__(self, documents, axes, confirmed_topics, topic_key, topic_aliases, local_forms):
        self.documents = documents
        self.axes = axes
        self.confirmed_topics = confirmed_topics
        self.topic_key = topic_key
        self.local_forms = local_forms
        self.local = {}
        self.equivalent = {}
        if topic_key is not None and confirmed_topics:
            for doc in documents:
                for item in self.entries(doc, "topic"):
                    self.equivalent.setdefault(topic_key(item["name"]), set()).add(item["value"])
                    for form in (topic_aliases or {}).get(item["value"], ()):
                        self.equivalent.setdefault(topic_key(form), set()).add(item["value"])

    def entries(self, doc, axis):
        values = self.axes[doc].get(axis) or []
        if self.confirmed_topics and axis == "topic":
            return [entry for entry in values if entry["source"] == "manual" or entry.get("indexed")]
        return values

    def matches(self, doc, axis, entry, value):
        topic_key = self.topic_key
        if axis != "topic" or topic_key is None or not self.confirmed_topics:
            return _matches(axis, entry, value)
        # Only a whole, unambiguous topic can trigger a hard filter in discovery mode.
        # A broad joined label is not proof of any one of its components.
        if self.local_forms and doc not in self.local:
            self.local[doc] = {
                (tid, label, topic_key(form))
                for tid, label, form in self.local_forms(doc, self.documents[doc][0].version)
            }
        return (value == entry["value"] or value == entry["name"] or
                (entry["value"], entry["name"], topic_key(value)) in self.local.get(doc, ()) or
                self.equivalent.get(topic_key(value)) == {entry["value"]})

    def known(self, axis, value):
        return (axis == "language" and bool(_language_codes(value))) or any(
            self.matches(doc, axis, entry, value) for doc in self.documents for entry in self.entries(doc, axis))


def _resolve_filters(conditions, matcher, use_content_exclude):
    unknown = []
    include = {}
    for axis in INCLUDE:
        value = getattr(conditions, axis)
        if _given(value):
            if unknown_facet(axis, value) or (matcher.confirmed_topics and axis == "topic") or matcher.known(axis, value):
                include[axis] = value
            elif value not in unknown:
                unknown.append(value)
    exclude = []
    content_exclude_terms: list[str] = []
    for name, axis in EXCLUDE:
        for value in getattr(conditions, name):
            if not _given(value):
                continue
            if matcher.known(axis, value):
                exclude.append((axis, value))
            elif axis == "topic" and use_content_exclude:
                content_exclude_terms.append(value)
            elif value not in unknown:
                unknown.append(value)
    return include, exclude, content_exclude_terms, unknown


def _lookup_vectors(documents, fusion):
    vectors = {}
    if fusion is not None:
        every = [row for group in documents.values() for row in group]
        try:
            vectors = {row.evidence_id: vector for row, vector in
                       zip(every, fusion.lookup([dense.row_key(row) for row in every]), strict=True)
                       if vector is not None}
        except Exception:  # noqa: BLE001 - cache/lookup failure falls back to words and tags
            vectors = {}
    document_vectors = {}
    for doc, group in documents.items():
        first = [row for row in group if row.text.strip()][:DOCUMENT_PAGES]
        found = _unit_mean([vectors[row.evidence_id] for row in first if row.evidence_id in vectors])
        if found is not None:
            document_vectors[doc] = found
    return vectors, document_vectors


def _exclusions(documents, matcher, exclude, content_exclude_terms, labels, *, fusion, document_vectors, confirm):
    def said(doc, axis, entry, value):
        # Matched by value, id or whole name: every word of the tag. Matched through one name part only: the typed
        # word alone, so "연료전지" does not exclude a "수전해·연료전지" document that is about 수전해 only.
        if _whole_match(axis, entry, value):
            terms = [value, entry["name"], entry["value"].replace("_", " "), *_name_parts(entry["name"])]
        else:
            terms = [value]
        words = {_squeeze(word) for word in terms} - {""}
        group = documents[doc]
        pages = [row for row in group if any(word in _squeeze(row.text) for word in words)]
        return pages if len(pages) >= min(CONFIRM_PAGES, len(group)) else []

    def meant(doc, value):
        if confirm is None or fusion is None or doc not in document_vectors:
            return False
        try:
            query_vector = fusion.query(value.strip())
        except Exception:  # noqa: BLE001 - busy or failing model leaves words-only confirmation
            return False
        return math.sumprod(document_vectors[doc], query_vector) >= confirm

    excluded, doubtful = [], {}
    matched_content_terms: set[str] = set()
    topics = {v: _TopicExclusion(v) for v in content_exclude_terms if _squeeze(v)}
    for doc, group in documents.items():
        names, unsure, shown = [], [], []
        for axis, value in exclude:
            for entry in matcher.entries(doc, axis):
                if not matcher.matches(doc, axis, entry, value):
                    continue
                if entry["source"] in DIRECT:
                    names.append(entry["name"])
                elif pages := said(doc, axis, entry, value):
                    names.append(entry["name"])
                    shown += pages
                elif meant(doc, value):
                    names.append(entry["name"])
                else:
                    unsure.append(entry["name"])
        doc_title = (labels or {}).get(doc, "")
        for value, topic in topics.items():
            if pages := _central_topic_pages(group, doc_title, topic):
                names.append(value.strip())
                shown += pages
                matched_content_terms.add(value)
        if names:
            shown = _unique_rows(shown)[:PAGES] or group[:1]
            excluded.append(Excluded(doc, tuple(dict.fromkeys(names)),
                                     tuple(Page(row, _excerpt(row)) for row in shown)))
        elif unsure:
            doubtful[doc] = tuple(dict.fromkeys(unsure))
    return excluded, doubtful, matched_content_terms


def _filter_targets(documents, matcher, include, conditions, excluded, doubtful):
    out = {item.document_id for item in excluded}
    removed, untagged = 0, set()
    matched: dict[str, list[str]] = {}
    met: dict[str, int] = {}
    targets = []
    for doc in documents:
        if doc in out:
            continue
        names, count, conflict = [], 0, False
        for axis, value in include.items():
            found = matcher.entries(doc, axis)
            if unknown_facet(axis, value):
                if not any(entry["value"] == UNKNOWN for entry in found):
                    conflict = True
                else:
                    count += 1
                    names.append(f"{UNKNOWN_FACETS[axis]} {UNKNOWN}")
                continue
            # A missing value is not a conflicting language.
            found = [entry for entry in found if not unknown_facet(axis, entry["value"])]
            hits = [entry for entry in found if matcher.matches(doc, axis, entry, value)]
            trusted = [entry for entry in found if entry["source"] in TRUSTED.get(axis, ())]
            if (matcher.confirmed_topics and axis == "topic" and not hits) or (
                    trusted and not any(entry in trusted for entry in hits)):
                conflict = True
            if not found and axis in TRUSTED:
                untagged.add(doc)
            if hits:
                count += 1
                names += [entry["name"] for entry in hits]
        years = [entry for entry in matcher.entries(doc, "year") if entry["value"].isdigit()
                 and (conditions.year_from is None or conditions.year_from <= int(entry["value"]))
                 and (conditions.year_to is None or int(entry["value"]) <= conditions.year_to)]
        if years and (conditions.year_from is not None or conditions.year_to is not None):
            count += 1
            names += [entry["name"] for entry in years]
        if conflict:
            removed += 1
            untagged.discard(doc)
            doubtful.pop(doc, None)
            continue
        targets.append(doc)
        matched[doc], met[doc] = names, count
    untagged &= set(targets)
    return targets, matched, met, removed, len(untagged)


def _word_scores(targets, target_rows, conditions, labels):
    # Guest discovery includes titles and Korean words with different particles in query and prose.
    terms = set()
    if labels is not None:
        terms = {token for token in tokens(conditions.text) + stems(conditions.text) if len(token) >= 2}
    korean = {term for term in terms if re.fullmatch(r"[가-힣]{2,}", term)}
    words = {doc: 0.0 for doc in targets}
    page_words = {}
    for row, score in page_bm25(target_rows, conditions.text, len(target_rows)):
        page_words[row.evidence_id] = score
        words[row.document_id] = max(words[row.document_id], score)
    if korean:
        # Give particle variants lower priority than all exact hits. Avoid tokenizing
        # and stemming every word of every unranked page on each question.
        variant = re.compile(r"\b(?:" + "|".join(sorted(korean)) + r")(?:" + "|".join(PARTICLES) + r")\b")
        fallback = min(page_words.values(), default=1.0) / 2
        for row in target_rows:
            if row.evidence_id not in page_words and variant.search(row.text):
                page_words[row.evidence_id] = fallback
                words[row.document_id] = max(words[row.document_id], fallback)
    return words, page_words, terms


def _meaning_scores(targets, target_rows, conditions, documents, *, fusion, sparse_rank, vectors, document_vectors):
    meaning = {doc: 0.0 for doc in targets}
    page_meaning = {}
    use_meaning = fusion is not None and (not target_rows or any(row.evidence_id in vectors for row in target_rows))
    if sparse_rank is not None and target_rows and conditions.text.strip():
        # Only compare KURE scores with each other. Pending pages still contribute
        # to the full BM25 signal, never a second time as semantic evidence.
        ranked = sparse_rank(target_rows, conditions.text)
        use_meaning = ranked is not None
        for row, score in ranked or ():
            if score > 0:
                page_meaning[row.evidence_id] = score
                meaning[row.document_id] = max(meaning[row.document_id], score)
    elif use_meaning and target_rows and conditions.text.strip():
        try:
            question = fusion.query(conditions.text)
        except Exception:  # noqa: BLE001 - busy or failing model falls back to words and tags
            use_meaning = False
        else:
            for doc in targets:
                sims = []
                for row in documents[doc]:
                    if row.evidence_id in vectors:
                        page_meaning[row.evidence_id] = math.sumprod(vectors[row.evidence_id], question)
                        sims.append(page_meaning[row.evidence_id])
                if not sims:
                    continue
                parts = [math.fsum(sorted(sims, reverse=True)[:2]) / min(2, len(sims))]
                if doc in document_vectors:
                    parts.append(math.sumprod(document_vectors[doc], question))
                meaning[doc] = max(0.0, math.fsum(parts) / len(parts))
    return meaning, page_meaning, use_meaning


def _rank_targets(documents, targets, conditions, labels, weights, axes, matched, met, *,
                  fusion, sparse_rank, vectors, document_vectors):
    target_rows = [row for doc in targets for row in documents[doc]]
    words, page_words, terms = _word_scores(targets, target_rows, conditions, labels)
    meaning, page_meaning, use_meaning = _meaning_scores(
        targets, target_rows, conditions, documents, fusion=fusion, sparse_rank=sparse_rank,
        vectors=vectors, document_vectors=document_vectors,
    )
    asked = conditions.text.casefold()
    tag_counts = {}
    for doc in targets:
        named = [entry["name"] for axis, values in axes[doc].items() for entry in values
                 if not unknown_facet(axis, entry["value"]) and entry["name"].strip() and entry["name"].casefold() in asked]
        tag_counts[doc] = float(len(named) + met[doc])
        matched[doc] = named + matched[doc]

    signals = {"meaning": _scaled(meaning), "words": _scaled(words), "tags": _scaled(tag_counts)}
    hits = []
    for doc in targets:
        values = {key: signals[key][doc] for key in ("meaning", "words", "tags")}
        score = sum(weights[key] * values[key] for key in weights)
        if labels is not None:
            title = labels.get(doc, "")
            title_match = bool(terms.intersection(tokens(title))) or (
                len(_squeeze(title)) > 1 and _squeeze(title) in _squeeze(asked))
            if title_match:
                score += weights["words"]
                values["title"] = 1.0
            if not score:
                continue
        if use_meaning and (sparse_rank is None or meaning[doc] > 0):
            chosen = sorted((row for row in documents[doc] if row.evidence_id in page_meaning),
                            key=lambda r: (-page_meaning[r.evidence_id], r.locator.number, r.evidence_id))
        else:
            chosen = sorted((row for row in documents[doc] if row.evidence_id in page_words),
                            key=lambda r: (-page_words[r.evidence_id], r.locator.number, r.evidence_id))
        chosen = chosen[:PAGES] or documents[doc][:1]
        hits.append(Hit(doc, score, values, tuple(dict.fromkeys(matched[doc])),
                        tuple(Page(row, _excerpt(row)) for row in chosen)))
    hits.sort(key=lambda hit: (-hit.score, hit.document_id))
    return hits, use_meaning


def rank(rows: list[Evidence], tags: dict, conditions: Conditions, *, fusion=None, limit: int = LIMIT, labels=None,
         weights: dict | None = None, confirm: float | None = None, confirmed_topics=False, topic_key=None,
         topic_aliases=None, local_forms=None, content_exclude: bool | None = None, sparse_rank=None) -> Found:
    """Rank the documents of ``rows`` (all in the requester's scope) for ``conditions``.

    ``tags`` is the `content_tags.effective_tags` result for those documents; ``fusion`` a `dense.Fusion`
    or ``sparse_rank`` scores the retained pages. AI exclusions are confirmed by words; ``confirm`` (default
    `CONFIRM_SIMILARITY`, None) is the meaning threshold that also confirms them, used only when a fusion is given.
    """
    weights = WEIGHTS if weights is None else weights
    confirm = CONFIRM_SIMILARITY if confirm is None else confirm
    limit = min(limit, LIMIT)
    documents: dict[str, list[Evidence]] = {}
    for row in sorted(map(visible_evidence, rows), key=lambda r: (r.document_id, r.locator.number, r.evidence_id)):
        documents.setdefault(row.document_id, []).append(row)
    axes = {doc: tags.get(doc) or {} for doc in documents}

    matcher = _FacetMatcher(documents, axes, confirmed_topics, topic_key, topic_aliases, local_forms)
    use_content_exclude = (labels is not None) if content_exclude is None else bool(content_exclude)
    include, exclude, content_exclude_terms, unknown = _resolve_filters(conditions, matcher, use_content_exclude)
    vectors, document_vectors = _lookup_vectors(documents, fusion)
    excluded, doubtful, matched_content_terms = _exclusions(
        documents, matcher, exclude, content_exclude_terms, labels,
        fusion=fusion, document_vectors=document_vectors, confirm=confirm,
    )
    # Any unregistered exclude term that did not match a central topic of any document stays in `unknown`
    for value in content_exclude_terms:
        if value not in matched_content_terms and value not in unknown:
            unknown.append(value)

    targets, matched, met, removed, kept_untagged = _filter_targets(
        documents, matcher, include, conditions, excluded, doubtful,
    )
    hits, use_meaning = _rank_targets(
        documents, targets, conditions, labels, weights, axes, matched, met,
        fusion=fusion, sparse_rank=sparse_rank, vectors=vectors, document_vectors=document_vectors,
    )
    counts: dict[str, int] = {}
    for item in excluded:
        for name in item.names:
            counts[name] = counts.get(name, 0) + 1
    return Found(hits=hits[:limit], removed=removed, kept_untagged=kept_untagged,
                 excluded=excluded[:EXCLUDED_SHOWN], excluded_counts=counts, doubtful=doubtful, unknown=unknown, meaning=use_meaning)
