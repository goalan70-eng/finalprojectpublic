"""Authorized citation, preview, download and original-page responses."""
import base64
from dataclasses import asdict
from html import escape
from io import BytesIO
import json
import re
from time import perf_counter

from . import capture_links, source_media
from .contracts import Failure
from .docx_tables import cells_at
from .domain import displayed_value
from .domain.adjudication import visible_page_text
from .native_numbers import PPTX_COORDINATES, pptx_at
from .office import office_preview
from .office_render import docx_section_picture, slide_picture
from .pdf_tables import PDF_RENDER_LOCK, pdf_cell_at
from .public_excerpt import without_unbound_numbers
from .sheet_facts import cell_at as sheet_cell_at
from .sheet_preview import sheet_preview
from .source_media import THUMBNAIL_SIDE, page_picture
from .source_observation_ingestion import STALE_REASON, is_stale
from .validation import check_original
from .visual_index import LABELS as VISUAL_LABELS, Region
from .web_contract import DIGEST, EVIDENCE, MEDIA, citation_url


def citation_position(query):
    requested = set(query) - {"version", "current"}
    if not requested:
        return None, None
    if requested == {"observation"}:
        values = query["observation"]
        if len(values) != 1 or not re.fullmatch(r"source-cell-[0-9a-f]{64}", values[0]):
            raise ValueError("Invalid observation identity")
        return "observation", values[0]
    if requested == {"table", "row", "column"}:
        kind = "cell"
    elif any(requested == set(keys) for keys in PPTX_COORDINATES.values()):
        kind = "native"
    else:
        raise ValueError("Invalid source position")
    if not all(len(query[key]) == 1 and re.fullmatch(r"[0-9]{1,8}", query[key][0]) for key in requested):
        raise ValueError("Invalid cell position")
    return kind, {key: int(query[key][0]) for key in requested}


def page_html(source, loc):
    import pypdfium2

    data = BytesIO()
    with PDF_RENDER_LOCK, pypdfium2.PdfDocument(source["original"]) as pdf:
        page = pdf[loc["number"] - 1]
        try:
            width, height = page.get_size()
            bitmap = page.render(scale=min(1.5, 1050 / max(width,height)))
            try:
                rendered = bitmap.to_pil()
                if cell := loc.get("cell") or loc.get("observation"):
                    from PIL import ImageDraw
                    x0,y0,x1,y1 = cell["bbox"]
                    if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height):
                        raise ValueError("Invalid PDF cell bounds")
                    xscale,yscale = rendered.width/width,rendered.height/height
                    ImageDraw.Draw(rendered).rectangle((x0*xscale,y0*yscale,x1*xscale,y1*yscale),
                                                        outline="#b91c1c",width=2)
                if region := loc.get("visual_region"):
                    x0, y0, x1, y1 = region.display_bbox or region.bbox
                    from math import ceil, floor
                    bounds = (floor(x0 * rendered.width), floor(y0 * rendered.height),
                              min(rendered.width-1,ceil(x1 * rendered.width)),
                              min(rendered.height-1,ceil(y1 * rendered.height)))
                    if region.full_page_highlight:
                        from PIL import ImageDraw
                        ImageDraw.Draw(rendered).rectangle(bounds, outline="#b91c1c", width=3)
                    else:
                        rendered = rendered.crop((bounds[0], bounds[1],
                                                  ceil(x1 * rendered.width), ceil(y1 * rendered.height)))
                rendered = rendered.copy()
            finally:
                bitmap.close()
        finally:
            page.close()
    rendered.save(data,format="PNG",compress_level=2)
    image = base64.b64encode(data.getvalue()).decode("ascii")
    page_image = f'<img alt="PDF {loc["number"]}쪽" src="data:image/png;base64,{image}">'
    if cell := loc.get("cell") or loc.get("observation"):
        attrs = " ".join(f'data-{k}="{cell[k]}"' for k in ("table","row","column"))
        box = escape(json.dumps(cell["bbox"],separators=(",",":")),quote=True)
        name = "원문 표시값" if cell.get("displayed_only") else f'원본 표 {cell["table"]}'
        page_image = (f'<figure id="cited-cell" {attrs} data-bbox="{box}">'
                      f'<figcaption>{name}, {cell["row"]}행 {cell["column"]}열 (붉은 테두리)</figcaption>'
                      f'{page_image}</figure>')
        if declarations := cell.get("declarations"):
            clauses = "".join(f'<li>{escape(item["raw"])}</li>' for item in declarations)
            page_image += f'<h2>원본에 표시된 단위와 집계 조건</h2><ul>{clauses}</ul>'
        if cell.get("historical_binding"):
            page_image += "<p>이전 추출 판본의 원본 위치입니다. 이 판본의 셀은 현재 계산 근거로 사용하지 않습니다.</p>"
    if region := loc.get("visual_region"):
        bbox = escape(json.dumps(region.display_bbox or region.bbox, separators=(",", ":")), quote=True)
        mode = "full-page-highlight" if region.full_page_highlight else "crop"
        description = "원문 영역" if region.verified_boundary else "자동 검출 후보 · 붉은 테두리를 원문에서 확인하세요"
        if region.subtype == "manual":
            description = "· 직접 선택한 영역"
        page_image = (f'<figure id="cited-visual-region" data-mode="{mode}" data-bbox="{bbox}">{page_image}'
                      f'<figcaption>{VISUAL_LABELS[region.group]} {description}</figcaption></figure>')
    return f'<h1>PDF {loc["number"]}쪽</h1>{page_image}'


