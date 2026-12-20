"""Pure-Python OOXML chart, PPTX slide, and DOCX visual renderer using Pillow.

All archive access goes through `office.Package` (rejecting XXE, external
relationships, and oversized packages/parts) with no external binaries.
"""

from io import BytesIO
from zipfile import BadZipFile, ZipFile
from xml.etree import ElementTree as ET

from PIL import Image, ImageDraw

from .office_drawing import (
    A, C, CHART_PALETTE, DEFAULT_SLIDE_H, DEFAULT_SLIDE_W, DEFAULT_THEME, DGM, MAX_MEDIA_BYTES,
    MAX_MEDIA_PIXELS, MAX_SIDE, MC, MIN_SIDE, OFFICE_RENDER_VERSION, P, PIC, PRESET_COLORS, R, RASTER_SUFFIXES,
    W, WP, _choose_mc, _clamp_side, _contrast_text, _decode_image, _extract_fill, _font, _safe_int, _text_width,
    _theme_colors, _truncate, _wrap_lines,
)
from .office_charts import render_chart_png, render_chart_xml, _chart_title_text


# ---- PPTX slide renderer ------------------------------------------------------------------------------------------

def slide_count(original: bytes) -> int | None:
    """Number of slides in a stored PPTX package, or None if invalid."""
    from .office import Package

    try:
        with ZipFile(BytesIO(original)) as archive:
            pkg = Package(archive)
            pres = pkg.xml("ppt/presentation.xml")
            return sum(1 for _ in pres.iter(P + "sldId"))
    except (BadZipFile, ET.ParseError, ValueError, KeyError, OSError):
        return None


def _read_xfrm(node: ET.Element | None) -> tuple[int, int, int, int] | None:
    if node is None:
        return None
    off = node.find(A + "off")
    ext = node.find(A + "ext")
    if off is None or ext is None:
        return None
    return _safe_int(off.get("x")), _safe_int(off.get("y")), _safe_int(ext.get("cx")), _safe_int(ext.get("cy"))


def _placeholder_key(sp: ET.Element) -> tuple[str | None, str | None]:
    ph = sp.find(f"{P}nvSpPr/{P}nvPr/{P}ph")
    if ph is None:
        return None, None
    return ph.get("type", "body"), ph.get("idx")


def _collect_placeholders(root: ET.Element | None) -> dict[tuple[str | None, str | None], tuple[int, int, int, int]]:
    out: dict[tuple[str | None, str | None], tuple[int, int, int, int]] = {}
    if root is None:
        return out
    for sp in root.findall(f".//{P}spTree/{P}sp"):
        ph_type, ph_idx = _placeholder_key(sp)
        if ph_type is None and ph_idx is None:
            continue
        box = _read_xfrm(sp.find(f"{P}spPr/{A}xfrm"))
        if box is not None:
            out[(ph_type, ph_idx)] = box
            out.setdefault((ph_type, None), box)
            if ph_idx is not None:
                out.setdefault((None, ph_idx), box)
    return out


def _shape_box(node: ET.Element, sp_pr_tag: str, layout_ph: dict, master_ph: dict) -> tuple[int, int, int, int] | None:
    xfrm_node = node.find(sp_pr_tag) if sp_pr_tag == P + "xfrm" else (node.find(f"{sp_pr_tag}/{A}xfrm") if sp_pr_tag else node.find(A + "xfrm"))
    xfrm = _read_xfrm(xfrm_node)
    if xfrm is not None and xfrm[2] > 0 and xfrm[3] > 0:
        return xfrm
    if node.tag == P + "sp":
        ph_type, ph_idx = _placeholder_key(node)
        for src in (layout_ph, master_ph):
            for key in ((ph_type, ph_idx), (ph_type, None), (None, ph_idx)):
                if key in src:
                    return src[key]
    return None


