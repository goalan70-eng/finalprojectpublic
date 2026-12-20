"""Assign one editable primary topic after a guest upload has finished indexing."""
import math
import re
from statistics import mean, pstdev

from . import dense, kure, topic_discovery as discovery, topic_ranking as ranking
from . import topic_recommendations as recommendations
from .domain.adjudication import visible_evidence


def _references(rows):
    """Give the opening most weight but let the introduction, body and end contribute."""
    pages = [row for row, lines in recommendations.source_passages(rows) if lines]
    if len(pages) <= 1:
        return [(row, 1.) for row in pages]
    rest = list(dict.fromkeys((1, len(pages) // 2, len(pages) - 1)))
    return [(pages[0], 2 / 3), *((pages[i], 1 / (3 * len(rest))) for i in rest)]


def _scores(app, catalog, document, version, cached):
    if getattr(app, "no_embeddings", False):
        return {}
    # The two bounded extraction pools contain only attested spellings.
    forms = list(dict.fromkeys(c["form"] for c in cached["review_pool"] + cached["topic_pool"]
                              if not ranking.META.search(c["form"])))
    if len(forms) < 2 or not (kure.auto_model() or dense.active()):
        return {}
    rows = sorted(map(visible_evidence, app.scope.candidates(catalog, {document})),
                  key=lambda row: (row.locator.number, row.evidence_id))
    if any(row.version != version for row in rows):
        return {}
    references = _references(rows)
    if not references:
        return {}
    if kure.auto_model():
        values = kure.topic_scores(app.db, references, forms)
    else:
        # Stored BGE page embeddings are unit vectors. Encode each candidate once.
        vectors = dense.active().lookup([dense.row_key(row) for row, _ in references])
        if any(v is None for v in vectors):
            return {}
        weights = [weight for _, weight in references]
        reference = [math.sumprod(weights, column) for column in zip(*vectors, strict=True)]
        values = app.topic_matcher.topic_scores(reference, forms)
    return {name: value for name, value in values.items() if math.isfinite(value)}


def _supported(item, vocabulary, contact_acronyms):
    # A possible alias or an ambiguous ID still requires the owner's choice.
    if item.get("choose_existing") or item.get("alternatives"):
        return False
    proposed = item.get("proposed_name")
    if proposed:
        if item.get("form") in contact_acronyms:
            return False
        names = (proposed,)
        if discovery.proposal_id(proposed) != item["tag_id"] or ranking.META.search(proposed):
            return False
    else:
        names = vocabulary.forms(item["tag_id"])
    form = item.get("form")
    if form is None:
        # Fixed-list suggestions already passed the independent proof test.
        return not proposed and item["tag_id"] in vocabulary.ai
    return (form and form in item["excerpt"] and not ranking.META.search(form)
            and any(discovery.key(name) == discovery.key(form) for name in names))


_SECTION_LABEL = re.compile(
    r"(?i)overview|outlook|discussion|highlights?|trends?|updates?|questions?|conclusions?|"
    r"introduction|findings|background|summary|appendix|contents|전망|추이|세부내용|시사점|요약|배경|결론")


def _evidence(item, details, defined=False):
    """A semantic match or an existing ID alone cannot qualify a new assignment."""
    form = item.get("form")
    if not form:
        return 3  # A fixed-list topic already passed independent mention and BM25 checks.
    c = details.get(form, {})
    keyword = c.get("keyword", False)
    if item.get("proposed_name") and not keyword and not defined:
        # Without an explicit signal, an isolated acronym could be the publisher.
        if _SECTION_LABEL.fullmatch(form) or (re.fullmatch("[A-Z]{2,7}", form)
                and form == item["proposed_name"] and not c.get("title_only")):
            return None
    places, mentions = item["places"], item["mentions"]
    title = c.get("title") or c.get("heading")
    lead = c.get("anchor", 0)
    phrase = " " in form or "-" in form
    reused = item.get("reused", False)
    if not (defined or keyword or title or (lead and (places >= 2 or mentions >= 3))
            or (places >= 2 and mentions >= 3 and (reused or phrase))
            or (reused and mentions >= 2 and not c)):
        return None
    # The extractor has already capped frequency and location counts.
    # Use its full precision instead of reducing strong candidates to a tie.
    return c.get("score", 2 * min(places, 5) + min(mentions, 10))


def _body_leader(ranked, details, scores, center, spread):
    """Break close semantic contests only with independent evidence across locations."""
    if len(ranked) < 2:
        return None
    # Only corroborate the leading suggestion. Frequency alone should
    # never promote a runner-up over a stronger local phrase.
    item = ranked[0][1]
    form = item.get("form")
    lead = details.get(form, {})
    # Repetition cannot rescue a generic term with weak semantic support.
    if not lead.get("anchor") or scores.get(form, center) < center + spread:
        return None
    for _, other in ranked[1:]:
        rival = other.get("form")
        c = details.get(rival, {})
        if (rival not in scores or scores[rival] - scores[form] > spread
                or c.get("keyword") or c.get("title") or c.get("score", 0) > lead["score"]
                or item["places"] <= other["places"] or item["mentions"] < 2 * other["mentions"]):
            return None
    return item


def _decide(items, cached, vocabulary, scores):
    details = {c["form"]: c for c in cached["topic_pool"] + cached["review_pool"]}
    values = list(scores.values())
    spread = pstdev(values) if values else 0.
    center = mean(values) if spread else 0.
    ranked = []
    named = []
    definitions = cached.get("topic_summary", {}).get("definitions", {})
    semantic = spread > 1e-6
    for item in items:
        if not _supported(item, vocabulary, cached["contact_acronyms"]):
            continue
        form = item.get("form")
        defined = form in definitions
        evidence = _evidence(item, details, defined)
        if evidence is None:
            continue
        c = details.get(form, {})
        # Same units as indexed_order: one within-document standard deviation
        # is ten points. Do not clip the top two scores to the same ceiling.
        score = evidence
        if semantic:
            score = evidence / 4 + 10 * (scores.get(form, center) - center) / spread
        if defined:
            named.append(item)
        # The semantic ballot already rewards reuse during shortlisting.
        # Avoid a second bonus for an unanchored single word.
        reuse = item.get("reused", False)
        if semantic and form and not (c.get("title") or c.get("keyword") or " " in form or "-" in form):
            reuse = False
        score += 5 * (reuse + c.get("keyword", False) + c.get("title_term", False))
        if c.get("heading_subject"):
            # The whole section embedding often describes the series. Offset
            # at most one standard deviation, leaving strong competitors intact.
            score += 10 if semantic else 5
        ranked.append((score, item))
    # An acronym's embedding alone does not encode its spelled-out meaning.
    # Only an explicitly named subject corroborated across pages qualifies.
    if named:
        return (named[0], []) if len(named) == 1 else (None, [])
    # One extra corroborating signal has the same weight as an author keyword.
    if semantic and (leader := _body_leader(ranked, details, scores, center, spread)):
        ranked = [(score + 5 if item is leader else score, item) for score, item in ranked]
    ranked.sort(key=lambda pair: -pair[0])
    if not ranked:
        return None, []
    # Without an index signal the evidence scores are discrete. With one,
    # differences within a tenth of a standard deviation are inconclusive.
    tied = [item for score, item in ranked if ranked[0][0] - score <= (1 if semantic else 0)]
    return (tied[0], []) if len(tied) == 1 else (None, tied)


def _offer_tie(app, catalog, document, version, cached, vocabulary, tied):
    """Never send an owner's label, weak alternative or unapproved document."""
    reviewer = app.topic_luna
    key = cached.get("review_key")
    if not reviewer or not key or not reviewer.approved(document, version):
        return
    if (catalog.document_grade(document) != 0 or document in catalog.topic_assignments(app.collection)
            or catalog.indexed_topic(version, vocabulary.list_id)):
        return
    forms = {item["form"] for item in tied if item.get("form")}
    pool = [c for c in cached["review_pool"] if c["form"] in forms]
    shortlist = None
    if len(pool) >= 2 and recommendations.needs_review(app, catalog, document, cached, vocabulary):
        rows = sorted(map(visible_evidence, app.scope.candidates(catalog, {document})),
                      key=lambda row: (row.locator.number, row.evidence_id))
        if not rows or any(row.version != version for row in rows):
            return
        shortlist = ranking.shortlist(pool, ranking.opening(rows), version, (), reviewer.broker.margin)
        if shortlist and app.topic_matcher:
            shortlist = app.topic_matcher.review_pairs(shortlist, pool)
    reviewer.offer(document, version, key, shortlist, summary=cached["topic_summary"])


def _selection(choice, vocabulary):
    # A rename, a changed alias target or different local evidence invalidates approval.
    return recommendations.digest([choice["tag_id"], choice.get("proposed_name"), choice.get("form"),
                                   vocabulary.resolve(choice["tag_id"]), choice["evidence_id"], choice["excerpt"]])


def _matches_approval(choice, vocabulary, approved):
    if _selection(choice, vocabulary) == approved:
        return True
    # A previous approval may have published this exact draft while our review was in flight.
    # Reconstruct only its former identity. The local spelling, evidence and excerpt must still match.
    tid = choice["tag_id"]
    name = vocabulary.editor.get(tid)
    if not name or not choice.get("reused") or tid in vocabulary.user_defined:
        return False
    draft = dict(choice, tag_id=discovery.proposal_id(name), proposed_name=name)
    return _selection(draft, vocabulary) == approved


def _offer_check(app, catalog, document, version, cached, vocabulary, items, choice, scores):
    """Send document spellings, never workspace labels, private aliases or file names."""
    reviewer = app.topic_luna
    key = cached.get("review_key")
    if (not key or not reviewer.approved(document, version) or catalog.document_grade(document) != 0
            or not items):
        return
    options = {}
    for item in ([choice] if choice else []) + items:
        form = item.get("form") or vocabulary.ai.get(item["tag_id"])
        if not form or ranking.CONTACT.search(form):
            if item is choice:
                return
            continue
        options.setdefault(discovery.proposal_id(form), form)
    if not options:
        return
    rows = sorted(map(visible_evidence, app.scope.candidates(catalog, {document})),
                  key=lambda row: (row.locator.number, row.evidence_id))
    if not rows or any(row.version != version for row in rows):
        return
    packet = dict(heading=ranking.opening(rows)[:ranking.MAX_HEADING], tags=list(options.values()),
                  check=choice is not None)
    reviewer.offer(document, version, key, (tuple(options), packet),
                   candidate=_selection(choice, vocabulary) if choice else None, scores=scores)


def _primary_candidates(app, catalog, document, cached, vocabulary, scores):
    def shortlist(values):
        return recommendations.ranked_suggestions(app, catalog, document, cached, vocabulary, set(),
                                                  index_scores=values)

    items = shortlist(scores)
    if not scores or not items:
        return items
    # Unverified abbreviations can crowd out all local phrases before
    # _decide filters them. Retry the local ballot once, keeping the same
    # authorization, alias, edition and evidence checks. Never bypass a tie.
    details = {c["form"]: c for c in cached["topic_pool"] + cached["review_pool"]}
    definitions = cached["topic_summary"].get("definitions", {})
    if all(item.get("proposed_name") and not item.get("alternatives") and not item.get("choose_existing")
           and re.fullmatch("[A-Z]{2,7}", item.get("form", ""))
           and _evidence(item, details, item["form"] in definitions) is None for item in items):
        return shortlist({})
    return items


def _compatible(items, cached, app, catalog, document):
    """Require document-specific support before a suggestion can become a primary."""
    definitions = cached.get("topic_summary", {}).get("definitions", {})
    details = {c["form"]: c for c in cached["review_pool"]}
    # When the strongest phrase is a reporting unit, a stray word from
    # a repeated header or column is not sufficient for automatic fallback.
    if cached.get("unit_led"):
        anchored = {c["form"] for c in cached["review_pool"]
                    if c.get("keyword") or c.get("title_only") or c.get("heading_subject")
                    or (c.get("title") and " " in c["form"])}
        items = (item for item in items if not item.get("form") or item["form"] in anchored
                 or item["form"] in definitions)
    peers = None
    for item in items:
        form = item.get("form")
        if item.get("proposed_name") and form not in definitions:
            # Repetition and embedding similarity can surface ordinary words,
            # even in a short line misidentified as a heading. Keep those in
            # the suggestions, but don't create a new workspace label for them.
            term = details.get(form, {})
            phrase = " " in form or "-" in form
            if not (term.get("keyword") or term.get("pdf_keyword") or term.get("title_only")
                    or term.get("heading_subject") or term.get("title_term")
                    or (phrase and (term.get("whole_heading") or term.get("title")))):
                continue
        if item.get("reused") and form and re.fullmatch("[A-Z]{3,5}", form):
            if peers is None:
                peers = list(catalog.topic_peers(app.scope, document))
            meanings = {(peer or {}).get("definitions", {}).get(form)
                        for peer, chosen in peers if item["tag_id"] in chosen}
            current = definitions.get(form)
            if current is not None and meanings != {current}:
                continue
            if current is None and any(meanings):
                continue
        yield item


def apply_primary(app, catalog, document, active, *, approval=None):
    """Keep user edits authoritative even if the upload changes while CPU scoring runs."""
    entry = next((item for item in app.sources.values() if item.document_id == document), None)
    if (not entry or not app.own_upload(entry.id) or entry.format not in {"pdf", "pptx", "docx"}
            or "topic" in entry.axis_tags):
        return
    version = entry.sha
    if version in app.restored_topic_holds:
        return

    def current():
        if not active() or app.current_versions(catalog).get(document) != version:
            return False
        progress = catalog.pdf_progress(document)
        return not progress or progress["state"] == "complete"

    # Another upload may commit while we calculate the scores. Re-read the
    # workspace vocabulary without encoding the same phrases a second time.
    signature = None
    for attempt in range(3):
        revision = catalog.data_revision()
        reviewer = app.topic_luna
        stamp = catalog.topic_assignment_stamp(app.collection, document)
        if not current() or (stamp is not None and not (
                reviewer and reviewer.replacing(document, version, stamp))):
            return
        vocabulary, _, profile = recommendations.profile(app, catalog)
        if not vocabulary.list_id or catalog.indexed_topic(version, vocabulary.list_id):
            return
        cached = catalog.topic_recommendations(document, version, profile)
        if not cached:
            # A concurrent commit may have invalidated the earlier cache write.
            if attempt == 0:
                recommendations.analyze_document(app, catalog, document)
                continue
            return
        if cached["partial"] or not cached["pages"] or (dense.active() and cached["vectors"] != cached["pages"]):
            return
        required = reviewer and reviewer.required(document)
        if required and not reviewer.approved(document, version):
            return
        if cached.get("balanced_sections") and not required:
            return
        if approval and (approval.version != version or approval.key != cached.get("review_key")):
            return
        if signature != cached["signature"]:
            scores = approval.scores if approval else _scores(app, catalog, document, version, cached)
            signature = cached["signature"]
        items = _primary_candidates(app, catalog, document, cached, vocabulary, scores)
        eligible = _compatible(items, cached, app, catalog, document)
        choice, tied = _decide(eligible, cached, vocabulary, scores)
        if cached.get("balanced_sections"):
            choice = None
        if approval:
            if not choice or not _matches_approval(choice, vocabulary, approval.candidate):
                return
        elif required or (choice and choice.get("proposed_name") and reviewer and reviewer.approved(document, version)):
            if app.external_allowed(catalog, entry) and current():
                _offer_check(app, catalog, document, version, cached, vocabulary, items, choice, scores)
            return
        elif not choice:
            # An opted-in review may reorder these suggestions. Only the
            # owner's confirmation can turn a tie into an assignment.
            if tied and app.external_allowed(catalog, entry) and current():
                _offer_tie(app, catalog, document, version, cached, vocabulary, tied)
            return

        def validate():
            if not current():
                return False
            if approval:
                if (not reviewer.checking(document, approval.key, approval)
                        or not reviewer.approved(document, version) or catalog.document_grade(document) != 0
                        or not app.external_allowed(catalog, entry)):
                    return False
            elif reviewer and reviewer.required(document):
                return False
            source = app.scope.source(catalog, choice["evidence_id"], include_original=False)
            return (source and source["document_id"] == document and source["version"] == version
                    and source["kind"] == choice["kind"] and source["number"] == choice["number"]
                    and source["number"] > 0 and choice["excerpt"] and choice["excerpt"] in source["text"])

        if catalog.keep_indexed_topic(app.collection, document, version, vocabulary.list_id,
                                      choice["evidence_id"], choice["tag_id"], proposal=choice.get("proposed_name"),
                                      data_revision=revision, validate=validate, replacing=stamp if approval else None):
            if catalog.indexed_topic(version, vocabulary.list_id):
                app.indexed_topic_revision += 1
                return True
            return
