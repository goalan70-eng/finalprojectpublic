"""Topic suggestions, manual assignments and vocabulary editing."""
from . import topic_discovery, topic_recommendations
from .events import Events
from .storage import EDITOR_TOPIC_PREFIX, TopicNameError, _clean_name, clean_topic_form
from .web_contract import UPLOAD_GRADE, InvalidTopic, SimilarTopic, citation_url


class TopicRoutes:
    def topic_update(self):
        if self.app.topic_luna and self.app.topic_luna.broker.uses_api:
            from .topic_api import describe
            return {"topic_revision": self.app.indexed_topic_revision, "tag_review": describe(self.app)}
        if self.app.auto_topics and self.app.topic_luna:
            return {"topic_revision": self.app.indexed_topic_revision,
                    "auto_topic_luna": self.app.topic_luna.require_all}
        if self.app.auto_topics or self.app.facets_with_topics:
            return {"topic_revision": self.app.indexed_topic_revision}
        return {}

    def document_topic_recommendations(self, catalog, key, query):
        app = self.app
        if not app.topic_recommendations or self.command not in ("GET", "POST") or query:
            return self.denied()
        item = app.visible_source(catalog, key)
        version = app.current_versions(catalog).get(item.document_id) if item else None
        if version is None or not app.own_upload(key):
            return self.denied()
        document = item.document_id

        def snapshot():
            vocabulary, _, profile = topic_recommendations.profile(app, catalog)
            cached = catalog.topic_recommendations(document, version, profile)
            if cached is None:
                return None
            assigned = catalog.topic_assignments(app.collection).get(document)
            fallback = item.axis_tags.get("topic", ())
            if app.auto_topics and assigned is None and "topic" not in item.axis_tags:
                indexed = catalog.indexed_topic(version, vocabulary.list_id)
                if indexed and (tag := vocabulary.resolve(indexed)):
                    fallback = (tag[0],)
            current = assigned if assigned is not None else fallback
            confirmed = {resolved[0] for tag in current if (resolved := vocabulary.resolve(tag))}
            review, priority = (app.topic_luna.status(document, cached.get("review_key"))
                                if app.topic_luna and app.external_allowed(catalog, item) else (None, ()))
            if assigned is None and version in app.restored_topic_holds:
                review = "blocked"
            if (not review and not current and assigned is None and app.topic_luna
                    and app.topic_luna.required(document) and not cached["partial"]
                    and (not app.topic_luna.approved(document, version) or catalog.document_grade(document) != 0
                         or not app.external_allowed(catalog, item))):
                review = "blocked"
            if (assigned is not None and review and not app.topic_luna.replacing(
                    document, version, catalog.topic_assignment_stamp(app.collection, document))):
                review, priority = None, ()
            rejected = app.topic_luna.rejected(document, cached["review_key"]) if review == "rejected" else None
            equivalents = (app.topic_luna.equivalents(document, cached["review_key"])
                           if review == "ranked" else ())
            suggestions = topic_recommendations.ranked_suggestions(
                app, catalog, document, cached, vocabulary, confirmed, priority, equivalents=equivalents)
            valid = []
            for suggestion in suggestions:
                proposal = suggestion.get("proposed_name")
                if proposal is not None:
                    if (not app.topic_discovery or not proposal
                            or topic_discovery.proposal_id(proposal) != suggestion["tag_id"]):
                        continue
                    tag = (suggestion["tag_id"], proposal)
                else:
                    tag = vocabulary.resolve(suggestion["tag_id"])
                if tag is None or tag[0] in confirmed:
                    continue
                form = suggestion.get("form")
                if rejected and topic_discovery.proposal_id(form or tag[1]) == rejected:
                    continue
                names = (tag[1],) if proposal else vocabulary.forms(tag[0])
                if form is not None and (not form or form not in suggestion["excerpt"]
                                         or all(topic_discovery.key(n) != topic_discovery.key(form) for n in names)):
                    continue
                evidence_id = suggestion["evidence_id"]
                source = app.scope.source(catalog, evidence_id, include_original=False)
                if (source is None or source["document_id"] != document or source["version"] != version
                        or source["kind"] != suggestion["kind"] or source["number"] != suggestion["number"]
                        or source["number"] < 1 or suggestion["excerpt"] not in source["text"]):
                    continue
                valid.append({"tag_id": tag[0], "name": tag[1], "excerpt": suggestion["excerpt"],
                              **({"discovered": True} if proposal is not None else {}),
                              **{k: suggestion[k] for k in ("alternatives", "choose_existing") if k in suggestion},
                              **({k: suggestion[k] for k in ("shared", "reused", "mentions", "form", "places")}
                                 if form else {}),
                              "evidence_id": evidence_id, "document_id": document, "version": version,
                              "locator": {field: source[field] for field in ("kind", "number", "printed_label")},
                              "citation_url": citation_url(evidence_id, version, current=True)})
            token = topic_recommendations.digest(
                [document, version, profile, cached["signature"], assigned, fallback, valid, review])
            return cached, assigned, fallback, len(current), token, valid, review

        state = snapshot()
        if self.command == "POST":
            body = self.body({"tag_id", "revision", "review", "existing_id", "remember_alias"})
            if "review" in body:
                if (not self.app.luna_review_available
                        or set(body) != {"review", "revision"} or body["review"] is not True
                        or not isinstance(body.get("revision"), str) or not app.topic_luna):
                    raise ValueError("Invalid topic review request")
                if (state and state[6] == "waiting" and state[4] == body["revision"]
                        and app.topic_luna.flush(document, state[0]["review_key"])):
                    return self.json(200, {"status": "pending"})
                return self.json(409, {"status": "failed", "error": "topic_recommendation_changed"})
            tag, revision = body.get("tag_id"), body.get("revision")
            existing = body.get("existing_id")
            remember = body.get("remember_alias", False)
            if type(remember) is not bool or (remember and (not existing or not app.guest)):
                raise ValueError("Invalid alias choice")
            if (not isinstance(tag, str) or not isinstance(revision, str)
                    or ("existing_id" in body and (not isinstance(existing, str) or not existing))):
                raise ValueError("Invalid topic recommendation")

            selected = next((s for s in state[5] if s["tag_id"] == tag), None) if state else None
            proposal = selected["name"] if selected and selected.get("discovered") and not existing else None

            def validate():
                actual = snapshot()
                if (app.current_versions(catalog).get(document) != version or actual is None
                        or actual[4] != revision or not selected or selected not in actual[5]):
                    return False
                if existing:
                    return any(option["tag_id"] == existing and (not remember or option["reason"] != "equivalent")
                               for option in selected.get("alternatives", ()))
                return not selected.get("choose_existing")

            if state and catalog.add_confirmed_topic(app.collection, document, existing or tag, previous=state[1],
                                                     proposed_name=proposal,
                                                     remember_alias=remember,
                                                     linked_form=selected["name"] if existing and selected else None,
                                                     fallback=state[2], editor=app.principal, validate=validate):
                if state[6] in ("waiting", "pending", "approved", "rejected", "unsure"):
                    app.topic_luna.grant(document, None)
                return self.json(200, {"status": "ready"})
            return self.json(409, {"status": "failed", "error": "topic_recommendation_changed"})

        if app.current_versions(catalog).get(document) != version:
            return self.denied()
        if state is None:
            app.background_index(document, refresh_topics=True)
            failed = self.server.accounts.topic_failed(self.guest_job_scope, document)
            return self.json(200, {"status": "unavailable" if failed else "pending", "suggestions": []})
        cached, assigned, fallback, count, token, valid, review = state
        primary = None
        replacing = (assigned is not None and app.topic_luna and app.topic_luna.replacing(
            document, version, catalog.topic_assignment_stamp(app.collection, document)))
        if app.auto_topics and (assigned is None or replacing) and "topic" not in item.axis_tags and not cached["partial"]:
            if fallback:
                primary = "applied"
            elif review in ("waiting", "pending"):
                primary = "review"
            else:
                primary = self.server.accounts.primary_status(self.guest_job_scope, document)
        return self.json(200, {"status": "partial" if cached["partial"] else "ready", "suggestions": valid,
                               **({"primary_status": primary} if primary else {}),
                               **({"topic_review": review} if review else {}),
                               **({"manual_preserved": True} if replacing else {}),
                               "can_confirm": count < topic_recommendations.MAX_SUGGESTIONS, "revision": token,
                               "indexed_pages": cached["pages"], "vector_pages": cached["vectors"]})

    def topic_edit(self, catalog, path):
        """Topic editing (design §8), for a server whose principal is on the editor list only. Bodies that do not
        parse or carry unknown fields get the common bad-request reply; values that break the topic rules get
        `invalid_topic`."""
        # 2026-12-09: anyone may list the topics they can choose, and the uploader may set their own file's topics.
        own = (len(path) == 3 and path[0] == "documents" and path[2] == "topics" and self.command == "POST"
               and self.app.own_upload(path[1]))
        if path == ["topics", "choices"] and self.command == "GET":
            return self.topic_choices(catalog)
        if path == ["topics", "matches"] and self.command == "POST" and self.app.topic_matcher:
            return self.topic_matches(catalog)
        alias_edit = (len(path) == 3 and path[0] == "topics" and path[2] == "aliases" and self.command == "POST"
                      and (self.app.topic_editor or (self.app.guest and self.app.topic_discovery)))
        setup = (path == ["topics", "setup"] and self.command == "POST"
                 and (self.app.topic_editor or (self.app.guest and self.app.identity.grade == UPLOAD_GRADE)))
        if not self.app.topic_editor and not own and not alias_edit and not setup:
            return self.denied()
        try:
            if setup:
                return self.topic_setup(catalog)
            if alias_edit:
                body = self.body({"name", "remove"})
                name = clean_topic_form(body.get("name"))
                remove = body.get("remove", False)
                vocabulary, allowed = self.app.choosable_topics(catalog)
                if path[1] not in vocabulary.editor or path[1] not in allowed:
                    return self.denied()
                if type(remove) is not bool or (not remove and
                        vocabulary.name_index(allowed).get(topic_discovery.key(name), set()) - {path[1]}):
                    raise InvalidTopic("Invalid topic alias")
                self.topic_event(["remove_alias" if remove else "add_alias"],
                    lambda meta: catalog.change_topic_alias(self.app.collection, path[1], name,
                                                            editor=self.app.principal, remove=remove),
                    topic_id=path[1])
                return self.json(200, {"status": "ready"})
            if path == ["topics"] and self.command == "GET":
                return self.topic_list(catalog)
            if path == ["topics"] and self.command == "POST":
                return self.topic_add(catalog)
            if len(path) == 2 and path[0] == "topics" and self.command == "POST":
                return self.topic_change(catalog, path[1])
            if len(path) == 3 and path[0] == "documents" and path[2] == "topics" and self.command == "POST":
                return self.document_topics(catalog, path[1])
        except SimilarTopic:
            return self.json(409, {"status": "failed", "error": "topic_choice_required"})
        except (TopicNameError, InvalidTopic):
            return self.json(400, {"status": "failed", "error": "invalid_topic"})
        return self.denied()

    def topic_matches(self, catalog):
        """Preview writable choices locally. No save, document analysis or external review."""
        names = self.body({"names"}).get("names")
        if not isinstance(names, list) or not 1 <= len(names) <= 6:
            raise ValueError("Invalid topic count")
        names = [clean_topic_form(name) for name in names]
        vocabulary, allowed = self.app.choosable_topics(catalog)
        choices = dict(sorted({vocabulary.resolve(tid) for tid in allowed}))
        by_key = vocabulary.name_index(allowed)
        matches, pending = [], []
        for i, name in enumerate(names):
            ident = topic_discovery.key(name)
            same = sorted(by_key.get(ident, ()))
            if same:
                matches.extend(dict(index=i, tag_id=tid, name=choices[tid], reason="equivalent") for tid in same)
            else:
                pending.append((i, name))
        for i, tid in self.app.similar_topics(vocabulary, pending).items():
            matches.append(dict(index=i, tag_id=tid, name=choices[tid], reason="similar"))
        return self.json(200, {"status": "ready", "matches": matches})

    def topic_event(self, actions, write, **ids):
        """Run one change and log it under `topic_edit`, one event per action: principal, ids and counts only."""
        events = Events(self.app.events)
        with events.stage("topic_edit") as meta:
            meta.update(action=actions[0], principal=self.app.principal, **ids)
            result = write(meta)
        for action in actions[1:]:
            events.emit("topic_edit", "ok", 0.0, dict(meta, action=action))
        return result

    def topic_list(self, catalog):
        """The topics an editor may work with: AI topics of the current list attached to a document this server may
        show (hidden ones marked), and every editor topic. Only editor-written descriptions are returned."""
        collection = self.app.collection
        current = catalog.current_topic_list(collection)
        list_id = current["list_id"] if current else None
        rows = catalog.editor_topics(collection)
        renamed = {row["from_topic_id"] for row in rows if list_id and row["from_list_id"] == list_id}
        hidden = catalog.hidden_ai_topics(collection, list_id) if list_id else set()
        seen = self.app.seen_ai_topics(catalog, list_id) if list_id else set()
        topics = [{"id": topic["id"], "name": topic["name"], "kind": "ai", "hidden": topic["id"] in hidden}
                  for topic in (current["topics"] if current else ()) if topic["id"] in seen - renamed]
        for row in rows:
            entry = {"id": row["topic_id"], "name": row["name"], "kind": "editor", "hidden": row["hidden"]}
            if row["description_source"] == "editor" and row["description"]:
                entry["description"] = row["description"]
            topics.append(entry)
        return self.json(200, {"status": "ready", "list_id": list_id, "topics": topics})

    def topic_choices(self, catalog):
        """Topic ids and shown names this requester may give a document (`App.choosable_topics`); no descriptions."""
        vocabulary, choosable = self.app.choosable_topics(catalog)
        found = {}
        for topic in choosable:
            shown = vocabulary.resolve(topic)
            if shown is not None:
                found.setdefault(shown[0], shown[1])
        order = [*vocabulary.ai, *vocabulary.editor]
        topics = [{"id": topic, "name": found[topic],
                   **({"aliases": vocabulary.synonyms.get(topic, [])} if topic in vocabulary.editor
                      and (self.app.topic_editor or (self.app.guest and self.app.topic_discovery)) else {})}
                  for topic in order if topic in found]
        return self.json(200, {"status": "ready", "topics": topics})

    def check_ai_name(self, catalog, name, except_id=None):
        vocabulary, allowed = self.app.choosable_topics(catalog)
        if any(tid != except_id and tid in allowed and topic_discovery.key(label) == topic_discovery.key(name)
               for tid, label in vocabulary.ai.items()):
            raise InvalidTopic("Existing AI topic")

    def topic_setup(self, catalog):
        """Register vocabulary only. An empty list dismisses onboarding for this session."""
        names = self.body({"names"}).get("names")
        if not isinstance(names, list) or len(names) > 100:
            raise InvalidTopic("Expected topic names")
        cleaned = [_clean_name(name) for name in names]
        if cleaned:
            def resolve():
                vocabulary, allowed = self.app.choosable_topics(catalog)
                known = vocabulary.name_index(allowed)
                unique = {}
                for name in cleaned:
                    key = topic_discovery.key(name)
                    if not key:
                        raise InvalidTopic("Invalid topic name")
                    if key not in known:
                        unique.setdefault(key, (None, name))
                return list(unique.values())

            def write(meta):
                ids = catalog.choose_editor_topics(self.app.collection, resolve, editor=self.app.principal)
                meta["count"] = len(ids)

            self.topic_event(["setup"], write)
        self.session.topic_setup_done = True
        return self.json(200, {"status": "ready"})

    def topic_add(self, catalog):
        body = self.body({"name", "description"})
        name, description = body.get("name"), body.get("description")
        if not isinstance(name, str) or ("description" in body and not isinstance(description, str)):
            raise InvalidTopic("Invalid topic")
        self.check_ai_name(catalog, name)

        def write(meta):
            meta["topic_id"] = catalog.add_editor_topic(self.app.collection, name, description,
                                                        editor=self.app.principal)
            return meta["topic_id"]
        return self.json(200, {"status": "ready", "id": self.topic_event(["add"], write)})

    def topic_change(self, catalog, topic_id):
        """Rename, describe, hide or show again one topic. An AI topic is changed only while it is in the current list
        and attached to a document this server may show; otherwise it is answered like an unknown topic."""
        body = self.body({"name", "description", "hidden"})
        name, description, hidden = body.get("name"), body.get("description"), body.get("hidden")
        if (not body or ("name" in body and not isinstance(name, str))
                or ("description" in body and not isinstance(description, str))
                or ("hidden" in body and type(hidden) is not bool)):
            raise InvalidTopic("Invalid topic change")
        actions = [action for key, action in (("name", "rename"), ("description", "describe"),
                                              ("hidden", "hide" if hidden else "unhide")) if key in body]
        collection, editor = self.app.collection, self.app.principal
        if name is not None:
            self.check_ai_name(catalog, name, topic_id)
        if topic_id.startswith(EDITOR_TOPIC_PREFIX):
            if all(row["topic_id"] != topic_id for row in catalog.editor_topics(collection)):
                return self.denied()
            found = self.topic_event(actions, lambda meta: catalog.update_editor_topic(
                collection, topic_id, editor=editor, name=name, description=description, hidden=hidden),
                topic_id=topic_id)
            return self.json(200, {"status": "ready", "id": topic_id}) if found else self.denied()
        current = catalog.current_topic_list(collection)
        listed = {topic["id"]: topic for topic in current["topics"]} if current else {}
        if topic_id not in listed or topic_id not in self.app.seen_ai_topics(catalog, current["list_id"]):
            return self.denied()
        if "description" in body:
            raise InvalidTopic("AI topic descriptions are not edited")
        list_id = current["list_id"]

        def write(meta):
            result = topic_id
            if name is not None:
                result = catalog.rename_ai_topic(collection, list_id, topic_id, name, editor=editor,
                                                 ai_description=listed[topic_id].get("description") or "")
                meta["editor_topic_id"] = result   # the audit log links the AI id to the editor topic named for it
            if hidden is not None:
                catalog.set_ai_topic_hidden(collection, list_id, topic_id, hidden, editor=editor)
            return result
        return self.json(200, {"status": "ready", "id": self.topic_event(actions, write, topic_id=topic_id)})

    def document_topics(self, catalog, key):
        """An editor's topics for one document of this server's scope (approved-list id), or back to automatic.
        AI topic ids count only when attached to a document this server may show, as in `GET topics`."""
        body = self.body({"topics", "names", "automatic", "separate", "review", "connection"})
        item = self.app.visible_source(catalog, key)
        if item is None or item.document_id not in self.app.current_versions(catalog):
            return self.denied()
        collection, editor, doc = self.app.collection, self.app.principal, item.document_id
        if body.get("automatic") is True and set(body) <= {"automatic", "review", "connection"}:
            reviewer = self.app.topic_luna if self.app.auto_topics else None
            review = body.get("review", False)
            if "review" in body and (review is not True or not reviewer or not self.app.own_upload(key)
                                     or not self.app.luna_review_available or not reviewer.accepts(body.get("connection"))
                                     or catalog.document_grade(doc) != 0 or not self.app.external_allowed(catalog, item)):
                return self.denied(403)
            if reviewer and (review or reviewer.require_all):
                if not review:
                    return self.denied(403)
                def request_review(meta):
                    reviewer.grant(doc, item.sha, required=True, renew=True, connection_id=body.get("connection"),
                                   replacing=catalog.topic_assignment_stamp(collection, doc))
                    if catalog.clear_indexed_topic(item.sha):
                        self.app.indexed_topic_revision += 1

                self.topic_event(["automatic_review"], request_review, document_id=doc)
            else:
                if reviewer:
                    reviewer.grant(doc, None)
                self.app.restored_topic_holds.discard(item.sha)
                self.topic_event(["automatic"], lambda meta: catalog.set_topic_assignment(collection, doc, None,
                                                                                          editor=editor), document_id=doc)
            if self.app.auto_topics and self.app.background_index:
                self.app.background_index(doc, refresh_topics=True)
            return self.json(200, {"status": "ready"})
        if "automatic" in body or "review" in body or "topics" not in body:
            raise InvalidTopic("Invalid topic choice")
        # "names" (2026-12-09): topics written by the person; a new name becomes a new editor topic.
        topics = self.app.decide_topics(catalog, body["topics"], body.get("names", []), separate=body.get("separate"))
        self.topic_event(["assign"], lambda meta: catalog.set_topic_assignment(collection, doc, topics, editor=editor),
                         document_id=doc, count=len(topics))
        if self.app.auto_topics and self.app.topic_luna:
            self.app.topic_luna.grant(doc, None)
        # The ids are returned only when names were written: then some may be new to the caller.
        return self.json(200, {"status": "ready", "topics": topics} if body.get("names") else {"status": "ready"})
