"""Dispatch authenticated API requests under the workspace's current search preference."""

from . import azure_openai, effort_settings, embedding_control, embedding_search, guest_connections, web_readers
from .authorization import GRADE_NAMES, GRADES
from .web_contract import UPLOAD_GRADE
from .web_embeddings import search_status


class WorkspaceRoutes:
    def full_ocr(self, catalog):
        body = self.body({"source_id", "version", "action", "job_id"})
        key, action = body.get("source_id"), body.get("action")
        if (not isinstance(key, str) or not isinstance(body.get("version"), str)
                or action not in ("preview", "start", "cancel")
                or (action == "cancel" and not isinstance(body.get("job_id"), str))):
            raise ValueError("Invalid OCR request")
        app = self.app
        item = app.visible_source(catalog, key)
        if (not item or item.format != "pdf" or item.sha != body["version"]
                or app.current_versions(catalog).get(item.document_id) != item.sha):
            return self.denied()
        info = app.ocr.request_full(catalog, key, item, action, body.get("job_id"))
        if isinstance(info, str):
            return self.json(409, {"status": "failed", "error": info})
        versions = app.current_versions(catalog)
        if versions.get(item.document_id) != item.sha:
            return self.denied()
        return self.json(200, {"status": "ready", "ocr": app.ocr.status(versions), **info})

    def active_reader(self, app=None):
        app = self.app if app is None else app
        if app.guest:
            if app.guest_reader_detached:
                return None
            return app.guest_reader_override or self.server.guest_chat
        return app.reader_model

    def budget_for(self, model):
        if getattr(model, "external", True) is False:
            return None
        return self.server.guest_chat_budget if self.app.guest else self.app.reader_budget

    def switch_guest_reader(self):
        body = self.body({"provider", "model", "key", "save_demo", "company"} | azure_openai.FIELDS)
        code, response = guest_connections.change(self.server, self.app, self.question_session, body)
        if "guest_connection" in response:
            response["visual_read"] = self.visual_read_ready()[0]
        return self.json(code, response)

    def external_policy(self):
        return {"block_from": GRADES[self.app.external_block],
                "local": getattr(self.active_reader(), "external", True) is False,
                "editable": self.workspace_app is None or self.app.identity.grade == UPLOAD_GRADE}

    def api(self, catalog, path, query):
        with embedding_search.preference(embedding_search.enabled() and not self.app.no_embeddings
                                         and self.app.embedding_search_enabled):
            return self.workspace_api(catalog, path, query)

    def workspace_api(self, catalog, path, query):
        self.reader_epoch = self.app.reader_epoch
        if self.workspace_app is not None:
            # A temporary guest can narrow and restore access to their own uploads.
            # Directory-managed accounts must keep the grade assigned by the server.
            if path == ["identity", "grade"] and not self.app.guest:
                return self.denied(403)
            if path[0] == "workspace":
                return self.backup_contract(path)
        if path == ["session", "shortcut-hint"] and self.command == "POST":
            if query:
                raise ValueError("Shortcut hint belongs to the current session")
            self.body(set())
            # Two windows can finish onboarding together. Only one shows the hint.
            with self.app.lock:
                show = not self.session.shortcut_hint_shown
                self.session.shortcut_hint_shown = True
            return self.json(200, {"status": "ready", "show": show})
        if path == ["embeddings"] and self.command in ("GET", "POST"):
            if query:
                raise ValueError("Embedding choice belongs to this workspace")
            if self.command == "GET":
                return self.embedding_settings(catalog)
            return self.configure_embeddings(catalog)
        self.app.forget_withdrawn_uploads()
        self.app.notice_withdrawals(catalog)
        if path == ["ocr", "full"] and not query:
            if self.command == "POST":
                return self.full_ocr(catalog)
            return self.json(200, {"status": "ready", "ocr": self.app.ocr.status(self.app.current_versions(catalog))})
        if path == ["ocr"] and self.command in ("GET", "POST"):
            if query:
                raise ValueError("Unexpected query")
            if self.command == "POST":
                enabled = self.body({"enabled"}).get("enabled")
                if type(enabled) is not bool:
                    raise ValueError("Expected an OCR switch")
                self.app.ocr.configure(enabled)
            self.app.ocr.schedule(catalog)
            return self.json(200, {"status": "ready", **self.app.ocr.status(self.app.current_versions(catalog))})
        if path[0] == "feedback":
            from .web_feedback import feedback_route
            return feedback_route(self, catalog, path, query)
        if path == ["topics", "auto-review"] and self.command == "POST":
            reviewer = self.app.topic_luna
            if not self.guest_job_scope or not self.app.auto_topics or not reviewer or query:
                return self.denied()
            body = self.body({"enabled", "connection"})
            enabled = body.get("enabled")
            if type(enabled) is not bool:
                raise ValueError("Expected a boolean review setting")
            with self.app.lock:
                if enabled and (not self.app.luna_review_available or not reviewer.accepts(body.get("connection"))):
                    return self.denied(403)
                reviewer.require_all = enabled
            if reviewer.broker.uses_api:
                from .topic_api import describe
                return self.json(200, {"status": "ready", "tag_review": describe(self.app)})
            return self.json(200, {"status": "ready", "auto_topic_luna": enabled})
        if path == ["source-state"] and self.command == "GET":
            snapshot = self.version_snapshot(catalog)
            settings = embedding_control.choice(self.app)
            settings["ocr"] = self.app.ocr.status({doc: ver for doc, (ver, current) in snapshot.items() if current})
            marks = self.app.upload_editions(catalog, snapshot)
            editions = {item.document_id: marks[key] for key, item in self.app.sources.items() if key in marks}
            return self.json(200, {"status": "ready", **self.topic_update(), **settings, "versions": [
                {"document_id": document_id, "version": version, "current": current,
                 **({"searchable": True} if not current else {}),
                 **({"edition": editions[document_id]} if document_id in editions else {})}
                for document_id, (version, current) in snapshot.items()]})
        if path == ["approved-documents"] and self.command == "GET":
            update = self.topic_update()
            # auto_tags: the tags of each listed document's current version, by axis (a person's axis tags included,
            # source "manual"); the free `tags` stay as they were. No topic description is returned.
            tags, _ = self.app.content_tags(catalog)
            documents = []
            versions = self.version_snapshot(catalog)
            editions = self.app.upload_editions(catalog, versions)
            for key in self.app.sources:
                if (item := self.app.visible_source(catalog, key)) is not None:
                    entry = item.listing()
                    if item.format == "pdf" and versions.get(item.document_id) == (item.sha, True):
                        self.app.ocr.enqueue(item.document_id, item.sha)
                    if key in editions:
                        entry["edition"] = editions[key]
                    elif versions.get(item.document_id) == (item.sha, False):
                        entry["edition"] = "이전 판본"
                    if item.grade:
                        entry["access_grade"] = GRADES[item.grade]
                    if tags.get(item.document_id):
                        entry["auto_tags"] = tags[item.document_id]
                    if self.app.own_upload(key):
                        entry["own"] = True     # this principal uploaded it and may set its topics (2026-12-09)
                    documents.append(entry)
            return self.json(200,{"status":"ready","documents":documents, **update,
                # "open": any PDF, PPTX or DOCX may be uploaded (--upload-dir); "approved": only listed bytes.
                "uploads": "open" if self.app.upload_dir is not None else "approved"})
        if path == ["identity", "grade"] and self.command == "POST":
            grade = self.body({"grade"}).get("grade")
            if grade not in GRADES:
                raise ValueError("Invalid grade")
            self.app.set_grade(grade)
            self.app.ocr.schedule(catalog, refresh=True)
            return self.json(200, {"status": "ready", "grade": grade})
        if path == ["identity", "external-grade"] and self.command == "POST":
            grade = self.body({"block_from"}).get("block_from")
            if grade not in GRADES:
                raise ValueError("Invalid external grade")
            with self.app.lock:
                policy = self.external_policy()
                if not policy["editable"]:
                    return self.denied(403)
                if policy["local"]:
                    return self.json(409, {"status": "denied", "error": "local_reader_active"})
                self.app.set_external_block(grade)
                policy = self.external_policy()
            return self.json(200, {"status": "ready", "external_policy": policy})
        if path == ["identity"] and self.command == "GET":
            # Who this server answers for, for the page header: the principal and, in the simulated organization, its
            # own role, part and other values. Nothing about other principals or about any document's policy.
            attributes = {}
            for selector in sorted(self.app.identity.attributes):
                kind, _, name = selector.partition(":")
                attributes.setdefault(kind, []).append(name)
            # can_edit_topics only shows or hides the page's editing controls; every topic route checks it again.
            return self.json(200, {"status": "ready", "principal": self.app.principal, "simulated": self.app.simulated,
                                   "attributes": attributes, "can_edit_topics": self.app.topic_editor,
                                   "authenticated": self.workspace_app is not None and not self.app.guest,
                                   "guest": self.app.guest,
                                   "external_policy": self.external_policy(),
                                   "visual_read": self.visual_read_ready()[0],
                                   "grade": GRADES[self.app.identity.grade], "grades": [{"id": grade, "name": GRADE_NAMES[grade]} for grade in GRADES]})
        if path == ["reader-effort"] and self.command == "POST":
            if query:
                raise ValueError("Unexpected query")
            body = self.body({"key", "part", "level", "reset"})
            with self.app.lock:
                response = effort_settings.change(self.app, self.active_reader(), body)
            return self.json(*response)
        if path == ["reader-status"] and self.command == "GET":
            # Whether questions can use the reading path, and whether it sends text out: the page names the tab and
            # tells the user before they ask. No key, address or setting beyond the model's name.
            model = self.active_reader()
            return self.json(200, {"status": "ready", "attached": model is not None,
                                   "reasoning": effort_settings.profile(self.app, model),
                                   "chat_available": model is not None and getattr(model, "supports_tools", True),
                                   # Whether the attached model sends text outside this machine: yes unless the driver
                                   # says it is local, as chat_harness.scoped_reading treats it (a driver without the
                                   # attribute was reported as local; 2026-12-08). Says nothing about which reports.
                                   "external": model is not None and getattr(model, "external", True) is not False,
                                   "model": getattr(model, "name", None) if model is not None else None})
        if path == ["guest-ollama"] and self.command == "GET":
            if not self.app.guest or "ollama" not in self.server.guest_chat_choices or query:
                return self.denied()
            return self.json(200, {"status": "ready", **web_readers.local_options(self.app.ollama_port)})
        if path == ["reader-options"] and self.command == "GET":
            return self.json(200, self.app.reader_options())
        if path == ["reader"] and self.command == "POST":
            if query:
                raise ValueError("Unexpected reader query")
            if self.app.guest and self.server.guest_chat_choices:
                return self.switch_guest_reader()
            return self.json(*self.app.connect_reader(self.body({"provider", "key", "model"} | azure_openai.FIELDS)))
        if path == ["search-status"] and self.command == "GET":
            return self.json(200, {"status": "ready", "search": search_status(self.app, catalog)})
        if path == ["registrations"] and self.command == "POST":
            key = self.body({"source_id"}).get("source_id")
            if not isinstance(key,str):
                raise ValueError("Invalid source")
            return self.finish_registration(catalog, key, retry=True) if self.app.visible_source(catalog,key) else self.denied()
        if path == ["uploads"] and self.command == "POST":
            return self.upload(catalog)
        if (len(path) == 3 and path[0] == "registrations" and path[2] == "dismiss-failed"
                and self.command == "POST"):
            if self.body({"confirm"}).get("confirm") is not True:
                raise ValueError("Missing failure dismissal confirmation")
            if not self.app.discard_failed_upload(catalog, path[1]):
                return self.denied()
            return self.json(200, {"status": "ready", "removed": 1})
        if path == ["registrations"] and self.command == "GET":
            # Every source this principal may see, with its registration, in one reply: the question screen reads
            # them all when it opens, and one request per source was 236 requests per page on the trial catalog.
            # The same visibility as approved-documents and the one-source read below; no other source is named.
            # A source that left the view between the two reads (the grade was lowered) is left out; the reply then
            # becomes the grade change (Handler.reply).
            found = [(key, self.app.registration(catalog,key)) for key in self.app.sources
                     if self.app.visible_source(catalog,key) is not None]
            return self.json(200,{"status":"ready","registrations":[
                dict(row,source_id=key) for key, row in found if row is not None]})
        if len(path) == 3 and path[0] == "registrations" and path[2] == "opening" and self.command == "GET":
            return self.opening(catalog, path[1])
        if len(path) == 2 and path[0] == "registrations" and self.command == "GET":
            found = self.app.registration(catalog,path[1]) if self.app.visible_source(catalog,path[1]) else None
            return self.denied() if found is None else self.json(200,found)
        if path == ["research", "visual-read", "preview"] and self.command == "POST":
            return self.visual_read_preview(catalog)
        if path == ["research", "visual-read", "discard"] and self.command == "POST":
            return self.discard_visual_preview()
        if path == ["research", "visual-index"] and self.command == "POST" and self.app.visual_index is not None:
            return self.visual_evidence(catalog)
        if path[:2] == ["research","visual-layout"] and self.app.visual_layout is not None:
            if len(path)==2 and self.command=="POST":
                return self.start_visual_layout(catalog)
            if len(path)==3 and self.command=="GET":
                state = self.app.visual_layout.lookup(catalog,path[2],self.session)
                return self.json(200,state) if state is not None else self.denied()
            if len(path)==4 and self.command=="POST" and path[3] in ("cancel","retry"):
                self.body(set())
                state = self.app.visual_layout.control(catalog,path[2],self.session,path[3])
                return self.json(*state) if state is not None else self.denied()
        if path == ["questions"] and self.command == "POST":
            return self.question(catalog)
        if path == ["research", "filters"] and self.command == "GET":
            return self.research_filters(catalog)
        if path == ["research", "navigation"] and self.command == "POST":
            return self.research_navigation(catalog)
        if path == ["research", "observations"] and self.command == "GET":
            return self.research_observations(catalog, query)
        if path == ["research", "queries"] and self.command == "POST":
            return self.research_query(catalog)
        if path == ["research", "documents"] and self.command == "POST":
            return self.research_documents(catalog)
        if path == ["research", "extracts"] and self.command == "POST" and self.app.guest:
            return self.report_extracts(catalog)
        if path == ["research", "digests"] and self.command == "POST":
            return self.digest(catalog)
        if path[0] == "citations" and 2 <= len(path) <= 3 and self.command == "GET":
            return self.citation(catalog,path[1],path[2] if len(path) == 3 else "",query)
        if len(path) == 3 and path[0] == "documents" and path[2] == "topic-audit":
            audit = getattr(self.app, "topic_audit", None)
            if (not audit or self.command != "POST" or query or not self.guest_job_scope
                    or not self.app.luna_review_available):
                return self.denied()
            body = self.body({"names", "context", "revision", "consent", "stage", "ticket", "decision"})
            return self.json(*audit.request(self.guest_job_scope, self.app, path[1], body))
        if len(path) == 3 and path[0] == "documents" and path[2] == "topic-recommendations":
            return self.document_topic_recommendations(catalog, path[1], query)
        if len(path) == 3 and path[0] == "documents" and path[2] == "ai-analysis" and self.command == "GET":
            if query:
                return self.denied()
            return self.document_ai_analysis_get(catalog, path[1])
        if len(path) == 3 and path[0] == "documents" and path[2] == "ai-analyze" and self.command == "POST":
            if query:
                return self.denied()
            return self.document_ai_analyze_post(catalog, path[1])
        if path[0] in ("topics", "documents"):
            return self.topic_edit(catalog, path)
        return self.denied()
