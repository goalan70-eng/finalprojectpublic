"""Build original-only observations from an Office table's native grid."""

from dataclasses import dataclass, field, replace
import re

from . import office_units
from .source_observations import Declaration, Observation


UNIT_LABELS = {"단위", "측정 단위", "unit", "units", "measurement unit"}
ROW_LABELS = {"row", "row id", "record", "행", "행 id", "기록", "기록 id"}
PERIOD_LABELS = {"period", "기간", "집계 기간", "보고 기간", "대상 기간", "분기"}
_HEADER_FIELDS = (
    UNIT_LABELS, ROW_LABELS, PERIOD_LABELS,
    {"entity", "company", "기업", "회사"},
    {"region", "market", "지역", "권역", "시장"},
    {"metric", "measure", "지표", "측정 항목"},
    {"value", "quantity", "count", "값", "수치", "수량"},
    {"status", "classification", "분류", "상태"},
    {"scope", "condition", "집계 범위", "적용 조건"},
)
_NUMBER = re.compile(r"\s*[(+-]?(?:\d[\d,.]*|\.\d+)(?:\s*[%)]|\s*)")
_MARKED = re.compile(r"^(?P<value>.*?\d[\d,.)%]*)\s*(?P<marker>\*{1,3}|[†‡§])\s*$", re.S)
_YEAR = re.compile(r"\s*(?:19|20)\d{2}\s*")
_PLACEHOLDERS = {"-", "–", "—", "n/a", "na", "n.a.", "..", "...", "…", "x", "nm", "n.m.", "*"}
MAX_HEADER_ROWS = 4


@dataclass(frozen=True)
class Slot:
    raw: str
    owner: tuple[int, int]
    notes: tuple[Declaration, ...] = ()
    limitations: tuple[str, ...] = ()
    indent: int = 0


@dataclass(frozen=True)
class TableContext:
    """Declarations whose ownership of one native table is structurally established."""

    units: tuple[Declaration, ...] = ()
    notes: tuple[Declaration, ...] = ()
    marked_notes: tuple[Declaration, ...] = ()
    limitations: tuple[str, ...] = ()
    explicit_headers: int = 0
    evidence: dict = field(default_factory=dict)


def named(label):
    return " ".join(label.casefold().split())


def numeric(raw):
    """A number as displayed, optionally followed by one symbol footnote marker."""
    text = raw.strip()
    if marked := _MARKED.match(text):
        text = marked["value"]
    return bool(text) and bool(_NUMBER.fullmatch(text))


def placeholder(raw):
    return named(raw) in _PLACEHOLDERS


def inferred_header(grid):
    """Require complementary field names before treating an unmarked row as a header."""
    first = [slot.raw for (row, _), slot in grid.items() if row == 1 and slot.raw.strip()]
    names = {named(label) for label in first}
    named_fields = sum(bool(field & names) for field in _HEADER_FIELDS)
    numeric_body = any(_NUMBER.fullmatch(slot.raw) for (row, _), slot in grid.items() if row > 1)
    return 1 if named_fields >= 2 and numeric_body and not any(_NUMBER.fullmatch(raw) for raw in first) else 0


def _owned_rows(grid):
    """Row -> [(column, slot)] of slots owning their own position, in column order (built once)."""
    owned = {}
    for (r, col), slot in sorted(grid.items()):
        if slot.owner == (r, col):
            owned.setdefault(r, []).append((col, slot))
    return owned


def _own(grid, row, owned=None):
    return (_owned_rows(grid) if owned is None else owned).get(row, [])


def _header_like(grid, row, first=False, owned=None):
    """Labels only: no value, placeholder or number other than a calendar year.

    A single label merged across the full width heads the table only as its
    first row; lower down it is a row-group label.
    """
    cells = [(col, slot.raw) for col, slot in _own(grid, row, owned) if slot.raw.strip()]
    positions = [slot.owner for (r, _), slot in grid.items() if r == row]
    full_width = first and len(cells) == 1 and len(set(positions)) == 1 and len(positions) > 1
    if not full_width and not any(col > 1 for col, _ in cells):
        return False  # A lone left label is a row or group label, not a column header.
    for _, raw in cells:
        if placeholder(raw) or (numeric(raw) and not _YEAR.fullmatch(raw)):
            return False
    return True