def _draw_text_body(canvas: Image.Image, draw: ImageDraw.ImageDraw, node: ET.Element,
                    box_px: tuple[float, float, float, float], scale_px: float,
                    theme: dict[str, tuple[int, int, int]], default_bg: tuple[int, int, int] | None):
    tx_body = node.find(P + "txBody")
    if tx_body is None:
        tx_body = node.find(A + "txBody")
    if tx_body is None:
        return
    x0, y0, x1, y1 = box_px
    pad = max(2.0, 4.0 * scale_px)
    inner_w = max(8.0, (x1 - x0) - 2 * pad)
    ph_type, _ = _placeholder_key(node)
    default_pt = 28.0 if ph_type in ("title", "ctrTitle") else 18.0 if ph_type == "subTitle" else 14.0
    default_bold = ph_type in ("title", "ctrTitle")

    cur_y = y0 + pad
    max_y = y1 - pad
    for para in tx_body.findall(A + "p"):
        if cur_y >= max_y:
            break
        runs_text = "".join(t.text or "" for t in para.iter(A + "t")).strip()
        if not runs_text:
            cur_y += max(4.0, default_pt * 0.6 * scale_px)
            continue
        p_pr = para.find(A + "pPr")
        align = p_pr.get("algn", "l") if p_pr is not None else ("ctr" if ph_type == "ctrTitle" else "l")
        has_bullet = False
        if p_pr is not None and p_pr.find(A + "buNone") is None:
            if p_pr.find(A + "buChar") is not None or p_pr.find(A + "buAutoNum") is not None or _safe_int(p_pr.get("lvl"), 0) > 0:
                has_bullet = True
        prefix = "• " if has_bullet else ""
        # Inspect first non-empty run for size, bold, and color
        first_r_pr = para.find(f"{A}r/{A}rPr")
        if first_r_pr is None and p_pr is not None:
            first_r_pr = p_pr.find(A + "defRPr")
        pt = default_pt
        bold = default_bold
        color = _contrast_text(default_bg)
        if first_r_pr is not None:
            if "sz" in first_r_pr.attrib:
                pt = max(6.0, _safe_int(first_r_pr.attrib["sz"], int(default_pt * 100)) / 100.0)
            if "b" in first_r_pr.attrib:
                bold = first_r_pr.attrib["b"] in ("1", "true")
            explicit = _extract_fill(first_r_pr, theme)
            if explicit is not None:
                color = explicit
        # Ensure readable contrast against solid fill if specified identically
        if default_bg is not None and sum(abs(a - b) for a, b in zip(color, default_bg)) < 45:
            color = _contrast_text(default_bg)
        font_px = max(7, int(round(pt * (scale_px * 96.0 / 72.0))))
        font = _font(font_px, bold=bold)
        wrapped = _wrap_lines(draw, prefix + runs_text, font, inner_w)
        line_h = max(font_px + 2, int(round(font_px * 1.24)))
        for line in wrapped:
            if cur_y + font_px > max_y + 2:
                break
            lw = _text_width(draw, line, font)
            if align == "ctr":
                tx = x0 + max(pad, ((x1 - x0) - lw) / 2.0)
            elif align == "r":
                tx = max(x0 + pad, x1 - pad - lw)
            else:
                tx = x0 + pad
            draw.text((tx, cur_y), line, fill=color, font=font)
            cur_y += line_h


