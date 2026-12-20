'''Transient PDF locations and their search context, private to one guest workspace.'''
from dataclasses import replace
from hashlib import sha256
import json
import os
import re
import sqlite3
from threading import Lock
from time import perf_counter

from . import dense, embedding_search, retrieval, visual_appearance, visual_caption_rank, visual_data, visual_reference_notes, visual_references
from .visual_context import (
    CAPTION_PREFIX, REFERENCE_LABEL, Candidate, caption_evidence, chunk, context_for_regions,
    evidence, in_area, query_text, rank_signals, wide_caption,
)
from .visual_rerank import WorkspaceScores
from .visual_index import LABELS, Context, Region, VisualPage


def region_token(region):
    # A later Heron result must never silently redirect an earlier preview.
    return "v" + sha256(json.dumps([region.group, region.bbox]).encode()).hexdigest()[:24]


def add_lines(parts, lines, number):
    # Preserve line provenance without clipping the remainder of a long OCR page
    # at the single-context limit. Respect the existing maximum of 20 contexts.
    for source, kind in (("native", "body"), ("ocr", "ocr")):
        group = []
        size = 0
        for line in lines:
            if len(parts) >= 20:
                return
            if line.get("source", "native") != source or not line["text"].strip():
                continue
            if group and size + len(line["text"]) > 600:
                parts.append(chunk(kind, group, number))
                group, size = [], 0
            group.append(line)
            size += len(line["text"]) + 1
        if group and len(parts) < 20:
            parts.append(chunk(kind, group, number))


REFERENCE = re.compile(
    rf"(?<![A-Za-z0-9가-힣])(?P<label>{REFERENCE_LABEL})\s*"
    r"(?P<number>[A-Z]?[\d]+(?:[.-]\d+)*)(?![A-Za-z0-9]|[.-]\d)", re.I)
TYPES = {
    "표": "table", "table": "table", "사진": "image", "이미지": "image", "photo": "image",
    "차트": "chart", "그래프": "chart", "chart": "chart", "graph": "chart",
    "지도": "map", "map": "map", "수식": "equation", "equation": "equation",
    "다이어그램": "diagram", "도식": "diagram", "diagram": "diagram",
}


def reference_key(match):
    label = match["label"].lower()
    kind = "table" if label in ("table", "표") else "chart" if label in ("chart", "도표") else "figure"
    return kind, match["number"].upper()


def caption_key(text):
    match = REFERENCE.match(text.lstrip(CAPTION_PREFIX))
    return reference_key(match) if match else None


def link_references(contexts, lines, boxes, number):
    """Link only unique numbered captions and explicit references on this physical page."""
    owners = {}
    for _, parts in contexts:
        for part in parts:
            if part["kind"] == "caption" and (key := caption_key(part["text"])):
                owners[key] = parts if key not in owners else None
    if not owners:
        return
    counts = {}
    for line in lines:
        text = line["text"]
        if line.get("source", "native") != "native" or len(text) > 600:
            continue
        keys = {reference_key(m) for m in REFERENCE.finditer(text)}
        if len(keys) != 1:
            continue
        key = keys.pop()
        parts = owners.get(key)
        if not parts or counts.get(key, 0) >= 2 or any(text in c["text"] for c in parts):
            continue
        if any(in_area(line["bbox"], area) >= .22 for area in boxes):
            continue
        parts.append(chunk("body", [line], number))
        counts[key] = counts.get(key, 0) + 1


