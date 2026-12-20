"""Local evidence selection for pending topic recommendations."""
from dataclasses import asdict, dataclass
from functools import lru_cache
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import unicodedata

from . import dense, topic_discovery, topic_luna, topic_ranking
from .domain.adjudication import visible_evidence
from .retrieval import page_bm25
from .topic_vocabulary import load_vocabulary


REVISION = "topic-bm25-v3"
MAX_SUGGESTIONS = 3
MAX_AMBIGUOUS = 4
MAX_EXCERPT = 460
NLI_THRESHOLD = 0.85
MODEL_REVISION = "topic-nli-v1"
DATA = Path(__file__).parent / "data" / "evidence_topic_glossary.json"
REFERENCE = re.compile(r"(?im)^\s*(?:\d+[.]?\s+)?(?:references|bibliography|works cited|참고\s*문헌|인용\s*문헌)\s*[:.]?\s*$")
CONTENTS = re.compile(r"(?im)^\s*(?:table of contents|contents|목\s*차|차\s*례)\s*[:.]?\s*$")
APPENDIX = re.compile(r"(?im)^\s*(?:appendix|annex|부록)(?:\s|$)")
BOILERPLATE = re.compile(r"^\s*(?:key\s*words?|subjects?|topics?|주제어|핵심\s*어휘|키워드)\s*[:：]|[.·…]{3,}\s*\d+\s*$", re.I)
SENTENCE = re.compile(r"[^\n.!?]+(?:[.!?](?=\s|$)|(?=\n|$))|[^\n]+")
CAPTION = re.compile(r"^\s*(?:table|표)\s*\d", re.I)
KOREAN_WORD = re.compile(r"[가-힣]{2,}")


@dataclass(frozen=True)
class Suggestion:
    tag_id: str
    evidence_id: str
    kind: str
    number: int
    excerpt: str


@lru_cache(maxsize=1)
def glossary():
    data = DATA.read_bytes()
    return sha256(data).hexdigest(), json.loads(data)


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def seed_topics(catalog, collection):
    if catalog.current_topic_list(collection) is not None:
        return
    _, data = glossary()
    entries = [{key: row[key] for key in ("id", "name", "description")} for row in data["topics"]]
    catalog.keep_topic_list(data["list_id"], "existing-akasha-topics", 0, [], entries, collection=collection)