def _draw_pptx_table(canvas: Image.Image, draw: ImageDraw.ImageDraw, tbl: ET.Element,
                     box_px: tuple[float, float, float, float], scale_px: float,
                     theme: dict[str, tuple[int, int, int]], text_masked: bool):
    x0, y0, x1, y1 = box_px
    if text_masked:
        draw.rectangle((x0, y0, x1, y1), fill=(255, 255, 255))
        return
    cols = [_safe_int(c.get("w"), 1) for c in tbl.findall(f"{A}tblGrid/{A}gridCol")]
    rows = tbl.findall(A + "tr")
    if not cols or not rows:
        return
    total_w = max(1, sum(cols))
    row_hs = [_safe_int(r.get("h"), 1) for r in rows]
    total_h = max(1, sum(row_hs))
    col_xs = [x0]
    acc = 0.0
    for cw in cols:
        acc += cw
        col_xs.append(x0 + (acc / total_w) * (x1 - x0))
    row_ys = [y0]
    acc = 0.0
    for rh in row_hs:
        acc += rh
        row_ys.append(y0 + (acc / total_h) * (y1 - y0))
    tbl_pr = tbl.find(A + "tblPr")
    first_row_header = tbl_pr is not None and tbl_pr.get("firstRow") in ("1", "true")

    covered: set[tuple[int, int]] = set()
    for ri, tr in enumerate(rows):
        tcs = tr.findall(A + "tc")
        for ci, tc in enumerate(tcs):
            if ci >= len(cols):
                break
            if (ri, ci) in covered or tc.get("hMerge") in ("1", "true") or tc.get("vMerge") in ("1", "true"):
                continue
            rs = max(1, _safe_int(tc.get("rowSpan"), 1))
            cs = max(1, _safe_int(tc.get("gridSpan"), 1))
            for dr in range(rs):
                for dc in range(cs):
                    if dr or dc:
                        covered.add((ri + dr, ci + dc))
            cx0, cy0 = col_xs[ci], row_ys[ri]
            cx1, cy1 = col_xs[min(len(cols), ci + cs)], row_ys[min(len(rows), ri + rs)]
            tc_pr = tc.find(A + "tcPr")
            fill = _extract_fill(tc_pr, theme)
            if fill is None:
                fill = (226, 232, 240) if (first_row_header and ri == 0) else ((248, 250, 252) if ri % 2 == 1 else (255, 255, 255))
            draw.rectangle((cx0, cy0, cx1, cy1), fill=fill, outline=(203, 213, 225))
            txt = "\n".join("".join(t.text or "" for t in p.iter(A + "t")).strip()
                            for p in tc.findall(f"{A}txBody/{A}p")).strip()
            if txt:
                pt = 10.5
                r_pr = tc.find(f".//{A}rPr")
                if r_pr is not None and "sz" in r_pr.attrib:
                    pt = max(6.0, min(18.0, _safe_int(r_pr.attrib["sz"], 1050) / 100.0))
                font_px = max(7, int(round(pt * (scale_px * 96.0 / 72.0))))
                font = _font(font_px, bold=(first_row_header and ri == 0))
                lines = _wrap_lines(draw, txt, font, max(4.0, (cx1 - cx0) - 6))
                ty = cy0 + 3
                for line in lines:
                    if ty + font_px > cy1 - 1:
                        break
                    draw.text((cx0 + 3, ty), line, fill=_contrast_text(fill), font=font)
                    ty += font_px + 2


def _draw_slide_picture(canvas, pkg, child, box, slide_rels):
    px0, py0, px1, py1 = box
    blip = child.find(f"{P}blipFill/{A}blip")
    rid = blip.get(R + "embed") if blip is not None else None
    rel = slide_rels.get(rid) if rid else None
    if rel:
        pic_img = _decode_image(pkg, rel[0])
        if pic_img is not None:
            crop = child.find(f"{P}blipFill/{A}srcRect")
            if crop is not None:
                iw, ih = pic_img.size
                l = max(0, min(iw - 1, int(iw * _safe_int(crop.get("l")) / 100000)))
                t = max(0, min(ih - 1, int(ih * _safe_int(crop.get("t")) / 100000)))
                rr = max(l + 1, min(iw, iw - int(iw * _safe_int(crop.get("r")) / 100000)))
                bb = max(t + 1, min(ih, ih - int(ih * _safe_int(crop.get("b")) / 100000)))
                pic_img = pic_img.crop((l, t, rr, bb))
            tw, th = max(1, int(round(px1 - px0))), max(1, int(round(py1 - py0)))
            resized = pic_img.resize((tw, th), Image.Resampling.LANCZOS)
            canvas.paste(resized, (int(round(px0)), int(round(py0))), resized)