def split_caption_lines(lines, number, *, extend=False, wide=False):
    """Recover native captions emitted as individual words, without changing body/OCR text."""
    native = [line for line in lines if line.get("source", "native") == "native" and line["text"].strip()]
    anchors = [line for line in native if re.fullmatch(r"fig(?:ure)?\.?|그림|표|table|chart|도표",
                                                        line["text"].strip(), re.I)]
    if extend:
        anchors.extend(line for line in native if re.fullmatch(
            r"[<(\[]?(?:fig(?:ure)?\.?|table|chart|그림|표|도표)\s*[A-Z]?\d+(?:[.-]\d+)*[.>:)\]]?"
            r"(?:\s+(?:fig(?:ure)?\.?|table|chart|그림|표|도표)(?:\s*[A-Z]?\d+\.?)?)?|[<\[(](?:fig(?:ure)?\.?|table|그림|표)",
            line["text"].strip(), re.I))
    if wide:
        anchors.extend(line for line in native if line["text"].strip() in CAPTION_PREFIX.strip())
        anchors.extend(line for line in native if re.fullmatch(
            rf"[〔〈《【［（]\s*(?:{REFERENCE_LABEL})(?:\s*[A-Z]?\d+(?:[.-]\d+)*[〕〉》】］）]?)?",
            line["text"].strip(), re.I))
    if not anchors:
        return []
    ordered = sorted(native, key=lambda line: line["bbox"][0])
    rows = []
    for anchor in anchors[:128]:
        left, top, right, bottom = anchor["bbox"]
        height = bottom - top
        if height <= 0:
            continue
        separate_opener = wide and anchor["text"].strip() in CAPTION_PREFIX.strip()
        words = [anchor]
        gap = min(.018, 1.6 * height)
        for line in ordered:
            x, y, end, low = line["bbox"]
            if x > right + gap:
                break
            if min(low, bottom) - max(top, y) < .5 * height:
                continue
            if x < left and left - gap <= end <= left + .001:
                # A label in running prose, preceded by a word on the same line.
                words = []
                break
            if x < right - .001 or line is anchor:
                continue
            if (extend or len(words) >= 2) and not (separate_opener and len(words) == 1) and caption_key(line["text"]):
                break
            words.append(line)
            right = end
        if len(words) < 2:
            continue
        item = chunk("caption", words, number)
        if extend:
            item["text"] = " ".join(deduplicate_fragment(w["text"]) for w in words)[:600]
        # Some PDFs emit the opening bracket, label, closing bracket and title
        # independently. Require the paired delimiter and a real same-row title.
        if separate_opener and not wide_caption(item):
            continue
        match = REFERENCE.match(item["text"].lstrip(CAPTION_PREFIX))
        if not match:
            continue
        rest = match.string[match.end():].strip(" .:->]" if extend else " .:-")
        if len(rest) < 3 or re.match(
                r"[,)]|(?:[a-z]|에|에서|에는|와|과|의|을|를|은|는|shows?|depicts?|illustrates?|"
                r"presents?|demonstrates?|displays?|compares?)\b", rest, re.I):
            continue
        rows.append((reference_key(match), item))
    # Parallel translations are one caption only when the label and number agree.
    merged = []
    for key, item in sorted(rows, key=lambda pair: pair[1]["bbox"][1]):
        x, y, _, _ = item["bbox"]
        for prev_key, previous in reversed(merged):
            box = previous["bbox"]
            if key == prev_key and abs(box[0] - x) <= .015 and 0 <= y - box[3] <= .014:
                previous.update(chunk("caption", [previous, item], number))
                break
        else:
            merged.append((key, item))
    return [item for _, item in merged]


def deduplicate_fragment(text):
    """Some PDFs paint identical text twice at nearly the same coordinates."""
    words = text.split()
    middle = len(words) // 2
    if middle >= 2 and words[:middle] == words[middle:]:
        return " ".join(words[:middle])
    return text.strip()


def recovered_captions(lines, areas, number, *, wide=False):
    # Only the same physical page and native words participate. Keep the baseline
    # context intact so a missing auxiliary vector can fall back to the full text.
    rows = split_caption_lines(lines, number, extend=True, wide=wide)
    if not rows:
        return {}
    distinct = []
    for item in sorted(rows, key=lambda v: -len(v["text"])):
        if any(caption_key(item["text"]) == caption_key(other["text"])
               and in_area(item["bbox"], other["bbox"]) >= .5 for other in distinct):
            continue
        distinct.append(item)
    return {i: Context.from_json(c, number)
            for i, (_, parts) in enumerate(context_for_regions(distinct, areas, number, wide=wide))
            for c in parts if c["kind"] == "caption"}