class CitationRoutes:
    def citation(self, catalog, key, action, query):
        versions = query.get("version",[])
        if not EVIDENCE.fullmatch(key) or len(versions) != 1 or not DIGEST.fullmatch(versions[0]):
            return self.denied()
        version = versions[0]
        scope = self.app.scope
        # Details and page turns normally need only metadata. An unmeasured legacy
        # document may need its physical page count once, after authorization.
        started = perf_counter()
        with_original = action not in ("", "artifacts", "goto", "preview")
        # goto (the viewer's page turner): the same document's position `number`, answered as that position's own
        # details; `number` is not a position inside this citation.
        goto = query.get("number") if action == "goto" else None
        if action == "goto":
            query = {name: values for name, values in query.items() if name != "number"}
            if goto is None or len(goto) != 1 or not re.fullmatch(r"[1-9][0-9]{0,6}", goto[0]):
                raise ValueError("Invalid position number")
        file_candidate = self.app.capacity is not None and action in ("download", "preview", "thumbnail")
        source = scope.source(catalog,key,include_original=with_original and not file_candidate)
        if source is not None and file_candidate:
            if action == "download" or source["format"] == "pdf":
                source = dict(source, original=self.app.upload_dir / f'{version}.{source["format"]}')
            else:
                source = scope.source(catalog, key, include_original=True)
        current = query.get("current")
        if current is not None and current != ["1"]:
            raise ValueError("Invalid current citation selector")
        if source is None or source["version"] != version:
            return self.denied()

        def still_allowed():
            return (scope.allows_evidence(catalog, key, version) and
                    (current is None or self.version_snapshot(catalog).get(source["document_id"]) == (version, True)))

        if current is not None and not still_allowed():
            return self.denied()
        if with_original:
            check_original(source["original"],version)
        source_ms = (perf_counter() - started) * 1000
        loc = {k:source[k] for k in ("kind","number","printed_label")}
        capture = None
        if "capture" in query:
            if (action not in ("", "preview", "thumbnail") or len(query["capture"]) != 1
                    or set(query) - {"version", "current", "capture"}):
                return self.denied()
            capture = self.app.capture_links.resolve(key, version, current is not None, query["capture"][0])
            if capture is None:
                return self.denied()
            if capture.display_number is not None:
                # Render only the signed physical location. Discard the anchor's text, native
                # values and printed label: none belong to this page.
                loc.update(number=capture.display_number, printed_label=None, display_only=True)
                source = dict(source, number=capture.display_number, text="", payload=None, printed_label=None)
            if capture.group != "page":
                loc["capture"] = asdict(capture)
            if action == "preview" and source["format"] == "pdf" and capture.bbox:
                manual = capture.group == "manual"
                loc["visual_region"] = Region("visual" if manual else capture.group, "manual" if manual else "capture",
                                               capture.bbox, None, verified_boundary=False, full_page_highlight=True)
        visual_position = query.get("visual_region")
        if visual_position is not None:
            if (
                len(visual_position) != 1
                or not re.fullmatch(r"[0-9]{1,2}|v[0-9a-f]{24}|m[0-9a-f]{24}", visual_position[0])
                or set(query) != {"version", "current", "visual_region"}
                or current is None or source["format"] != "pdf" or action not in ("", "preview")
            ):
                return self.denied()
            token = visual_position[0]
            if token.startswith("m"):
                visual_region = self.app.manual_regions.lookup(version, loc["number"], token)
                if visual_region is None:
                    return self.denied()
            elif self.app.visual_index is None:
                return self.denied()
            elif token.startswith("v"):
                live = self.app.live_visual
                visual_region = live and live.target(version, loc["number"], token)
                if visual_region is None or not visual_region.full_page_highlight:
                    return self.denied()
            else:
                if self.app.visual_index is self.app.live_visual:
                    return self.denied()
                visual_region = self.app.visual_index.region(version, loc["number"], int(token))
                if visual_region is None or not visual_region.verified_boundary:
                    return self.denied()
            loc["visual_region"] = visual_region
        position_kind, position = citation_position({k: v for k, v in query.items()
                                                    if k not in ("visual_region", "capture")})
        native = json.loads(source["payload"]) if source["payload"] and (action != "download" or position) else {}

        def unavailable():
            # DEC-1: an authorized reader learns that a withdrawn earlier reading
            # awaits refresh; everyone else receives the common denial.
            if is_stale(native, loc["kind"]) and still_allowed():
                return self.json(409, {"status": "refresh_required", "error": STALE_REASON,
                                       "evidence_id": key, "version": version})
            return self.denied()

        if position_kind == "cell":
            if loc["kind"] == "page":
                cell = pdf_cell_at(native,position)
            elif loc["kind"] == "section":
                original_cell = cells_at(native, position)
                cell = (position | {"header": original_cell["column_header"],"row_label": original_cell["row_label"]}
                        if original_cell else None)
            elif loc["kind"] == "sheet":
                cell = sheet_cell_at(native, position)
            else:
                cell = None
            if cell is None:
                return unavailable()
            loc["cell"] = cell
        elif position_kind == "native":
            target = pptx_at(native, position) if loc["kind"] == "slide" else None
            if target is None or target["native_locator"]["slide"] != loc["number"]:
                return unavailable()
            loc["native"] = target["native_locator"]
        elif position_kind == "observation":
            observation = displayed_value.resolve(source, native, position)
            if observation is None:
                return unavailable()
            loc["observation"] = observation
        if loc["kind"] == "section" and native.get("heading"):
            loc["heading"] = native["heading"]

        def physical_count():
            def original():
                full = scope.source(catalog, key)
                if full is None or full["version"] != version:
                    return None
                check_original(full["original"], version)
                return full["original"]

            return source_media.viewer_extent(catalog, source["document_id"], loc["kind"], version, original)

        if not still_allowed():
            return self.denied()
        if action == "goto":
            if position_kind is not None:
                raise ValueError("A position number takes no cell")
            number = int(goto[0])
            target = catalog.evidence_at(source["document_id"], loc["kind"], number)
            if target is not None:
                return self.citation(catalog, target, "", query)
            if number <= (physical_count() or 0):
                # Use the same scoped viewer-only link as an explicit chat location.
                page = capture_links.Location("page", display_number=number)
                token = self.app.capture_links.token(key, version, current is not None, page)
                return self.citation(catalog, key, "", dict(query, capture=[token]))
            return self.json(404, {"status": "unavailable", "error": "position_unavailable"})
        if not action:
            total = physical_count()
            positions = (list(range(1, total + 1)) if total is not None else
                         catalog.positions(source["document_id"], loc["kind"]))
            if not still_allowed():
                return self.denied()
        if not action and visual_position is not None:
            link = citation_url(key, version, "preview", current=True) + f"&visual_region={visual_position[0]}"
            return self.json(200, {"status": "ready", "evidence_id": key, "document_id": source["document_id"],
                                   "version": version, "locator": {k: loc[k] for k in ("kind", "number", "printed_label")},
                                   "positions": positions,
                                   "preview_url": link,
                                   "download_url": citation_url(key, version, "download", current=True),
                                   "artifacts_url": citation_url(key, version, "artifacts", current=True)})
        if not action:
            focus = "&capture=" + query["capture"][0] if capture else ""
            # A display-only page cannot be looked up again by its borrowed ID alone.
            display = ({"citation_url": citation_url(key, version, current=current is not None) + focus}
                       if loc.get("display_only") else {})
            return self.json(200,{"status":"ready","evidence_id":key,"document_id":source["document_id"],
                                  "version":version,"locator":loc, **display,
                                  "positions":positions,**{
                f"{part}_url":citation_url(key,version,part,loc.get("cell"),loc.get("native"),loc.get("observation"),
                                          current=current is not None) + (focus if part == "preview" else "")
                for part in ("preview","download","artifacts") if part != "artifacts" or not loc.get("display_only")}})
        if action == "download":
            fmt = source["format"]
            return self.reply(200,source["original"],MEDIA[fmt],[("Content-Disposition",f'attachment; filename="original.{fmt}"')])
        if action == "artifacts":
            identity = {"document_id": source["document_id"], "version": version, "evidence_id": key}
            items = native.get("items",[]) + [
                {**item, "native_source": {**item["native_source"], **identity}}
                for item in native.get("pptx_artifacts", [])
            ]
            warnings = ["scope_unavailable"] if any(item["scope"] is None for item in items) else []
            if items and native.get("unavailable_reason")=="native_unit_or_chart_structure_unavailable":
                warnings.append(native["unavailable_reason"])
            result = {"status":"ready","items":items,"warnings":warnings} if items else {
                "status":"unavailable","items":[],"reason":
                native.get("unavailable_reason","native_values_unavailable")}
            if native.get("pptx_refusals"):
                result["native_limitations"] = native["pptx_refusals"]
            if native.get("pdf_refusals"):
                result["native_limitations"] = native["pdf_refusals"]
            return self.json(200, result)
        if action == "thumbnail":
            # A small picture of a PDF page, PPTX slide, or DOCX chart/image section under access and version checks.
            fmt_kind = (source["format"], loc["kind"])
            if capture and capture.group != "page":
                try:
                    image = capture_links.picture(source, native, capture)
                except (OSError, RuntimeError, IndexError, ValueError):
                    image = None
                if not image:
                    return self.json(404, {"status": "unavailable", "error": "thumbnail_unavailable"})
            elif fmt_kind == ("pdf", "page"):
                image = page_picture(source["original"], loc["number"], THUMBNAIL_SIDE)
            elif fmt_kind == ("pptx", "slide"):
                image = slide_picture(source["original"], loc["number"], THUMBNAIL_SIDE)
            elif fmt_kind == ("docx", "section"):
                image = docx_section_picture(source["original"], loc["number"], THUMBNAIL_SIDE)
                if image is None:
                    return self.json(404, {"status": "unavailable", "error": "thumbnail_unavailable"})
            else:
                return self.json(404, {"status": "unavailable", "error": "thumbnail_unavailable"})
            if image is None:
                raise Failure("source_resolution", "source_preview_unavailable")
            if not still_allowed():
                return self.denied()
            return self.reply(200, image, "image/png")
        if action == "preview":
            raster_ms = verify_ms = io_ms = 0.0
            pdf = source["format"] == "pdf"
            preview_key = (version, loc["number"], tuple(sorted((k, tuple(v)) for k, v in query.items()
                                                               if k not in ("current", "version"))))
            content = self.app.preview_get(preview_key) if pdf else None
            cached = content is not None
            try:
                if not cached:
                    step = perf_counter()
                    original = scope.source(catalog, key)
                    if original is None or original["version"] != version:
                        return self.denied()
                    io_ms = (perf_counter() - step) * 1000
                    step = perf_counter()
                    check_original(original["original"], version)
                    verify_ms = (perf_counter() - step) * 1000
                    step = perf_counter()
                    if pdf:
                        content = page_html(original, loc)
                        self.app.preview_keep(preview_key, content)
                    elif loc["kind"] == "sheet":
                        content = sheet_preview(original, loc, native)
                    else:
                        content = office_preview(original, loc, native)
                    raster_ms = (perf_counter() - step) * 1000
            except (RuntimeError, IndexError, ValueError) as error:
                raise Failure("source_resolution","source_preview_unavailable") from error
            if source["format"] != "pdf" and (observation := loc.get("observation")):
                positions = {"table": "표", "shape": "도형", "row": "행", "column": "열",
                             "series": "계열", "category": "범주"}
                coordinates = " · ".join(f"{label} {observation[key]}"
                                        for key, label in positions.items() if key in observation)
                content += (f'<article id="cited-observation" data-source-cell="{observation["source_cell_id"]}">'
                            f'<h2>원문 표시값</h2><p>{coordinates}</p>'
                            f'<p>{escape(observation["row_label"])} / {escape(observation["header"])}</p>'
                            f'<pre id="original-observation-value">{escape(observation["raw"])}</pre></article>')
            source_text = source["text"]
            if loc["kind"] == "page":
                source_text = visible_page_text(version, loc["number"], source_text)
            detail = ""
            if "visual_region" not in loc and source["format"] not in ("docx", "xlsx", "csv"):
                # Sheets and visual crops already show the exact requested range.
                projected, notice = without_unbound_numbers(source_text)
                detail = f'<p>{escape(notice)}</p>' if notice else ""
                detail += f'<pre>{escape(projected)}</pre>'
            html = (f'<!doctype html><html lang="ko"><meta charset="utf-8"><title>원본 근거</title>'
                    f'<style>img{{max-width:100%;height:auto}} pre{{white-space:pre-wrap}}</style>'
                    f'<main data-version="{version}" data-kind="{loc["kind"]}" data-number="{loc["number"]}">'
                    f'{content}{detail}</main></html>')
            if not still_allowed():
                return self.denied()
            timings = (f"source;dur={source_ms:.3f}, original_io;dur={io_ms:.3f}, "
                       f"verify;dur={verify_ms:.3f}, render;dur={raster_ms:.3f}, "
                       f'preview_cache;desc="{("hit" if cached else "miss")}", '
                       f"total;dur={(perf_counter()-started)*1000:.3f}")
            return self.reply(200,html.encode(),"text/html; charset=utf-8",[("Server-Timing",timings)])
        return self.denied()