def _draw_slide_graphic(canvas, draw, pkg, child, box, slide_rels, scale_px, theme, text_masked):
    px0, py0, px1, py1 = box
    graphic = child.find(f"{A}graphic/{A}graphicData")
    if graphic is None:
        return
    chart_ref = graphic.find(C + "chart")
    if chart_ref is not None:
        if text_masked:
            draw.rectangle((px0, py0, px1, py1), fill=(255, 255, 255))
        else:
            rel = slide_rels.get(chart_ref.get(R + "id"))
            if rel and rel[1] == "chart":
                try:
                    chart_img = render_chart_xml(
                        pkg.xml(rel[0]), max(60, int(round(px1 - px0))),
                        max(45, int(round(py1 - py0))), theme=theme,
                    )
                    canvas.paste(chart_img, (int(round(px0)), int(round(py0))))
                except Exception:
                    pass
        return
    tbl = graphic.find(A + "tbl")
    if tbl is not None:
        _draw_pptx_table(canvas, draw, tbl, (px0, py0, px1, py1), scale_px, theme, text_masked)
        return
    dgm = graphic.find(DGM + "relIds")
    if dgm is not None:
        if text_masked:
            draw.rectangle((px0, py0, px1, py1), fill=(255, 255, 255))
        else:
            rel = slide_rels.get(dgm.get(R + "dm"))
            if rel and rel[1] == "diagramData":
                try:
                    pts = [line for pt in pkg.xml(rel[0]).iter(DGM + "pt")
                           if pt.get("type") != "doc"
                           for line in ["".join(t.text or "" for t in pt.iter(A + "t")).strip()] if line]
                    if pts:
                        draw.rectangle((px0, py0, px1, py1), fill=(248, 250, 252), outline=(203, 213, 225))
                        cols_d = min(len(pts), 4)
                        cw_d = (px1 - px0 - 16) / cols_d
                        df = _font(max(9, int(11 * scale_px)))
                        for idx_d, txt_d in enumerate(pts[:8]):
                            r_d, c_d = divmod(idx_d, cols_d)
                            bx = px0 + 8 + c_d * cw_d
                            by = py0 + 8 + r_d * max(24, int(34 * scale_px))
                            draw.rounded_rectangle((bx, by, bx + cw_d - 6, by + max(20, int(28 * scale_px))),
                                                   radius=4, fill=(239, 246, 255), outline=(59, 130, 246))
                            draw.text((bx + 6, by + 4), _truncate(draw, txt_d, df, cw_d - 16),
                                      fill=(30, 41, 59), font=df)
                except Exception:
                    pass


def _draw_slide_shape(canvas, draw, child, box, scale_px, theme, bg_fill, text_masked):
    px0, py0, px1, py1 = box
    if text_masked:
        if child.tag == P + "sp" and child.find(f".//{A}t") is not None:
            draw.rectangle((px0 - 1, py0 - 1, px1 + 1, py1 + 1), fill=(255, 255, 255))
        return
    sp_pr = child.find(P + "spPr")
    fill = _extract_fill(sp_pr, theme)
    ln_node = sp_pr.find(A + "ln") if sp_pr is not None else None
    outline = _extract_fill(ln_node, theme) if ln_node is not None and ln_node.find(A + "noFill") is None else None
    if child.tag == P + "cxnSp":
        draw.line((px0, py0, px1, py1), fill=outline or (71, 85, 105), width=max(1, int(1.5 * scale_px)))
    elif fill is not None or outline is not None:
        geom = sp_pr.find(A + "prstGeom") if sp_pr is not None else None
        kind_g = geom.get("prst", "rect") if geom is not None else "rect"
        if kind_g == "ellipse":
            draw.ellipse((px0, py0, px1, py1), fill=fill, outline=outline)
        elif kind_g == "roundRect":
            draw.rounded_rectangle((px0, py0, px1, py1), radius=max(4, int(8 * scale_px)),
                                   fill=fill, outline=outline)
        else:
            draw.rectangle((px0, py0, px1, py1), fill=fill, outline=outline)
    _draw_text_body(canvas, draw, child, (px0, py0, px1, py1), scale_px, theme, fill or bg_fill)


