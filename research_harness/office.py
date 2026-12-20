"""Native OOXML text, locator and cached chart values for local evidence."""

from base64 import b64encode
from decimal import Decimal, InvalidOperation, localcontext
from hashlib import sha256
from html import escape
from io import BytesIO
import posixpath
import re
from zipfile import BadZipFile, ZipFile
from xml.etree import ElementTree as ET

from . import office_units
from .contracts import ExtractedSpan, Failure, Locator
from .docx_tables import extract_table, observe_table, preview_table
from .native_numbers import pptx_at, pptx_coordinates, pptx_rows
from .office_tables import TableContext
from .public_excerpt import without_unbound_numbers
from .source_observations import Declaration, NATIVE_KEY, ObservationBatch

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
C = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
WP = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"
EIA_NATIVE_VERSION = "344ea0238594e16639f3810bc31993dce317fd1a628a73eb55176ce573e55009"
OBSERVATION_PARSERS = {"docx": "office-word-grid/1", "pptx": "office-drawingml-cache/1"}
_RASTER_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff")


class Package:
    def __init__(self, archive):
        self.archive = archive
        entries = archive.infolist()
        self.names = set(archive.namelist())
        if len(self.names) != len(entries) or len(entries) > 10000 or sum(x.file_size for x in entries) > 256 * 1024 * 1024:
            raise ValueError("Unsupported package size")

    def xml(self, name):
        data = self.archive.read(name)
        if len(data) > 16 * 1024 * 1024 or b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
            raise ValueError("Unsupported XML part")
        return ET.fromstring(data)

    def relationships(self, part):
        root, file = posixpath.split(part)
        rel = posixpath.join(root, "_rels", file + ".rels")
        if rel not in self.names:
            return {}
        result = {}
        for item in self.xml(rel):
            if item.attrib.get("TargetMode") == "External":
                continue
            address = item.attrib["Target"]
            resolved = posixpath.normpath(address[1:] if address.startswith("/") else posixpath.join(root,address))
            if resolved in self.names and "\\" not in resolved and not resolved.startswith("../"):
                result[item.attrib["Id"]] = (resolved, item.attrib["Type"].rsplit("/",1)[-1])
        return result


def paragraphs(root):
    lines = []
    for p in root.iter(A+"p"):
        parts = []
        for elem in p.iter():
            if elem.tag == A+"t":
                parts.append(elem.text or "")
            elif elem.tag == A+"br":
                parts.append("\n")
            elif elem.tag == A+"tab":
                parts.append("\t")
        lines.extend(part.strip() for part in "".join(parts).split("\n"))
    return lines


def chart_items(pkg, chart_path, scope, locator):
    chart = pkg.xml(chart_path)
    draw = [target for target,kind in pkg.relationships(chart_path).values() if kind=="chartUserShapes"]
    labels = [label for target in draw for label in paragraphs(pkg.xml(target)) if label]
    title_elem = chart.find(".//"+C+"title")
    title = " ".join(paragraphs(title_elem)).strip() if title_elem is not None else ""
    if not title:
        title = labels[0] if labels else ""
    axes = chart.findall(".//"+C+"valAx")
    percent = any("%" in f.attrib.get("formatCode","") for axis in axes for f in axis.findall(C+"numFmt"))
    percent = percent or any(label.casefold().strip() in ("percent", "percentage", "%") for label in labels)
    if not percent or not title:
        return []
    values = []
    for series in chart.iter(C+"ser"):
        name = series.find(f"{C}tx//{C}v")
        cats = series.find(C+"cat")
        quantities = series.find(C+"val")
        if name is None or not name.text or cats is None or quantities is None:
            return []
        # Multi-level categories need their own interpretation.
        if cats.find(".//"+C+"multiLvlStrCache") is not None:
            return []
        def indexed(node):
            return {int(p.attrib["idx"]):p.findtext(C+"v") for p in node.iter(C+"pt")}
        categories, amounts = indexed(cats), indexed(quantities)
        if not amounts or amounts.keys() != categories.keys():
            return []
        for index in sorted(amounts):
            raw, category = amounts[index], categories[index]
            try:
                number = Decimal(raw)
            except (InvalidOperation, TypeError):
                return []
            if not category or not number.is_finite() or abs(number.adjusted()) > 64:
                return []
            with localcontext() as context:
                context.prec = max(28, len(number.as_tuple().digits) + 2)
                value = format(number.scaleb(2),"f")
            values.append({"period":category,"scenario":name.text,"value":value,"native_value":raw})
    if not values:
        return []
    common = {"title":title,"definition":title,"scope":scope,"unit":"%",
              "locator":{"kind":"slide","number":locator.number,"printed_label":None},
              "source_part":chart_path,"rows":values}
    years = [label for label in labels if re.fullmatch(r"\d{4}",label)]
    marker = next((label for label in labels
                   if " ".join(label.casefold().split()) == "history projections"),None)
    if marker and len(years) == 1 and any(row["period"] == years[0] for row in values):
        common["period_note"] = f"{years[0]} · {' / '.join(marker.split())}"
    return [dict(common,kind="chart"), dict(common,kind="table",title=title+" · 원천 값")]


