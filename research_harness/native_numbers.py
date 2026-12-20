"""Shared numerical observation and coordinate adapters for approved native sources."""

from decimal import Decimal, localcontext
import math
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict

from .contracts import stable_id

PPTX_PARSER = "python-pptx/1.0.2;verified-native-v1"
METRICS = {"sales": "판매량", "production": "생산량", "sales_share": "판매 비중"}
UNITS = {"vehicles": "대", "percent": "%", "percentage_points": "%p"}
PPTX_COORDINATES = {"table": ("shape", "row", "column"), "chart": ("shape", "series", "category")}


class NumericalValue(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_min_length=1, allow_inf_nan=False)
    entity: str | None
    region: str | None
    period: str
    period_basis: Literal["calendar_quarter", "fiscal_quarter", "calendar_year", "fiscal_year",
                          "calendar_half", "fiscal_half", "explicit_month_range"]
    fiscal_year_end: str | None = None
    label: str
    status: Literal["actual", "forecast", "estimate", "preliminary", "unknown"]
    unit: str
    scale: str
    qualification: str | None
    scenario: str | None
    value: Decimal
    raw: str
    raw_unit: str

    @property
    def canonical_value(self):
        with localcontext() as context:
            context.prec = len(self.value.as_tuple().digits) + len(self.scale)
            return self.value * Decimal(self.scale)


def pptx_rows(native):
    """Conflict observations remain traceable, without being chart artifacts."""
    for artifact in native.get("pptx_artifacts", []):
        yield from artifact["rows"]
    yield from native.get("pptx_disputed", [])


def pptx_value(row):
    period, basis = row["reporting_period"], row["calendar_basis"]
    if basis not in ("calendar", "fiscal") or not re.fullmatch(r"[0-9]{4}-Q[1-4]", period):
        return None
    return NumericalValue(entity=row["entity"], region=row["region"], period=period,
                          period_basis=basis + "_quarter", label=METRICS[row["metric"]],
                          status=row["classification"], unit=UNITS[row["base_unit"]], scale=str(row["scale"]),
                          qualification=row["qualification"], scenario=row["scenario"],
                          value=Decimal(row["value"]), raw=row["value"], raw_unit=row["unit"])


def pptx_coordinates(locator):
    if locator["structure"] == "table":
        return {"shape": locator["shape_id"], "row": locator["row"], "column": locator["column"]}
    return {"shape": locator["shape_id"], "series": locator["series_index"], "category": locator["category_index"]}


def source_cell_id(document_id, version, locator, *, table_cell=None, pdf_box=None, pptx=None, docx_chart=None, xlsx=None):
    """Identify a physical observation independently of retrieval or interpretation.

    The version is the original's SHA-256. A PDF box identifies one cell on a
    supported page grid; PPTX charts distinguish values by series and category.
    """
    def integers(values, minimums):
        return all(type(value) is int and value >= minimum
                   for value, minimum in zip(values, minimums, strict=True))

    kind, number = locator.kind, locator.number
    if kind == "sheet" and xlsx is not None:
        # Sheet cells are addressed by sheet/row/column alone, so a change of
        # span numbering never changes the identity.
        if len(xlsx) != 3 or not integers(xlsx, (1, 1, 1)):
            return None
        return stable_id("source-cell", document_id, version, kind, 0, ("xlsx-cell", *xlsx))
    if type(number) is not int or number < 1:
        return None
    if kind == "page" and pdf_box is not None:
        if len(pdf_box) != 4 or not all(math.isfinite(x) for x in pdf_box):
            return None
        left, top, right, bottom = (round(float(x), 3) for x in pdf_box)
        if not (0 <= left < right and 0 <= top < bottom):
            return None
        position = ("pdf-cell", left, top, right, bottom)
    elif kind == "section" and table_cell and integers(table_cell, (1, 1, 1)):
        position = ("docx-table", *table_cell)
    elif kind == "section" and docx_chart and integers(docx_chart, (1, 0, 0)):
        position = ("docx-chart", *docx_chart)
    elif kind == "slide" and pptx and pptx.get("structure") in PPTX_COORDINATES:
        structure = pptx["structure"]
        # Table coordinates are one-based; native chart caches are zero-based.
        fields = ("shape_id", "row", "column") if structure == "table" else (
            "shape_id", "series_index", "category_index")
        coordinates = tuple(pptx.get(field) for field in fields)
        if not integers(coordinates, (1, 1, 1) if structure == "table" else (1, 0, 0)):
            return None
        position = ("pptx-" + structure, *coordinates)
    else:
        return None
    return stable_id("source-cell", document_id, version, kind, number, position)


def pptx_at(native, coordinates):
    return next((row for row in pptx_rows(native) if pptx_coordinates(row["native_locator"]) == coordinates), None)