def _render_slide(
    pkg, slide_root, slide_rels, layout_root, master_root, theme,
    slide_w_emu, slide_h_emu, side, highlight_shape, text_masked, locations=None, highlight_bbox=None,
) -> bytes:
    ratio = slide_w_emu / slide_h_emu
    if ratio >= 1.0:
        px_w, px_h = side, max(32, int(round(side / ratio)))
    else:
        px_h, px_w = side, max(32, int(round(side * ratio)))
    emu_to_px = px_w / slide_w_emu
    scale_px = px_w / 960.0  # reference 10 in @ 96 dpi

    canvas = Image.new("RGB", (px_w, px_h), (255, 255, 255))
    draw = ImageDraw.Draw(canvas)

    # Background resolution (slide -> layout -> master)
    bg_fill = None
    for root_node in (slide_root, layout_root, master_root):
        if root_node is None:
            continue
        bg_pr = root_node.find(f"{P}cSld/{P}bg/{P}bgPr")
        if bg_pr is not None:
            bg_fill = _extract_fill(bg_pr, theme)
            if bg_fill is not None:
                break
    if bg_fill is not None and not text_masked:
        draw.rectangle((0, 0, px_w, px_h), fill=bg_fill)

    layout_ph = _collect_placeholders(layout_root)
    master_ph = _collect_placeholders(master_root)
    highlight_box: tuple[float, float, float, float] | None = None

    def shape_box_to_px(child, nv_tag, box_tag, tf) -> tuple[float, float, float, float] | None:
        nonlocal highlight_box
        nv = child.find(f"{nv_tag}/{P}cNvPr")
        sid = _safe_int(nv.get("id") if nv is not None else None, -1)
        box = _shape_box(child, box_tag, layout_ph, master_ph)
        if box is None:
            return None
        x, y, w, h = tf(*box)
        pixel_box = x * emu_to_px, y * emu_to_px, (x + w) * emu_to_px, (y + h) * emu_to_px
        if locations is not None and child.tag in (P + "pic", P + "graphicFrame"):
            kind = ("image" if child.tag == P + "pic" else
                    "table" if child.find(f".//{A}tbl") is not None else "visual")
            locations.append((kind, tuple(v / n for v, n in zip(pixel_box, (px_w, px_h) * 2))))
        if highlight_shape is not None and sid == highlight_shape:
            highlight_box = pixel_box
        return pixel_box

    def render_tree(tree_node: ET.Element | None, tf):
        if tree_node is None:
            return
        for child in tree_node:
            if child.tag == MC + "AlternateContent":
                chosen = _choose_mc(child)
                if chosen is not None:
                    render_tree(chosen, tf)
                continue
            if child.tag == P + "grpSp":
                grp_xfrm = child.find(f"{P}grpSpPr/{A}xfrm")
                off = grp_xfrm.find(A + "off") if grp_xfrm is not None else None
                ext = grp_xfrm.find(A + "ext") if grp_xfrm is not None else None
                ch_off = grp_xfrm.find(A + "chOff") if grp_xfrm is not None else None
                ch_ext = grp_xfrm.find(A + "chExt") if grp_xfrm is not None else None
                if None not in (off, ext, ch_off, ch_ext):
                    ox, oy = _safe_int(off.get("x")), _safe_int(off.get("y"))
                    ocx, ocy = max(1, _safe_int(ext.get("cx"), 1)), max(1, _safe_int(ext.get("cy"), 1))
                    cx0, cy0 = _safe_int(ch_off.get("x")), _safe_int(ch_off.get("y"))
                    ccx, ccy = max(1, _safe_int(ch_ext.get("cx"), 1)), max(1, _safe_int(ch_ext.get("cy"), 1))

                    def sub_tf(x, y, w, h, _tf=tf, _ox=ox, _oy=oy, _ocx=ocx, _ocy=ocy,
                               _cx0=cx0, _cy0=cy0, _ccx=ccx, _ccy=ccy):
                        nx = _ox + (x - _cx0) * (_ocx / _ccx)
                        ny = _oy + (y - _cy0) * (_ocy / _ccy)
                        nw = w * (_ocx / _ccx)
                        nh = h * (_ocy / _ccy)
                        return _tf(nx, ny, nw, nh)

                    render_tree(child, sub_tf)
                else:
                    render_tree(child, tf)
                continue

            if child.tag == P + "pic":
                box = shape_box_to_px(child, P + "nvPicPr", P + "spPr", tf)
                if box is not None:
                    _draw_slide_picture(canvas, pkg, child, box, slide_rels)
                continue

            if child.tag == P + "graphicFrame":
                box = shape_box_to_px(child, P + "nvGraphicFramePr", P + "xfrm", tf)
                if box is not None:
                    _draw_slide_graphic(
                        canvas, draw, pkg, child, box, slide_rels, scale_px, theme, text_masked,
                    )
                continue

            if child.tag in (P + "sp", P + "cxnSp"):
                nv_tag = P + ("nvSpPr" if child.tag == P + "sp" else "nvCxnSpPr")
                box = shape_box_to_px(child, nv_tag, P + "spPr", tf)
                if box is not None:
                    _draw_slide_shape(canvas, draw, child, box, scale_px, theme, bg_fill, text_masked)

    render_tree(slide_root.find(f"{P}cSld/{P}spTree"), lambda x, y, w, h: (x, y, w, h))

    if highlight_bbox is not None:
        highlight_box = tuple(v * n for v, n in zip(highlight_bbox, (px_w, px_h) * 2))
    if highlight_box is not None and not text_masked:
        hx0, hy0, hx1, hy1 = highlight_box
        draw.rectangle((max(0, hx0), max(0, hy0), min(px_w - 1, hx1), min(px_h - 1, hy1)),
                       outline="#b91c1c", width=max(2, int(round(3 * scale_px))))

    out = BytesIO()
    canvas.save(out, format="PNG")
    return out.getvalue()