def pptx(pkg, original):
    from .pptx_native import extract
    from .pptx_observations import observations

    # The original reader also accepts lightweight OOXML packages without OPC
    # content types. Keep their original cached category/series surface.
    minimal_package = "[Content_Types].xml" not in pkg.names
    native = {} if minimal_package else extract(original, pkg)
    legacy_eia = sha256(original).hexdigest() == EIA_NATIVE_VERSION
    presentation = pkg.xml("ppt/presentation.xml")
    relationships = pkg.relationships("ppt/presentation.xml")
    for number, slide_id in enumerate(presentation.iter(P+"sldId"),1):
        part, kind = relationships[slide_id.attrib[R+"id"]]
        if kind != "slide":
            raise ValueError("Invalid presentation order")
        slide = pkg.xml(part)
        local_rels = pkg.relationships(part)
        lines = [line for line in paragraphs(slide) if line]
        # Diagram (SmartArt) text is kept in a data part of its own, not in the slide part.
        lines += [line for target,typ in local_rels.values() if typ=="diagramData"
                  for line in paragraphs(pkg.xml(target)) if line]
        notes = [line for target,typ in local_rels.values() if typ=="notesSlide"
                 for line in paragraphs(pkg.xml(target)) if line]
        scope = " ".join(line for line in lines+notes if re.match(r"(?i)^(note|scope)\b",line)) or None
        loc = Locator("slide",number)
        items, unsupported = [], False
        for ref in slide.iter(C+"chart"):
            relation = local_rels.get(ref.attrib.get(R+"id"))
            new = []
            if (legacy_eia or minimal_package) and relation and relation[1] == "chart":
                try:
                    new = chart_items(pkg, relation[0], scope, loc)
                except (TypeError, ValueError, KeyError):
                    pass
            items.extend(new)
            unsupported = unsupported or not new
        for item in items[::2]:
            lines.append(item["title"])
            lines.extend(f'{row["period"]} {row["scenario"]} {row["value"]} %' for row in item["rows"])
        artifacts, refusals, agreement, disputed = native.get(part, ([], [], [], []))
        if not lines and not notes:
            lines.extend(dict.fromkeys(item["native_source"]["shape_name"] for item in artifacts))
            lines.extend(dict.fromkeys(row["native_locator"]["shape_name"] for row in disputed))
            if not lines:
                lines.extend(dict.fromkeys(entry["native_locator"]["shape_name"] for entry in refusals))
        legacy_items = items if legacy_eia or minimal_package else []
        if legacy_items:
            # The frozen EIA interpretation is independent of the bounded new adapter.
            legacy_parts = {item["source_part"] for item in legacy_items}
            artifacts = [item for item in artifacts if item["source_part"] not in legacy_parts]
            refusals = [failure for failure in refusals if
                        failure["native_locator"].get("chart_part") not in legacy_parts]
            disputed = [row for row in disputed if row["native_locator"].get("chart_part") not in legacy_parts]
        payload = {"items":legacy_items,"source_part":part,
                   "pptx_artifacts":artifacts,"pptx_refusals":refusals,
                   "pptx_agreement":agreement,"pptx_disputed":disputed,"unavailable_reason":
                   "native_unit_or_chart_structure_unavailable" if
                   refusals or (unsupported and not artifacts) else "native_values_unavailable"}
        cells, tables, charts, limits = observations(pkg, slide, part, pptx_rows(payload))
        limits.extend(entry["reason"] for entry in refusals)
        if any(ref.get(R+"id") and not charts for ref in slide.iter(C+"chart")):
            limits.append("chart_structure_unavailable")
        payload.update(office_table_sources=tables, office_chart_sources=charts)
        payload.update(ObservationBatch(parser=OBSERVATION_PARSERS["pptx"], cells=tuple(cells),
                                        limitations=tuple(dict.fromkeys(limits))).native_payload())
        yield ExtractedSpan(loc,"\n".join(lines+notes),payload)


