"""Physical source observations shared by native extraction adapters."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .contracts import Locator
from .native_numbers import source_cell_id


NATIVE_KEY = "source_observations_v1"
CACHE_KEY = "source_observations_revision"
# Derived payload replaced together when an adapter revision changes. The PDF
# table keys are included so verified facts never outlive the reading that
# produced them; citation addresses and text remain unchanged.
OBSERVATION_PAYLOAD_KEYS = frozenset({
    NATIVE_KEY, CACHE_KEY, "pdf_physical_tables", "office_table_sources", "office_chart_sources",
    "office_image_parts", "pdf_labelled_bars", "pdf_tables", "pdf_unbound_tables", "pdf_refusals",
})
Positive = Annotated[int, Field(strict=True, gt=0)]
Nonnegative = Annotated[int, Field(strict=True, ge=0)]
Box = tuple[float, float, float, float]


class Declaration(BaseModel):
    """Original text and the structural scope established by the adapter."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    text: str = Field(min_length=1)
    scope: Literal["document", "section", "location", "table", "header", "row", "column", "cell"]
    locator: Locator | None = None
    bbox: Box | None = None
    marker: str | None = None
    # Native origin of a supporting declaration inside an Office package:
    # the OOXML part, the slide shape and the 1-based body paragraph number.
    part: str | None = Field(default=None, min_length=1)
    shape: Positive | None = None
    paragraph: Positive | None = None


class GlyphMarker(BaseModel):
    """An annotation marker separated from a body by font size and baseline."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    text: str = Field(min_length=1)
    labels: tuple[str, ...]
    kind: Literal["superscript", "subscript"]
    position: Literal["trailing", "leading"]
    bbox: Box
    owner_bbox: Box
    gap: float
    size_ratio: float
    rise_ratio: float


class GlyphHazard(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    reason: str = Field(min_length=1)
    bbox: Box


class GlyphReading(BaseModel):
    """Separate readings of one cell: glyphs, visible body, number and markers."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    revision: str = Field(min_length=1)
    source_text: str
    visible_text: str
    status: Literal["separated", "annotated_text", "display_only", "ambiguous"]
    numeric_text: str | None = None
    reason: str | None = None
    markers: tuple[GlyphMarker, ...] = ()
    hazards: tuple[GlyphHazard, ...] = ()


class Observation(BaseModel):
    """One native slot. Business interpretations belong to a separate ledger."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    raw: str = Field(min_length=1)
    state: Literal["candidate", "grounded"] = "candidate"
    table: Positive | None = None
    shape: Positive | None = None
    sheet: Positive | None = None
    row: Positive | None = None
    column: Positive | None = None
    formula: str | None = None
    series: Nonnegative | None = None
    category: Nonnegative | None = None
    bbox: Box | None = None
    glyph_bbox: Box | None = None
    merged_owner: tuple[Positive, Positive] | None = None
    native_value: str | None = None
    row_path: tuple[str, ...] = ()
    column_path: tuple[str, ...] = ()
    unit: tuple[Declaration, ...] = ()
    period: tuple[Declaration, ...] = ()
    footnotes: tuple[Declaration, ...] = ()
    scope: tuple[Declaration, ...] = ()
    exceptions: tuple[Declaration, ...] = ()
    limitations: tuple[str, ...] = ()
    glyphs: GlyphReading | None = None

    @model_validator(mode="after")
    def check_position_kind(self):
        if (self.series is not None or self.category is not None) and any(
                value is not None for value in (self.table, self.sheet, self.row, self.column, self.merged_owner, self.bbox)):
            raise ValueError("table and chart positions are distinct")
        return self

    def identity(self, document_id: str, version: str, locator: Locator) -> str | None:
        if locator.kind == "sheet":
            if self.sheet and self.row and self.column:
                return source_cell_id(document_id, version, locator, xlsx=(self.sheet, self.row, self.column))
            return None
        if locator.kind == "page" and self.table and self.row and self.column and self.shape is None:
            return source_cell_id(document_id, version, locator, pdf_box=self.bbox)
        if locator.kind == "section" and self.table and self.row and self.column and self.shape is None:
            return source_cell_id(document_id, version, locator, table_cell=(self.table, self.row, self.column))
        if locator.kind == "section" and self.shape and self.table is None and self.series is not None and self.category is not None:
            return source_cell_id(document_id, version, locator, docx_chart=(self.shape, self.series, self.category))
        if locator.kind == "slide" and self.shape and self.table is None:
            if self.row and self.column:
                position = dict(structure="table", shape_id=self.shape, row=self.row, column=self.column)
            elif self.series is not None and self.category is not None:
                position = dict(structure="chart", shape_id=self.shape, series_index=self.series, category_index=self.category)
            else:
                return None
            return source_cell_id(document_id, version, locator, pptx=position)
        return None

    def display_id(self, document_id: str, version: str, locator: Locator) -> str | None:
        if self.state != "grounded" or not self.raw.strip():
            return None
        if self.glyphs is not None and self.glyphs.status == "ambiguous":
            return None
        if self.merged_owner is not None and self.merged_owner != (self.row, self.column):
            return None
        return self.identity(document_id, version, locator)


class ObservationBatch(BaseModel):
    """Adapter output for one enclosing ExtractedSpan and parser configuration."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    parser: str = Field(min_length=1)
    cells: tuple[Observation, ...]
    limitations: tuple[str, ...] = ()

    def native_payload(self) -> dict:
        return {NATIVE_KEY: self.model_dump(mode="json", exclude_none=True, exclude_defaults=True)}
