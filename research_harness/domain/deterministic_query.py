"""HTTP contract adapter for explicit numerical research requests."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..reporting_periods import fiscal_calendar_close, parse_period
from . import displayed_value, structured_query as numerical

Text = Annotated[str, Field(max_length=256)]
FactStatus = Literal["actual", "forecast", "estimate", "preliminary"]
PeriodClass = Literal["calendar_year", "fiscal_year", "calendar_quarter", "fiscal_quarter",
                      "calendar_half", "fiscal_half", "explicit_month_range"]
ScopeTerm = Literal["retail", "wholesale", "fleet", "registration", "delivery", "cumulative", "standalone"]
CALCULATIONS = {"compare", "absolute_change", "relative_change", "percentage_points"}
DECREASE = {"absolute_change", "relative_change"}


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True, str_min_length=1)


class TargetInput(Input):
    metric: Text | None = None
    period: Text | None = None
    period_class: PeriodClass | None = None
    entity: Text | None = None
    region: Text | None = None
    fiscal_year_end: Text | None = None
    unit: Text | None = None
    scale: Text | None = None
    include_statuses: list[FactStatus] = Field(default_factory=list, max_length=4)
    exclude_statuses: list[FactStatus] = Field(default_factory=list, max_length=4)
    allow_unclassified: bool = False
    scenario: Text | None = None
    aggregation_scope: Text | None = None
    include_scope: list[ScopeTerm] = Field(default_factory=list, max_length=7)
    exclude_scope: list[ScopeTerm] = Field(default_factory=list, max_length=7)
    document_ids: list[Text] | None = Field(default=None, min_length=1, max_length=20)


class DisplayedCell(Input):
    document_id: Text
    page: int | None = Field(default=None, gt=0)
    slide: int | None = Field(default=None, gt=0)
    section: int | None = Field(default=None, gt=0)
    sheet: int | None = Field(default=None, gt=0)
    table: int | None = Field(default=None, gt=0)
    row_label: Text | None = None
    column_header: Text | None = None
    source_cell_id: Annotated[str, Field(pattern=r"^source-cell-[0-9a-f]{64}$")] | None = None

    @property
    def locations(self):
        return {kind: number for kind in ("page", "slide", "section", "sheet") if (number := getattr(self, kind)) is not None}


class OperationInput(Input):
    kind: Text
    targets: list[TargetInput] = Field(default_factory=list, max_length=2)
    orientation: Literal["signed", "decrease_magnitude"] = "signed"
    denominator: Literal["before", "after"] | None = None
    normalize_scale: bool = False
    target_unit: Text | None = None
    cell: DisplayedCell | None = None


class Request(Input):
    operations: list[OperationInput] = Field(min_length=1, max_length=16)
    presentation: Literal["table", "chart"] = "table"
    evidence_query: Annotated[str, Field(max_length=400)] | None = None

    @property
    def evidence_documents(self):
        """A non-text operation can narrow, but never widen, authorized retrieval."""
        documents = set()
        for operation in self.operations:
            if operation.cell is not None and not operation.targets:
                documents.add(operation.cell.document_id)
            else:
                for target in operation.targets:
                    if target.document_ids is None:
                        return None
                    documents.update(target.document_ids)
        return documents or None


def _target_issue(spec):
    if not (spec.metric and spec.period and spec.period_class):
        return "지표, 기간, 기간 기준을 지정해 주세요."
    basis = None if spec.period_class == "explicit_month_range" else spec.period_class.split("_", 1)[0]
    period = parse_period(spec.period.replace("/", "~"), basis)
    if period is None or (period.key, period.kind) != (spec.period, spec.period_class):
        return "기간 키와 기간 기준이 일치하도록 지정해 주세요."
    if spec.fiscal_year_end and (basis != "fiscal" or fiscal_calendar_close(spec.fiscal_year_end) != spec.fiscal_year_end):
        return "회계 마감일은 회계기간과 함께 MM-DD로 지정해 주세요."
    if set(spec.include_statuses) & set(spec.exclude_statuses) or set(spec.include_scope) & set(spec.exclude_scope):
        return "같은 조건을 포함과 제외에 동시에 지정할 수 없습니다."
    if spec.allow_unclassified and (len(set(spec.document_ids or ())) != 1 or spec.include_statuses or spec.exclude_statuses):
        return "분류 미기재 수치는 단일 원본과 분류 조건 없이 지정해 주세요."
    return None


def _target(spec):
    # The existing quarter policy defaults to standalone values. An explicitly
    # selected, source-supported cumulative qualifier is an explicit override.
    included_scope = frozenset(spec.include_scope)
    if "cumulative" in numerical.scope_terms(spec.aggregation_scope, source=True)[0]:
        included_scope |= {"cumulative"}
    return numerical.Target(spec.entity, spec.region, spec.metric, spec.period, spec.period_class,
                            frozenset(spec.include_statuses), frozenset(spec.exclude_statuses),
                            spec.aggregation_scope, spec.scenario, spec.unit,
                            documents=None if spec.document_ids is None else frozenset(spec.document_ids),
                            scope_required=included_scope, scope_excluded=frozenset(spec.exclude_scope),
                            source_observation=spec.allow_unclassified, scale=spec.scale,
                            fiscal_year_end=spec.fiscal_year_end, exact_conditions=True)


def _operation(spec):
    def missing(note):
        return numerical.Operation(spec.kind, reason=note)

    if spec.kind not in CALCULATIONS | {"lookup", "convert", "displayed_value"}:
        return numerical.Operation(spec.kind, reason="이 정형 연산은 지원하지 않습니다.", issue="unsupported_operation")
    if ((spec.orientation != "signed" and spec.kind not in DECREASE)
            or (spec.denominator is not None and spec.kind != "relative_change")
            or (spec.normalize_scale and spec.kind not in CALCULATIONS)
            or (spec.target_unit is not None and spec.kind != "convert")
            or (spec.cell is not None and spec.kind != "displayed_value")):
        return missing("선택한 방향, 분모, 단위 또는 원본 셀 조건은 해당 연산에 적용할 수 없습니다.")
    if spec.kind == "displayed_value":
        if spec.cell is None or spec.targets:
            return missing("원본과 물리 위치, 셀을 지정해 주세요.")
        cell = spec.cell
        if (len(cell.locations) != 1 or (cell.table and cell.slide)
                or bool(cell.row_label) != bool(cell.column_header)
                or not (cell.source_cell_id or cell.row_label)):
            return missing("물리 쪽·슬라이드·절 중 하나와 셀 ID 또는 행·열 이름을 지정해 주세요.")
        (kind, number), = cell.locations.items()
        return numerical.Operation(spec.kind, displayed_cell=(cell.document_id, kind, number, cell.row_label,
                                                               cell.column_header, cell.table, cell.source_cell_id))
    if len(spec.targets) != (2 if spec.kind in CALCULATIONS else 1):
        return missing("조회를 위한 한 대상 또는 비교 순서의 두 대상을 지정해 주세요.")
    for target in spec.targets:
        if issue := _target_issue(target):
            return missing(issue)
    if spec.kind == "convert" and spec.target_unit is None:
        return missing("환산할 단위를 지정해 주세요.")
    return numerical.Operation(spec.kind, tuple(_target(target) for target in spec.targets),
                               denominator=spec.denominator, decrease=spec.orientation == "decrease_magnitude",
                               normalize=spec.normalize_scale, requested_unit=spec.target_unit)


def filters(allowed, versions, labels):
    documents = [
        {"document_id": key, "version": version, "label": labels.get(key, key)}
        for key, (version, current) in sorted(versions.items()) if current
    ]
    facts, conflicted = numerical.reconcile_source_cells(numerical.stored_facts(allowed))
    rows = {}
    for fact in facts:
        source = fact.evidence
        if fact.source_cell_id in conflicted or versions.get(source.document_id) != (source.version, True):
            continue
        cell = fact.cell
        option = dict(document_id=source.document_id, version=source.version, entity=cell.entity, region=cell.region,
                      metric=cell.label, period=cell.period, period_class=cell.period_basis,
                      fiscal_year_end=fiscal_calendar_close(cell.fiscal_year_end), status=cell.status,
                      unit=cell.unit, scale=cell.scale, scenario=cell.scenario, aggregation_scope=cell.qualification,
                      allow_unclassified=cell.status == "unknown")
        rows[tuple(option.values())] = option
    ordered = sorted(rows.values(), key=lambda row: tuple(str(value) for value in row.values()))
    return {"status": "ready", "documents": documents, "filters": ordered}


def execute(request, allowed, labels, recheck):
    facts, conflicted = numerical.reconcile_source_cells(numerical.stored_facts(allowed))

    def locate(document, kind, number, row, column, table, identity):
        return displayed_value.locate(allowed, {document}, number, row, column,
                                      kind=kind, table=table, source_cell_id=identity)

    operations = tuple(_operation(specification) for specification in request.operations)
    packet = numerical.assemble(operations, facts, conflicted, labels, recheck, displayed=locate)
    if dataset := packet.get("comparison"):
        dataset["view"] = request.presentation
    return packet
