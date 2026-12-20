"""Identity, provenance and reconciliation of native numerical observations."""

from dataclasses import asdict, dataclass

from ..contracts import stable_id
from ..docx_tables import CellFact, PARSER
from ..native_numbers import NumericalValue, PPTX_PARSER, pptx_coordinates, pptx_rows, pptx_value, source_cell_id
from ..pdf_tables import PDFCellFact, VERIFIED_PDF_PARSERS, pdf_cell_locator, verified_cell_rows
from ..reporting_periods import fiscal_calendar_close
from ..sheet_facts import CSV_LEDGER_PARSER, LEDGER_PARSER, SheetCellFact
from ..sheet_matrix import CSV_MATRIX_PARSER, MATRIX_PARSER
from ..storage import Evidence

SHEET_PARSERS = frozenset({LEDGER_PARSER, CSV_LEDGER_PARSER, MATRIX_PARSER, CSV_MATRIX_PARSER})


@dataclass(frozen=True)
class Fact:
    cell: NumericalValue
    evidence: Evidence
    parser: str
    native: dict | None = None

    @property
    def id(self):
        if self.native is not None:
            return stable_id("fact", self.evidence.evidence_id, self.evidence.version, self.parser,
                             pptx_coordinates(self.native["native_locator"]))
        return stable_id("fact", self.evidence.evidence_id, self.evidence.version, self.parser,
                         self.cell.table, self.cell.row, self.cell.column)

    @property
    def source_cell_id(self):
        doc, version, locator = self.evidence.document_id, self.evidence.version, self.evidence.locator
        if self.native is not None:
            return source_cell_id(doc, version, locator, pptx=self.native["native_locator"])
        if locator.kind == "sheet":
            # Sheet/row/column alone: the same cell keeps its ID whatever span holds it.
            return source_cell_id(doc, version, locator, xlsx=(self.cell.sheet, self.cell.row, self.cell.column))
        if self.parser in VERIFIED_PDF_PARSERS:
            return source_cell_id(doc, version, locator, pdf_box=self.cell.bbox)
        return source_cell_id(doc, version, locator, table_cell=(self.cell.table, self.cell.row, self.cell.column))

    @property
    def locator(self):
        if self.native is not None:
            return {**asdict(self.evidence.locator), "native": self.native["native_locator"]}
        if self.parser in VERIFIED_PDF_PARSERS:
            return {**asdict(self.evidence.locator), "cell": pdf_cell_locator(self.cell)}
        if self.evidence.locator.kind == "sheet":
            cell = self.cell
            return {**asdict(self.evidence.locator), "cell": {
                "sheet": cell.sheet, "table": cell.table, "row": cell.row, "column": cell.column, "address": cell.address,
                "header": cell.column_header, "row_label": cell.row_label}}
        heading = (self.evidence.native or {}).get("heading")
        return {**asdict(self.evidence.locator), **({"heading": heading} if heading else {}), "cell": {
            "table": self.cell.table, "row": self.cell.row, "column": self.cell.column,
            "header": self.cell.column_header, "row_label": self.cell.row_label}}

    @property
    def binding(self):
        if self.parser in VERIFIED_PDF_PARSERS:
            return "native_pdf_cell"
        if self.evidence.locator.kind == "sheet":
            return "native_sheet_cell"
        if self.native is None:
            return "native_docx_cell"
        return "native_pptx_" + self.native["native_locator"]["structure"]

    @property
    def structure(self):
        identity = (self.evidence.document_id, self.evidence.version, self.evidence.locator.kind,
                    self.evidence.locator.number)
        if self.native is None:
            return identity, self.cell.table
        return identity, self.native["native_locator"]["shape_id"]

    def public(self, marker, slot_id):
        cell = self.cell
        source = self.native or {}
        unit_labels = source.get("source_unit_labels") or []
        table_unit = source.get("source_fields", {}).get("unit")
        original_unit = table_unit or (unit_labels[0] if len(unit_labels) == 1 else cell.raw_unit)
        return dict(fact_id=self.id, source_cell_id=self.source_cell_id,
                    entity=cell.entity, region=cell.region, metric_id=cell.label,
                    label=cell.label, status=cell.status, period=cell.period, period_class=cell.period_basis,
                    fiscal_year_end=fiscal_calendar_close(cell.fiscal_year_end),
                    value=format(cell.value, "f"), raw=source.get("native_value", cell.raw),
                    canonical_value=format(cell.canonical_value, "f"), unit=cell.unit, scale=cell.scale,
                    raw_unit=original_unit, display_unit=cell.raw_unit, source_unit_labels=unit_labels,
                    scenario=cell.scenario, qualifier=cell.qualification,
                    evidence_id=self.evidence.evidence_id, document_id=self.evidence.document_id,
                    version=self.evidence.version, locator=self.locator, binding=self.binding,
                    source_parser=self.parser, column=getattr(cell, "column_header", None),
                    source_period=source.get("period", getattr(cell, "source_period", cell.period)),
                    source_label=source.get("source_label", getattr(cell, "source_label", None)),
                    series_label=source.get("series_label"), numeric_encoding=source.get("numeric_encoding", "source_unit"),
                    marker=marker, slot_id=slot_id, lines=[])


def stored_facts(evidence):
    for source in evidence:
        if source.locator.kind == "section":
            for table in (source.native or {}).get("structured_tables", []):
                if table["parser"] == PARSER:
                    yield from (Fact(CellFact.model_validate(row), source, table["parser"]) for row in table["facts"])
        elif source.locator.kind == "slide":
            for row in pptx_rows(source.native or {}):
                if value := pptx_value(row):
                    yield Fact(value, source, PPTX_PARSER, row)
        elif source.locator.kind == "sheet":
            for table in (source.native or {}).get("structured_tables", []):
                if table["parser"] in SHEET_PARSERS:
                    yield from (Fact(SheetCellFact.model_validate(row), source, table["parser"])
                                for row in table["facts"])
        elif source.locator.kind == "page":
            yield from (Fact(PDFCellFact.model_validate(row), source, parser)
                        for parser, row in verified_cell_rows(source.native or {}))


def reconcile_source_cells(facts):
    """Collapse retrieval aliases and retain incompatible bindings for routing."""
    groups = {}
    for fact in facts:
        if key := fact.source_cell_id:
            cell = fact.cell
            signature = (cell.entity, cell.region, cell.label, cell.period, cell.period_basis, cell.fiscal_year_end, cell.status,
                         cell.unit, cell.scale, cell.qualification, cell.scenario, cell.value)
            bindings = groups.setdefault(key, {})
            previous = bindings.get(signature)
            if previous is None or fact.id < previous.id:
                bindings[signature] = fact
    conflicted = {key for key, bindings in groups.items() if len(bindings) > 1}
    return tuple(fact for bindings in groups.values() for fact in bindings.values()), conflicted