def extract_page(number, raw, *, detailed=False, references=False, wide=False, data_queries=False):
    boxes = raw["boxes"][:64]
    lines = raw.get("lines", [])
    areas = [box["bbox"] for box in boxes]
    captions = split_caption_lines(lines, number, wide=wide) if boxes else []
    contexts = context_for_regions([*lines, *captions], areas, number, wide=wide)
    details = recovered_captions(lines, areas, number, wide=wide) if detailed and boxes else {}
    if references:
        visual_references.link_native(contexts, details, lines, areas, number, reference_key)
    else:
        link_references(contexts, lines, areas, number)
    extra = None
    regions = []
    for box, (label, parts) in zip(boxes, contexts, strict=True):
        kind = label or box.get("type_hint")
        if kind == "graph":
            kind = "chart"
        inside = [line for line in lines if in_area(line["bbox"], box["bbox"]) >= .6]
        add_lines(parts, inside, number)
        detail = details.get(len(regions))
        if (data_queries and detailed and not detail and len(parts) < 20
                and not any(part["kind"] == "caption" for part in parts)):
            if extra is None:
                extra = visual_data.nearby_words(lines, areas, number)
            # A noisy OCR syllable must not hide the native label. Keep its
            # provenance separate and prioritize native words before OCR.
            known = {part["text"] for part in parts}
            recovered = [part for part in extra[len(regions)] if part["text"] not in known]
            parts[:0] = recovered[:20 - len(parts)]
        regions.append(Region.from_json({
            "group": kind if kind in LABELS else "visual", "bbox": box["bbox"],
            "subtype": None if label else box.get("subtype"),
            "type_confidence": None if label else box.get("type_confidence"),
            "confidence": box["score"], "verified_boundary": False, "context": parts,
        }, number, True))
        if detail:
            old = next((c for c in regions[-1].context if c.kind == "caption"), None)
            if not old or (caption_key(old.text) == caption_key(detail.text)
                           and len(detail.text) > len(old.text)):
                regions[-1] = replace(regions[-1], caption_detail=detail)
    if not regions and raw.get("sparse") and any(line.get("source") == "ocr" for line in lines):
        # A scan can contain searchable words without a detectable boundary.
        parts = []
        add_lines(parts, lines, number)
        regions.append(Region.from_json({
            "group": "visual", "subtype": "page", "bbox": [0, 0, 1, 1],
            "verified_boundary": False, "context": parts,
        }, number, True))
    return VisualPage(bool(regions), tuple(regions))


def displayed_context(region):
    if not region.caption_detail:
        return region.context
    return (region.caption_detail, *(c for c in region.context if c.kind != "caption"))[:20]


def retain_picture_types(page, previous, boxes):
    """Keep an existing picture category only for an unambiguous near-identical region."""
    known = [r for r in previous.regions if r.group in ("chart", "diagram", "image", "map")]
    if not known:
        return page
    regions = []
    for i, region in enumerate(page.regions):
        if region.group == "visual" and region.subtype != "page":
            matches = [r for r in known if in_area(region.bbox, r.bbox) >= .95
                       and in_area(r.bbox, region.bbox) >= .95]
            if len(matches) == 1 and (matches[0].group != "image" or boxes[i].get("picture_vote")):
                # Keep the detailed geometry, detection score and current supporting text.
                # The prior category is not a new classifier prediction.
                region = replace(region, group=matches[0].group)
        regions.append(region)
    return replace(page, regions=tuple(regions))


SEMANTIC_FLOOR = .52
SEMANTIC_SUPPORT = .56
SUPPORT_DEPTH = 5
REQUEST_WORDS = frozenset("""
    a an and or as at by for from in into of on the to with about which how where what
    after before between showing shown show compare comparing compared versus
    자료 그림 사진 표 도표 차트 그래프 지도 다이어그램 찾아줘 찾아주세요 보여줘 보여주세요
    어디 어디에 있나요 따라 따른 비교한 보여주는 나타낸 표시한
""".split())


