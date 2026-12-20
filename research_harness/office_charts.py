"""Render OOXML chart parts without starting an Office application."""

from io import BytesIO
import math
from zipfile import BadZipFile, ZipFile
from xml.etree import ElementTree as ET

from PIL import Image, ImageDraw

from .office_display import display as office_display
from .office_drawing import (
    A, C, CHART_PALETTE, DEFAULT_THEME, _clamp_side, _contrast_text, _extract_color, _extract_fill, _font,
    _paragraphs_text, _safe_int, _text_width, _theme_colors, _truncate, _UNIT_MULTIPLIER, _wrap_lines,
)


def _chart_title_text(chart_root: ET.Element) -> str:
    title_node = chart_root.find(f"{C}chart/{C}title")
    if title_node is None:
        return ""
    rich = title_node.find(f"{C}tx/{C}rich")
    if rich is not None:
        text = _paragraphs_text(rich)
        if text:
            return text
    text = _paragraphs_text(title_node)
    if text:
        return text
    pts = [pt.findtext(C + "v", "").strip() for pt in title_node.findall(f".//{C}strCache/{C}pt")]
    return " ".join(p for p in pts if p)


def _series_name(series: ET.Element, idx: int) -> str:
    tx = series.find(C + "tx")
    if tx is not None:
        direct = tx.findtext(C + "v", "").strip()
        if direct:
            return direct
        pts = [pt.findtext(C + "v", "").strip() for pt in tx.findall(f".//{C}strCache/{C}pt")]
        joined = " ".join(p for p in pts if p)
        if joined:
            return joined
    return f"계열 {idx + 1}"


def _chart_cache(parent: ET.Element, kind: str) -> ET.Element | None:
    """Read values stored in the chart itself. Never follow formulas or linked workbooks."""
    for path in (f"{C}{kind}Ref/{C}{kind}Cache", C + kind + "Cache", C + kind + "Lit"):
        node = parent.find(path)
        if node is not None:
            return node
    return None


def _point_count(node: ET.Element, indices=()) -> int:
    # Bound sparse arrays before allocation, as for the native chart extractor.
    declared = node.find(C + "ptCount")
    try:
        count = max(int(declared.get("val", "0")) if declared is not None else 0,
                    max(indices, default=-1) + 1)
    except ValueError:
        return 0
    return count if 0 < count <= 10_000 else 0


def _read_categories(series: ET.Element, tag: str) -> tuple[list[str], bool]:
    parent = series.find(C + tag)
    if parent is None:
        return [], False
    multi = parent.find(f".//{C}multiLvlStrCache")
    if multi is not None:
        pt_count = _point_count(multi)
        levels = list(reversed(multi.findall(C + "lvl")))
        level_maps = []
        for lvl in levels:
            level_maps.append({_safe_int(pt.get("idx"), -1): (pt.findtext(C + "v") or "").strip() for pt in lvl.findall(C + "pt")})
        active = [""] * max(0, len(level_maps) - 1)
        out = []
        for i in range(pt_count):
            changed = False
            for li, lmap in enumerate(level_maps[:-1]):
                if i in lmap or changed:
                    active[li] = lmap.get(i, "")
                    changed = True
            leaf = level_maps[-1].get(i, "") if level_maps else ""
            out.append(" / ".join(part for part in (*active, leaf) if part) or str(i + 1))
        return out, False
    for kind in ("num", "str"):
        cache = _chart_cache(parent, kind)
        if cache is not None:
            pts = {_safe_int(pt.get("idx"), -1): (pt.findtext(C + "v") or "").strip() for pt in cache.findall(C + "pt")}
            return [pts.get(i, "") for i in range(_point_count(cache, pts))], kind == "num"
    return [], False


def _read_numbers(series: ET.Element, tag: str) -> tuple[list[float | None], str]:
    parent = series.find(C + tag)
    cache = _chart_cache(parent, "num") if parent is not None else None
    if cache is None:
        return [], "General"
    fmt = cache.findtext(C + "formatCode", "General") or "General"
    pts: dict[int, float | None] = {}
    for pt in cache.findall(C + "pt"):
        idx = _safe_int(pt.get("idx"), -1)
        if idx < 0:
            continue
        raw = (pt.findtext(C + "v") or "").strip()
        try:
            num = float(raw)
            pts[idx] = num if math.isfinite(num) else None
        except ValueError:
            pts[idx] = None
    return [pts.get(i) for i in range(_point_count(cache, pts))], fmt


