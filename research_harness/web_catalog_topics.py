"""Workspace tagging, topic choices, and document finder configuration."""

from types import SimpleNamespace

from . import document_finder as finding
from . import embedding_search, kure_search, reading, topic_discovery, topic_recommendations
from .authorization import AccessScope
from .events import Events
from .storage import Catalog, _clean_name, clean_topic_form
from .topic_vocabulary import load_vocabulary
from .web_contract import InvalidTopic, SimilarTopic


def tag_names(axes):
    """Content tags by axis as the names shown on chips: axis -> [name, ...], empty axes left out."""
    return {axis: [entry["name"] for entry in entries] for axis, entries in (axes or {}).items() if entries}


class CatalogTopics:
    def tagging_model(self):
        """The attached model when it may tag at registration: an outside one only while the token budget lasts."""
        model = self.reader_model
        if not getattr(model, "supports_tools", True):
            return None
        if model is not None and getattr(model, "external", True) is not False and self.reader_budget.exhausted():
            return None
        return model

    def auto_tag(self, document_id, key, catalog=None) -> dict:
        """Tag one document just registered (lead decision 2026-12-09: "자료 유형과 주제 다 ai연동 중에 보고서 등록 시
        자동으로 태그가 붙여지도록"). With `catalog` (during the registration): rule tags only. Without it (a background
        thread): rule tags and, with a model attached, the document type and topics from the collection's current
        topic list (no list is made here; without one only the document type). An outside model is given the document
        while the token budget is not used up; its usage counts against that budget. Never raises: the registration stands and the `tag` command can tag later."""
        model = None if catalog is not None else self.tagging_model()
        external = model is not None and getattr(model, "external", True) is not False
        item = self.sources.get(key)
        if item is None:
            return {"status": "skipped"}
        from .tagger import run_tagging

        def tag(kept):
            def respond(*args):
                # A retry can happen after another tab changes the threshold or document grade.
                if self.reader_model is not model or not self.external_allowed(kept, item):
                    raise reading.ModelError("external_sharing_not_allowed")
                return model.respond(*args)

            driver = SimpleNamespace(name=model.name, respond=respond) if external else model
            return run_tagging(kept, {key: item}, AccessScope(self.identity, self.collection, frozenset({document_id})),
                               model=driver, make_list=False, external_block=self.external_block,
                               events=Events(self.events))
        try:
            if catalog is not None:
                result = tag(catalog)
            else:
                with Catalog(self.db) as kept:
                    result = tag(kept)
        except Exception as error:  # noqa: BLE001 - tags are hints; the document is registered either way
            Events(self.events).emit("auto_tag", "failed", 0.0, {"error": type(error).__name__})
            return {"status": "failed", "error": type(error).__name__}
        if external:
            self.reader_budget.add(result["usage"])
        return dict(result, status="ready")

    def document_finder(self, catalog, tags=None, *, scope=None):
        """The document finder over this server's scope (design 2026-12-09 §6): (conditions, document ids or None) ->
        document_finder.Found.

        Rows come from `scope.candidates`: current versions the scope may read, narrowed to the given documents (a
        chatbot shelf or the selected reports). Tags are
        `content_tags` (read at the first call unless given). Use the same KURE preference as the reader.
        Events contain counts and backend state only."""
        access = scope or self.scope

        def find(conditions, document_ids=None):
            nonlocal tags
            with Events(self.events).stage("document_finder") as meta:
                if tags is None:
                    tags = self.content_tags(catalog)[0]
                model = embedding_search.kure_model()

                def sparse_rank(rows, text):
                    hits, reason, partial = kure_search.semantic_hits(catalog, rows, text, len(rows), model, access)
                    if hits is None:
                        meta.update(mode="bm25", fallback=reason or "index_incomplete")
                    else:
                        meta.update(mode="kure_partial" if partial and partial.missing else "kure_e")
                    return hits

                found = finding.rank(access.candidates(catalog, document_ids), tags, conditions,
                                     fusion=None if model else embedding_search.fusion(), sparse_rank=sparse_rank if model else None,
                                     confirmed_topics=self.topic_recommendations,
                                     labels=self.labels if self.guest else None,
                                     topic_key=topic_discovery.key if self.topic_discovery else None,
                                     topic_aliases=catalog.topic_aliases(self.collection),
                                     local_forms=catalog.local_topic_forms,
                                     content_exclude=True)
                meta.update(documents=len(found.hits), excluded=len(found.excluded), removed=found.removed,
                            kept_untagged=found.kept_untagged, unknown=len(found.unknown), meaning=found.meaning)
            return found
        return find

    def seen_ai_topics(self, catalog, list_id):
        """AI topic ids of the collection's current list attached to a document this server may show: stored AI tags of
        its current version, or an editor's choice for it. Only these AI names may reach the requester (design §6)."""
        versions = self.current_versions(catalog)
        seen = {row.value for rows in catalog.tags_for(versions.values()).values() for row in rows
                if row.axis == "topic" and row.source == "ai" and row.list_id == list_id}
        assigned = catalog.topic_assignments(self.collection)
        return seen | {topic for doc in versions for topic in assigned.get(doc, ())}

    def choosable_topics(self, catalog):
        """(vocabulary, ids a person may give a document): shown editor topics, and AI topics of the current list (or
        the renamed AI ids standing for editor topics) attached to a document this server may show."""
        vocabulary = load_vocabulary(catalog, self.collection)
        seen = self.seen_ai_topics(catalog, vocabulary.list_id) if vocabulary.list_id else set()
        if self.topic_recommendations:
            # The inherited collection list is public configuration inside this guest workspace.
            seen |= set(vocabulary.ai) | set(vocabulary.alias)
        return vocabulary, set(vocabulary.editor) | ((set(vocabulary.ai) | set(vocabulary.alias)) & seen)

    def similar_topics(self, vocabulary, names, *, cached_only=False):
        if not self.topic_matcher or not names:
            return {}
        matched = {}
        targets = [(tid, form) for tid in sorted(vocabulary.editor) for form in vocabulary.forms(tid)]
        for i, tid in self.topic_matcher.compare(names, targets, cached_only=cached_only):
            matched.setdefault(i, tid)
        return matched

    def decide_topics(self, catalog, ids, names, *, preview=False, separate=None) -> list[str]:
        """Resolve written names like recommendations. Ambiguous legacy names require an explicit ID."""
        if (not isinstance(ids, list) or not isinstance(names, list) or len(ids) > 3 or len(names) > 6
                or any(not isinstance(value, str) for value in [*ids, *names]) or len(set(ids)) != len(ids)):
            raise InvalidTopic("Invalid topic choice")
        cleaned = [clean_topic_form(name) for name in names]
        separate = [] if separate is None else separate
        if (not isinstance(separate, list) or len(separate) > len(names)
                or any(not isinstance(item, dict) or set(item) != {"name", "tag_id"}
                       or item["name"] not in cleaned or not isinstance(item["tag_id"], str) for item in separate)):
            raise InvalidTopic("Invalid topic decision")

        def resolve():
            vocabulary, choosable = self.choosable_topics(catalog)
            if not set(ids) <= choosable:
                raise InvalidTopic("Topic not choosable")
            by_key = vocabulary.name_index(choosable)
            chosen = {}
            for topic in ids:
                ident = topic_discovery.key(vocabulary.resolve(topic)[1])
                if ident in chosen:
                    raise InvalidTopic("Topic choices repeat")
                chosen[ident] = (topic, None)
            for name in cleaned:
                ident = topic_discovery.key(name)
                if ident in chosen:
                    continue
                matches = by_key.get(ident, set())
                if len(matches) > 1:
                    raise InvalidTopic("Choose an existing topic ID")
                existing = next(iter(matches), None)
                if existing is not None:
                    primary = topic_discovery.key(vocabulary.resolve(existing)[1])
                    chosen.setdefault(primary, (existing, None))
                else:
                    name = _clean_name(topic_discovery.display_name(name))
                    chosen[ident] = (None, name)
            if len(chosen) > topic_recommendations.MAX_SUGGESTIONS:
                raise InvalidTopic("Too many distinct topics")
            new = [(i, name) for i, (tid, name) in enumerate(chosen.values()) if not tid]
            matches = self.similar_topics(vocabulary, new, cached_only=catalog.db.in_transaction)
            for i, name in new:
                if i in matches and {"name": name, "tag_id": matches[i]} not in separate:
                    raise SimilarTopic("Choose an existing tag or explicitly keep a separate one")
            return list(chosen.values())

        if preview or not cleaned:
            return [tid for tid, _ in resolve() if tid is not None]
        if self.topic_matcher:
            resolve()  # Never call the encoder while holding a SQLite write lock.
        return catalog.choose_editor_topics(self.collection, resolve, editor=self.principal)
