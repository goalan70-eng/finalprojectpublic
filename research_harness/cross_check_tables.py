"""Supply comparison context for simple, explicitly labelled native tables."""
from collections import Counter, defaultdict
import re

from .cross_check_text import metric_label
from .fact_tables import _norm_table_unit, _TABLE_UNIT
from .guest_figures import mentions
from .measurements import normalize_quantity
from .office_units import explicit_unit
from .reading_text import flat, fold
from .source_observations import NATIVE_KEY


def _amount(cell, declared):
    raw = fold(cell["raw"]).strip()
    # A complete quantity in the cell takes precedence over the table default.
    values = mentions(raw)
    if len(values) == 1 and values[0][:2] == (0, len(raw)):
        return raw
    units = {u["text"] for u in cell.get("unit", ()) if u.get("scope") == "table"}
    if len(units) != 1 or any(u.get("scope") != "table" for u in cell.get("unit", ())):
        return
    unit, quantity = _norm_table_unit(units.pop())
    if not quantity or (quantity.unit, quantity.scale) != (declared.unit, declared.scale):
        return
    parsed = normalize_quantity(raw, table_unit=unit, locale="en_US" if "," in raw else None)
    if parsed:
        amount = f"{raw} {unit}"
        if mentions(amount) == [(0, len(amount), (parsed.unit, parsed.amount))]:
            return amount


def table_lines(row, text, requested):
    """Yield (verbatim excerpt, comparison input, literal row). Never infer a column by proximity."""
    batch = (row.native or {}).get(NATIVE_KEY) or {}
    if not requested or not batch.get("cells") or batch.get("limitations") or "|" not in text:
        return
    tables = defaultdict(dict)
    for cell in batch["cells"]:
        if cell.get("table") and cell.get("row") and cell.get("column"):
            tables[cell.get("shape"), cell["table"]][cell["row"], cell["column"]] = cell
    lines = text.splitlines(keepends=True)
    positions = defaultdict(list)
    for index, line in enumerate(lines):
        positions[flat(line)].append(index)
    for grid in tables.values():
        if (len(grid) < 4 or len(grid) > 2 * len(lines) or {c for _, c in grid} != {1, 2}
                or len(grid) != 2 * max(r for r, _ in grid)
                or any(c.get("state") != "grounded" or c.get("merged_owner") or c.get("footnotes")
                       or c.get("exceptions") or c.get("scope")
                       or set(c.get("limitations", ())) - {"unbound_header", "header_band_from_type_contrast"}
                       for c in grid.values())):
            continue
        if (fold(grid[1, 1]["raw"]).strip().casefold() not in {"항목", "구분", "지표", "item", "metric", "category"}
                or fold(grid[1, 2]["raw"]).strip().casefold() not in {"금액", "값", "실적", "수량", "amount", "value"}):
            continue
        # Match the entire native grid to one consecutive block of delivered text.
        rows = [flat(grid[i, 1]["raw"] + " | " + grid[i, 2]["raw"]) for i in range(1, len(grid) // 2 + 1)]
        starts = positions[rows[0]]
        if len(starts) != 1 or starts[0] == 0:
            continue
        start = starts[0]
        if list(map(flat, lines[start:start + len(rows)])) != rows:
            continue
        heading = lines[start - 1].strip()
        declaration = explicit_unit(heading)
        if not declaration or not (declared := _norm_table_unit(declaration[0])[1]):
            continue
        caption = _TABLE_UNIT.sub("", heading).strip()
        first = start - 1
        if not caption or re.match(r"^(?:단위|units?)\s*[:：]", caption, re.I):
            if first == 0:
                continue
            first -= 1
            caption = lines[first].strip()
        if not caption or "|" in caption or explicit_unit(caption) or len(_TABLE_UNIT.findall(heading)) > 1:
            continue
        labels = [metric_label(grid[i, 1]["raw"]) for i in range(2, len(rows) + 1)]
        counts = Counter(labels)
        for i, name in enumerate(labels, 2):
            if not grid[i, 2]["raw"].strip():
                break  # A section heading may change the scope of all following rows.
            if name not in requested or counts[name] != 1:
                continue
            amount = _amount(grid[i, 2], declared)
            excerpt = "".join(lines[first:start + i]).strip()
            if len(excerpt) > 480:
                break
            if amount:
                yield excerpt, f"{caption} {grid[i, 1]['raw']} {amount}", rows[i - 1]