def _nice_bounds(lo: float, hi: float, include_zero: bool = True, steps: int = 5) -> tuple[float, float, list[float]]:
    if include_zero:
        lo = min(0.0, lo)
        hi = max(0.0, hi)
    if lo == hi:
        pad = 1.0 if lo == 0.0 else abs(lo) * 0.2
        lo, hi = (0.0, lo + pad) if lo >= 0 else (lo - pad, 0.0)
    span = hi - lo
    if span <= 0:
        span = 1.0
    raw_step = span / max(2, steps)
    mag = 10.0 ** math.floor(math.log10(raw_step))
    norm = raw_step / mag
    step_mult = 1.0 if norm <= 1.2 else 2.0 if norm <= 2.5 else 5.0 if norm <= 6.0 else 10.0
    step = step_mult * mag
    nice_lo = math.floor(lo / step) * step
    nice_hi = math.ceil(hi / step) * step
    ticks = []
    cur = nice_lo
    for _ in range(25):
        if cur > nice_hi + step * 1e-6:
            break
        ticks.append(0.0 if abs(cur) < step * 1e-9 else cur)
        cur += step
    return nice_lo, nice_hi, ticks


def _format_tick(value: float, is_percent: bool) -> str:
    shown = value * 100.0 if is_percent else value
    if abs(shown) >= 1000:
        text = f"{shown:,.0f}"
    elif abs(shown - round(shown)) < 1e-6:
        text = f"{round(shown):,}"
    elif abs(shown) >= 10:
        text = f"{shown:,.1f}"
    else:
        text = f"{shown:,.2f}".rstrip("0").rstrip(".")
    return f"{text}%" if is_percent else text


def _format_data_label(value: float, fmt: str, *, pct_share: float | None = None) -> str:
    if pct_share is not None:
        return f"{pct_share * 100.0:.1f}%"
    try:
        shown = office_display(str(value), fmt)
        if shown:
            return shown
    except Exception:
        pass
    is_pct = "%" in (fmt or "")
    return _format_tick(value, is_pct)


def _show_flag(node: ET.Element | None, tag: str) -> bool | None:
    if node is None:
        return None
    child = node.find(C + tag)
    if child is None:
        return None
    return child.get("val", "1") in ("1", "true")


def _series_show_labels(plot_node: ET.Element, ser_node: ET.Element) -> tuple[bool, bool, str | None]:
    for scope in (ser_node.find(C + "dLbls"), plot_node.find(C + "dLbls")):
        if scope is None:
            continue
        if _show_flag(scope, "delete") is True:
            return False, False, None
        show_val = _show_flag(scope, "showVal") is True
        show_pct = _show_flag(scope, "showPercent") is True
        fmt_node = scope.find(C + "numFmt")
        fmt = fmt_node.get("formatCode") if fmt_node is not None else None
        if show_val or show_pct:
            return show_val, show_pct, fmt
    return False, False, None


def _parse_chart_plots(plot_area: ET.Element, theme: dict[str, tuple[int, int, int]]) -> list[dict]:
    plot_nodes = [node for node in plot_area if node.tag.endswith("Chart")]
    axes_by_id = {}
    for ax in plot_area:
        if ax.tag.endswith("Ax"):
            ax_id = ax.find(C + "axId")
            if ax_id is not None and ax_id.get("val"):
                axes_by_id[ax_id.get("val")] = ax

    parsed_plots = []
    color_idx = 0
    for plot_node in plot_nodes:
        plot_kind = plot_node.tag.removeprefix(C)
        ax_ids = [el.get("val") for el in plot_node.findall(C + "axId") if el.get("val")]
        val_axis = next((axes_by_id[i] for i in ax_ids if i in axes_by_id and axes_by_id[i].tag == C + "valAx"), None)
        cat_axis = next((axes_by_id[i] for i in ax_ids if i in axes_by_id and axes_by_id[i].tag == C + "catAx"), None)
        axis_fmt = "General"
        axis_title = ""
        explicit_min = explicit_max = None
        if val_axis is not None:
            nf = val_axis.find(C + "numFmt")
            if nf is not None and nf.get("formatCode"):
                axis_fmt = nf.get("formatCode", "General")
            axis_title = _paragraphs_text(val_axis.find(C + "title"))
            built_in = val_axis.find(f"{C}dispUnits/{C}builtInUnit")
            if built_in is not None and built_in.get("val") in _UNIT_MULTIPLIER and not axis_title:
                axis_title = f"({built_in.get('val')})"
            smin = val_axis.find(f"{C}scaling/{C}min")
            smax = val_axis.find(f"{C}scaling/{C}max")
            try:
                if smin is not None and smin.get("val"):
                    explicit_min = float(smin.get("val"))
                if smax is not None and smax.get("val"):
                    explicit_max = float(smax.get("val"))
            except ValueError:
                pass
        cat_title = _paragraphs_text(cat_axis.find(C + "title")) if cat_axis is not None else ""
        grouping_node = plot_node.find(C + "grouping")
        grouping = grouping_node.get("val", "clustered") if grouping_node is not None else "clustered"
        bar_dir_node = plot_node.find(C + "barDir")
        bar_dir = bar_dir_node.get("val", "col") if bar_dir_node is not None else "col"

        series_list = []
        for s_idx, ser in enumerate(plot_node.findall(C + "ser")):
            sp_pr = ser.find(C + "spPr")
            fill_rgb = _extract_fill(sp_pr, theme)
            line_rgb = _extract_color(sp_pr.find(A + "ln") if sp_pr is not None else None, theme)
            rgb = fill_rgb or line_rgb or CHART_PALETTE[color_idx % len(CHART_PALETTE)]
            color_idx += 1
            if plot_kind in ("scatterChart", "bubbleChart"):
                xs, _ = _read_numbers(ser, "xVal")
                ys, y_fmt = _read_numbers(ser, "yVal")
                cats = [str(x) if x is not None else "" for x in xs]
                vals, val_fmt = ys, (y_fmt if y_fmt != "General" else axis_fmt)
            else:
                cats, _ = _read_categories(ser, "cat")
                vals, val_fmt = _read_numbers(ser, "val")
                xs = []
                if val_fmt == "General":
                    val_fmt = axis_fmt
            show_val, show_pct, lbl_fmt = _series_show_labels(plot_node, ser)
            series_list.append({
                "name": _series_name(ser, s_idx),
                "cats": cats,
                "xs": xs,
                "vals": vals,
                "fmt": lbl_fmt or val_fmt or axis_fmt,
                "color": rgb,
                "show_val": show_val,
                "show_pct": show_pct,
                "ser_node": ser,
            })
        if series_list:
            parsed_plots.append({
                "kind": plot_kind,
                "grouping": grouping,
                "bar_dir": bar_dir,
                "axis_id": val_axis.find(C + "axId").get("val") if val_axis is not None and val_axis.find(C + "axId") is not None else f"ax-{len(parsed_plots)}",
                "axis_fmt": axis_fmt,
                "axis_title": axis_title,
                "cat_title": cat_title,
                "min": explicit_min,
                "max": explicit_max,
                "series": series_list,
            })
    return parsed_plots