def word_content(node):
    """Source-order text of a Word node, and (footnote ID, character offset) for each reference.

    Runs are joined as written: Word may split one word across runs. Tabs and breaks
    count only inside a run; w:tab elsewhere defines a tab stop, not a character. A non-breaking hyphen
    (w:noBreakHyphen) is a hyphen; before docx v3 it was dropped ("2019-20" stored as "201920").
    A text box is saved twice (drawing and VML fallback) and is read once, one line per
    paragraph of the box.
    """
    parts, references = [], []

    def walk(element):
        for child in element:
            if child.tag == W+"t":
                parts.append(child.text or "")
            elif element.tag == W+"r" and child.tag in (W+"tab",W+"ptab"):
                parts.append("\t")
            elif element.tag == W+"r" and child.tag in (W+"br",W+"cr"):
                parts.append("\n")
            elif element.tag == W+"r" and child.tag == W+"noBreakHyphen":
                # Word writes a non-breaking hyphen as an element, not a character ("2019-20", "like-for-like");
                # it is read as a hyphen. An optional (soft) hyphen is not shown and adds nothing.
                parts.append("-")
            elif child.tag == W+"footnoteReference":
                references.append((child.attrib[W+"id"],sum(map(len,parts))))
            elif child.tag == MC+"AlternateContent":
                chosen = child.find(MC+"Choice")
                chosen = child.find(MC+"Fallback") if chosen is None else chosen
                if chosen is not None:
                    walk(chosen)
            elif child.tag == W+"txbxContent":
                for block in child:
                    if parts and not parts[-1].endswith("\n"):
                        parts.append("\n")
                    walk(block)
                parts.append("\n")
            else:
                walk(child)

    walk(node)
    return "".join(parts), references


def word_text(node):
    return word_content(node)[0].strip()


def _plain_body_paragraph(node):
    """Only ordinary text runs can establish a prose region for publication."""
    run_parts = (W+"rPr", W+"t", W+"footnoteReference")
    return all(child.tag == W+"pPr" or
               (child.tag == W+"r" and all(part.tag in run_parts for part in child))
               for child in node)


def heading(paragraph):
    style = paragraph.find(f"{W}pPr/{W}pStyle")
    outline = paragraph.find(f"{W}pPr/{W}outlineLvl")
    if outline is not None or (style is not None and re.match(r"(?i)heading\d*$",style.attrib.get(W+"val",""))):
        return word_text(paragraph)
    leading = []
    for run in paragraph.findall(W+"r"):
        text = word_content(run)[0]
        if text.strip():
            bold = run.find(f"{W}rPr/{W}b")
            if bold is None or bold.attrib.get(W+"val","true") in ("0","false","off"):
                break
        leading.append(text)
    title = "".join(leading).strip()
    return title if 0 < len(title) <= 180 else ""