def supported_documents(ranked, question, strategy):
    """For longer requests, require corroboration within one authorized version.

    Returns None for unfiltered searches. A word repeated across multiple pages
    is a lead for manual inspection, not a verified answer.
    """
    if not ranked:
        return None
    text = query_text(question)
    words = set(retrieval.tokens(text)) - REQUEST_WORDS
    if not words:
        return {}
    if len(words) < 4:
        return None
    identifiers = {w.casefold() for w in re.findall(r"(?<![A-Za-z0-9])[A-Z][A-Z0-9-]+(?![A-Za-z0-9])", text)}
    terms = set(retrieval.question_terms(text)) - REQUEST_WORDS
    terms = {w for w in terms if len(w) > 1}
    # Broad trend words and their translations do not establish a subject.
    terms -= {"변화", "추이", "추세", "증가", "감소", "change", "changes", "trend", "trends",
              "increase", "decrease"}
    expanded = bool(retrieval.expansion(text))
    korean_query = bool(retrieval.HANGUL.search(text))
    corroborated = set()
    sources = {}
    semantic = set()
    for hit in ranked:
        row = hit.candidate
        body = evidence(row, strategy).text
        if row.region.caption_detail:
            body = row.region.caption_detail.text + "\n" + body
        # A strong match can support only its own document version. Korean queries
        # against non-Korean evidence need the lower floor for cross-language recall.
        threshold = SEMANTIC_FLOOR if korean_query and not retrieval.HANGUL.search(body) else SEMANTIC_SUPPORT
        if hit.cosine is not None and hit.cosine >= threshold:
            semantic.add((row.doc, row.version))
        matched = terms.intersection(retrieval.page_tokens(body))
        doc = sources.setdefault((row.doc, row.version), {})
        local = set()
        for word in matched:
            # Count a plural or an attached particle only once.
            roots = retrieval.stems(word)
            root = roots[0] if roots and roots[0] in terms else word
            if root.endswith("s") and root[:-1] in terms:
                root = root[:-1]
            doc.setdefault(root, set()).add(row.page)
            local.add(root)
        if len(local) >= 2:
            corroborated.add((row.doc, row.version))
    supported = {}
    for key, matched in sources.items():
        lexical = key in corroborated if expanded else len(matched) >= 2
        if key in semantic or identifiers.intersection(matched) or lexical:
            supported[key] = "match"
        elif any(len(pages) >= 3 for pages in matched.values()):
            supported[key] = "review"
    return None if len(semantic) == len(sources) else supported