def slide_picture(original: bytes, number: int, side: int = 1500, *,
                  highlight_shape: int | None = None, text_masked: bool = False,
                  locations=None, highlight_bbox=None) -> bytes | None:
    """Render 1-based slide `number` of a stored PPTX package to PNG bytes."""
    from .office import Package

    side = _clamp_side(side)
    try:
        with ZipFile(BytesIO(original)) as archive:
            pkg = Package(archive)
            pres = pkg.xml("ppt/presentation.xml")
            pres_rels = pkg.relationships("ppt/presentation.xml")
            sld_ids = list(pres.iter(P + "sldId"))
            if not 1 <= number <= len(sld_ids):
                return None
            sld_sz = pres.find(P + "sldSz")
            slide_w_emu = _safe_int(sld_sz.get("cx") if sld_sz is not None else None, DEFAULT_SLIDE_W) or DEFAULT_SLIDE_W
            slide_h_emu = _safe_int(sld_sz.get("cy") if sld_sz is not None else None, DEFAULT_SLIDE_H) or DEFAULT_SLIDE_H

            target = pres_rels.get(sld_ids[number - 1].attrib[R + "id"])
            if not target or target[1] != "slide":
                return None
            slide_part = target[0]
            slide_root = pkg.xml(slide_part)
            slide_rels = pkg.relationships(slide_part)

            layout_part = next((p for p, k in slide_rels.values() if k == "slideLayout"), None)
            layout_root = pkg.xml(layout_part) if layout_part else None
            layout_rels = pkg.relationships(layout_part) if layout_part else {}
            master_part = next((p for p, k in layout_rels.values() if k == "slideMaster"), None)
            master_root = pkg.xml(master_part) if master_part else None
            master_rels = pkg.relationships(master_part) if master_part else {}
            theme_part = (next((p for p, k in master_rels.values() if k == "theme"), None)
                          or ("ppt/theme/theme1.xml" if "ppt/theme/theme1.xml" in pkg.names else None))
            theme = _theme_colors(pkg, theme_part)

            return _render_slide(
                pkg, slide_root, slide_rels, layout_root, master_root, theme,
                slide_w_emu, slide_h_emu, side, highlight_shape, text_masked, locations, highlight_bbox,
            )
    except (BadZipFile, ET.ParseError, ValueError, KeyError, OSError):
        return None