def header_band(grid, explicit=0):
    """Leading label rows established by type contrast with at least two numeric body rows.

    Returns (row count, basis). Repeated-header markup sets a minimum. An
    unmarked band needs every row to hold labels only, the following row not
    to, and two or more following rows to hold numbers.
    """
    rows = sorted({row for row, _ in grid})
    if not rows:
        return explicit, "explicit" if explicit else "none"
    owned = _owned_rows(grid)
    band = 0
    while band < min(MAX_HEADER_ROWS, len(rows) - 1) and _header_like(grid, rows[band], band == 0, owned):
        band += 1
    body = rows[band:]
    numeric_rows = [row for row in body if any(numeric(slot.raw) and not _YEAR.fullmatch(slot.raw)
                                               for _, slot in _own(grid, row, owned))]
    if band and (len(numeric_rows) < 2 or _header_like(grid, body[0], owned=owned)):
        band = 0
    if explicit >= band:
        return explicit, "explicit" if explicit else "none"
    return band, "type_contrast"


def stub_columns(grid, header_count):
    """Leading columns whose body holds labels only, before the first numeric column."""
    columns = sorted({col for _, col in grid})
    body = [(row, col, slot) for (row, col), slot in grid.items() if row > header_count]
    stub = []
    for col in columns:
        own = [slot.raw for row, c, slot in body if c == col and slot.owner == (row, col) and slot.raw.strip()]
        if any(numeric(raw) for raw in own) or not own:
            break
        stub.append(col)
    return tuple(stub) if len(stub) < len(columns) else ()


def _section_parents(grid, header_count, stub):
    """Body rows that head a group: proven by a full-width merge or by deeper indentation."""
    if not stub:
        return {}
    rows = sorted({row for row, _ in grid if row > header_count})
    columns = sorted({col for _, col in grid})
    lead = stub[0]
    sections = {}
    for row in rows:
        slot = grid.get((row, lead))
        if not slot or slot.owner != (row, lead) or not slot.raw.strip() or slot.limitations:
            continue
        # A row may stop short of the table's width (Word gridBefore/gridAfter): a position no cell covers
        # holds no value and is not part of a merge.
        others = [grid[row, col] for col in columns if col not in stub and (row, col) in grid]
        if any(other.owner[0] == row and other.owner != (row, lead) and other.raw.strip() for other in others):
            continue
        if any(other.owner[0] != row for other in others):
            continue
        full_width = all((row, col) in grid and grid[row, col].owner == (row, lead) for col in columns if col != lead)
        sections[row] = (slot, full_width)
    parents, current, depth = {}, None, 0
    for row in rows:
        if row in sections:
            slot, full_width = sections[row]
            following = next((r for r in rows if r > row and r not in sections), None)
            child = grid.get((following, lead)) if following else None
            proven = full_width or bool(child and child.indent > slot.indent)
            current = slot.raw if proven else None
            depth = child.indent if child else 0
            continue
        label = grid.get((row, lead))
        # A row less indented than the group's first child (e.g. a total) leaves the group.
        if current and label and grid.get(label.owner, label).indent < depth:
            current = None
        if current:
            parents[row] = current
    return parents


def _footnotes_for(raw, marked_notes):
    match = _MARKED.match(raw.strip())
    if not match:
        return ()
    return tuple(note for note in marked_notes if note.marker == match["marker"])


