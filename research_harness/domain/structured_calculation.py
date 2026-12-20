"""Calculate comparisons and build display rows from selected, grounded operands."""

from ..reporting_periods import fiscal_calendar_close
from . import calc, readers

CLASS_LABELS = {"actual": "확정 실적", "forecast": "전망", "estimate": "추정", "preliminary": "잠정"}


def _period_label(period, period_class):
    if period_class == "explicit_month_range":
        return period.replace("/", "~")
    if period_class.endswith("_half"):
        year, half=period.split("-H")
        basis="달력" if period_class.startswith("calendar") else "회계"
        return f"{basis} {year}년 {'상반기' if half == '1' else '하반기'}"
    year, _, quarter = period.partition("-Q")
    basis = "달력" if period_class.startswith("calendar") else "회계"
    return f"{basis} {year}년 {quarter}분기" if quarter else f"{basis} {year}년 연간"


def summary_line(fact, marker):
    cell = fact.cell
    details = f" · {cell.qualification}" if cell.qualification else ""
    heading = " · ".join(x for x in (cell.entity, cell.region, _period_label(cell.period, cell.period_basis), cell.label) if x)
    return f"{heading} ({CLASS_LABELS.get(cell.status, '원문 표시값, 분류 미표기')}{details}) — {cell.raw} {cell.raw_unit} [{marker}]"


def _operand(fact, normalize, mixed_classes):
    cell = fact.cell
    value = cell.canonical_value if normalize else cell.value
    return readers.Fact(cell.label, cell.label, value, cell.raw, cell.unit, "1" if normalize else cell.scale,
                        cell.period, cell.period_basis, cell.status, cell.entity,
                        None if mixed_classes else cell.scenario, cell.qualification, getattr(cell, "column_header", None),
                        fact.binding, fact.evidence.evidence_id, fact.evidence.document_id,
                        fact.evidence.version, fact.locator, ())


def calculate(operation, first, second, markers):
    if not first.source_cell_id or not second.source_cell_id or first.source_cell_id == second.source_cell_id:
        raise calc.NotComparable("same_source_cell")
    left, right = first.cell, second.cell
    if left.period_basis != right.period_basis:
        raise calc.NotComparable("period_basis_mismatch")
    if left.period_basis.startswith("fiscal_"):
        first_close = fiscal_calendar_close(left.fiscal_year_end)
        second_close = fiscal_calendar_close(right.fiscal_year_end)
        if not first_close or not second_close:
            raise calc.NotComparable("unverified_fiscal_calendar")
        if first_close != second_close:
            raise calc.NotComparable("incompatible_fiscal_calendar")
    mixed = left.status != right.status
    if (left.region != right.region or (left.period == right.period and not mixed)
            or mixed and not all(target.included == {source.status}
                                 for target, source in zip(operation.targets, (left, right), strict=True))):
        raise calc.NotComparable("basis_mismatch")
    if "unknown" in (left.status, right.status) and (
            mixed or first.structure != second.structure or not left.qualification
            or not all(target.source_observation for target in operation.targets)):
        raise calc.NotComparable("qualification_mismatch")
    if left.period_basis == right.period_basis == "explicit_month_range":
        def duration(key):
            start, end = key.split("/")
            yr, mo = map(int, start.split("-"))
            year, month = map(int, end.split("-"))
            return 12*(year-yr)+month-mo
        if duration(left.period) != duration(right.period):
            raise calc.NotComparable("period_basis_mismatch")
    if left.qualification != right.qualification or not left.qualification and first.structure != second.structure:
        raise calc.NotComparable("qualification_mismatch")
    if operation.kind == "percentage_points" and (left.unit, right.unit, left.scale, right.scale) != ("%", "%", "1", "1"):
        raise calc.NotComparable("percentage_points_require_percent")
    if operation.kind == "relative_change" and "%p" in (left.unit, right.unit):
        raise calc.NotComparable("relative_change_of_percentage_points")
    before, after = (_operand(fact, operation.normalize, mixed) for fact in (first, second))
    delta = calc.absolute_delta(before, after)
    if operation.decrease:
        if delta >= 0:
            raise calc.NotComparable("observed_value_did_not_decrease")
        delta = delta.copy_abs()
    row = {"kind": operation.kind, "orientation": "decrease_magnitude" if operation.decrease else "signed",
           "operand_fact_ids": [first.id, second.id], "source_markers": markers,
           "before": {"fact_id": first.id, "value": format(before.value, "f"), "period": left.period,
                      "status": left.status, "locator": first.locator},
           "after": {"fact_id": second.id, "value": format(after.value, "f"), "period": right.period,
                     "status": right.status, "locator": second.locator},
           "unit": after.unit, "scale": after.scale,
           "display_unit": after.unit if operation.normalize else right.raw_unit}
    shown = {"before": format(before.value, "f"), "after": format(after.value, "f")}
    if operation.kind == "compare":
        row["comparison"] = "higher" if delta > 0 else "lower" if delta < 0 else "equal"
    elif operation.kind == "relative_change":
        if operation.denominator is None:
            raise calc.NotComparable("missing_denominator")
        denominator, reference = (after, second) if operation.denominator == "after" else (before, first)
        if not denominator.value:
            raise calc.NotComparable("zero_denominator")
        if operation.decrease and denominator.value < 0:
            raise calc.NotComparable("negative_decrease_denominator")
        rate = calc.percent_change(delta, denominator.value, 2)
        row["relative"] = {"value": format(rate, "f"), "unit": "%", "denominator_fact_id": reference.id,
                           "denominator": format(denominator.value, "f"), "numerator": format(delta, "f"),
                           "rounding": "ROUND_HALF_UP:2"}
        change = f"|{shown['after']} − {shown['before']}|" if operation.decrease else (
            f"({shown['after']} − {shown['before']})")
        row["formula"] = f"{change} ÷ {format(denominator.value, 'f')} × 100 = {format(rate, 'f')}%"
    else:
        row["absolute"] = {"value": format(delta, "f"), "unit": "%p" if after.unit == "%" else row["display_unit"],
                           "scale": after.scale}
        change = f"|{shown['after']} − {shown['before']}|" if operation.decrease else (
            f"{shown['after']} − {shown['before']}")
        row["formula"] = f"{change} = {format(delta, 'f')} {row['absolute']['unit']}"
    return row