def slide_sketch(original: bytes, number: int, side: int = 400) -> bytes | None:
    """Text-masked RGB PNG of one slide for `reading.fine_detail()` picture detection."""
    return slide_picture(original, number, side=side, text_masked=True)


# ---- DOCX visual renderer -----------------------------------------------------------------------------------------

def docx_embedded_image_png(original: bytes, media_part: str, side: int = 1050) -> bytes | None:
    """Decode and resize an embedded raster image from a DOCX package into PNG bytes."""
    from .office import Package

    side = _clamp_side(side)
    try:
        with ZipFile(BytesIO(original)) as archive:
            pkg = Package(archive)
            img = _decode_image(pkg, media_part)
    except (BadZipFile, ET.ParseError, ValueError, KeyError, OSError):
        return None
    if img is None:
        return None
    w, h = img.size
    if max(w, h) > side:
        img.thumbnail((side, side), Image.Resampling.LANCZOS)
    rgb = Image.new("RGB", img.size, (255, 255, 255))
    rgb.paste(img, (0, 0), img)
    out = BytesIO()
    rgb.save(out, format="PNG")
    return out.getvalue()


def _section_blocks(pkg, body, section_number):
    """Read one section using the same drawing-only and heading boundaries as the text index."""
    from .office import body_blocks, docx_word_drawings, heading, word_block_text

    rels = pkg.relationships("word/document.xml")
    blocks = []
    current = 1
    for child in body_blocks(body):
        if child.tag not in (W + "p", W + "tbl"):
            continue
        text = word_block_text(child)
        if blocks and child.tag == W + "p" and text and heading(child):
            if current == section_number:
                return blocks
            current += 1
            blocks = []
        charts, images = docx_word_drawings(child, rels)
        if text or charts or images:
            blocks.append((text, charts, images))
    return blocks if current == section_number else []


def _docx_blocks(original, section_number):
    from .office import Package

    if section_number < 1:
        return []
    try:
        with ZipFile(BytesIO(original)) as archive:
            pkg = Package(archive)
            body = pkg.xml("word/document.xml").find(W + "body")
            if body is None:
                return []
            blocks = _section_blocks(pkg, body, section_number)
            result = []
            for text, charts, images in blocks:
                titles = []
                for part, name in charts:
                    try:
                        name = _chart_title_text(pkg.xml(part)) or name
                    except (ET.ParseError, ValueError, KeyError, OSError):
                        pass
                    titles.append((part, name))
                result.append((text, titles, images))
            return result
    except (BadZipFile, ET.ParseError, ValueError, KeyError, OSError):
        return []


def docx_section_visuals(original: bytes, section_number: int) -> tuple[list[tuple[str, str]], list[str]]:
    """Return the chart and image parts in the same order as the section viewer."""
    charts, images = [], []
    for _, parts, pictures in _docx_blocks(original, section_number):
        for part, title in parts:
            charts.append((part, title or f"차트 {len(charts) + 1}"))
        images.extend(pictures)
    return charts, list(dict.fromkeys(images))


def docx_picture_context(original: bytes, section_number: int, part: str) -> str:
    """Only the drawing's own block and its immediate text neighbours. Never guess a repeated anchor."""
    blocks = _docx_blocks(original, section_number)
    anchors = [i for i, (_, charts, images) in enumerate(blocks)
               if part in images or any(chart == part for chart, _ in charts)]
    if len(anchors) != 1:
        return ""
    i = anchors[0]
    lines = []
    for pos in range(max(0, i - 1), min(len(blocks), i + 2)):
        text, charts, images = blocks[pos]
        if text and (i == pos or not (charts or images)):
            lines.append(text[-240:] if pos < i else text[:240])
    return "\n".join(lines)