def _chart_legend_items(
    parsed_plots: list[dict], title: str, theme: dict[str, tuple[int, int, int]],
) -> tuple[bool, list[tuple[str, tuple[int, int, int]]]]:
    all_series = [s for p in parsed_plots for s in p["series"]]
    is_pie = len(parsed_plots) == 1 and parsed_plots[0]["kind"] in ("pieChart", "pie3DChart", "doughnutChart")

    legend_items = []
    if is_pie:
        ser0 = parsed_plots[0]["series"][0]
        pt_colors = {}
        for dpt in ser0["ser_node"].findall(C + "dPt"):
            idx = _safe_int(dpt.find(C + "idx").get("val") if dpt.find(C + "idx") is not None else -1, -1)
            col = _extract_fill(dpt.find(C + "spPr"), theme)
            if idx >= 0 and col is not None:
                pt_colors[idx] = col
        cats = ser0["cats"]
        vals = ser0["vals"]
        n_pts = max(len(cats), len(vals))
        for i in range(n_pts):
            legend_items.append((cats[i] if i < len(cats) and cats[i] else str(i + 1),
                                 pt_colors.get(i, CHART_PALETTE[i % len(CHART_PALETTE)])))
    elif len(all_series) > 1 or parsed_plots[0]["series"][0]["name"] != title:
        legend_items = [(s["name"], s["color"]) for s in all_series]
    return is_pie, legend_items


def _chart_value_axes(parsed_plots: list[dict]) -> tuple[list[dict], dict[str, int]]:
    axis_groups: list[dict] = []
    seen_ax: dict[str, int] = {}
    for p in parsed_plots:
        ax_id = p["axis_id"]
        if ax_id not in seen_ax:
            seen_ax[ax_id] = len(axis_groups)
            axis_groups.append({"plots": [], "fmt": p["axis_fmt"], "title": p["axis_title"],
                                "min": p["min"], "max": p["max"]})
        grp = axis_groups[seen_ax[ax_id]]
        grp["plots"].append(p)
        if grp["fmt"] == "General" and p["axis_fmt"] != "General":
            grp["fmt"] = p["axis_fmt"]

    # Compute y/value bounds per axis group (supports secondary axis on right for combo charts).
    for grp in axis_groups:
        lo, hi = float("inf"), float("-inf")
        is_pct_stacked = any(p["grouping"] == "percentStacked" for p in grp["plots"])
        if is_pct_stacked:
            lo, hi = 0.0, 1.0
            grp["is_percent"] = True
        else:
            for p in grp["plots"]:
                if p["grouping"] == "stacked" and p["kind"] in ("barChart", "bar3DChart", "areaChart", "area3DChart"):
                    n_cat = max((len(s["vals"]) for s in p["series"]), default=0)
                    for ci in range(n_cat):
                        pos = sum(max(0.0, s["vals"][ci]) for s in p["series"] if ci < len(s["vals"]) and s["vals"][ci] is not None)
                        neg = sum(min(0.0, s["vals"][ci]) for s in p["series"] if ci < len(s["vals"]) and s["vals"][ci] is not None)
                        lo, hi = min(lo, neg, pos), max(hi, neg, pos)
                else:
                    for s in p["series"]:
                        for v in s["vals"]:
                            if v is not None:
                                lo, hi = min(lo, v), max(hi, v)
            grp["is_percent"] = "%" in (grp["fmt"] or "") or any("%" in s["fmt"] for p in grp["plots"] for s in p["series"])
        if grp["min"] is not None:
            lo = grp["min"]
        if grp["max"] is not None:
            hi = grp["max"]
        if not math.isfinite(lo) or not math.isfinite(hi):
            lo, hi = 0.0, 1.0
        nlo, nhi, ticks = _nice_bounds(lo, hi, include_zero=(grp["min"] is None))
        grp["lo"], grp["hi"], grp["ticks"] = nlo, nhi, ticks
    return axis_groups, seen_ax