def word_table_context(part, before, after):
    """Declarations owned by one Word table through document order alone.

    Only the unbroken run of caption and unit paragraphs directly above the
    table, and note paragraphs directly below it, belong to it. A heading, a
    prose paragraph or another table ends the run, so one declaration never
    reaches a second table.
    """
    captions, units, statements = [], [], []
    for number, text, style in reversed(before):
        declared = office_units.explicit_unit(text)
        caption = office_units.is_caption(text, style)
        if not declared and not caption:
            break
        if caption:
            captions.append(Declaration(text=text, scope="table", marker="table_caption", part=part,
                                        paragraph=number))
        if declared:
            statements.append(text)
            units.append(Declaration(text=declared[0], scope="table", marker="unit_declaration", part=part,
                                     paragraph=number))
    notes, marked = [], []
    for number, text in after:
        marker, _ = office_units.note(text)
        declaration = Declaration(text=text, scope="table", marker="table_note", part=part, paragraph=number)
        if office_units.symbol_marker(marker):
            marked.append(declaration.model_copy(update={"scope": "cell", "marker": marker}))
        notes.append(declaration)
    limits = []
    distinct = {office_units.norm(unit.text) for unit in units}
    if len(distinct) > 1:
        limits.append("conflicting_unit_declarations")
        units = []
    units = list({office_units.norm(unit.text): unit for unit in reversed(units)}.values())
    evidence = {"declarations": [d.model_dump(mode="json", exclude_none=True)
                                 for d in (*reversed(captions), *units, *notes)]}
    return TableContext(units=tuple(units), notes=tuple(reversed(captions)) + tuple(
        note for note in notes if note not in marked), marked_notes=tuple(marked),
        limitations=tuple(limits), evidence=evidence)


def body_blocks(node):
    """Paragraphs and tables in document order, looking through block content controls (w:sdt) and custom XML."""
    for child in node:
        if child.tag == W+"sdt":
            content = child.find(W+"sdtContent")
            if content is not None:
                yield from body_blocks(content)
        elif child.tag == W+"customXml":
            yield from body_blocks(child)
        else:
            yield child


def docx_word_drawings(node, doc_rels):
    """Collect `(chart_parts, image_parts)` inside a Word XML subtree, respecting AlternateContent."""
    charts, images = [], []

    def walk(element, shape_name=""):
        if element.tag == MC + "AlternateContent":
            chosen = element.find(MC + "Choice")
            chosen = element.find(MC + "Fallback") if chosen is None else chosen
            if chosen is not None:
                walk(chosen, shape_name)
            return
        if element.tag == WP + "docPr":
            shape_name = element.attrib.get("name") or element.attrib.get("descr") or shape_name
        elif element.tag == C + "chart":
            rel = doc_rels.get(element.attrib.get(R + "id"))
            if rel and rel[1] == "chart":
                charts.append((rel[0], shape_name))
            return
        elif element.tag == A + "blip":
            rel = doc_rels.get(element.attrib.get(R + "embed") or element.attrib.get(R + "link"))
            if rel and rel[1] == "image" and rel[0].lower().endswith(_RASTER_EXTS):
                images.append(rel[0])
            return
        local_name = shape_name
        for child in element:
            if child.tag == WP + "docPr":
                local_name = child.attrib.get("name") or child.attrib.get("descr") or local_name
            walk(child, local_name)

    walk(node)
    return charts, list(dict.fromkeys(images))


def word_block_text(block):
    """Use the same section boundaries for extracted evidence and Word previews."""
    if block.tag == W + "tbl":
        return "\n".join(" | ".join(word_text(cell) for cell in row.findall(W+"tc"))
                         for row in block.findall(W+"tr"))
    return word_text(block)