def _stack_visuals(panels: list[tuple[str, Image.Image]], side: int, *, labeled: bool = True) -> bytes:
    side = _clamp_side(side)
    if len(panels) == 1:
        _, only = panels[0]
        rgb = only.convert("RGB")
        w, h = rgb.size
        scale = side / max(w, h)
        target = rgb.resize((max(32, int(round(w * scale))), max(32, int(round(h * scale)))), Image.Resampling.LANCZOS)
        out = BytesIO()
        target.save(out, format="PNG")
        return out.getvalue()
    panel_w = max(320, min(side, 960))
    gap = 12 if labeled else 6
    banner = 26 if labeled else 0
    resized: list[tuple[str, Image.Image]] = []
    total_h = gap
    for label, img in panels:
        rgb = img.convert("RGB")
        w, h = rgb.size
        rw = max(32, panel_w - 2 * gap)
        rh = max(48, int(round(h * (rw / max(1, w)))))
        resized.append((label, rgb.resize((rw, rh), Image.Resampling.LANCZOS)))
        total_h += banner + rh + gap
    canvas = Image.new("RGB", (panel_w, total_h), (255, 255, 255))
    draw = ImageDraw.Draw(canvas)
    font = _font(13, bold=True) if labeled else None
    cy = gap
    for label, p_img in resized:
        if labeled:
            draw.rectangle((gap, cy, panel_w - gap, cy + banner - 1), fill=(241, 245, 249), outline=(203, 213, 225))
            draw.text((gap + 6, cy + 4), _truncate(draw, label, font, panel_w - 40), fill=(30, 41, 59), font=font)
            cy += banner
        canvas.paste(p_img, (gap, cy))
        if labeled:
            draw.rectangle((gap, cy, gap + p_img.width - 1, cy + p_img.height - 1), outline=(226, 232, 240))
        cy += p_img.height + gap
    if max(canvas.size) > side:
        canvas.thumbnail((side, side), Image.Resampling.LANCZOS)
    out = BytesIO()
    canvas.save(out, format="PNG")
    return out.getvalue()


def docx_section_picture(original: bytes, number: int, side: int = 1500) -> bytes | None:
    """PNG rendering of charts and embedded raster images in 1-based DOCX section `number`."""
    from .office import Package

    charts, images = docx_section_visuals(original, number)
    if not charts and not images:
        return None
    side = _clamp_side(side)
    panels: list[tuple[str, Image.Image]] = []
    try:
        with ZipFile(BytesIO(original)) as archive:
            pkg = Package(archive)
            theme_part = "word/theme/theme1.xml" if "word/theme/theme1.xml" in pkg.names else None
            theme = _theme_colors(pkg, theme_part)
            for idx, (chart_part, title) in enumerate(charts[:6], 1):
                try:
                    c_img = render_chart_xml(pkg.xml(chart_part), 900, 560, theme=theme)
                    panels.append((title or f"차트 {idx}", c_img))
                except Exception:
                    continue
            for idx, media_part in enumerate(images[:6], 1):
                if len(panels) >= 6:
                    break
                m_img = _decode_image(pkg, media_part)
                if m_img is not None:
                    bg = Image.new("RGB", m_img.size, (255, 255, 255))
                    bg.paste(m_img, (0, 0), m_img)
                    panels.append((f"삽입 그림 {idx}", bg))
    except (BadZipFile, ET.ParseError, ValueError, KeyError, OSError):
        return None
    if not panels:
        return None
    return _stack_visuals(panels, side, labeled=False)


def docx_section_sketch(original: bytes, number: int, side: int = 400) -> bytes | None:
    """RGB PNG of embedded raster images ONLY in DOCX section `number` for `fine_detail()` detection."""
    from .office import Package

    _, images = docx_section_visuals(original, number)
    if not images:
        return None
    side = _clamp_side(side)
    panels: list[tuple[str, Image.Image]] = []
    try:
        with ZipFile(BytesIO(original)) as archive:
            pkg = Package(archive)
            for idx, media_part in enumerate(images[:4], 1):
                m_img = _decode_image(pkg, media_part)
                if m_img is not None:
                    bg = Image.new("RGB", m_img.size, (255, 255, 255))
                    bg.paste(m_img, (0, 0), m_img)
                    panels.append((f"그림 {idx}", bg))
    except (BadZipFile, ET.ParseError, ValueError, KeyError, OSError):
        return None
    if not panels:
        return None
    return _stack_visuals(panels, side, labeled=False)
