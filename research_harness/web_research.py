"""Scoped document lookup, structured navigation and public evidence links."""

from dataclasses import asdict, replace
import re

from . import document_finder as finding
from . import embedding_search, graph_reading, kure_search, library_search, reading, review_candidates
from . import retrieval, source_media, table_scope, visual_capture
from .domain import deterministic_query, displayed_value, navigation
from .domain.adjudication import visible_evidence
from .public_excerpt import evidence_excerpt, without_unbound_numbers
from .report_extracts import key_passages, search_excerpt
from .validation import check_original
from .web_catalog_topics import tag_names
from .web_contract import citation_url, valid_choice

FINDER_OPTIONS = ("year_from", "year_to", "year", "language", "doc_type", "topic")   # research/documents conditions
FINDER_EXCLUDES = ("exclude_topics", "exclude_doc_types")
MAX_CONDITION = 100   # characters of one condition value


class ResearchRoutes:
    def _ocr_choices(self, catalog, scope, selected, question, limit, result, dependencies, plan):
        """Offer OCR matches for inspection, never as native quotations or calculation inputs."""
        if result.get("reading", {}).get("clarification"):
            return dependencies
        if plan and plan.selected:
            selected = set(plan.selected) if selected is None else set(plan.selected).intersection(selected)
        rows = self.app.ocr.rows(catalog, scope, selected)
        if not rows:
            return dependencies
        from .chat_harness import public_hits
        limit = min(5, limit)
        query = (plan.query if plan else None) or question
        words = retrieval.lexical(rows, query, limit, bm25_only=True)
        ranked = []
        if model := embedding_search.kure_model():
            ranked, _, _ = kure_search.semantic_hits(catalog, rows, query, limit, model, scope)
        elif embedding_search.fusion():
            ranked = retrieval.lexical(rows, query, limit)
        # Preserve exact keyword matches even when an embedding is missing.
        hits = {}
        for row, score in [*words, *(ranked or [])]:
            if score > 0 and len(hits) < limit:
                hits.setdefault(row.evidence_id, (row, score))
        if hits:
            result["ocr_evidence"] = public_hits(hits.values(), scope)
            for entry, (row, _) in zip(result["ocr_evidence"], hits.values()):
                entry["text"], _ = search_excerpt(row, query, 180)
                entry["observation_kind"] = "ocr"
                entry["citation_url"] = citation_url(entry["evidence_id"], entry["version"], current=True)
            if result["status"] == "empty":
                result["status"] = "evidence_only"
            return (*dependencies, *(row for row, _ in hits.values()))
        return dependencies

    def _review_links(self, catalog, scope, rows, labels, versions, question, *, capture=False, tables=False,
                      whole_only=False):
        """Only existing rows get links. The final response and each click recheck access."""
        sources = self.app.source_ids()
        options = []
        originals = {}
        table = tables or review_candidates.table_question(question)
        for row in rows:
            current = versions.get(row.document_id, (None, False))[1]
            option = dict(document_id=row.document_id, source_id=sources.get(row.document_id),
                          evidence_id=row.evidence_id, version=row.version, locator=asdict(row.locator),
                          label=labels.get(row.document_id, ""), section=table_scope.heading(row.text),
                          citation_url=citation_url(row.evidence_id, row.version, current=current))
            if row.locator.kind in ("page", "slide") or (row.locator.kind == "section" and row.native and
                    (row.native.get("office_image_parts") or row.native.get("office_chart_sources"))):
                option["thumbnail_url"] = citation_url(row.evidence_id, row.version, "thumbnail", current=current)
                if capture or table or not row.text:
                    source = scope.source(catalog, row.evidence_id, include_original=row.version not in originals)
                    if not source or (source["document_id"], source["version"]) != (row.document_id, row.version):
                        continue
                    if row.version not in originals:
                        check_original(source["original"], row.version)
                        originals[row.version] = source["original"]
                    borrowed = source["number"] != row.locator.number
                    locations = []
                    # The start of an unreadable range could be a cover. Only an explicit visual
                    # request warrants cropping it. The full page remains available in both paths.
                    if capture or (table and not borrowed):
                        try:
                            locations = visual_capture.locate(originals[row.version], row, self.app.visual_index,
                                                              table=table, question=question)
                        except (ImportError, OSError, RuntimeError, ValueError, IndexError, ZeroDivisionError):
                            pass  # An uncertain boundary must not prevent opening the page.
                    if borrowed:
                        # The evidence ID authorizes the document, never text for this missing span.
                        number = row.locator.number
                        page = visual_capture.Location("page", display_number=number)
                        target = self.app.capture_links.links(row, current, page)
                        option.update(thumbnail_url=target["thumbnail_url"], citation_url=target["citation_url"],
                                      display_only=True)
                        locations = [replace(loc, display_number=number) for loc in locations]
                    if locations:
                        option["captures"] = [self.app.capture_links.links(row, current, place) for place in locations]
                if (table or whole_only) and row.locator.kind == "page":
                    # A detected rectangle can end mid-table. Keep the whole page as a
                    # separate, equally scoped selection even when crops are available.
                    option["table_review"] = True
                if current and (option.get("table_review") or not option.get("captures")):
                    page = visual_capture.Location("page", display_number=row.locator.number if option.get("display_only") else None)
                    option["capture_token"] = self.app.capture_links.token(row.evidence_id, row.version, True, page)
            else:
                option["excerpt"], option["excerpt_notice"] = search_excerpt(row, question, 120)
            options.append(option)
        return options

    def _unstored_visual_pages(self, catalog, scope, rows, text):
        """Mixed PDFs and decks can omit image-only pages from the text index.

        Extend an explicit location request within a small, authorized selection only.
        These ephemeral selectors never enter retrieval, quotes, or model history.
        """
        _, numbers = graph_reading.requested_locations(text)
        wanted = graph_reading.office_locations(text) | {("page", n) for n in numbers}
        if not wanted or len(wanted) > review_candidates.LIMIT:
            return []
        anchors = {}
        present = set()
        for row in rows:
            if row.locator.kind not in ("page", "slide"):
                continue
            anchors.setdefault(row.document_id, row)
            if len(anchors) > review_candidates.LIMIT:
                return []
            present.add((row.document_id, row.locator.number))
        extra = []
        for doc, row in anchors.items():
            missing = [n for kind, n in sorted(wanted) if n > 0 and kind == row.locator.kind
                       and (doc, n) not in present]
            if not missing:
                continue
            source = scope.source(catalog, row.evidence_id)
            if not source or (source["document_id"], source["version"]) != (doc, row.version):
                continue
            check_original(source["original"], row.version)
            extent = source_media.viewer_extent(catalog, doc, row.locator.kind, row.version, lambda: source["original"])
            extra.extend(replace(row, locator=replace(row.locator, number=n, printed_label=None),
                                 native=None, text="") for n in missing if n <= (extent or 0))
        return extra

    def _browse_visuals(self, catalog, scope, text, selected, earlier, labels, versions):
        """The user wants to see pages, without invoking a reader or consuming an image consent."""
        allowed = [visible_evidence(row) for row in scope.candidates(catalog, selected, empty=True)]
        allowed.extend(self._unstored_visual_pages(catalog, scope, allowed, text))
        model = embedding_search.kure_model()

        def semantic(rows, query):
            hits, _, _ = kure_search.semantic_hits(catalog, rows, query, 12, model, scope)
            return hits or ()

        prior = earlier[-1].question if earlier and re.search(r"관련|해당|같은|(?:^|\s)그\s", text) else ""
        rows = review_candidates.browse(text, allowed, semantic=semantic if model else None, prior=prior)
        links = self._review_links(catalog, scope, rows, labels, versions, text, capture=True)
        summary = ("확인할 자료를 선택하면 문서에서 해당 위치가 열립니다." if links
                   else "관련 자료를 찾지 못했습니다. 주제나 쪽 번호를 바꿔 보세요.")
        read = reading.Reading("candidates", summary=summary, written_by="program").public()
        read.update(served_documents=[], review_candidates=links)
        return {"status": "reading", "reading": read, "evidence": []}, tuple(rows)

    def _with_review_choices(self, catalog, scope, result, dependencies, text, plan, labels, versions):
        read = result["reading"]
        if read.get("clarification"):
            return dependencies
        pool = getattr(plan, "review_pool", ())
        if plan and plan.selected:
            pool = [row for row in pool if row.document_id in plan.selected]
        tables = getattr(plan, "review_tables", ())
        unverified = ()
        if plan and read.get("status") == "hold" and plan.selected:
            allowed = {r.evidence_id for r in dependencies if r.document_id in plan.selected}
            unverified = tuple(key for key in plan.review_unverified if key in allowed)
        if read.get("review_hint") == "aggregate_scope":
            tables = tuple(dict.fromkeys(q["evidence_id"] for q in read["quotes"] if q.get("evidence_id")))
        if tables:
            allowed = {r.evidence_id: r for r in dependencies if r.document_id in plan.selected}
            ordered = dict.fromkeys((*unverified, *tables))
            rows = [allowed[key] for key in ordered if key in allowed][:review_candidates.LIMIT]
        else:
            rows = review_candidates.alternatives(text, read, pool, dependencies, unverified=unverified)
        if not rows and review_candidates.table_question(text) and read.get("status") == "answer":
            # An answer from native text can coexist with the actual table for manual column checks.
            by_id = {row.evidence_id: row for row in dependencies}
            rows = [by_id[key] for key in dict.fromkeys(q.get("evidence_id") for q in read.get("quotes", ()))
                    if key in by_id][:review_candidates.LIMIT]
        optional = False
        if not rows and plan and plan.luna_assist and not read.get("checks"):
            rows = review_candidates.layout_choices(text, read, dependencies)
            optional = bool(rows)
        gaps = getattr(plan, "display_pages", ()) if read.get("status") in ("hold", "partial") else ()
        if gaps and not rows:
            # A text search may have no hits at all. Open the start of the requested range,
            # never a different page just because it contains a searchable footer.
            anchors = {r.document_id: r for r in dependencies if r.document_id in plan.selected}
            for doc, number in gaps:
                if anchor := anchors.pop(doc, None):
                    rows.append(replace(anchor, locator=replace(anchor.locator, number=number, printed_label=None),
                                        native=None, text=""))
                    if len(rows) == review_candidates.LIMIT:
                        break
        if rows:
            table_review = bool(tables) or any(check["kind"] in {"table_scope", "column_review"}
                                                for check in read.get("checks", ()))
            read["review_candidates"] = self._review_links(catalog, scope, rows, labels, versions, text,
                                                            tables=table_review, whole_only=optional)
            if optional and read["review_candidates"]:
                read["review_hint"] = "compare_layout"
            for page in read["review_candidates"]:
                if page["evidence_id"] in unverified:
                    page["unverified"] = True
            if gaps:
                # Sign a jump only for documents already present in the checked choices.
                # No image-only position is quoted or automatically sent to a model.
                by_doc = {page["document_id"]: page for page in reversed(read["review_candidates"])}
                for doc, number in sorted(gaps):
                    page = by_doc.get(doc)
                    if page is None or doc not in plan.selected:
                        continue
                    current = versions.get(doc, (None, False))[1]
                    place = visual_capture.Location("page", display_number=number)
                    link = self.app.capture_links.target(page["evidence_id"], page["version"], current, place)
                    page.setdefault("display_pages", []).append(dict(number=number, citation_url=link["citation_url"]))
            # Check all visible choices without treating them as pages sent to the model.
            seen = {row.evidence_id for row in dependencies}
            dependencies = (*dependencies, *(row for row in rows if row.evidence_id not in seen))
        if plan and (pool or plan.lexical_choices) and read.get("status") in {"answer", "partial", "hold"}:
            from .chat_harness import public_hits
            shown = {item.get("evidence_id") for field in ("quotes", "looked_sources", "review_candidates")
                     for item in read.get(field, ())}
            other = [(row, score) for row, score in plan.lexical_choices
                     if row.document_id in plan.selected and row.evidence_id not in shown]
            if other:
                result["lexical_evidence"] = public_hits(other, scope)
                shown.update(row.evidence_id for row, _ in other)
            related = review_candidates.related(read, pool, shown) if plan.selected else []
            if related:
                # These are links for the user, not citations, votes or input to the next model turn.
                result["related_evidence"] = public_hits([(row, None) for row in related], scope)
            if other or related:
                self.attach_citations(result)
                seen = {row.evidence_id for row in dependencies}
                added = [row for row, _ in other] + related
                dependencies = (*dependencies, *(row for row in added if row.evidence_id not in seen))
        return dependencies

    def edition_scope(self, scope, versions):
        # Existing API clients retain latest-only results. Never expand the authorized ID set or grade.
        if self.headers.get("X-Akasha-Editions") != "all":
            return scope
        previous = frozenset((doc, version) for doc, (version, current) in versions.items()
                             if not current and (scope.document_ids is None or doc in scope.document_ids))
        return replace(scope, previous_versions=previous) if previous else scope

    def opening(self, catalog, key):
        """Open a report at the first physical page or the first available section.
        The viewer then opens it like any citation, so the access and version checks are the citation's own."""
        found = self.app.registration(catalog, key) if self.app.visible_source(catalog, key) else None
        if found is None or found.get("status") != "ready":
            return self.denied()
        first = catalog.first_evidence(found["document_id"])
        if first is None:
            return self.json(404, {"status": "unavailable", "error": "position_unavailable"})
        evidence_id, kind, number, printed = first
        current = self.version_snapshot(catalog).get(found["document_id"]) == (found["version"], True)
        url = citation_url(evidence_id, found["version"], current=current)
        if kind in ("page", "slide") and number > 1:
            # The first stored text may follow the cover.
            number, printed = 1, None
            url = self.app.capture_links.target(evidence_id, found["version"], current,
                                                visual_capture.Location("page", display_number=1))["citation_url"]
        return self.json(200, {"status": "ready", "source_id": key, "document_id": found["document_id"],
                               "version": found["version"], "evidence_id": evidence_id,
                               "locator": {"kind": kind, "number": number, "printed_label": printed},
                               "citation_url": url})

    def chat_documents_allowed(self, catalog, keys, selected, model, *, allow_editions=False):
        versions = self.version_snapshot(catalog)
        scope = self.edition_scope(self.app.scope, versions) if allow_editions else self.app.scope
        for key in keys:
            item = self.app.sources.get(key)
            if (item is None or item.document_id not in selected or not self.reader_allowed(catalog, item, model)
                    or not scope.accepts_version(versions, item.document_id, item.sha)):
                return False
        return True

    def chosen_documents(self, catalog, chosen):
        """Document ids of the chosen approved-list ids, or None when one cannot be chosen.

        Only reports on this principal's approved list can be chosen; an unknown id and one the principal may not read
        get the same answer. The scope still decides what is read (current policy, revocation)."""
        items = [self.app.visible_source(catalog, key) if key in self.app.sources else None for key in chosen]
        if any(item is None for item in items):
            return None
        return frozenset(item.document_id for item in items)

    def version_snapshot(self, catalog):
        scope = self.app.scope
        return catalog.visible_versions(scope.identity, scope.collection, scope.document_ids)

    def research_filters(self, catalog):
        versions = self.version_snapshot(catalog)
        result = deterministic_query.filters(self.app.scope.candidates(catalog), versions, self.app.labels)
        if versions != self.version_snapshot(catalog):
            return self.json(409, {"status": "failed", "error": "source_state_changed"})
        return self.json(200, result)

    def research_navigation(self, catalog):
        body = self.body({"question", "documents", "library", "offset"})
        question = body.get("question")
        if not isinstance(question, str) or not question.strip() or len(question) > 2000:
            raise ValueError("Invalid navigation question")
        versions = self.version_snapshot(catalog)
        scope = self.edition_scope(self.app.scope, versions)
        selected = None
        if "documents" in body:
            if not valid_choice(body["documents"], self.app.capacity):
                raise ValueError("Invalid document selection")
            selected = self.chosen_documents(catalog, body["documents"])
            if selected is None:
                return self.denied()
        library = body.get("library", False)
        offset = body.get("offset", 0)
        if (type(library) is not bool or type(offset) is not int or offset < 0
                or (library and len(question) > 200)
                or ("offset" in body and (not library or not selected or len(selected) != 1))):
            raise ValueError("Invalid library search")
        allowed = [visible_evidence(row) for row in scope.candidates(catalog, selected)]
        scans = self.app.ocr.rows(catalog, scope, selected)
        scan_rows = {row.evidence_id: row for row in scans}
        labels = self.app.edition_labels(catalog, versions)
        if library:
            allowed.extend(scans)
            matches = library_search.search(allowed, question, labels, offset)
            pages = [row for row, _ in matches]
            cells = []
        else:
            report = navigation.analyze(allowed, question, labels)
            pages, cells = report.ranks["D"], report.cells
            if scans:
                seen = {row.evidence_id for row in pages}
                pages = [*pages, *(row for row, score in retrieval.lexical(scans, question, 5, bm25_only=True)
                                   if score > 0 and row.evidence_id not in seen)]
        dependencies = {row.evidence_id: row for row in pages}
        dependencies.update((row.evidence_id, row) for row, _ in cells)
        if versions != self.version_snapshot(catalog):
            return self.json(409, {"status": "failed", "error": "source_state_changed"})
        scope.require_current(catalog, dependencies.values())
        if any(not scope.accepts_version(versions, row.document_id, row.version) for row in dependencies.values()):
            return self.json(409, {"status": "failed", "error": "source_state_changed"})

        def reference(row, cell=None):
            return {"evidence_id": row.evidence_id, "document_id": row.document_id, "version": row.version,
                    **({"observation_kind": "ocr"} if scan_rows.get(row.evidence_id) is row else {}),
                    "locator": asdict(row.locator), "label": labels.get(row.document_id, row.document_id),
                    "citation_url": citation_url(row.evidence_id, row.version, observation=cell,
                                                 current=versions[row.document_id][1]),
                    **({"navigation_cell": cell} if cell is not None else {})}

        results = ([{**reference(row), **info} for row, info in matches] if library
                   else [reference(row) for row in pages])
        return self.json(200, {"status": "ready", "pages": results,
                               "cells": [reference(row, cell) for row, cell in cells]})

    def research_observations(self, catalog, query):
        kinds = {"page", "section", "slide", "sheet"} & query.keys()
        if (len(kinds) != 1 or "document_id" not in query
                or set(query) - (kinds | {"document_id", "offset"})
                or any(len(values) != 1 for values in query.values())):
            raise ValueError("Invalid observation discovery selector")
        kind, = kinds
        document = query["document_id"][0]
        number, offset = query[kind][0], query.get("offset", ["0"])[0]
        if (not re.fullmatch(r"doc-[0-9a-f]{64}", document)
                or not re.fullmatch(r"[1-9][0-9]{0,7}", number)
                or not re.fullmatch(r"[0-9]{1,8}", offset)):
            raise ValueError("Invalid observation discovery selector")
        versions = self.version_snapshot(catalog)
        version, current = versions.get(document, (None, False))
        if not current:
            return self.denied()
        scope = self.app.scope
        allowed = scope.candidates(catalog, {document})
        start = int(offset)
        cells = list(displayed_value.discover(allowed, document, int(number), kind))
        page = cells[start:start + 100]
        scope.require_current(catalog, {row.evidence_id: row for row, _ in page}.values())
        if versions.get(document) != self.version_snapshot(catalog).get(document):
            return self.json(409, {"status": "failed", "error": "source_state_changed"})
        options = []
        for _, cell in page:
            option = {key: cell[key] for key in ("source_cell_id", "table", "row", "column", "shape",
                                                  "series", "category", "row_label") if key in cell}
            options.append(option | {"column_header": cell["header"]})
        return self.json(200, {"status": "ready", "document_id": document, "version": version,
                               "kind": kind, "number": int(number), "locations": options,
                               "next_offset": start + 100 if len(cells) > start + 100 else None})

    def research_documents(self, catalog):
        """Documents for a "find documents about X" request without a model (design 2026-12-09 §6, the report search
        screen): the finder's ranking, its exclusions and notes, each document with its matched tags and two pages.

        Only authorized editions in the requester's scope are ranked (narrowed to `sources`, approved-list ids checked
        like the question route's report selector). Every page whose excerpt is returned goes through the version
        check: a document that changed or was withdrawn meanwhile turns the reply into 409 `source_state_changed`.
        Excerpts hide numbers that no cell or label binds, as the search tab's do."""
        body = self.body({"question", "sources", *FINDER_OPTIONS, *FINDER_EXCLUDES})
        question = body.get("question")
        if not isinstance(question, str) or len(question) > 4000 or not any(mark.isalnum() for mark in question):
            raise ValueError("Invalid question")
        years = {name: body.get(name) for name in ("year_from", "year_to")}
        options = {name: body.get(name) for name in FINDER_OPTIONS if name not in years}
        excludes = {name: body.get(name, []) for name in FINDER_EXCLUDES}
        if (any(value is not None and type(value) is not int for value in years.values())
                or any(value is not None and (not isinstance(value, str) or len(value) > MAX_CONDITION)
                       for value in options.values())
                or any(not isinstance(values, list) or any(not isinstance(value, str) or len(value) > MAX_CONDITION
                                                           for value in values) for values in excludes.values())):
            raise ValueError("Invalid finder conditions")
        # Past five values in one exclusion list Conditions raises ValueError: the common bad-request reply.
        conditions = finding.Conditions(question, **years, **options,
                                        **{name: tuple(values) for name, values in excludes.items()})
        chosen = body.get("sources")
        if chosen is not None and not valid_choice(chosen, self.app.capacity):
            raise ValueError("Invalid document selection")
        selected = None
        if chosen is not None:
            selected = self.chosen_documents(catalog, chosen)
            if selected is None:
                return self.denied()
        versions = self.version_snapshot(catalog)
        scope = self.edition_scope(self.app.scope, versions)
        tags, _ = self.app.content_tags(catalog)
        found = self.app.document_finder(catalog, tags, scope=scope)(conditions, selected)
        rows = {page.row.evidence_id: page.row for item in (*found.hits, *found.excluded) for page in item.pages}
        if versions != self.version_snapshot(catalog):
            return self.json(409, {"status": "failed", "error": "source_state_changed"})
        scope.require_current(catalog, rows.values())
        if any(not scope.accepts_version(versions, row.document_id, row.version) for row in rows.values()):
            return self.json(409, {"status": "failed", "error": "source_state_changed"})
        sources = self.app.source_ids()
        labels = self.app.edition_labels(catalog, versions)

        def page(item):
            row = item.row
            if self.app.guest:
                excerpt, notice = search_excerpt(row, question, finding.EXCERPT_CHARS)
            else:
                excerpt, notice = without_unbound_numbers(item.excerpt)
            entry = {"evidence_id": row.evidence_id, "version": row.version, "locator": asdict(row.locator),
                     "citation_url": citation_url(row.evidence_id, row.version), "excerpt": excerpt}
            return entry | ({"excerpt_notice": notice} if notice else {})

        def card(doc, pages, **fields):
            return {"document_id": doc, "source_id": sources.get(doc), "label": labels.get(doc, doc),
                    **fields, "tags": tag_names(tags.get(doc)), "pages": [page(item) for item in pages]}
        return self.json(200, {
            "status": "ready",
            "documents": [card(hit.document_id, hit.pages, matched=list(hit.matched),
                               **({"reason": "제목 일치" if hit.signals.get("title") else
                                   "본문 일치" if hit.signals["words"] else "태그 일치" if hit.matched else "의미 유사"}
                                  if self.app.guest else {})) for hit in found.hits],
            "excluded": [card(item.document_id, item.pages, names=list(item.names)) for item in found.excluded],
            # tag name -> documents excluded for it, counted before the cut to ten (`excluded` holds ten at most)
            "excluded_counts": {name: number for name, number in found.excluded_counts.items() if number},
            "removed": found.removed, "kept_untagged": found.kept_untagged,
            "doubtful": [{"document_id": doc, "names": list(names)} for doc, names in found.doubtful.items()],
            "unknown": list(found.unknown), "meaning": found.meaning})

    @staticmethod
    def attach_citations(result):
        for entry in (*result["evidence"], *result.get("lexical_evidence", ()), *result.get("related_evidence", ()),
                      *result.get("answer", {}).get("sources", ())):
            locator = entry["locator"]
            entry["citation_url"] = citation_url(entry["evidence_id"], entry["version"], cell=locator.get("cell"),
                                                 native=locator.get("native"), observation=locator.get("observation"))

    def report_extracts(self, catalog):
        """Guest extractive summaries. Never invoke a reader or change a question session."""
        body = self.body({"sources", "focus", "limit", "numeric"})
        keys, focus = body.get("sources"), body.get("focus", "")
        limit = body.get("limit", 3)
        numeric = body.get("numeric", False)
        if type(limit) is not int or not 1 <= limit <= 3 or type(numeric) is not bool:
            raise ValueError("Invalid extract options")
        if not valid_choice(keys) or len(keys) > 10 or not isinstance(focus, str) or len(focus) > 2000:
            raise ValueError("Invalid report selection or focus")
        versions = self.version_snapshot(catalog)
        selected = self.chosen_documents(catalog, keys)
        if selected is None:
            return self.denied()
        scope = self.edition_scope(self.app.scope, versions)
        labels = self.app.edition_labels(catalog, versions)
        grouped = {doc: [] for doc in selected}
        for row in scope.candidates(catalog, selected):
            grouped[row.document_id].append(row)
        model = embedding_search.kure_model()

        def sparse_rank(rows, text):
            hits, _, _ = kure_search.semantic_hits(catalog, rows, text, len(rows), model, scope)
            return hits

        documents = []
        for key in keys:
            source = self.app.sources.get(key)
            if source is None or source.document_id not in selected:
                return self.denied()
            doc = source.document_id
            pages = []
            for row, excerpt, notice in key_passages(grouped[doc], focus, limit=limit, numeric=numeric,
                                                     fusion=None if model else embedding_search.fusion(),
                                                     sparse_rank=sparse_rank if model else None):
                # Use the same display-safe text as the extract, including its number masking.
                context = reading.quote_context_fields(evidence_excerpt(row)[0], excerpt)
                pages.append({"evidence_id": row.evidence_id, "version": row.version,
                              "locator": asdict(row.locator), "excerpt": excerpt,
                              **context,
                              "citation_url": citation_url(row.evidence_id, row.version),
                              **({"excerpt_notice": notice} if notice else {})})
            documents.append({"source_id": key, "document_id": doc,
                              "label": labels.get(doc, doc), "pages": pages})
        scope.require_current(catalog, (row for rows in grouped.values() for row in rows))
        if versions != self.version_snapshot(catalog) or any(
                not scope.accepts_version(versions, row.document_id, row.version) for rows in grouped.values() for row in rows):
            return self.json(409, {"status": "failed", "error": "source_state_changed"})
        return self.json(200, {"status": "ready", "documents": documents})

    def decorate_reading(self, read, served, tags, *, question=None):
        """Links and ids the page needs on a reading answer: approved-list ids and chips of listed documents, checked
        citation and thumbnail links of quotes and looked pages, and every document the answer depends on."""
        # A document list (design 2026-12-09 §6): each listed or excluded document gets its approved-list id and
        # its chips; each page of a listed one the checked citation link. A listed document's pages were shown to
        # the model in this request and one stored page of each excluded document is kept with them (Shelf.depends),
        # so both are among `served` and go through the version check below.
        sources = self.app.source_ids()
        given = {row.evidence_id: row for row in served}
        for item in (*(read.get("documents") or ()), *(read.get("similar_documents") or ()), *(read.get("excluded") or ())):
            item["source_id"] = sources.get(item["document_id"])
            item["tags"] = tag_names(tags.get(item["document_id"]))
            for page in item.get("pages") or ():
                page["citation_url"] = citation_url(page["evidence_id"], page["version"])
                if question and (row := given.get(page["evidence_id"])) is not None:
                    page["excerpt"], notice = search_excerpt(row, question, finding.EXCERPT_CHARS)
                    if notice:
                        page["excerpt_notice"] = notice
        # Every document this answer depends on (2026-12-08): those whose text or picture the model was given,
        # those a find_documents call excluded (2026-12-09), and those behind the earlier summaries handed over with
        # the question (an answer may restate one). The page clears the answer when one of them is withdrawn; the
        # next follow-up drops the summary with them.
        read["served_documents"] = sorted({row.document_id for row in served} | set(read.get("carried") or ()))
        visual_sections = {row.evidence_id for row in served
                           if row.locator.kind == "section" and row.native
                           and (row.native.get("office_chart_sources") or row.native.get("office_image_parts"))}
        looked_ids = {item.get("evidence_id") for item in (read.get("looked_sources") or ())
                      if item.get("evidence_id")}
        for item in (*(read.get("quotes") or ()),
                     *(read.get("looked_sources") or ())):
            # Only entries tied to a stored row carry an evidence ID; opening one goes through
            # the citation endpoint, which checks access and version again.
            if item.get("evidence_id"):
                item["citation_url"] = citation_url(item["evidence_id"], item["version"])
                row = given.get(item["evidence_id"])
                # Verified tables/charts of a quoted page (R4), fetched through the same checked endpoint.
                item["has_artifacts"] = bool(row and row.native
                                             and (row.native.get("items") or row.native.get("pptx_artifacts")))
                kind = item["locator"]["kind"]
                if kind in ("page", "slide") or (kind == "section" and item["evidence_id"] in (visual_sections | looked_ids)):
                    item["thumbnail_url"] = citation_url(item["evidence_id"], item["version"], "thumbnail")