def table_observations(grid, header_count, coordinates, *, preferred_rows=None, context=None,
                       header_basis=None):
    """Project header and row labels by native coordinates, retaining one owner per cell."""
    context = context or TableContext()
    header_paths, internal = {}, {}
    for row, col in grid:
        if row > header_count:
            continue
        slot = grid[row, col]
        owner = grid.get(slot.owner)
        if owner and owner.raw.strip() and not owner.limitations:
            if declared := office_units.explicit_unit(owner.raw):
                # A unit statement written inside the table belongs to this table only.
                internal[slot.owner] = Declaration(text=declared[0], scope="table", marker="table_unit_cell")
                continue
            header_paths.setdefault(col, {})[slot.owner] = owner.raw
    if internal:
        inside = tuple(internal.values())
        texts = {named(unit.text) for unit in inside}
        outside = {named(unit.text) for unit in context.units}
        if len(texts) > 1 or (outside and outside != texts):
            context = replace(context, units=(), limitations=(*context.limitations, "conflicting_unit_declarations"))
        else:
            context = replace(context, units=inside[:1])
    paths = {col: tuple(owners.values()) for col, owners in sorted(header_paths.items())}
    unit_columns = tuple(col for col, path in paths.items() if named(path[-1]) in UNIT_LABELS)
    row_columns = [col for col, path in paths.items() if named(path[-1]) in ROW_LABELS]
    period_columns = [col for col, path in paths.items() if named(path[-1]) in PERIOD_LABELS]
    named_key = next(iter(row_columns or period_columns), None)
    stub = () if named_key or not paths else stub_columns(grid, header_count)
    key_columns = (named_key,) if named_key else stub or tuple(sorted(paths)[:1])
    parents = {} if named_key else _section_parents(grid, header_count, stub)
    owned = _owned_rows(grid)
    last_header = [named(slot.raw) for _, slot in _own(grid, header_count, owned)] if header_count else None
    merge_owners = {slot.owner for position, slot in grid.items() if position != slot.owner}
    row_index = {}
    for row, col in grid:
        if row <= header_count or row in row_index:
            continue
        labels = {}
        for key_col in key_columns:
            key = grid.get((row, key_col))
            label = grid.get(key.owner) if key else None
            if label and label.raw.strip() and not label.limitations:
                labels[key.owner] = label.raw
        repeated = bool(last_header) and [named(slot.raw) for _, slot in _own(grid, row, owned)] == last_header
        units = {}
        for unit_col in unit_columns:
            unit_slot = grid.get((row, unit_col))
            owner = grid.get(unit_slot.owner) if unit_slot else None
            if owner and owner.raw.strip() and not owner.limitations:
                units[unit_col] = owner.raw
        path = tuple(labels.values())
        if row in parents and parents[row] not in path:
            path = (parents[row], *path)
        row_index[row] = (path, units, repeated)

    column_units = {col: unit for col, path in paths.items()
                    if (unit := next((u for label in reversed(path) if (u := office_units.header_unit(label))), None))}
    observations = []
    for (row, col), slot in grid.items():
        if not slot.raw.strip():
            continue
        header = row <= header_count
        is_owner = slot.owner == (row, col)
        row_path, units, repeated = row_index.get(row, ((), {}, False))
        path = paths.get(col, ())
        value_cell = not header and not repeated and col not in unit_columns and col not in key_columns \
            and numeric(slot.raw)
        bound_units = ()
        if value_cell:
            bound_units = tuple(dict.fromkeys(text for unit_col, text in units.items()
                                              if not paths[unit_col][:-1] or paths[unit_col][:-1] == path[:-1]))
        preferred = (preferred_rows or {}).get((row, col))
        labels = (preferred,) if preferred else ()
        if not labels and not header and not repeated and col not in key_columns and row_path:
            labels = row_path
        limitations = list(slot.limitations)
        if not is_owner:
            limitations.append("covered_cell")
        if not header and not path:
            limitations.append("unbound_header")
        if repeated:
            limitations.append("repeated_header_row")
        if header_basis == "type_contrast" and not header and path:
            limitations.append("header_band_from_type_contrast")
        unit = tuple(Declaration(text=text, scope="row") for text in bound_units)
        if len({named(text) for text in bound_units}) > 1:
            limitations.append("conflicting_units")
        if value_cell and not bound_units:
            row_unit = next((u for label in row_path if (u := office_units.header_unit(label))), None)
            column_unit = column_units.get(col)
            declared = [text for text in (row_unit, column_unit) if text]
            if declared and not office_units.compatible(declared):
                limitations.append("conflicting_units")
            elif declared:
                unit = tuple(Declaration(text=text, scope=scope, marker=marker) for text, scope, marker in (
                    (row_unit, "row", "row_header_unit"), (column_unit, "column", "column_header_unit")) if text)
            elif context.units:
                unit = context.units
            limitations.extend(context.limitations)
        scope = context.notes if not header else ()
        footnotes = slot.notes + (_footnotes_for(slot.raw, context.marked_notes) if not header else ())
        observations.append(Observation(
            **coordinates, row=row, column=col, raw=slot.raw,
            state="grounded" if is_owner and not slot.limitations else "candidate",
            merged_owner=slot.owner if slot.owner in merge_owners else None,
            row_path=labels, column_path=() if header or repeated else path,
            unit=unit, footnotes=footnotes, scope=scope, limitations=tuple(dict.fromkeys(limitations)),
        ))
    return observations


def merge_map(grid):
    return [dict(row=row, column=col, owner=list(slot.owner))
            for (row, col), slot in grid.items() if slot.owner != (row, col)]