def _inner_plot_bounds(plot_area, width, height, automatic):
    """Honor a complete, explicit edge-based plot rectangle while retaining room for axis labels."""
    layout = plot_area.find(f"{C}layout/{C}manualLayout")
    if layout is None:
        return automatic
    attrs = {part.tag: part.get("val") for part in layout}
    if (attrs.get(C + "layoutTarget") != "inner"
            or any(attrs.get(C + k) != "edge" for k in ("xMode", "yMode"))
            or any(attrs.get(C + k, "factor") != "factor" for k in ("wMode", "hMode"))):
        return automatic
    try:
        x, y, w, h = (float(attrs[C + k]) for k in "xywh")
    except (KeyError, TypeError, ValueError):
        return automatic
    if not (0 <= x < x + w <= 1 and 0 <= y < y + h <= 1):
        return automatic
    left, top, right, bottom = automatic
    left, top = max(left, round(x * width)), max(top, round(y * height))
    right, bottom = min(right, round((x + w) * width)), min(bottom, round((y + h) * height))
    if min(right - left, bottom - top) < 40:
        return automatic
    return left, top, right, bottom


def _side_legend(draw, items, position, width, height, top, font, scale):
    """Use the stored side when all legend entries fit beside the chart."""
    if position not in ("l", "r") or not 1 <= len(items) <= 12:
        return 0, 0
    swatch = max(8, int(10 * scale))
    step = max(swatch + 6, int(18 * scale))
    column = swatch + 24 + math.ceil(max(_text_width(draw, name, font) for name, _ in items))
    if column > width / 3 or len(items) * step > height - top - 12:
        return 0, 0
    x = 10 if position == "l" else width - column + 8
    y = (height + top - len(items) * step) // 2
    for name, color in items:
        draw.rectangle((x, y + 2, x + swatch, y + 2 + swatch), fill=color)
        draw.text((x + swatch + 5, y), name, fill=(30, 41, 59), font=font)
        y += step
    return (column, 0) if position == "l" else (0, column)