def docx(pkg):
    from .pptx_observations import Unbound, _series, _text

    part = "word/document.xml"
    body = pkg.xml(part).find(W+"body")
    doc_rels = pkg.relationships(part)
    footnotes = {}
    for target, kind in doc_rels.values():
        if kind == "footnotes":
            for element in pkg.xml(target).findall(W+"footnote"):
                if element.attrib.get(W+"type") is None:
                    footnotes[element.attrib[W+"id"]] = word_text(element)
    groups = []
    current = []
    table_sources = []
    chart_sources = []
    chart_cells = []
    chart_limits = []
    image_parts = []
    name = ""
    paragraph_number = 0
    table_number = 0
    chart_number = 0
    preamble = []   # paragraphs since the last table or heading: (number, text, style)
    pending = None  # a table whose trailing note paragraphs are still being read

    def finish():
        nonlocal pending
        if pending is None:
            return
        target, slot, node, number, verified, before, after = pending
        context = word_table_context(part, before, after)
        target[slot] = observe_table(node, number, verified, footnotes, word_content, context)
        pending = None

    def collect_drawings(node):
        nonlocal chart_number
        c_parts, i_parts = docx_word_drawings(node, doc_rels)
        for chart_part, shape_name in c_parts:
            finish()
            chart_number += 1
            try:
                tree = pkg.xml(chart_part)
                c_cells, series_meta, issues = _series(tree, chart_part, chart_number, {})
                title = _text(tree.find(f"{C}chart/{C}title")) or shape_name or f"차트 {chart_number}"
                chart_sources.append({
                    "shape": chart_number, "chart_part": chart_part, "title": title,
                    "series": series_meta, "limitations": issues,
                })
                chart_cells.extend(c_cells)
                chart_limits.extend(issues)
            except Unbound as error:
                chart_sources.append({
                    "shape": chart_number, "chart_part": chart_part,
                    "title": shape_name or f"차트 {chart_number}", "series": [], "limitations": [str(error)],
                })
                chart_limits.append(str(error))
            except ET.ParseError:
                chart_limits.append("invalid_chart_xml")
        for media_part in i_parts:
            if media_part not in image_parts:
                image_parts.append(media_part)

    for child in body_blocks(body):
        if child.tag == W+"p":
            text = word_block_text(child)
            title = heading(child) if text else ""
            if title and (current or chart_sources or image_parts):
                finish()
                groups.append((name, current, table_sources, chart_sources, chart_cells, chart_limits, image_parts))
                current = []
                table_sources = []
                chart_sources = []
                chart_cells = []
                chart_limits = []
                image_parts = []
            if text:
                paragraph_number += 1
                style = child.find(f"{W}pPr/{W}pStyle")
                style = style.get(W+"val", "") if style is not None else ""
                if pending is not None and not title and office_units.note(text):
                    pending[6].append((paragraph_number, text))
                else:
                    finish()
                preamble = [] if title else [*preamble, (paragraph_number, text, style)]
                if title:
                    name = title
                # Offsets are positions in the stripped paragraph text. Markers stay out of that
                # text so that search terms and evidence identity are those of the source.
                raw, references = word_content(child)
                lead = len(raw) - len(raw.lstrip())
                current.append({"number":paragraph_number,"text":text,"heading":bool(title),
                                "plain_prose":not title and _plain_body_paragraph(child),
                                "footnotes":[{"id":ref,"text":footnotes[ref],
                                              "offset":min(max(offset-lead,0),len(text))}
                                             for ref,offset in references if ref in footnotes]})
            collect_drawings(child)
        elif child.tag == W+"tbl":
            finish()
            table_number += 1
            text = word_block_text(child)
            verified = extract_table(child, table_number) if text else None
            table_sources.append(None)
            pending = (table_sources, len(table_sources) - 1, child, table_number, verified, preamble, [])
            preamble = []
            if text:
                current.append({"number":None,"text":text,"heading":False,"footnotes":[],
                                "structured_table":verified})
            collect_drawings(child)
    finish()
    if current or chart_sources or image_parts:
        groups.append((name, current, table_sources, chart_sources, chart_cells, chart_limits, image_parts))
    for index, (title, rows, table_sources, c_sources, c_cells, c_limits, i_parts) in enumerate(groups, 1):
        if rows:
            text = "\n".join(row["text"] + "".join("\n" + note["text"] for note in row["footnotes"]) for row in rows)
        elif c_sources:
            text = "\n".join(c["title"] for c in c_sources if c.get("title")) or f"차트 {index}"
        else:
            text = ""
        tables = [table | {"block": index} for index, row in enumerate(rows)
                  if (table := row.pop("structured_table", None))]
        # The paragraph stream, text and section locator are canonical for older clients.
        cells = tuple(cell for observations, _ in table_sources for cell in observations) + tuple(c_cells)
        structures = [structure for _, structure in table_sources]
        limits = tuple(dict.fromkeys([*(limit for structure in structures for limit in structure.get("limitations", ())), *c_limits]))
        batch = ObservationBatch(parser=OBSERVATION_PARSERS["docx"], cells=cells, limitations=limits)
        native_map = {"heading": title, "paragraphs": rows, "source_part": part, "items": [],
                      "structured_tables": tables, "office_table_sources": structures,
                      "office_chart_sources": c_sources}
        if i_parts:
            native_map["office_image_parts"] = i_parts
        yield ExtractedSpan(Locator("section", index), text, native_map | batch.native_payload())