def _calculation_line(result):
    marks = ", ".join(result["source_markers"])
    if "relative" in result:
        ratio = result["relative"]
        label = "감소율" if result["orientation"] == "decrease_magnitude" else "변화율"
        formula = f" — 계산식 {result['formula']}" if result.get("formula") else ""
        return f"{label} {ratio['value']}% (분모 {ratio['denominator']} {result['display_unit']}){formula} [{marks}]"
    if "absolute" in result:
        change = result["absolute"]
        label = "감소량" if result["orientation"] == "decrease_magnitude" else "차이"
        formula = f" — 계산식 {result['formula']}" if result.get("formula") else ""
        return f"{label} {change['value']} {change['unit']}{formula} [{marks}]"
    return ""


def comparison_dataset(packet):
    results = packet["calculations"]
    operands = {tuple(item["operand_fact_ids"]) for item in results}
    if packet["status"] != "answered" or len(operands) != 1:
        return None
    first = results[0]
    fact_by_id = {fact["fact_id"]: fact for fact in packet["facts"]}
    rows = []
    for item in (first["before"], first["after"]):
        fact = fact_by_id[item["fact_id"]]
        rows.append({"fact_id": fact["fact_id"], "source_cell_id": fact["source_cell_id"],
                     "marker": fact["marker"], "value": item["value"],
                     "unit": first["display_unit"], "period": fact["period"], "period_class": fact["period_class"],
                     "period_label": _period_label(fact["period"], fact["period_class"]),
                     "scenario": CLASS_LABELS.get(fact["status"], "원문 표시값, 분류 미표기") + (f" · {fact['scenario']}" if fact["scenario"] else ""),
                     "qualification": fact["qualifier"], "support_markers": fact["support_markers"],
                     "document_id": fact["document_id"], "version": fact["version"], "locator": fact["locator"]})
    return {"view": "table", "title": " · ".join(x for x in (fact["entity"], fact["region"], fact["label"]) if x),
            "definition": fact["label"], "scope": fact["qualifier"], "unit": first["display_unit"],
            "scale": first["scale"], "rows": rows, "calculation_ids": [result["id"] for result in results]}
