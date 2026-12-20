"""Scope and serve visual evidence and page layout requests."""
from time import perf_counter

from . import embedding_search, visual_appearance
from .pdf_tables import PDF_RENDER_LOCK
from .validation import check_original
from .visual_context import Candidate as VisualCandidate, selected_context
from .visual_capture import Location, indexed_locations
from .visual_index import LABELS as VISUAL_LABELS
from .visual_layout import COORDINATES, MODES as LAYOUT_MODES, PageRef
from .visual_live import displayed_context, region_token
from .web_contract import DIGEST, EVIDENCE, citation_url, valid_choice


class VisualRoutes:
    def _visual_captures(self, entry, regions):
        key, version = entry["evidence_id"], entry["version"]
        crops = [self.app.capture_links.target(key, version, True, area)
                 for area in indexed_locations(regions)[:3]]
        result = {"thumbnail_url": citation_url(key, version, "thumbnail", current=True), "captures": crops}
        if not crops:
            result["capture_token"] = self.app.capture_links.token(key, version, True, Location("page"))
        return result

    def start_visual_layout(self, catalog):
        body = self.body({"mode","sources"})
        mode, sources = body.get("mode"),body.get("sources")
        if (not isinstance(mode,str) or mode not in LAYOUT_MODES or not isinstance(sources,list)
                or not 1<=len(sources)<=(5 if mode in ("preliminary", "detailed") else 1)):
            raise ValueError("Invalid visual inspection scope")
        refs = []
        current = self.app.current_versions(catalog)
        for part in sources:
            if (not isinstance(part,dict) or set(part)!={"evidence_id","version"}
                    or not isinstance(part["evidence_id"],str) or not EVIDENCE.fullmatch(part["evidence_id"])
                    or not isinstance(part["version"],str) or not DIGEST.fullmatch(part["version"])):
                raise ValueError("Invalid visual inspection source")
            key,version = part["evidence_id"],part["version"]
            row = self.app.scope.source(catalog,key,include_original=False)
            if (row is None or row["format"]!="pdf" or row["kind"]!="page"
                    or row["version"]!=version or current.get(row["document_id"])!=version):
                return self.denied()
            refs.append(PageRef(key,row["document_id"],version,row["number"],citation_url(key,version,current=True)))
        if mode=="document":
            import pypdfium2
            selected = refs[0]
            original = self.app.scope.source(catalog,selected.evidence_id)
            if original is None or original["version"]!=selected.version:
                return self.denied()
            check_original(original["original"],selected.version)
            with PDF_RENDER_LOCK, pypdfium2.PdfDocument(original["original"]) as pdf:
                last = len(pdf)
            positions = catalog.positions(selected.document_id,"page")
            if positions!=list(range(1,last+1)):
                return self.json(409,{"status":"failed","error":"visual_document_pages_unavailable"})
            refs = []
            for page in positions:
                key = catalog.evidence_at(selected.document_id,"page",page)
                refs.append(PageRef(key,selected.document_id,selected.version,page,
                                    citation_url(key,selected.version,current=True)))
        refs = tuple(dict.fromkeys(refs))
        key = self.app.visual_layout.submit(self.session,self.grade_epoch,mode,refs)
        if key is None:
            return self.json(429,{"status":"failed","error":"visual_queue_full"})
        return self.json(202,self.app.visual_layout.accepted(key))

    def visual_evidence(self, catalog):
        """Bind visual locations to current, authorized evidence before ranking."""
        body = self.body({"action", "source_id", "version", "documents", "limit", "question", "deep", "live"})
        key, version = body.get("source_id"), body.get("version")
        chosen, limit = body.get("documents"), body.get("limit", 20)
        question = body.get("question", "")
        deep = body.get("deep",False)
        if body.get("action") not in ("list", "status") or type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("Invalid visual index request")
        if not isinstance(question,str) or len(question) > 4000 or type(deep) is not bool:
            raise ValueError("Invalid visual question")
        started = perf_counter()
        index = self.app.live_visual if body.get("live") is True and self.app.live_visual else self.app.visual_index
        live = index is self.app.live_visual
        unavailable = pending = ocr_missing = 0
        searching = index.contextual and body["action"] == "list" and bool(question.strip())
        if key is not None or version is not None:
            if chosen is not None or not isinstance(key, str) or not isinstance(version, str):
                raise ValueError("Invalid visual source selection")
            chosen = [key]
        elif chosen is not None and not valid_choice(chosen, self.app.capacity):
            raise ValueError("Invalid visual document selection")
        current = self.app.current_versions(catalog)
        results = []
        eligible = []
        page_records = {}
        optional_results = []
        indexed = 0
        for source_id in chosen if chosen is not None else tuple(self.app.sources):
            source = self.app.visible_source(catalog, source_id)
            if source is None or source.format != "pdf" or (
                current.get(source.document_id) != source.sha or version is not None and version != source.sha
            ):
                if key is not None:
                    return self.denied()
                continue
            prepared = index.pages(source.sha)
            if live:
                failures, missing = index.problems(source.sha)
                unavailable += failures
                ocr_missing += missing
                pending += max(0, len(catalog.positions(source.document_id, "page")) - len(prepared) - failures)
            for number, record in prepared.items():
                if body["action"] == "list" and not (record.regions or record.review):
                    indexed += 1
                    continue
                evidence_id = catalog.evidence_at(source.document_id, "page", number)
                if not evidence_id:
                    continue
                item = self.app.scope.source(catalog, evidence_id, include_original=False)
                if item is None or item["version"] != source.sha:
                    continue
                indexed += 1
                if body["action"] == "status":
                    continue
                link = citation_url(evidence_id, item["version"], current=True)
                entry = {"source_id": source_id,"document_id":source.document_id,"label":source.label,
                         "version":item["version"],"evidence_id":evidence_id,"citation_url":link,
                         "locator":{"kind":"page","number":number,"printed_label":item["printed_label"]},
                         "full_page_ref":PageRef(evidence_id,source.document_id,item["version"],number,link).original(),
                         "coordinate_space":COORDINATES,
                         "inspection_only":True,"has_artifacts":False}
                if searching:
                    page_records[source.document_id, number] = entry
                    eligible.extend(VisualCandidate(source.document_id,source.sha,number,i,r)
                                    for i,r in enumerate(record.regions))
                    continue
                if len(results) >= limit:
                    continue
                locations = [
                    {"kind": region.group, "label": VISUAL_LABELS[region.group], "subtype": region.subtype,
                     "bbox": region.bbox, "confidence": region.confidence, "citation_url": f"{link}&visual_region={region_token(region) if live else i}"}
                    for i, region in enumerate(record.regions)
                    if region.verified_boundary or (live and region.subtype != "page")
                ]
                titles = list(dict.fromkeys(VISUAL_LABELS[r.group] for r in record.regions))
                results.append({**entry,**self._visual_captures(entry, record.regions),
                                "rank":len(results)+1,"visual_locations":locations,
                                "visual_labels":titles,"visual_review":record.review})
        if body["action"] == "status":
            return self.json(200, {"status": "ready", "indexed": indexed, **(
                {"pending": pending, "unavailable": unavailable, "ocr_missing": ocr_missing} if live else {})})
        tiered = searching and index.confirmation is not None
        stage_timing = {}
        image_hits = set()
        deep_status = None
        if searching:
            if embedding_search.enabled() and index.fusion is not None:
                index.fusion.reset_query_timing()
            selected = None
            if live:
                confirmed, uncertain = index.search_tiers(
                    eligible, question, limit, timing=stage_timing, image_hits=image_hits)
            else:
                confirmed, uncertain = index.search_tiers(eligible, question, limit)
            if deep:
                deep_status = "unavailable"
                if self.app.visual_layout is not None and index.confirmation is not None and confirmed:
                    deep_status = "local_sufficient"
                elif self.app.visual_luna_replay is not None and limit==5 and not image_hits:
                    selected = self.app.visual_luna_replay.select(question,confirmed+uncertain)
            if selected is not None:
                deep_status = "cached_luna"
                image_hits.clear()
                confirmed,uncertain = selected
                tiered = True
            ranked = [(row,score,False) for row,score in confirmed]
            ranked.extend((row,score,True) for row,score in uncertain)
            for position,(row,score,optional) in enumerate(ranked,1):
                entry = page_records[row.doc,row.page]
                r = row.region
                deep_review = deep_status == "cached_luna" and optional
                show_region = (r.contextual_highlight or (live and r.subtype != "page")) and not deep_review
                position_key = region_token(r) if live else row.position
                target = (f"{entry['citation_url']}&visual_region={position_key}"
                          if show_region else entry["citation_url"])
                context = displayed_context(r) if live else selected_context(r,index.strategy)
                contexts = [c.provenance() for c in context]
                label = VISUAL_LABELS[r.group]
                destination = optional_results if optional else results
                if live:
                    entry = {**entry, "visual_subtype": r.subtype, "visual_type_confidence": r.type_confidence}
                    if optional and visual_appearance.location(row) in image_hits:
                        entry["visual_match_source"] = "appearance"
                    elif not deep_review and (note := index.reference_note(row, question)):
                        entry["visual_reference_note"] = note
                destination.append({**entry,**self._visual_captures(entry, (r,) if show_region else ()),
                                "rank":position,"visual_locations":[],"visual_labels":[label],
                                "visual_review":not show_region,"visual_target":target,
                                "visual_association_review":r.association_review or deep_review,
                                "visual_body_bbox":r.bbox,"visual_display_bbox":r.display_bbox,
                                "visual_context":contexts,"visual_score":score,
                                "match_status":("uncertain" if optional else "confirmed_relevance")
                                if tiered else ("uncertain" if optional else "contextual_relevance"),
                                "analysis_policy":index.policy})
        if any(not self.app.scope.allows_evidence(catalog, row["evidence_id"], row["version"])
               for row in (*results,*optional_results)):
            return self.denied()
        summary = f"시각 근거 {len(results)}쪽을 찾았습니다."
        timing = f"visual_search;dur={(perf_counter()-started)*1000:.3f}"
        if searching and embedding_search.enabled() and index.fusion is not None and (parts := index.fusion.query_timing()):
            waited, model_ms = parts
            timing += f", query_wait;dur={waited:.3f}, query_embedding;dur={model_ms:.3f}"
        for stage, elapsed in stage_timing.items():
            timing += f", {stage};dur={elapsed:.3f}"
        headers = [("Server-Timing", timing)]
        if live:
            total = len(results) + len(optional_results)
            summary = (f"확인할 시각 자료 후보가 {total}개 있습니다." if total else
                       "현재까지 분석한 쪽에서 관련 시각 자료를 찾지 못했습니다.")
            if image_hits:
                summary += f" 이 중 {len(image_hits)}개는 모양이나 색상이 비슷한 후보입니다."
            if pending:
                summary += f" 분석이 남은 {pending}쪽은 완료 후 다시 검색하세요."
            return self.json(200, {"status":"ready", "evidence":results, "visual_results":{
                "summary":summary, "uncertain":optional_results, "pending":pending,
                "unavailable":unavailable, "ocr_missing":ocr_missing, "indexed":indexed}}, headers)
        if tiered:
            summary = "관련 시각 근거를 찾았습니다." if results else "관련 근거를 찾지 못했습니다"
            if deep_status == "unavailable":
                summary = "저장된 심층 분석이 없어 로컬 검색 결과를 표시합니다. "+summary
            elif deep_status == "local_sufficient":
                summary = "로컬에서 관련 근거를 찾았습니다."
            return self.json(200, {"status":"ready","evidence":results,"visual_results":{
                "summary":summary,"relevance_status":"confirmed" if results else "insufficient",
                "uncertain":optional_results,**({"deep_status":deep_status} if deep else {}),
            }}, headers)
        if searching:
            summary = (f"질문과 관련된 시각 자료 후보 {len(results)}쪽을 찾았습니다." if results else
                       "질문과 관련된 시각 자료를 찾지 못했습니다.")
        return self.json(200, {"status": "ready", "evidence": results, "visual_results":{"summary":summary}}, headers)