def normalize(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def aliases_for(topic):
    _, data = glossary()
    entry = next((row for row in data["topics"] if row["id"] == topic.id and row["name"] == topic.name), {})
    return tuple(dict.fromkeys((topic.name, *entry.get("aliases", ())))), entry.get("model_label")


@lru_cache(maxsize=512)
def alias_pattern(alias):
    words = normalize(alias)
    if not words:
        return re.compile(r"(?!)")
    if re.search(r"[가-힣]", words):
        join = lambda value: r"\s*".join(map(re.escape, value.split()))
        return re.compile(r"(?<!\w)" + join(words) + r"(?=$|[^\w]|은|는|이|가|을|를|의|과|와|에서|에|로|으로|도|및)")
    return re.compile(r"(?<!\w)" + re.escape(words) + r"(?!\w)")


def evidence_hash(rows, topics, partial, vector_revision=None, vector_coverage=(), model_revision=None):
    from .pdf_publication import from_rows
    return digest([REVISION, MODEL_REVISION, from_rows(rows).get("keywords", []), MAX_SUGGESTIONS, MAX_AMBIGUOUS, MAX_EXCERPT, NLI_THRESHOLD,
                   glossary()[0], [(t.id, t.name, t.description) for t in topics], partial, vector_revision,
                   vector_coverage, model_revision, [(r.evidence_id, r.version, r.locator.kind, r.locator.number,
                                                      r.text) for r in rows]])


def profile(app, catalog):
    vocabulary = load_vocabulary(catalog, app.collection)
    topics = vocabulary.tagging_topics()
    if getattr(app, "topic_discovery", False):
        # Editor topics are resolved against live, authorized assignments
        # when ranking. An approval does not invalidate every document.
        topics = [t for t in topics if t.id in vocabulary.ai]
    classifier = app.topic_classifier
    revision = digest([app.principal, app.collection, vocabulary.list_id, glossary()[0], REVISION,
                       MODEL_REVISION, MAX_SUGGESTIONS, MAX_AMBIGUOUS, MAX_EXCERPT, NLI_THRESHOLD,
                       getattr(classifier, "revision", None), [asdict(topic) for topic in topics]])
    if getattr(app, "topic_discovery", False):
        revision = digest([revision, topic_discovery.REVISION, topic_ranking.REVISION, "title-definitions-v3",
                           app.topic_luna.revision if getattr(app, "topic_luna", None) else None])
    return vocabulary, topics, revision


def _workspace_topics(app, catalog, document, cached, vocabulary, confirmed, *,
                      edition_match=topic_discovery.same_edition):
    """Resolve only currently visible assignments and confirmed local spellings."""
    peers = list(catalog.topic_peers(app.scope, document))
    summaries = [p for p, _ in peers if p and p.get("ranking") == topic_ranking.REVISION
                 and p.get("revision") == topic_discovery.REVISION]
    active = {resolved[0] for _, chosen in peers for value in chosen
              if (resolved := vocabulary.resolve(value)) is not None}
    base = catalog.current_topic_list(app.collection) or {}
    blocked = [item["name"] for item in base.get("topics", [])]
    blocked.extend(form for tid, label, form in cached.get("linked_forms", ())
                   if tid in confirmed and vocabulary.editor.get(tid) == label)
    # Guest editor names remain choosable when the last assignment is removed.
    # Never treat a name attached only to inaccessible documents as unassigned.
    guest = getattr(app, "guest", False)
    attached = {vocabulary.alias.get(t, t) for tags in catalog.topic_assignments(app.collection).values()
                for t in tags} if guest else set()
    if guest and getattr(app, "auto_topics", False):
        attached.update(catalog.indexed_topic_ids(app.collection))
    groups = {}
    # A previous edition can restrict filler only if the current document
    # independently supports one of that edition's confirmed topics.
    editions = {resolved[0] for peer, chosen in peers
                if chosen and peer and peer.get("ranking") == topic_ranking.REVISION
                and edition_match(cached["topic_summary"], peer)
                for tid in chosen if (resolved := vocabulary.resolve(tid))}
    approved = {topic_discovery.key(name) for tid in editions for name in vocabulary.forms(tid)}
    unavailable = set()
    for topic in catalog.editor_topics(app.collection):
        tid = topic["topic_id"]
        orphan = guest and tid not in attached and not topic["from_list_id"]
        if (tid in active or orphan) and tid in vocabulary.editor and tid not in confirmed:
            for form in vocabulary.forms(tid):
                groups.setdefault(topic_discovery.key(form), {})[tid] = form
        elif tid not in confirmed:
            unavailable.update(vocabulary.forms(tid) or (topic["name"],))
    blocked.extend(name for name in unavailable if topic_discovery.key(name) not in groups)
    reuse = [next(iter(group.items())) for group in groups.values() if len(group) == 1]
    return summaries, approved, groups, blocked, reuse


def needs_review(app, catalog, document, cached, vocabulary):
    """A local alias or confirmed edition may settle a tie while it waits.

    Workspace names are used only for this decision, never added to the
    outward packet. Keep the original document scores independent of popularity.
    """
    _, approved, groups, blocked, _ = _workspace_topics(
        app, catalog, document, cached, vocabulary, (), edition_match=topic_ranking.same_review)
    pool = cached["review_pool"]
    scores = {topic_discovery.proposal_id(c["name"]): c["score"] for c in pool}
    choices = topic_discovery.select(pool, limit=topic_ranking.MAX_CHOICES, blocked=blocked)
    distinct = {}
    for item in choices:
        name = topic_discovery.key(item["proposed_name"])
        owners = groups.get(name, {})
        if len(owners) > 1:
            continue  # Only the user can disambiguate conflicting existing IDs.
        if owners and name in approved:
            return False
        identity = next(iter(owners), item["tag_id"])
        distinct.setdefault(identity, (scores[item["tag_id"]], bool(owners)))
    if len(distinct) < 2 or (len(distinct) <= MAX_SUGGESTIONS and all(known for _, known in distinct.values())):
        return False
    first, second = list(distinct.values())[:2]
    return first[0] - second[0] <= app.topic_luna.broker.margin


def _local_forms(app, catalog, document, cached, vocabulary, groups, represented):
    """Refresh authorized user names and aliases, even for already indexed documents.

    Changing a spelling never invalidates the model packet, re-embeds the
    workspace or edits a previous assignment. Cache both matches and misses.
    """
    forms = {name for tid, aliases in vocabulary.synonyms.items() for name in aliases
             if set(groups.get(topic_discovery.key(name), ())) == {tid}}
    # A multi-page document can also mention an exact company label that
    # the open-ended extractor never proposes (e.g. a name with a number).
    # Do not keep expanding this pass with every auto-generated tag.
    for key, group in groups.items():
        if len(group) != 1 or key in represented:
            continue
        tid, name = next(iter(group.items()))
        # Bare English words still need the independent-use check in
        # _single_terms. "Moisture content" need not mean "Moisture".
        compound = " " in name or "-" in name or re.fullmatch(r"[가-힣]{3,}", name)
        if ((compound and (tid in vocabulary.user_defined or cached.get("short_note")))
                or (tid in vocabulary.user_defined and any(c.isdigit() for c in name))):
            forms.add(name)
    if not forms:
        return ()
    key = digest([cached["signature"], sorted(forms), topic_ranking.REVISION])
    cache = app.topic_form_cache
    hit = cache.get(document)
    if hit and hit[0] == key:
        return hit[1]
    rows = sorted(map(visible_evidence, app.scope.candidates(catalog, {document})),
                  key=lambda row: (row.locator.number, row.evidence_id))
    version = app.current_versions(catalog).get(document)
    if not version or not rows or any(row.version != version for row in rows):
        return ()
    matches = topic_discovery.extract(source_passages(rows), explicit_forms=forms,
                                      short_note=cached.get("short_note", False))
    roles = topic_ranking.secondary_roles(rows, matches)
    matches = [c for c in matches if topic_discovery.key(c["name"]) not in roles]
    cache[document] = (key, matches)
    return matches


def ranked_suggestions(app, catalog, document, cached, vocabulary, confirmed, priority=(), *, equivalents=(),
                       index_scores=None):
    """Rerank locally supported names against the current workspace on each read."""
    if not app.topic_discovery:
        return cached["suggestions"]
    summaries, approved, groups, blocked, reuse = _workspace_topics(
        app, catalog, document, cached, vocabulary, confirmed)
    counts, total = topic_discovery.peer_counts(cached["topic_summary"], summaries)
    featured = {ident for p in summaries for ident in p.get("featured", ())}
    context = dict(blocked=blocked, reusable=reuse, counts=counts, peers=total)
    base = cached["topic_pool"]
    represented = {topic_discovery.key(c["name"]) for c in [*base, *cached["review_pool"]]}
    extra = [c for c in _local_forms(app, catalog, document, cached, vocabulary, groups, represented)
             if topic_discovery.key(c["name"]) not in represented
             and len(groups.get(topic_discovery.key(c["name"]), ())) == 1]
    if index_scores and not priority:
        pool = topic_ranking.indexed_order([*base, *extra], cached["review_pool"], index_scores, featured, context)
    else:
        pool = topic_ranking.rerank([*base, *extra], cached["review_pool"], priority, featured, **context)
    # Keep a defined subject in the bounded automatic ballot. All identity,
    # visibility and alias checks below apply to it like any other candidate.
    if index_scores is not None and not priority:
        definitions = cached["topic_summary"].get("definitions", {})
        if definitions and pool:
            lead_score = max(c["score"] for c in pool) + 1
            pool = [dict(c, score=lead_score) if c["form"] in definitions else c for c in pool]
        elif not definitions:
            subject = next((c for c in cached["review_pool"] if c.get("heading_subject")), None)
            if subject:
                # A single-location term can have been pruned during fusion.
                # Reinsert before visibility, duplicate and alias checks.
                ident = topic_discovery.key(subject["name"])
                score = max((c["score"] for c in pool), default=0) + 1
                pool = [dict(subject, score=score)] + [c for c in pool if topic_discovery.key(c["name"]) != ident]
    pool = topic_discovery.edition_candidates(pool, approved, groups)
    # Rank before hiding this document's own choices. Otherwise, after
    # accepting A, an overlapping variant of A can displace B or C. Always
    # derive the order from the live pool, never trust a previous response.
    occupied = [name for tid in confirmed if tid in vocabulary.editor for name in vocabulary.forms(tid)]
    if occupied:
        current = {topic_discovery.key(name) for name in occupied}
        offered = topic_discovery.select(pool, limit=MAX_SUGGESTIONS, **context)
        if any(topic_discovery.key(item["form"]) in current for item in offered):
            context["preferred"] = [item["form"] for item in offered]
        blocked.extend(occupied)
    selected = combine(pool, cached["suggestions"], vocabulary.ai, confirmed, **context)
    drafts = []
    for item in selected:
        if "proposed_name" not in item:
            continue
        name = item["proposed_name"]
        conflict = groups.get(topic_discovery.key(name), ())
        if len(conflict) > 1:
            item["choose_existing"] = True
            item["alternatives"] = [dict(tag_id=tid, name=vocabulary.editor[tid], reason="equivalent")
                                    for tid in conflict]
        else:
            drafts.append((item["tag_id"], name))
    matcher = getattr(app, "topic_matcher", None)
    if matcher and drafts and (reuse or confirmed):
        protected = {topic_discovery.key(name) for name in blocked}
        available = {(tid, name) for tid, name in reuse
                     if topic_discovery.key(name) not in protected}
        # A manual selection may already occupy a slot. Let the owner link
        # a variant to it instead of offering only another, duplicate ID.
        available.update((tid, form) for tid in confirmed if tid in vocabulary.editor for form in vocabulary.forms(tid))
        matches = matcher.compare(drafts, sorted(available), cached_only=catalog.db.in_transaction)
        options = {}
        for draft, tid in matches:
            name = vocabulary.editor[tid]
            reviewed = any((tid, form) in available and
                           frozenset((draft, topic_discovery.proposal_id(form))) in equivalents
                           for form in vocabulary.forms(tid))
            if draft not in options or (reviewed and options[draft]["reason"] != "review"):
                options[draft] = dict(tag_id=tid, name=name, reason="review" if reviewed else "similar")
        for item in selected:
            if item["tag_id"] in options:
                item["alternatives"] = [options[item["tag_id"]]]
    return selected


def combine(pool, prior, names, confirmed, **context):
    selected = topic_discovery.select(pool, limit=MAX_SUGGESTIONS, **context)
    # One topic per concept. A single child does not prove the entire group.
    for item in prior:
        name = names.get(item["tag_id"])
        if (not name or item["tag_id"] in confirmed or (selected and "·" in name)
                or topic_discovery.SKIP.search(item["excerpt"])):
            continue
        if any(topic_discovery.key(s["form"]) == topic_discovery.key(name) for s in selected if "form" in s):
            continue
        if len(selected) < MAX_SUGGESTIONS:
            selected.append(item)
    return selected


def _document_facets(app, catalog, document, version, rows, cached=None):
    """Use the topic worker's authorized evidence, without a second page query."""
    from .tagger import RULE_PAGES, RULES_VERSION, _rule_rows

    source = next((s for s in app.sources.values() if s.document_id == document), None)
    if not source or not app.own_upload(source.id) or source.sha != version:
        return
    progress = catalog.pdf_progress(document)
    if progress and progress["state"] != "complete":
        return
    # A dense preview and the final ranking often see identical text.
    # Reuse only if both the input and the stored rule output still match.
    head = max(RULE_PAGES.values())
    selected = rows[:head] + (rows[-1:] if len(rows) > head else [])
    from .pdf_publication import from_rows
    key = digest([RULES_VERSION, version, source.label, from_rows(rows), [r.text for r in selected]])
    previous = [t for t in catalog.tags_for([version]).get(version, ())
                if t.source == "rule" and t.axis in RULE_PAGES]

    def stamp(tags):
        return digest([key, sorted((t.axis, t.value, t.tagger) for t in tags)])

    stored = stamp(previous)
    if cached and cached.get("facet_stamp") == stored:
        return stored
    facets = _rule_rows(version, source, rows)
    updated = stamp(facets)
    if stored == updated:
        return stored

    def current():
        return (app.sources.get(source.id) is source
                and app.current_versions(catalog).get(document) == version)

    if catalog.replace_tags(version, "rule", RULE_PAGES, facets, validate=current):
        # The browser must refresh even when no primary topic is assigned.
        app.indexed_topic_revision += 1
        return updated


def analyze_document(app, catalog, document, *, partial=False):
    """Run in the workspace queue. Only the current scope can supply text."""
    version = app.current_versions(catalog).get(document)
    if version is None:
        return
    data_revision = catalog.data_revision()
    vocabulary, topics, revision = profile(app, catalog)
    rows = sorted(map(visible_evidence, app.scope.candidates(catalog, {document})),
                  key=lambda row: (row.locator.number, row.evidence_id))
    if any(row.version != version or row.document_id != document for row in rows):
        return
    cached = catalog.topic_recommendations(document, version, revision)
    facet_stamp = None
    if getattr(app, "facets_with_topics", False):
        try:
            facet_stamp = _document_facets(app, catalog, document, version, rows, cached)
        except Exception:
            # A malformed metadata field must not cancel independent topic work.
            print("Guest document facet extraction failed", flush=True)
    fusion = dense.active()
    vector_revision = getattr(getattr(fusion, "embedder", None), "identity", None)
    vectors = {}
    if fusion is not None:
        try:
            vectors = {row.evidence_id: vector for row, vector in
                       zip(rows, fusion.lookup([dense.row_key(row) for row in rows]), strict=True)
                       if vector is not None}
        except (OSError, ValueError):
            pass
    final_pass = not partial
    partial = partial and len(vectors) < len(rows)
    signature = evidence_hash(rows, topics, partial, vector_revision, sorted(vectors),
                              getattr(app.topic_classifier, "revision", None))
    blocked = [t.name for t in topics]
    reviewer = getattr(app, "topic_luna", None)
    # Automatic assignment decides after the final index scores are available.
    # A high-confidence local decision must not also queue a model request.
    granted = (final_pass and not getattr(app, "auto_topics", False)
               and reviewer and reviewer.approved(document, version)
               and document not in catalog.topic_assignments(app.collection))

    def offer_review(result):
        if granted and result.get("review_key"):
            shortlist = topic_ranking.shortlist(result["review_pool"], topic_ranking.opening(rows), version,
                                                blocked, reviewer.broker.margin)
            if shortlist and not needs_review(app, catalog, document, result, vocabulary):
                shortlist = None
            if shortlist and getattr(app, "topic_matcher", None):
                shortlist = app.topic_matcher.review_pairs(shortlist, result["review_pool"])
            reviewer.offer(document, version, result["review_key"], shortlist, summary=result["topic_summary"])

    if cached and cached["signature"] == signature and (not granted or cached.get("review_key")):
        offer_review(cached)
        return
    lexical_signature = evidence_hash(rows, topics, False, model_revision=getattr(app.topic_classifier, "revision", None))
    discovery_enabled = getattr(app, "topic_discovery", False)
    if fusion is None or app.topic_classifier is None:
        suggestions = suggest(rows, topics, fusion=fusion, vectors=vectors, classifier=app.topic_classifier,
                              independent_support=discovery_enabled)
    else:
        # The same lexical shortlist drives arm C. Dense rescoring can change the displayed B evidence
        # while the same shortlist/excerpts stay cached for the optional classifier.
        scores = dict(cached["model_scores"]) if cached and cached["lexical_signature"] == lexical_signature else {}

        def classify(items):
            keys = [digest(item) for item in items]
            missing = [(key, item) for key, item in zip(keys, items) if key not in scores]
            if missing:
                values = app.topic_classifier([item for _, item in missing])
                if len(values) != len(missing):
                    return []
                scores.update((key, value) for (key, _), value in zip(missing, values))
            return [scores[key] for key in keys]

        suggestions = suggest(rows, topics, fusion=fusion, vectors=vectors, classifier=classify,
                              independent_support=discovery_enabled)
    records = [asdict(item) for item in suggestions]
    discovery = {}
    if discovery_enabled:
        pool = topic_discovery.extract(source_passages(rows))
        expanded, _ = topic_ranking.prepare(rows, source_passages(rows), base=pool)
        # Apply the same evidence gate before peer statistics, semantic voting
        # and review so neither an alias nor a previous edition can promote it.
        fixed = [dict(name=name, form=name) for s in records if (name := vocabulary.ai.get(s["tag_id"]))]
        roles = topic_ranking.secondary_roles(rows, [*pool, *expanded, *fixed])
        unit_led = bool(pool and roles.get(topic_discovery.key(pool[0]["name"])) == "unit")
        if roles:
            pool = [c for c in pool if topic_discovery.key(c["name"]) not in roles]
            expanded = [c for c in expanded if topic_discovery.key(c["name"]) not in roles]
            records = [s for s in records if topic_discovery.key(vocabulary.ai.get(s["tag_id"], "")) not in roles]
        summary = topic_discovery.summary(rows, pool)
        summary["ranking"] = topic_ranking.REVISION
        summary["featured"] = [t["tag_id"] for t in topic_discovery.select(pool, blocked=blocked)]
        discovery = {"topic_pool": pool, "review_pool": expanded, "topic_summary": summary,
                     "secondary_roles": roles, "unit_led": unit_led,
                     "contact_acronyms": topic_ranking.contact_acronyms(rows, [*pool, *expanded]),
                     "short_note": len(rows) == 1 and len(rows[0].text) <= topic_ranking.MAX_HEADING}
        if discovery["short_note"] and topic_ranking.balanced_sections(rows[0].text):
            discovery["balanced_sections"] = True
        summary["definitions"] = topic_ranking.title_definitions(rows, pool, discovery["contact_acronyms"])
        if reviewer:
            summary["review_guard"] = topic_ranking.review_guard(rows, expanded)
            discovery["review_key"] = digest([version, revision, lexical_signature])
    if app.current_versions(catalog).get(document) == version:
        catalog.keep_topic_recommendations(document, version, revision, {
            "signature": signature, "lexical_signature": lexical_signature, "facet_stamp": facet_stamp,
            "model_scores": scores if fusion is not None and app.topic_classifier is not None else {},
            "partial": partial, "vectors": len(vectors), "pages": len(rows),
            "suggestions": records, **discovery,
        }, data_revision=data_revision)
        if discovery:
            offer_review(discovery)


def source_passages(rows):
    """Keep the original slices so quotes can be checked on the physical source."""
    in_references = False
    for row in rows:
        text = row.text
        appendix = APPENDIX.search(text)
        start = 0
        if in_references:
            if not appendix:
                continue
            in_references = False
            start = appendix.start()
        reference = REFERENCE.search(text, start)
        end = reference.start() if reference else len(text)
        in_references = reference is not None
        contents = CONTENTS.search(text, start, end)
        if contents and contents.start() - start < 180:
            continue
        lines = []
        for part in SENTENCE.finditer(text, start, end):
            value = part.group().strip()
            if value and not BOILERPLATE.search(value):
                start_index = part.start() + len(part.group()) - len(part.group().lstrip())
                lines.append((start_index, start_index + len(value), value))
        if lines:
            yield row, lines


def _proof(row, lines, patterns):
    matches = []
    for index, (start, end, value) in enumerate(lines):
        text = normalize(value)
        if not any(pattern.search(text) for pattern in patterns):
            continue
        matches.append((index, start, end, text))
    if not matches:
        return None
    quote = None
    level = 0
    for index, start, end, text in matches:
        if end - start > MAX_EXCERPT:
            continue
        # A support window may include a heading and its body or a caption and numeric rows.
        neighbors = lines[max(0, index - 2):index + 5]
        left, right = start, end
        for p_start, p_end, _ in neighbors:
            a, b = min(left, p_start), max(right, p_end)
            gap = row.text[left:p_end] if p_start >= right else row.text[p_start:right]
            if b - a <= MAX_EXCERPT and not re.search(r"\n[ \t\r]*\n", gap):
                left, right = a, b
        contained = {name for _, a, b, name in matches if left <= a < b <= right}
        words = len(re.findall(r"\w+", text))
        numeric_rows = sum(len(re.findall(r"(?<!\w)\d+(?:[.,]\d+)?", value)) >= 2
                           for a, b, value in neighbors if left <= a < b <= right and a != start)
        caption = any(CAPTION.match(value) and left <= a <= start for a, _, value in neighbors)
        window = row.text[left:right].strip()
        confidence = 0
        # Short operational notes can supply two distinct, specific Korean
        # phrases on adjacent lines. A repeated keyword alone is insufficient.
        short_support = (len(contained) >= 2 and len(window) >= 32 and
                         len({p.pattern for p in patterns if any(p.search(line) for line in contained)
                              and re.search("[가-힣]", p.pattern)}) >= 2)
        if short_support or (len(contained) >= 2 and len(window) >= 62) or (caption and numeric_rows >= 2):
            confidence = 2
        elif words >= 7 and len(window) >= 115:
            confidence = 1
        if confidence > level:
            level, quote = confidence, window
    return (level, quote) if quote else None


def _independent_mentions(passages, patterns):
    """A glossary fallback must not revive a single repeated template."""
    first = None
    for _, lines in passages:
        for _, _, text in lines:
            if len(text) < 18 or topic_discovery.SKIP.search(text):
                continue
            normalized = normalize(text)
            if any(pattern.search(normalized) for pattern in patterns):
                signature = topic_discovery.template(normalized)
                if first is not None and first != signature:
                    return True
                first = signature
    return False


def suggest(rows, topics, *, fusion=None, vectors=None, classifier=None, independent_support=False):
    """Return at most three independent labels, each with a real location and quote."""
    rows = sorted((visible_evidence(row) for row in rows if row.locator.kind in {"page", "slide", "section"}),
                  key=lambda row: (row.locator.number, row.evidence_id))
    passages = list(source_passages(rows))
    vector_by_id = vectors or {}
    supported, ambiguous = [], []
    for topic in topics:
        aliases, label = aliases_for(topic)
        patterns = tuple(alias_pattern(alias) for alias in aliases)
        proof = [(row, candidate) for row, lines in passages if (candidate := _proof(row, lines, patterns))]
        if not proof or (independent_support and not _independent_mentions(passages, patterns)):
            continue
        query = " ".join((*aliases, topic.description))
        # Search the attested surface spelling as well, for example 연료전지의. The
        # regular BM25 tokenizer keeps a Korean word and its particle together.
        observed = {}
        for _, (_, excerpt) in proof:
            for word in KOREAN_WORD.findall(excerpt):
                if len(observed) < 24 and any(pattern.match(word) for pattern in patterns):
                    observed[word] = None
        lexical_query = " ".join((query, *observed))
        lexical = {row.evidence_id: score for row, score in page_bm25(rows, lexical_query, len(rows))}
        q = None
        if fusion is not None and any(row.evidence_id in vector_by_id for row, _ in proof):
            try:
                q = fusion.query(query)
            except Exception:  # Optional signal. Lexical evidence remains usable.
                pass
        def rank(item):
            row, (level, _) = item
            vec = vector_by_id.get(row.evidence_id)
            score = lexical.get(row.evidence_id, 0.0)
            extra = max(0.0, math.sumprod(vec, q)) if vec is not None and q is not None else 0.0
            return level, score + extra, -row.locator.number
        best = max(proof, key=rank)
        row, (level, excerpt) = best
        # A match unsupported by the indexed lexical fields cannot qualify.
        if lexical.get(row.evidence_id, 0.0) <= 0:
            continue
        item = Suggestion(topic.id, row.evidence_id, row.locator.kind, row.locator.number, excerpt)
        record = (rank(best), item)
        if level == 2:
            supported.append(record)
        elif label:
            ambiguous.append((record, label))
    if classifier and len(supported) < MAX_SUGGESTIONS:
        shortlist = sorted(ambiguous, key=lambda pair: (-pair[0][0][1], pair[0][1].tag_id))[:MAX_AMBIGUOUS]
        try:
            accepted = classifier([(item.excerpt, label) for (_, item), label in shortlist]) if shortlist else []
        except Exception:  # Classifier failures preserve the independently supported BM25 results.
            accepted = []
        if len(accepted) == len(shortlist):
            supported += [record for (record, _), score in zip(shortlist, accepted)
                          if type(score) in (int, float) and math.isfinite(score) and NLI_THRESHOLD <= score <= 1]
    supported.sort(key=lambda pair: (-pair[0][0], -pair[0][1], pair[1].tag_id))
    return [item for _, item in supported[:MAX_SUGGESTIONS]]