def extract_office(original, kind):
    try:
        with ZipFile(BytesIO(original)) as archive:
            pkg = Package(archive)
            spans = list(pptx(pkg, original) if kind=="pptx" else docx(pkg))
    except (BadZipFile, ET.ParseError, ValueError, KeyError, AttributeError, OSError, RuntimeError) as error:
        raise Failure("extraction","office_parse_failed") from error
    if not any(span.text for span in spans):
        raise Failure("extraction","no_text_layer")
    return spans


def marked_text(text, footnotes):
    """Escape paragraph text and put a marker where each note is referenced.

    Output extracted before offsets were recorded has none and is shown as stored.
    """
    pieces, done = [], 0
    for note in sorted((note for note in footnotes if "offset" in note),key=lambda note: note["offset"]):
        marker = escape(note["id"])
        pieces.append(escape(text[done:note["offset"]]))
        pieces.append(f'<sup data-footnote-id="{marker}" style="white-space:nowrap">[각주 {marker}]</sup>')
        done = note["offset"]
    pieces.append(escape(text[done:]))
    return "".join(pieces)


def office_preview(source, locator, native):
    from .office_render import docx_embedded_image_png, render_chart_png, slide_picture

    capture = locator.get("capture") or {}

    def anchor(kind, index):
        if capture.get("group") == kind and capture.get("index") == index:
            return ' id="cited-visual-region"'
        return ""

    original = source.get("original")
    if source["format"]=="pptx":
        entry = locator.get("native")
        detail = ""
        if entry:
            coords = pptx_coordinates(entry)
            row = pptx_at(native, coords)
            attributes = " ".join(f'data-{key}="{value}"' for key, value in coords.items())
            detail = (f'<article id="cited-native" {attributes}><h2>도형 {coords["shape"]} · '
                      f'{escape(entry["shape_name"])}</h2>')
            if entry["structure"] == "table":
                heads = "".join(f'<th scope="col">{escape(header)}</th>' for header in row.get("source_headers", []))
                cells = "".join(f"<td>{escape(value)}</td>" for value in row.get("source_row", []))
                detail += f'<p>원본 표 {coords["row"]}행 {coords["column"]}열</p>'
                if heads and cells:
                    detail += f'<table border="1"><thead><tr>{heads}</tr></thead><tbody><tr>{cells}</tr></tbody></table>'
            else:
                detail += (f'<p>계열 {coords["series"]} · {escape(row["series_label"])} / 범주 {coords["category"]}'
                           f' · {escape(row["period"])}</p><p>원본 차트 파트 {escape(entry["chart_part"])}</p>')
            raw = escape(row["native_value"])
            detail += (f'<p>원본 값 <strong id="native-raw-value">{raw}</strong> · '
                       f'표시 {escape(row["value"])} {escape(row["unit"])}</p></article>')
        slide_img_html = ""
        if isinstance(original, (bytes, bytearray)):
            obs = locator.get("observation") or {}
            highlight = (entry or {}).get("shape_id") or obs.get("shape")
            png = slide_picture(bytes(original), locator["number"], side=1050, highlight_shape=highlight,
                                highlight_bbox=capture.get("bbox"))
            if png:
                encoded = b64encode(png).decode("ascii")
                attrs = ' id="cited-visual-region"' if capture else ""
                slide_img_html = (f'<figure class="office-slide-preview"{attrs}>'
                                  f'<img alt="원본 슬라이드 {locator["number"]}" src="data:image/png;base64,{encoded}">'
                                  f'<figcaption>원본 슬라이드 {locator["number"]}</figcaption></figure>')
        return (f'<h1>원본 슬라이드 {locator["number"]}</h1>'
                f'<p>네이티브 텍스트와 차트 값 · {escape(native.get("source_part",""))}</p>{slide_img_html}{detail}')
    title = escape(native.get("heading") or "제목 없는 절")
    chunks = [f'<h1>원본 절 {locator["number"]} · {title}</h1>']
    tables = {table["block"]: table for table in native.get("structured_tables", [])}
    for index, row in enumerate(native.get("paragraphs",[])):
        if index in tables:
            chunks.append(preview_table(tables[index], locator.get("cell")))
            continue
        number = row["number"]
        label = f"문단 {number}" if number is not None else "표 텍스트"
        text, notice = (row["text"], None) if number is not None else without_unbound_numbers(row["text"])
        chunks.append(f'<article data-paragraph="{number or ""}"><h2>{label}</h2>'
                      f'<p style="white-space:pre-wrap">{marked_text(text,row["footnotes"])}</p>')
        if notice:
            chunks.append(f'<p>{escape(notice)}</p>')
        shown = set()
        for footnote in row["footnotes"]:
            if footnote["id"] not in shown:
                shown.add(footnote["id"])
                marker = escape(footnote["id"])
                chunks.append(f'<aside data-footnote-id="{marker}" style="white-space:pre-wrap">'
                              f'각주 {marker} · {escape(footnote["text"])}</aside>')
        chunks.append("</article>")
    if isinstance(original, (bytes, bytearray)):
        obs_cells = (native.get(NATIVE_KEY) or {}).get("cells") or []
        for chart_index, chart in enumerate(native.get("office_chart_sources") or [], 1):
            shape = chart.get("shape")
            chart_part = chart.get("chart_part", "")
            chart_title = escape(chart.get("title") or f"차트 {shape}")
            png = render_chart_png(bytes(original), chart_part, side=1050) if chart_part else None
            if png:
                encoded = b64encode(png).decode("ascii")
                chunks.append(
                    f'<figure class="office-chart"{anchor("chart", chart_index)} data-shape="{shape}" data-chart-part="{escape(chart_part)}">'
                    f'<figcaption>원본 차트 {shape} · {chart_title}</figcaption>'
                    f'<img alt="원본 차트 {shape}" src="data:image/png;base64,{encoded}"></figure>'
                )
            rows_for_chart = [c for c in obs_cells if c.get("shape") == shape and "series" in c and "category" in c]
            if rows_for_chart:
                body_rows = "".join(
                    f'<tr><td>{escape(" / ".join(c.get("row_path") or []) or str(c["series"]))}</td>'
                    f'<td>{escape(" / ".join(c.get("column_path") or []) or str(c["category"]))}</td>'
                    f'<td>{escape(str(c.get("raw", "")))}</td></tr>'
                    for c in rows_for_chart[:120]
                )
                chunks.append(
                    f'<table border="1" class="office-chart-values"><caption>{chart_title} · 원천 값</caption>'
                    f'<thead><tr><th>계열</th><th>범주</th><th>값</th></tr></thead>'
                    f'<tbody>{body_rows}</tbody></table>'
                )
        for index, media_part in enumerate(native.get("office_image_parts") or [], 1):
            png = docx_embedded_image_png(bytes(original), media_part, side=1050)
            if png:
                encoded = b64encode(png).decode("ascii")
                chunks.append(
                    f'<figure class="office-image"{anchor("image", index)}>'
                    f'<figcaption>원본 삽입 그림 {index}</figcaption>'
                    f'<img alt="원본 삽입 그림 {index}" src="data:image/png;base64,{encoded}"></figure>'
                )
    return "".join(chunks)
