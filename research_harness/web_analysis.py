"""AI analysis and visual question handling within the current authorized workspace."""
from contextlib import nullcontext
from hashlib import sha256
from pathlib import Path
import re
import secrets
from time import monotonic, perf_counter

from . import ai_doc_analysis, capture_summary, effort_settings, model_clients, reading, visual_read
from .events import Events
from .presentation import reading_view
from .storage import Catalog
from .validation import check_original
from .web_contract import DIGEST, EVIDENCE, KEY, citation_url, valid_choice


class AnalysisRoutes:
    def ai_doc_analysis_ready(self, app=None):
        """Keep the active reader for policy checks even if it cannot analyze a scan."""
        target_app = self.app if app is None else app
        model = self.active_reader(target_app)
        supports = getattr(model, "supports_visual_read", None)
        return bool(callable(supports) and supports() and visual_read.renderer_available()), model

    def reader_allowed(self, catalog, item, model):
        if self.app.guest and not self.app.own_upload(item.id):
            return False
        return getattr(model, "external", True) is False or self.app.external_allowed(catalog, item)

    def document_ai_analysis_get(self, catalog, key):
        """Return text-absence status and any preserved AI-only document analysis for `(document_id, version)`."""
        item = self.app.visible_source(catalog, key)
        if item is None:
            return self.denied()
        version = self.app.current_versions(catalog).get(item.document_id)
        if version is None:
            return self.denied()
        progress = catalog.pdf_progress(item.document_id)
        stats = ai_doc_analysis.document_text_stats(
            catalog, item.document_id, item.format, indexing=progress, version=version
        )
        saved = ai_doc_analysis.load(self.app.ai_analysis_dir, item.document_id, version)
        model_ready, model = self.ai_doc_analysis_ready()
        page_count = stats["page_count"]
        return self.json(200, {
            "status": "ready",
            "source_id": key,
            "document_id": item.document_id,
            "version": version,
            "label": item.label,
            "format": item.format,
            "needs_ai_analysis": stats["needs_ai_analysis"],
            "text_chars": stats["text_chars"],
            "page_count": page_count,
            "large_document_warning": bool(page_count is not None and page_count >= ai_doc_analysis.LARGE_DOC_WARN_PAGES),
            "large_document_threshold": ai_doc_analysis.LARGE_DOC_WARN_PAGES,
            "external_allowed": self.reader_allowed(catalog, item, None),
            "analysis_allowed": self.reader_allowed(catalog, item, model),
            "external": getattr(model, "external", True) is not False,
            "model_available": model_ready,
            "model": getattr(model, "name", None) if model_ready else None,
            "analysis": saved,
        })

    def document_ai_analyze_post(self, catalog, key):
        """Check the selected reader before rendering the PDF or consulting cached analysis."""
        body = self.body({"confirm", "confirm_large", "force", "max_pages", "expected_model", "expected_external"})
        item = self.app.visible_source(catalog, key)
        if item is None:
            return self.denied()
        version = self.app.current_versions(catalog).get(item.document_id)
        if version is None:
            return self.denied()
        model_ready, model = self.ai_doc_analysis_ready()
        if not self.reader_allowed(catalog, item, model):
            return self.json(403, {"status": "denied", "error": "external_sharing_not_allowed"})
        if body.get("confirm") is not True:
            return self.json(403, {"status": "denied", "error": "ai_analysis_consent_required"})
        external = getattr(model, "external", True) is not False
        if (("expected_model" in body and body["expected_model"] != getattr(model, "name", None))
                or ("expected_external" in body and body["expected_external"] is not external)):
            return self.json(409, {"status": "failed", "error": "ai_analysis_reader_changed"})
        confirm_large = body.get("confirm_large")
        if confirm_large is not None and type(confirm_large) is not bool:
            raise ValueError("Invalid confirm_large option")
        force = body.get("force", False)
        if type(force) is not bool:
            raise ValueError("Invalid force option")
        max_pages = body.get("max_pages", ai_doc_analysis.DEFAULT_MAX_PAGES)
        if max_pages is not None and (type(max_pages) is not int or not 1 <= max_pages <= ai_doc_analysis.ABSOLUTE_MAX_PAGES):
            raise ValueError("Invalid max_pages option")
        if item.format != "pdf":
            return self.json(422, {"status": "failed", "error": "unsupported_format"})
        if not force:
            existing = ai_doc_analysis.load(self.app.ai_analysis_dir, item.document_id, version)
            if existing is not None:
                return self.json(200, {"status": "ready", "cached": True, "analysis": existing})
        if not model_ready or model is None:
            return self.json(409, {"status": "failed", "error": "ai_analysis_unavailable"})
        first = catalog.first_evidence(item.document_id)
        if first is None:
            return self.denied()
        source, original = self._source_original_for_pdf(catalog, first[0], version)
        if source is None or original is None:
            return self.denied()
        original_bytes = original.read_bytes() if isinstance(original, Path) else bytes(original)
        budget = self.budget_for(model)
        started = perf_counter()
        try:
            analysis = ai_doc_analysis.analyze_document(
                original_bytes,
                document_id=item.document_id,
                source_id=key,
                version=version,
                label=item.label,
                model=effort_settings.for_task(self.app, model, "analysis"),
                max_pages=max_pages,
                cancel=self.request_stale,
                budget=budget,
            )
        except reading.ModelError as exc:
            code = exc.code or "ai_analysis_failed"
            status_code = 429 if code in ("model_busy", "token_budget_exhausted") else 409 if code == "cancelled" else 503
            return self.json(status_code, {"status": "failed", "error": code})
        except ValueError as exc:
            return self.json(422, {"status": "failed", "error": str(exc) or "pdf_render_failed"})
        # Re-verify authorization, grade, and current version AFTER the external call before persisting.
        if (self.request_stale()
                or self.app.visible_source(catalog, key) is None
                or not self.reader_allowed(catalog, item, model)
                or self.app.current_versions(catalog).get(item.document_id) != version):
            return self.json(409, {"status": "failed", "error": "source_state_changed"})
        ai_doc_analysis.save(self.app.ai_analysis_dir, analysis)
        Events(self.app.events).emit("ai_doc_analysis", "ready", perf_counter() - started, {
            "page_count": analysis["page_count"],
            "analyzed_pages": analysis["analyzed_pages"],
            "model_calls": analysis["model_calls"],
            "model": analysis["model"],
            "truncated": analysis["truncated"],
            "usage": analysis["usage"],
        })
        return self.json(200, {"status": "ready", "cached": False, "analysis": analysis})

    def visual_read_ready(self, app=None):
        """Return `(True, reader_model)` only when this same process can render and read PDF pages."""
        target_app = self.app if app is None else app
        if not (getattr(target_app, "visual_read_enabled", False) or getattr(self.server, "visual_read", False)):
            return False, None
        ready, model = self.ai_doc_analysis_ready(target_app)
        return ready, model if ready else None

    def _source_original_for_pdf(self, catalog, evidence_id, version):
        """Fetch an authorized PDF original path or bytes and verify its SHA-256 digest."""
        file_candidate = self.app.capacity is not None
        source = self.app.scope.source(catalog, evidence_id, include_original=not file_candidate)
        if source is None or source["format"] != "pdf" or source["kind"] != "page" or source["version"] != version:
            return None, None
        original = (self.app.upload_dir / f"{version}.pdf") if file_candidate else source["original"]
        check_original(original, version)
        return source, original

    def discard_visual_preview(self):
        key = self.body({"preview_id"}).get("preview_id")
        if not isinstance(key, str) or not visual_read.PREVIEW_ID_RE.fullmatch(key):
            raise ValueError("Invalid preview ID")
        self.app.visual_previews.discard(key, owner_session_id=id(self.session),
                                         workspace_generation=self.app.workspace_generation,
                                         principal=self.app.principal)
        return self.json(200, {"status": "ready"})

    def visual_read_preview(self, catalog):
        """Bind an authorized local capture or PDF selection to a single-use preview ID.

        Makes zero external provider calls. Defaults to sending the complete authorized PDF page
        (`scope="page"`) so titles, axes, legends, units, and footnotes are never clipped; optional
        explicit sub-region cropping (`scope="region"`) remains supported when requested.
        """
        body = self.body({"question", "documents", "regions", "pages"})
        question = body.get("question")
        if (not isinstance(question, str) or not 1 <= len(question.strip()) <= 4000
                or not any(mark.isalnum() for mark in question)):
            raise ValueError("Invalid visual preview question")
        question = question.strip()
        if "regions" in body and "pages" in body:
            raise ValueError("Specify either regions or pages")
        raw_items = body.get("pages") if "pages" in body else body.get("regions")
        if not isinstance(raw_items, list) or not 1 <= len(raw_items) <= visual_read.MAX_REGIONS:
            raise ValueError("Select one or two authorized PDF pages")

        item_allowed_keys = {"source_id", "evidence_id", "version", "region_token", "bbox", "scope", "capture_token", "view_bbox"}
        parsed_specs = []
        region_source_ids = []
        for entry in raw_items:
            if not isinstance(entry, dict) or entry.keys() - item_allowed_keys:
                raise ValueError("Invalid visual selection fields")
            src_id = entry.get("source_id")
            ev_id = entry.get("evidence_id")
            ver = entry.get("version")
            scope_mode = entry.get("scope", "page")
            if (not isinstance(src_id, str) or not KEY.fullmatch(src_id)
                    or not isinstance(ev_id, str) or not EVIDENCE.fullmatch(ev_id)
                    or not isinstance(ver, str) or not DIGEST.fullmatch(ver)
                    or scope_mode not in ("page", "region", "capture")):
                raise ValueError("Invalid visual selection item")
            if scope_mode == "capture":
                token = entry.get("capture_token")
                if (len(raw_items) != 1 or "pages" in body or "bbox" in entry or "region_token" in entry
                        or not isinstance(token, str) or len(token) > 512
                        or not re.fullmatch(r"[0-9a-f]+\.[0-9a-f]{32}", token)):
                    raise ValueError("Expected one signed capture")
                # The signed locator fixes the page. A new selection gets its own one-use consent.
                view = visual_read.validate_bbox(entry["view_bbox"]) if "view_bbox" in entry else None
                parsed_specs.append((src_id, ev_id, ver, scope_mode, token, view))
                region_source_ids.append(src_id)
                continue
            if "capture_token" in entry or "view_bbox" in entry:
                raise ValueError("Unexpected capture token")
            token = entry.get("region_token")
            bbox = entry.get("bbox")
            if token is not None and (not isinstance(token, str)
                                      or not re.fullmatch(r"[0-9]{1,2}|v[0-9a-f]{24}|m[0-9a-f]{24}", token)):
                raise ValueError("Invalid visual region token")
            if bbox is not None:
                bbox = visual_read.validate_bbox(bbox)
            if scope_mode == "region" and token is None and bbox is None:
                raise ValueError("Region mode requires a region_token or bbox")
            if token is not None and bbox is not None:
                raise ValueError("Specify either region_token or bbox")
            parsed_specs.append((src_id, ev_id, ver, scope_mode, token, bbox))
            region_source_ids.append(src_id)

        chosen = body.get("documents")
        if chosen is not None:
            if not valid_choice(chosen, self.app.capacity):
                raise ValueError("Invalid document selection")
            if any(src_id not in chosen for src_id in region_source_ids):
                raise ValueError("Selected page outside chosen documents")
            doc_keys = list(dict.fromkeys(chosen))
        else:
            doc_keys = list(dict.fromkeys(region_source_ids))

        if parsed_specs[0][3] == "capture" and doc_keys != region_source_ids:
            raise ValueError("Only the captured document may be selected")
        # Authorize selected documents and intersect external-sharing scope BEFORE rendering a single pixel.
        selected = self.chosen_documents(catalog, doc_keys)
        if selected is None:
            return self.denied()
        if not self.chat_documents_allowed(catalog, doc_keys, selected, self.active_reader()):
            return self.json(403, {"status": "denied", "error": "external_sharing_not_allowed"})
        if not visual_read.renderer_available():
            return self.json(503, {"status": "failed", "error": "visual_renderer_unavailable"})

        preview = self._prepare_visual_preview(catalog, question, doc_keys, selected, parsed_specs)
        if preview is None:
            return  # An access or rendering error was already sent.
        self.app.visual_previews.create(preview)
        return self.json(200, visual_read.preview_response(
            preview, recipient=visual_read.recipient_label(preview.provider)))


    def _prepare_visual_preview(self, catalog, question, doc_keys, selected, parsed_specs):
        """Bind scoped pixels locally. Only the manual route publishes a single-use preview ID."""
        versions_before = self.version_snapshot(catalog)
        current = self.app.current_versions(catalog)
        document_versions = {}
        for key in doc_keys:
            item = self.app.sources.get(key)
            if item is None or current.get(item.document_id) != item.sha:
                return self.denied()
            document_versions[item.document_id] = item.sha

        bound_regions = []
        remaining_bytes = visual_read.MAX_TOTAL_IMAGE_BYTES
        remaining_chars = visual_read.MAX_EXCERPT_CHARS
        scope = self.app.scope

        # Native page text has no reliable crop boundaries. Only a whole page may include it.
        page_rows = ({row.evidence_id: row for row in scope.candidates(catalog, selected)}
                     if any(spec[3] == "page" for spec in parsed_specs) else {})

        for idx, (src_id, ev_id, ver, scope_mode, token, manual_bbox) in enumerate(parsed_specs, start=1):
            item = self.app.sources.get(src_id)
            if item is None or current.get(item.document_id) != ver:
                return self.denied()
            if scope_mode == "capture":
                try:
                    bound_regions = capture_summary.bind(self.app, catalog, item, src_id, ev_id, ver, token,
                                                         view_bbox=manual_bbox)
                except (ImportError, OSError, RuntimeError, ValueError, IndexError, ZeroDivisionError) as err:
                    error = "visual_payload_too_large" if str(err) == "visual_payload_too_large" else "visual_render_failed"
                    return self.json(422, {"status": "failed", "error": error})
                if not bound_regions:
                    return self.denied()
                break
            source, original = self._source_original_for_pdf(catalog, ev_id, ver)
            if source is None or source["document_id"] != item.document_id:
                return self.denied()
            page_num = source["number"]
            page_link = citation_url(ev_id, ver, current=True)
            resolved_region = None
            resolved_token = None
            region_kind = "page"
            region_group = "visual"

            if token is not None:
                if token.startswith("m"):
                    resolved_region = self.app.manual_regions.lookup(ver, page_num, token)
                    region_kind = "manual"
                elif token.startswith("v"):
                    live = self.app.live_visual
                    resolved_region = live.target(ver, page_num, token) if live is not None else None
                    if resolved_region is not None and not resolved_region.full_page_highlight:
                        resolved_region = None
                    region_kind = "auto"
                else:
                    if self.app.visual_index is not None and self.app.visual_index is not self.app.live_visual:
                        resolved_region = self.app.visual_index.region(ver, page_num, int(token))
                        if resolved_region is not None and not resolved_region.verified_boundary:
                            resolved_region = None
                    region_kind = "auto"
                if resolved_region is None:
                    return self.denied()
                resolved_token = token
                region_group = resolved_region.group
                highlight_bbox = resolved_region.display_bbox or resolved_region.bbox
            elif manual_bbox is not None:
                resolved_token = self.app.manual_regions.register(ver, page_num, manual_bbox)
                region_kind = "manual"
                highlight_bbox = manual_bbox
            else:
                highlight_bbox = (0.0, 0.0, 1.0, 1.0)

            render_bbox = (0.0, 0.0, 1.0, 1.0) if scope_mode == "page" else highlight_bbox
            per_region_budget = max(256 * 1024, remaining_bytes // max(1, len(parsed_specs) - idx + 1))
            try:
                if scope_mode == "page":
                    rendered = visual_read.render_pdf_page(original, page_num, max_bytes=per_region_budget)
                else:
                    rendered = visual_read.render_pdf_crop(original, page_num, render_bbox, max_bytes=per_region_budget)
            except ValueError as err:
                if str(err) == "visual_payload_too_large":
                    return self.json(422, {"status": "failed", "error": "visual_payload_too_large"})
                raise

            remaining_bytes -= len(rendered.png_bytes)

            alias = f"R{idx}"
            excerpt_budget = remaining_chars // max(1, len(parsed_specs) - idx + 1)
            excerpt_text = (visual_read.collect_region_excerpt(page_rows.get(ev_id), resolved_region, excerpt_budget)
                            if scope_mode == "page" else "")
            remaining_chars -= len(excerpt_text)

            cite_url = f"{page_link}&visual_region={resolved_token}" if resolved_token is not None else page_link
            bound_regions.append(visual_read.BoundRegion(
                alias=alias,
                source_id=src_id,
                document_id=item.document_id,
                version=ver,
                evidence_id=ev_id,
                physical_page=page_num,
                printed_label=source["printed_label"],
                doc_label=self.app.labels.get(item.document_id, item.label),
                region_kind=region_kind,
                region_token=resolved_token,
                region_group=region_group,
                bbox=render_bbox,
                png_bytes=rendered.png_bytes,
                sha256=rendered.sha256,
                width=rendered.width,
                height=rendered.height,
                rotation=rendered.rotation,
                citation_url=cite_url,
                page_citation_url=page_link,
                excerpt=excerpt_text,
                send_scope=scope_mode,
            ))

        total_image_bytes = sum(len(region.png_bytes) for region in bound_regions)
        excerpt_chars = sum(len(region.excerpt) for region in bound_regions)
        if total_image_bytes > visual_read.MAX_TOTAL_IMAGE_BYTES or excerpt_chars > visual_read.MAX_EXCERPT_CHARS:
            return self.json(422, {"status": "failed", "error": "visual_payload_too_large"})
        excerpts_out = [{"alias": r.alias, "label": r.doc_label, "page": r.physical_page, "text": r.excerpt}
                        for r in bound_regions if r.excerpt]

        # Re-verify current versions and grade epoch before binding the preview.
        if self.app.grade_epoch != self.grade_epoch or versions_before != self.version_snapshot(catalog):
            return self.json(409, {"status": "failed", "error": "source_state_changed"})
        if not self.chat_documents_allowed(catalog, doc_keys, selected, self.active_reader()):
            return self.json(403, {"status": "denied", "error": "external_sharing_not_allowed"})

        can_send, reader_model = self.visual_read_ready()
        provider = (getattr(reader_model, "provider", None)
                    if not isinstance(getattr(reader_model, "provider", None), model_clients.Provider)
                    else reader_model.provider.name) if can_send else None
        model_name = getattr(reader_model, "name", None) if can_send else None
        now = monotonic()
        return visual_read.VisualPreview(
            preview_id="vr_" + secrets.token_hex(16),
            owner_session_id=id(self.session),
            workspace_generation=self.app.workspace_generation,
            principal=self.app.principal,
            grade_epoch=self.grade_epoch,
            provider=provider,
            model=model_name,
            can_send=can_send,
            external=getattr(reader_model, "external", True) is not False,
            question=question,
            source_ids=tuple(sorted(doc_keys)),
            document_versions=document_versions,
            regions=tuple(bound_regions),
            excerpts=tuple(excerpts_out),
            excerpt_chars=excerpt_chars,
            total_image_bytes=total_image_bytes,
            created_at=now,
            expires_at=now + visual_read.PREVIEW_TTL_SECONDS,
        )

    def answer_visual_read(self, catalog, preview, reader_model, chosen, selected, mode, *, context_turns):
        outcome = self._dispatch_visual_read(catalog, preview, reader_model, chosen, selected)
        if outcome is None:
            return
        result, _ = outcome
        read = result["reading"]
        visual = read.get("visual_read") or {}
        if context_turns and preview.capture_summary and visual.get("summary") and read["status"] in ("answer", "partial"):
            # A fresh named branch, never implicit session history. No images, excerpts or verified facts.
            state = self.question_session
            state.clear_active()
            try:
                state.selected = selected
                image = preview.regions[0]
                anchor = (image.document_id, image.version, image.evidence_id)
                summary = "[이미지 AI 요약 · 미검증] " + read["summary"]
                state.reading = (reading.Earlier(preview.question, summary, frozenset(preview.document_versions),
                                                 image_anchor=anchor),)
                self._remember_turn(result, self.version_snapshot(catalog))
            finally:
                state.clear_active()
        if mode is not None:
            result["presentation"] = reading_view(mode, result["reading"])
        return self.json(200, result)

    def _dispatch_visual_read(self, catalog, preview, reader_model, chosen, selected):
        """Shared checks for a confirmed manual request or an authorized chat page."""
        scope = self.app.scope
        budget = self.budget_for(reader_model)
        if budget is not None and budget.exhausted():
            return {
                "status": "reading",
                "evidence": [],
                "reading": {
                    "status": "failed",
                    "reason": "token_budget_exhausted",
                    "summary": "",
                    "quotes": [],
                    "looked_sources": [],
                    "served_documents": sorted(preview.document_versions),
                    "visual_read": {"status": "failed", "reason": "token_budget_exhausted"},
                },
            }, ()

        def before_dispatch():
            if self.request_stale():
                raise reading.ModelError("cancelled")
            if budget is not None and budget.exhausted():
                raise reading.ModelError("token_budget_exhausted")
            if self.app.grade_epoch != self.grade_epoch:
                raise reading.ModelError("source_state_changed")
            with self.app.memory.active() if hasattr(self.app, "memory") else nullcontext(), Catalog(self.app.db) as fresh:
                if not self.chat_documents_allowed(fresh, chosen, selected, reader_model):
                    raise reading.ModelError("source_state_changed")
                live_versions = self.app.current_versions(fresh)
                for doc_id, expected_ver in preview.document_versions.items():
                    if live_versions.get(doc_id) != expected_ver:
                        raise reading.ModelError("source_state_changed")
                for region in preview.regions:
                    if sha256(region.png_bytes).hexdigest() != region.sha256:
                        raise reading.ModelError("visual_preview_corrupt")
                # The wider view and capture share one authorized original.
                targets = preview.regions[:1] if preview.capture_summary else preview.regions
                for region in targets:
                    if not scope.allows_evidence(fresh, region.evidence_id, region.version, region.document_id):
                        raise reading.ModelError("source_state_changed")
                    if preview.capture_summary:
                        src = capture_summary.source_for_capture(self.app, fresh, region.document_id,
                                                                  region.evidence_id, region.version)
                    else:
                        src, _ = self._source_original_for_pdf(fresh, region.evidence_id, region.version)
                    if src is None:
                        raise reading.ModelError("source_state_changed")

        def check_region_live(region):
            token = region.region_token
            if token is None:
                return True
            if token.startswith("m"):
                return self.app.manual_regions.lookup(region.version, region.physical_page, token) is not None
            if token.startswith("v"):
                live = self.app.live_visual
                found = live.target(region.version, region.physical_page, token) if live is not None else None
                return found is not None and found.full_page_highlight
            if self.app.visual_index is not None and self.app.visual_index is not self.app.live_visual:
                found = self.app.visual_index.region(region.version, region.physical_page, int(token))
                return found is not None and found.verified_boundary
            return False

        try:
            read_payload, served = visual_read.execute_visual_read(
                catalog,
                scope,
                self.app.labels,
                preview,
                effort_settings.for_task(self.app, reader_model, "visual"),
                budget=budget,
                cancel=self.request_stale,
                before_dispatch=before_dispatch,
                citation_builder=citation_url,
                check_region_live=check_region_live,
            )
        except reading.ModelError as err:
            if err.code == "source_state_changed":
                return self.json(409, {"status": "failed", "error": "source_state_changed"})
            raise

        # Fresh post-dispatch access & version check before returning anything to the browser.
        if self.app.grade_epoch != self.grade_epoch:
            return self.json(409, {"status": "failed", "error": "grade_changed"})
        if not self.chat_documents_allowed(catalog, chosen, selected, reader_model):
            return self.denied()
        scope.require_current(catalog, served)
        current = self.version_snapshot(catalog)
        if any(current.get(doc_id) != (ver, True) for doc_id, ver in preview.document_versions.items()):
            return self.json(409, {"status": "failed", "error": "source_state_changed"})
        if any(current.get(row.document_id) != (row.version, True) for row in served):
            return self.json(409, {"status": "failed", "error": "source_state_changed"})

        return {"status": "reading", "evidence": [], "reading": read_payload}, served