def render_chart_xml(chart_root: ET.Element, width: int, height: int,
                     *, theme: dict[str, tuple[int, int, int]] | None = None) -> Image.Image:
    """Render an OOXML chartSpace XML tree onto an RGB Pillow image."""
    theme = dict(DEFAULT_THEME, **(theme or {}))
    width = max(120, int(width))
    height = max(90, int(height))
    img = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(img)

    title = _chart_title_text(chart_root)
    plot_area = chart_root.find(f".//{C}plotArea")
    if plot_area is None:
        draw.rectangle((1, 1, width - 2, height - 2), outline=(210, 214, 220))
        msg = f"{title or '차트'} (차트 영역 없음)"
        draw.text((16, height // 2 - 10), _truncate(draw, msg, _font(14), width - 32), fill=(80, 90, 100), font=_font(14))
        return img

    parsed_plots = _parse_chart_plots(plot_area, theme)

    has_points = any(any(v is not None for v in s["vals"]) for p in parsed_plots for s in p["series"])
    if not parsed_plots or not has_points:
        draw.rectangle((1, 1, width - 2, height - 2), outline=(210, 214, 220))
        msg = f"{title or '차트'} (표시할 수 있는 차트 값이 없습니다)"
        draw.text((16, height // 2 - 10), _truncate(draw, msg, _font(14), width - 32), fill=(80, 90, 100), font=_font(14))
        return img

    scale = max(0.55, min(1.35, min(width / 820.0, height / 520.0)))
    title_font = _font(int(18 * scale), bold=True)
    axis_font = _font(int(11 * scale))
    label_font = _font(int(10 * scale))
    legend_font = _font(int(11 * scale))

    draw.rectangle((0, 0, width - 1, height - 1), outline=(226, 232, 240))
    top_y = int(12 * scale)
    if title:
        for line in _wrap_lines(draw, title, title_font, width - 32, max_lines=2):
            tw = _text_width(draw, line, title_font)
            draw.text((max(12.0, (width - tw) / 2.0), top_y), line, fill=(15, 23, 42), font=title_font)
            top_y += int(22 * scale)
        top_y += int(4 * scale)
    else:
        top_y += int(6 * scale)

    is_pie, legend_items = _chart_legend_items(parsed_plots, title, theme)
    position = chart_root.find(f"{C}chart/{C}legend/{C}legendPos")
    left, right = _side_legend(draw, legend_items, position.get("val") if position is not None else None,
                               width, height, top_y, legend_font, scale)

    # Slice colors come from the legend entries even when the legend is already on a side.
    legend_h = 0
    if legend_items and not (left or right):
        rows_used, cur_x = 1, 16
        for name, _ in legend_items[:12]:
            item_w = _text_width(draw, _truncate(draw, name, legend_font, width * 0.4), legend_font) + int(28 * scale)
            if cur_x + item_w > width - 16 and cur_x > 16:
                rows_used += 1
                cur_x = 16
            cur_x += item_w
        legend_h = rows_used * int(18 * scale) + int(10 * scale)

    if is_pie:
        _render_pie_chart(draw, parsed_plots[0], left, width - left - right, height, top_y, legend_h, legend_items,
                          axis_font, label_font, legend_font, scale)
        return img

    is_horizontal = len(parsed_plots) == 1 and parsed_plots[0]["bar_dir"] == "bar" and parsed_plots[0]["kind"] in ("barChart", "bar3DChart")
    is_scatter = all(p["kind"] in ("scatterChart", "bubbleChart") for p in parsed_plots)

    axis_groups, seen_ax = _chart_value_axes(parsed_plots)

    primary = axis_groups[0]
    secondary = axis_groups[1] if len(axis_groups) > 1 else None

    # Margins
    cat_labels: list[str] = []
    for p in parsed_plots:
        for s in p["series"]:
            if len(s["cats"]) > len(cat_labels):
                cat_labels = list(s["cats"])
    max_tick_w = max((_text_width(draw, _format_tick(t, primary["is_percent"]), axis_font) for t in primary["ticks"]), default=24)
    sec_tick_w = max((_text_width(draw, _format_tick(t, secondary["is_percent"]), axis_font) for t in secondary["ticks"]), default=0) if secondary else 0

    left_m = int(max(44 * scale, max_tick_w + (26 * scale if primary["title"] else 14 * scale)))
    if is_horizontal:
        max_cat_w = max((_text_width(draw, _truncate(draw, c, axis_font, width * 0.28), axis_font) for c in cat_labels), default=36)
        left_m = int(max(left_m, min(width * 0.3, max_cat_w + 16)))
    right_m = int(max(18 * scale, sec_tick_w + 16 * scale)) if secondary else int(18 * scale)
    bottom_m = int((34 if not is_horizontal else 30) * scale) + legend_h + (int(16 * scale) if parsed_plots[0]["cat_title"] else 0)
    x0, y0 = left + left_m, top_y
    x1, y1 = max(x0 + 40, width - right - right_m), max(y0 + 40, height - bottom_m)
    x0, y0, x1, y1 = _inner_plot_bounds(plot_area, width, height, (x0, y0, x1, y1))

    if is_scatter:
        _render_scatter(draw, parsed_plots, primary, x0, y0, x1, y1, axis_font, label_font, scale)
    elif is_horizontal:
        _render_horizontal_bars(draw, parsed_plots[0], primary, cat_labels, x0, y0, x1, y1, axis_font, label_font, scale)
    else:
        _render_cartesian(draw, parsed_plots, axis_groups, seen_ax, cat_labels, x0, y0, x1, y1, axis_font, label_font, scale)

    if legend_h:
        _draw_legend(draw, legend_items, 16, height - legend_h + int(4 * scale), width - 16, legend_font, scale)
    return img


def _render_pie_chart(draw, plot, left, width, height, top_y, legend_h, legend_items,
                      axis_font, label_font, legend_font, scale):
    ser = plot["series"][0]
    vals = [max(0.0, v or 0.0) for v in ser["vals"]]
    total = sum(vals)
    cx = left + width / 2.0
    avail_h = max(60, height - top_y - legend_h - int(12 * scale))
    radius = max(24.0, min(width * 0.36, avail_h * 0.44))
    cy = top_y + avail_h / 2.0
    bbox = [cx - radius, cy - radius, cx + radius, cy + radius]
    if total <= 0:
        draw.ellipse(bbox, outline=(180, 190, 200), width=2)
    else:
        angle = -90.0
        is_donut = plot["kind"] == "doughnutChart"
        for idx, val in enumerate(vals):
            if val <= 0:
                continue
            sweep = 360.0 * (val / total)
            color = legend_items[idx][1] if idx < len(legend_items) else CHART_PALETTE[idx % len(CHART_PALETTE)]
            draw.pieslice(bbox, start=angle, end=angle + sweep, fill=color, outline=(255, 255, 255), width=2)
            mid_rad = math.radians(angle + sweep / 2.0)
            if sweep >= 14 and (ser["show_val"] or ser["show_pct"] or sweep >= 22):
                share = val / total
                txt = (f"{share * 100:.1f}%" if ser["show_pct"] and not ser["show_val"]
                       else _format_data_label(val, ser["fmt"]) if ser["show_val"]
                       else f"{share * 100:.0f}%")
                lr = radius * (0.72 if is_donut else 0.65)
                tx = cx + lr * math.cos(mid_rad) - _text_width(draw, txt, label_font) / 2.0
                ty = cy + lr * math.sin(mid_rad) - int(6 * scale)
                draw.text((tx, ty), txt, fill=_contrast_text(color), font=label_font)
            angle += sweep
        if is_donut:
            ir = radius * 0.45
            draw.ellipse([cx - ir, cy - ir, cx + ir, cy + ir], fill=(255, 255, 255))
    if legend_h:
        _draw_legend(draw, legend_items, 16, height - legend_h + int(4 * scale), width - 16, legend_font, scale)


def _render_scatter(draw, plots, axis_grp, x0, y0, x1, y1, axis_font, label_font, scale):
    all_x = [x for p in plots for s in p["series"] for x in s["xs"] if x is not None]
    xlo, xhi, xticks = _nice_bounds(min(all_x, default=0.0), max(all_x, default=1.0), include_zero=False)
    ylo, yhi, yticks = axis_grp["lo"], axis_grp["hi"], axis_grp["ticks"]
    draw.rectangle((x0, y0, x1, y1), outline=(148, 163, 184))
    for yt in yticks:
        py = y1 - (yt - ylo) / max(1e-12, yhi - ylo) * (y1 - y0)
        draw.line((x0, py, x1, py), fill=(232, 236, 242))
        lbl = _format_tick(yt, axis_grp["is_percent"])
        draw.text((x0 - _text_width(draw, lbl, axis_font) - 6, py - int(6 * scale)), lbl, fill=(71, 85, 105), font=axis_font)
    for xt in xticks:
        px = x0 + (xt - xlo) / max(1e-12, xhi - xlo) * (x1 - x0)
        draw.line((px, y0, px, y1), fill=(232, 236, 242))
        lbl = _format_tick(xt, False)
        draw.text((px - _text_width(draw, lbl, axis_font) / 2.0, y1 + 4), lbl, fill=(71, 85, 105), font=axis_font)
    r = max(3, int(4 * scale))
    for p in plots:
        for s in p["series"]:
            pts = []
            for x, y in zip(s["xs"], s["vals"]):
                if x is None or y is None:
                    continue
                px = x0 + (x - xlo) / max(1e-12, xhi - xlo) * (x1 - x0)
                py = y1 - (y - ylo) / max(1e-12, yhi - ylo) * (y1 - y0)
                pts.append((px, py, y))
            for i in range(len(pts) - 1):
                draw.line((pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1]), fill=s["color"], width=max(1, int(2 * scale)))
            for px, py, val in pts:
                draw.ellipse((px - r, py - r, px + r, py + r), fill=s["color"], outline=(255, 255, 255))
                if s["show_val"]:
                    txt = _format_data_label(val, s["fmt"])
                    draw.text((px + r + 2, py - int(6 * scale)), txt, fill=(30, 41, 59), font=label_font)


def _render_horizontal_bars(draw, plot, axis_grp, cat_labels, x0, y0, x1, y1, axis_font, label_font, scale):
    vlo, vhi, vticks = axis_grp["lo"], axis_grp["hi"], axis_grp["ticks"]
    is_pct = axis_grp["is_percent"]
    for vt in vticks:
        px = x0 + (vt - vlo) / max(1e-12, vhi - vlo) * (x1 - x0)
        draw.line((px, y0, px, y1), fill=(226, 232, 240))
        lbl = _format_tick(vt, is_pct)
        draw.text((px - _text_width(draw, lbl, axis_font) / 2.0, y1 + 4), lbl, fill=(71, 85, 105), font=axis_font)
    zero_x = x0 + (0.0 - vlo) / max(1e-12, vhi - vlo) * (x1 - x0)
    draw.line((zero_x, y0, zero_x, y1), fill=(100, 116, 139))
    draw.line((x0, y0, x0, y1), fill=(148, 163, 184))
    n_cat = max(len(cat_labels), max((len(s["vals"]) for s in plot["series"]), default=0), 1)
    band_h = (y1 - y0) / n_cat
    stacked = plot["grouping"] in ("stacked", "percentStacked")
    n_ser = max(1, len(plot["series"]))
    for ci in range(n_cat):
        cy0 = y0 + ci * band_h
        lbl = _truncate(draw, cat_labels[ci] if ci < len(cat_labels) else str(ci + 1), axis_font, max(20, x0 - 12))
        draw.text((max(4.0, x0 - _text_width(draw, lbl, axis_font) - 8), cy0 + band_h / 2 - int(6 * scale)),
                  lbl, fill=(30, 41, 59), font=axis_font)
        if stacked:
            total = sum(abs(s["vals"][ci] or 0.0) for s in plot["series"] if ci < len(s["vals"])) if plot["grouping"] == "percentStacked" else 1.0
            pos_cur, neg_cur = 0.0, 0.0
            bh = min(band_h * 0.66, 28 * scale)
            by0 = cy0 + (band_h - bh) / 2.0
            for s in plot["series"]:
                v = s["vals"][ci] if ci < len(s["vals"]) else None
                if v is None:
                    continue
                val = (v / total) if (plot["grouping"] == "percentStacked" and total > 0) else v
                start_v, end_v = (pos_cur, pos_cur + val) if val >= 0 else (neg_cur + val, neg_cur)
                if val >= 0:
                    pos_cur += val
                else:
                    neg_cur += val
                bx0 = x0 + (start_v - vlo) / max(1e-12, vhi - vlo) * (x1 - x0)
                bx1 = x0 + (end_v - vlo) / max(1e-12, vhi - vlo) * (x1 - x0)
                draw.rectangle((min(bx0, bx1), by0, max(bx0, bx1), by0 + bh), fill=s["color"])
        else:
            slot_h = band_h * 0.72 / n_ser
            pad_top = band_h * 0.14
            for si, s in enumerate(plot["series"]):
                v = s["vals"][ci] if ci < len(s["vals"]) else None
                if v is None:
                    continue
                vx = x0 + (v - vlo) / max(1e-12, vhi - vlo) * (x1 - x0)
                by0 = cy0 + pad_top + si * slot_h
                by1 = by0 + max(2.0, slot_h * 0.85)
                draw.rectangle((min(zero_x, vx), by0, max(zero_x, vx), by1), fill=s["color"])
                if s["show_val"]:
                    txt = _format_data_label(v, s["fmt"])
                    draw.text((max(zero_x, vx) + 3, by0), txt, fill=(30, 41, 59), font=label_font)


def _render_cartesian(draw, plots, axis_groups, seen_ax, cat_labels, x0, y0, x1, y1, axis_font, label_font, scale):
    primary = axis_groups[0]
    secondary = axis_groups[1] if len(axis_groups) > 1 else None
    ylo, yhi, yticks = primary["lo"], primary["hi"], primary["ticks"]

    def y_px(val: float, grp: dict) -> float:
        return y1 - (val - grp["lo"]) / max(1e-12, grp["hi"] - grp["lo"]) * (y1 - y0)

    for yt in yticks:
        py = y_px(yt, primary)
        draw.line((x0, py, x1, py), fill=(226, 232, 240))
        lbl = _format_tick(yt, primary["is_percent"])
        draw.text((x0 - _text_width(draw, lbl, axis_font) - 6, py - int(6 * scale)), lbl, fill=(71, 85, 105), font=axis_font)
    if secondary:
        for yt in secondary["ticks"]:
            py = y_px(yt, secondary)
            lbl = _format_tick(yt, secondary["is_percent"])
            draw.text((x1 + 6, py - int(6 * scale)), lbl, fill=(71, 85, 105), font=axis_font)

    zero_y = y_px(0.0, primary)
    draw.line((x0, zero_y, x1, zero_y), fill=(100, 116, 139))
    draw.line((x0, y0, x0, y1), fill=(148, 163, 184))
    if secondary:
        draw.line((x1, y0, x1, y1), fill=(148, 163, 184))

    n_cat = max(len(cat_labels), max((len(s["vals"]) for p in plots for s in p["series"]), default=0), 1)
    band_w = (x1 - x0) / n_cat
    step_lbl = max(1, math.ceil(n_cat / max(1, int((x1 - x0) / max(45.0, 56.0 * scale)))))
    for ci in range(n_cat):
        cx = x0 + (ci + 0.5) * band_w
        if ci % step_lbl == 0:
            raw_c = cat_labels[ci] if ci < len(cat_labels) else str(ci + 1)
            lbl = _truncate(draw, raw_c, axis_font, max(32.0, band_w * step_lbl - 4))
            draw.text((cx - _text_width(draw, lbl, axis_font) / 2.0, y1 + 5), lbl, fill=(30, 41, 59), font=axis_font)

    # Bar plots first, then area plots, then line plots on top.
    bar_plots = [p for p in plots if p["kind"] in ("barChart", "bar3DChart")]
    area_plots = [p for p in plots if p["kind"] in ("areaChart", "area3DChart")]
    line_plots = [p for p in plots if p["kind"] in ("lineChart", "line3DChart")]

    for p in area_plots:
        grp = axis_groups[seen_ax[p["axis_id"]]]
        stacked = p["grouping"] in ("stacked", "percentStacked")
        baseline = [0.0] * n_cat
        for s in p["series"]:
            pts_top, pts_bot = [], []
            for ci in range(n_cat):
                v = s["vals"][ci] if ci < len(s["vals"]) and s["vals"][ci] is not None else 0.0
                if p["grouping"] == "percentStacked":
                    tot = sum(abs(ss["vals"][ci] or 0.0) for ss in p["series"] if ci < len(ss["vals"]))
                    v = (v / tot) if tot > 0 else 0.0
                cx = x0 + (ci + 0.5) * band_w
                top_v = baseline[ci] + v if stacked else v
                pts_top.append((cx, y_px(top_v, grp)))
                pts_bot.append((cx, y_px(baseline[ci], grp)))
                if stacked:
                    baseline[ci] = top_v
            poly = pts_top + list(reversed(pts_bot))
            tint = tuple(min(255, int(c + (255 - c) * 0.45)) for c in s["color"])
            if len(poly) >= 3:
                draw.polygon(poly, fill=tint, outline=s["color"])

    if bar_plots:
        # Count bar series groups across bar plots.
        bar_items = []
        for p in bar_plots:
            grp = axis_groups[seen_ax[p["axis_id"]]]
            if p["grouping"] in ("stacked", "percentStacked"):
                bar_items.append(("stacked", p, grp))
            else:
                for s in p["series"]:
                    bar_items.append(("single", (p, s), grp))
        n_slots = max(1, len(bar_items))
        slot_w = min(46.0 * scale, band_w * 0.76 / n_slots)
        total_w = slot_w * n_slots
        for ci in range(n_cat):
            left_start = x0 + (ci + 0.5) * band_w - total_w / 2.0
            for slot_idx, (mode, payload, grp) in enumerate(bar_items):
                bx0 = left_start + slot_idx * slot_w + 1
                bx1 = left_start + (slot_idx + 1) * slot_w - 1
                if bx1 <= bx0:
                    bx1 = bx0 + 1
                if mode == "stacked":
                    p = payload
                    tot = sum(abs(s["vals"][ci] or 0.0) for s in p["series"] if ci < len(s["vals"])) if p["grouping"] == "percentStacked" else 1.0
                    pos_c, neg_c = 0.0, 0.0
                    for s in p["series"]:
                        v = s["vals"][ci] if ci < len(s["vals"]) else None
                        if v is None:
                            continue
                        val = (v / tot) if (p["grouping"] == "percentStacked" and tot > 0) else v
                        a, b = (pos_c, pos_c + val) if val >= 0 else (neg_c + val, neg_c)
                        if val >= 0:
                            pos_c += val
                        else:
                            neg_c += val
                        py0, py1 = y_px(b, grp), y_px(a, grp)
                        draw.rectangle((bx0, min(py0, py1), bx1, max(py0, py1)), fill=s["color"])
                else:
                    _, s = payload
                    v = s["vals"][ci] if ci < len(s["vals"]) else None
                    if v is None:
                        continue
                    py_val = y_px(v, grp)
                    py_base = y_px(0.0, grp)
                    draw.rectangle((bx0, min(py_val, py_base), bx1, max(py_val, py_base)), fill=s["color"])
                    if s["show_val"]:
                        txt = _format_data_label(v, s["fmt"])
                        tx = (bx0 + bx1) / 2.0 - _text_width(draw, txt, label_font) / 2.0
                        ty = min(py_val, py_base) - int(13 * scale) if v >= 0 else max(py_val, py_base) + 2
                        draw.text((tx, max(y0, ty)), txt, fill=(30, 41, 59), font=label_font)

    r = max(3, int(3.5 * scale))
    lw = max(2, int(2.2 * scale))
    for p in line_plots:
        grp = axis_groups[seen_ax[p["axis_id"]]]
        for s in p["series"]:
            pts = []
            for ci in range(n_cat):
                v = s["vals"][ci] if ci < len(s["vals"]) else None
                if v is None:
                    continue
                pts.append((x0 + (ci + 0.5) * band_w, y_px(v, grp), v))
            for i in range(len(pts) - 1):
                draw.line((pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1]), fill=s["color"], width=lw)
            for px, py, val in pts:
                draw.ellipse((px - r, py - r, px + r, py + r), fill=s["color"], outline=(255, 255, 255))
                if s["show_val"]:
                    txt = _format_data_label(val, s["fmt"])
                    draw.text((px - _text_width(draw, txt, label_font) / 2.0, max(y0, py - int(14 * scale))),
                              txt, fill=(30, 41, 59), font=label_font)


def _draw_legend(draw, legend_items, left_x, top_y, right_x, font, scale):
    cx, cy = left_x, top_y
    sw = max(8, int(10 * scale))
    for name, color in legend_items[:12]:
        label = _truncate(draw, name, font, (right_x - left_x) * 0.4)
        tw = _text_width(draw, label, font)
        if cx + sw + 6 + tw + 12 > right_x and cx > left_x:
            cx = left_x
            cy += int(17 * scale)
        draw.rectangle((cx, cy + 2, cx + sw, cy + 2 + sw), fill=color)
        draw.text((cx + sw + 5, cy), label, fill=(30, 41, 59), font=font)
        cx += sw + 6 + tw + 14


def render_chart_png(original: bytes, chart_part: str, side: int = 1050) -> bytes | None:
    """Render an embedded OOXML chart part (`ppt/charts/...` or `word/charts/...`) to PNG bytes."""
    from .office import Package

    side = _clamp_side(side)
    try:
        with ZipFile(BytesIO(original)) as archive:
            pkg = Package(archive)
            if chart_part not in pkg.names:
                return None
            theme_part = next((cand for cand in ("word/theme/theme1.xml", "ppt/theme/theme1.xml") if cand in pkg.names), None)
            theme = _theme_colors(pkg, theme_part)
            chart_root = pkg.xml(chart_part)
    except (BadZipFile, ET.ParseError, ValueError, KeyError, OSError):
        return None
    w, h = side, max(90, int(round(side * 0.625)))
    img = render_chart_xml(chart_root, w, h, theme=theme)
    out = BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()