class LiveVisualIndex:
    contextual = True
    strategy = "D"
    policy = "local-pdf-context-v1"
    confirmation = None
    fusion = None

    def __init__(self, *, detailed=None, references=None, review_notes=None, wide=None, data_queries=None):
        self.reranker = None
        self.image_encoder = None
        self.images = {}
        self.image_count = 0
        self.detailed = os.getenv("AKASHA_VISUAL_DETAILS") == "1" if detailed is None else detailed
        if self.detailed:
            self.policy = "local-pdf-caption-v2"
        self.references = os.getenv("AKASHA_VISUAL_REFERENCES") == "1" if references is None else references
        self.review_notes = (os.getenv("AKASHA_VISUAL_REVIEW_NOTES") == "1"
                             if review_notes is None else review_notes)
        if self.references:
            self.policy = "local-pdf-references-v1" if self.detailed else "local-pdf-references-basic-v1"
        self.wide = os.getenv("AKASHA_VISUAL_WIDE_CAPTIONS") == "1" if wide is None else wide
        if self.wide:
            self.policy += "-wide-v1"
        self.data_queries = self.detailed and (
            os.getenv("AKASHA_VISUAL_DATA_QUERIES") == "1" if data_queries is None else data_queries)
        if self.data_queries:
            self.policy += "-data-v1"
        self.score_memo = WorkspaceScores() if self.detailed and os.getenv("AKASHA_VISUAL_FAST") == "1" else None
        self.lock = Lock()
        self.records = {}
        self.targets = {}
        self.keys = {}
        self.embedded_pages = {}
        self.failures = {}
        self.ocr_missing = {}

    def attach_semantic(self, path, shared):
        if isinstance(shared, dense.Fusion):
            self.fusion = shared

    def pages(self, version):
        with self.lock:
            return {n: page for n, (_, page) in sorted(self.records.get(version, {}).items())}

    def target(self, version, number, token):
        with self.lock:
            return self.targets.get(version, {}).get((number, token))

    def forget(self, version):
        with self.lock:
            if self.score_memo is not None:
                # Detach even if a request is still computing against the old snapshot.
                self.score_memo = WorkspaceScores()
            for mapping in (self.records, self.targets, self.failures, self.ocr_missing, self.embedded_pages):
                mapping.pop(version, None)
            self.image_count -= sum(len(v) for v in self.images.pop(version, {}).values())
            return self.keys.pop(version, set())

    def reference_note(self, candidate, question):
        if not self.review_notes or not question or candidate.region.subtype == "page":
            return None
        with self.lock:
            record = self.records.get(candidate.version, {}).get(candidate.page)
            if not record:
                return None
            page = record[1]
            i = candidate.position
            if not 0 <= i < len(page.reference_notes) or page.regions[i] is not candidate.region:
                return None
            notes = page.reference_notes[i]
        return visual_reference_notes.matching_note(notes, question, REQUEST_WORDS) if notes else None

    def failed(self, version, number):
        with self.lock:
            self.failures.setdefault(version, set()).add(number)

    def problems(self, version):
        with self.lock:
            return len(self.failures.get(version, ())), len(self.ocr_missing.get(version, ()))

    def publish(self, ref, raw, model, *, raster_directory=None):
        page = extract_page(ref.page, raw, detailed=self.detailed, references=self.references, wide=self.wide,
                            data_queries=self.data_queries)
        if self.review_notes and page.regions:
            notes = visual_reference_notes.collect(
                page.regions, raw.get("lines", []), [box["bbox"] for box in raw["boxes"][:64]],
                ref.page, reference_key)
            page = replace(page, reference_notes=notes)
        version = ref.version
        with self.lock:
            pages = self.records.setdefault(version, {})
            previous = pages.get(ref.page)
            if model == "heron" and previous:
                page = retain_picture_types(page, previous[1], raw["boxes"])
            targets = self.targets.setdefault(version, {})
            for region in page.regions:
                if region.subtype != "page":
                    targets[ref.page, region_token(region)] = region
            self.failures.get(version, set()).discard(ref.page)
            if previous and previous[1].regions and (not page.regions or previous[0] == "heron" and model == "s"):
                return page
            self.image_count -= len(self.images.get(version, {}).pop(ref.page, {}))
            pages[ref.page] = model, page
            self.embedded_pages.get(version, set()).discard(ref.page)
            missing = self.ocr_missing.setdefault(version, set())
            if raw.get("ocr_status") in ("failed", "unavailable"):
                missing.add(ref.page)
            else:
                missing.discard(ref.page)
        self.embed_page(ref, (lambda: visual_appearance.verified_raster(raster_directory, raw))
                        if raster_directory is not None else None)
        return page

    def missing_embeddings(self, version, number=None):
        with self.lock:
            records = self.records.get(version, {})
            missing = []
            for n in records if number is None else (number,):
                if n not in records:
                    continue
                regions = records[n][1].regions
                if (self.fusion is not None and n not in self.embedded_pages.get(version, ())
                        and any(r.context or r.caption_detail for r in regions)):
                    missing.append(n)
                elif (self.image_encoder is not None and n not in self.images.get(version, {})
                      and any(r.subtype != "page" for r in regions)):
                    missing.append(n)
            return missing

    def embed_page(self, ref, raster):
        """Use the retained, current layout, including captions, without running detection or OCR again."""
        version = ref.version
        with self.lock:
            record = self.records.get(version, {}).get(ref.page)
            if not record:
                return
            page = record[1]
            fusion = self.fusion
            rows = []
            if fusion is not None and ref.page not in self.embedded_pages.get(version, ()):
                rows = [evidence(Candidate(ref.document_id, version, ref.page, i, r), self.strategy)
                        for i, r in enumerate(page.regions) if r.context]
                rows.extend(caption_evidence(Candidate(ref.document_id, version, ref.page, i, r))
                            for i, r in enumerate(page.regions) if r.caption_detail)
                self.keys.setdefault(version, set()).update(dense.row_key(row) for row in rows)
            encoder = self.image_encoder if ref.page not in self.images.get(version, {}) else None
        if rows:
            try:
                for start in range(0, len(rows), 2):
                    if self.fusion is not fusion:
                        return
                    fusion.fill(rows[start:start + 2], batch=2)
                with self.lock:
                    if self.records.get(version, {}).get(ref.page) is record:
                        self.embedded_pages.setdefault(version, set()).add(ref.page)
            except (OSError, RuntimeError, ValueError, sqlite3.Error):
                pass  # A missing visual vector still permits lexical search.
        if encoder is not None and raster is not None and encoder is self.image_encoder:
            self._index_images(ref, raster, page, encoder)

    def _index_images(self, ref, raster, page, encoder):
        boxes = list(dict.fromkeys(r.bbox for r in page.regions if r.subtype != "page"))
        if not boxes:
            return
        try:
            vectors = encoder.encode(raster(), boxes)
        except Exception as error:
            visual_appearance.LOG.warning("Image indexing skipped (%s)", type(error).__name__)
            return
        with self.lock:
            current = self.records.get(ref.version, {}).get(ref.page)
            if (current and current[1] is page and ref.page not in self.images.get(ref.version, {})
                    and self.image_count + len(vectors) <= visual_appearance.MAX_VECTORS):
                self.images.setdefault(ref.version, {})[ref.page] = vectors
                self.image_count += len(vectors)

    def _image_leads(self, eligible, question, timing):
        # The caller has already applied guest, source and version restrictions.
        # Build the shortlist from this request only, never the whole feature store.
        candidates = {}
        with self.lock:
            for row in eligible:
                if row.region.subtype == "page":
                    continue
                vector = self.images.get(row.version, {}).get(row.page, {}).get(row.region.bbox)
                if vector is not None:
                    candidates.setdefault(visual_appearance.location(row), (row, vector))
        if not candidates:
            return []
        rows, vectors = zip(*candidates.values())
        try:
            started = perf_counter()
            scores = self.image_encoder.similarities(question, vectors)
            if timing is not None and scores:
                timing["visual_image"] = (perf_counter() - started) * 1000
            return visual_appearance.select(rows, scores)
        except Exception as error:
            visual_appearance.LOG.warning("Image search skipped (%s)", type(error).__name__)
            return []

    def search_tiers(self, eligible, question, limit, *, timing=None, image_hits=None):
        use_images = embedding_search.enabled() and self.image_encoder is not None and visual_appearance.appearance_query(question)
        brief = (visual_data.topic(question) if self.data_queries and limit > 0
                 and embedding_search.enabled() and self.fusion is not None and not visual_caption_rank.INTENT.search(question)
                 else None)
        if use_images or brief:
            eligible = list(eligible)
        matches, review = self._text_tiers(eligible, question, limit, timing=timing)
        if brief and not matches and not review:
            # Retry only on abstention. Preserve the full question for the
            # relevance check and never promote a retry to primary evidence.
            leads, uncertain = self._text_tiers(eligible, question, limit, timing=timing, topic=brief)
            roots = visual_caption_rank.subject_terms(brief, REQUEST_WORDS)
            review = [(c, v) for c, v in leads + uncertain
                      if c.region.subtype != "page" and any(
                          part.source == "native" and part.page == c.page
                          and any(retrieval.HANGUL.search(root) and root in part.text for root in roots)
                          for part in displayed_context(c.region))][:limit]
        if not use_images or len(matches) >= limit:
            return matches, review
        seen = {visual_appearance.location(c) for c, _ in matches + review}
        extra = []
        for row, score in self._image_leads(eligible, question, timing):
            key = visual_appearance.location(row)
            if key not in seen:
                seen.add(key)
                extra.append((row, score))
                if image_hits is not None:
                    image_hits.add(key)
                if len(matches) + len(extra) == limit:
                    break
        # Preserve primary results. Image scores and text scores are not comparable.
        return matches, (extra + review)[:limit - len(matches)]

    def _text_tiers(self, eligible, question, limit, *, timing=None, topic=None):
        memo = self.score_memo
        # Type-only queries must also discover detections with no OCR or caption.
        clean = re.sub(r"\s*(?:(?:찾아|보여)\s*(?:줘|주세요)|찾기|목록|[?.!])+\s*$",
                       "", question.strip()).strip().lower()
        clean = re.sub(r"[을를]$", "", clean)
        kind = TYPES.get(clean)
        pattern = visual_references.REFERENCE if self.references else REFERENCE
        numbered = pattern.fullmatch(clean)
        if kind or numbered or clean in ("그림", "시각 자료", "시각 근거"):
            results = {}
            for row in eligible:
                region = row.region
                if region.subtype == "page" or (kind and region.group != kind):
                    continue
                if numbered and not any(
                        c.kind == "caption" and (match := pattern.match(c.text.lstrip(CAPTION_PREFIX)))
                        and reference_key(match) == reference_key(numbered)
                        for c in displayed_context(region)):
                    continue
                results.setdefault((row.doc, row.version, row.page, region.bbox), (row, region.confidence or 0))
                if len(results) >= limit:
                    break
            return list(results.values()), []
        # Score a reserve of candidates so weak documents cannot crowd out a
        # second supported figure on the same page. Keep the response budget fixed.
        depth = max(limit, SUPPORT_DEPTH)
        terms = visual_caption_rank.subject_terms(question, REQUEST_WORDS) if self.detailed else set()
        fusion = self.fusion if embedding_search.enabled() else None
        rerank = self.detailed and fusion is not None and len(terms) >= 4
        ranked = rank_signals(eligible, topic or question, self.strategy, depth * 2 if fusion else depth,
                              fusion=fusion, floor=SEMANTIC_FLOOR, lexical_floor=0.,
                              include_siblings=True, detailed=self.detailed, rerank_views=rerank)
        if fusion and not any(hit.cosine is not None for hit in ranked):
            ranked = ranked[:depth]
        if rerank and any(hit.body_rank is not None for hit in ranked):
            scored = visual_caption_rank.assess(ranked, question, terms)
            matches, review = [], []
            for value, hit, direct in scored[:limit]:
                target = matches if direct and hit.candidate.region.subtype != "page" else review
                target.append((hit.candidate, value))
            if self.reranker is not None:
                if not scored and limit > 0:
                    review = self.reranker.recover(
                        question, ranked, visual_caption_rank.requested_kind(question), timing, memo=memo)
                else:
                    self.reranker.reorder(question, matches, review, timing, memo=memo, terms=terms)
            return matches, review
        support = supported_documents(ranked, question, self.strategy)
        matches, review = [], []
        for hit in ranked:
            row = hit.candidate
            status = "match" if support is None else support.get((row.doc, row.version))
            if not status:
                continue
            if len(matches) + len(review) >= depth:
                break
            uncertain = status == "review" or not hit.lexical or row.region.subtype == "page"
            (review if uncertain else matches).append((row, hit.score))
        matches, review = matches[:limit], review[:max(0, limit - len(matches))]
        if (rerank and self.reranker is not None and self.reranker.verify_regions
                and (matches or review) and retrieval.HANGUL.search(question)):
            self.reranker.reorder(question, matches, review, timing, memo=memo,
                                  terms=terms, fallback=True)
        return matches, review
