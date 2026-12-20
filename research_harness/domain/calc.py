"""Deterministic calculations from original operands with explicit comparability checks."""

from decimal import Context, Decimal, ROUND_HALF_EVEN, ROUND_HALF_UP

from .readers import Fact, period_class


class NotComparable(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


# Covers bounded native chart caches and every supported unit scale, with
# room for direct callers. Bound before aligning coefficients or forming ratios.
_MAX_DIGITS = 512
_MAX_EXPONENT = 512
_MAX_DELTA_DIGITS = _MAX_DIGITS + 2 * _MAX_EXPONENT + 1


def _check_value(value: Decimal, max_digits: int = _MAX_DIGITS) -> None:
    if not value.is_finite():
        raise NotComparable("unsupported_numeric_range")
    _, digits, exponent = value.as_tuple()
    if len(digits) > max_digits or abs(exponent) > _MAX_EXPONENT:
        raise NotComparable("unsupported_numeric_range")


def _subtract(after: Decimal, before: Decimal) -> Decimal:
    for value in (after, before):
        _check_value(value)
    exponent = min(after.as_tuple().exponent, before.as_tuple().exponent)
    # Align both values at the finer exponent and allow an extra carry digit.
    precision = max(after.adjusted(), before.adjusted()) - exponent + 2
    context = Context(prec=precision, rounding=ROUND_HALF_EVEN, Emin=-4096, Emax=4096, clamp=0)
    return context.subtract(after, before)


def comparable(before: Fact, after: Fact, *, kind: str) -> None:
    if before.metric_id != after.metric_id or before.label != after.label:
        raise NotComparable("different_metric_or_row")
    if before.unit != after.unit or before.scale != after.scale:
        raise NotComparable("unit_or_scale_mismatch")
    if before.entity != after.entity:
        raise NotComparable("different_entity_or_geography")
    if before.scenario != after.scenario:
        raise NotComparable("different_scenario")
    if kind == "revision":
        if before.period != after.period or before.status != "forecast" or after.status != "forecast":
            raise NotComparable("revision_requires_same_target_period_forecasts")
    elif kind == "change":
        if before.period_class != after.period_class:
            raise NotComparable("period_basis_mismatch")
    elif kind == "standalone_from_cumulative":
        if before.status != "actual" or after.status != "actual":
            raise NotComparable("cumulative_split_requires_actuals")


def places(value: Decimal) -> int:
    return max(0, -value.as_tuple().exponent)


def percent_change(absolute: Decimal, denominator: Decimal, percent_places: int) -> Decimal:
    # A delta can contain more digits than either of its bounded operands.
    _check_value(absolute, _MAX_DELTA_DIGITS)
    _check_value(denominator)
    if denominator.is_zero():
        raise NotComparable("zero_denominator")
    if not -_MAX_EXPONENT <= percent_places <= _MAX_EXPONENT:
        raise NotComparable("unsupported_numeric_range")

    # Compare the exact remainder to one half at the requested display scale.
    # Decimal division before quantization can round a near-half value twice.
    numerator, numerator_base = absolute.as_integer_ratio()
    divisor, divisor_base = denominator.as_integer_ratio()
    scaled = abs(numerator * divisor_base)
    base = abs(divisor * numerator_base)
    shift = 2 + percent_places
    if shift >= 0:
        scaled *= 10 ** shift
    else:
        base *= 10 ** -shift
    quotient, remainder = divmod(scaled, base)
    coefficient = Decimal(quotient + (2 * remainder >= base)).as_tuple().digits
    sign = int(absolute.is_signed() != denominator.is_signed())
    return Decimal((sign, coefficient, -percent_places))


def absolute_delta(before: Fact, after: Fact, *, kind: str = "change") -> Decimal:
    comparable(before, after, kind=kind)
    return _subtract(after.value, before.value)


def change(calc_id: str, before: Fact, after: Fact, *, kind: str = "change", percent_places: int = 2,
           source_ids: list[str]) -> dict:
    """Absolute change, and relative change unless the quantity is itself a percentage."""
    absolute = absolute_delta(before, after, kind=kind)
    out = {
        "id": calc_id, "operation": "after_minus_before" if kind != "revision" else "new_minus_previous_forecast",
        "kind": kind, "metric_id": after.metric_id, "label": after.label, "entity": after.entity,
        "before": {"period": before.period, "column": before.column, "raw": before.raw, "status": before.status},
        "after": {"period": after.period, "column": after.column, "raw": after.raw, "status": after.status},
        "absolute": {"value": str(absolute), "unit": "%p" if after.unit == "%" else after.unit,
                     "scale": after.scale, "places": places(absolute)},
        "source_ids": source_ids,
    }
    if after.unit != "%" and before.value != 0:
        ratio = percent_change(absolute, before.value, percent_places)
        out["relative"] = {"value": str(ratio), "unit": "%", "rounding": f"ROUND_HALF_UP {percent_places}dp",
                           "denominator": "before"}
    return out


def standalone_quarter(calc_id: str, cumulative: Fact, first: Fact, *, source_ids: list[str]) -> dict:
    """Q2 standalone = H1 cumulative − Q1, only for the same fiscal year, metric and unit."""
    comparable(first, cumulative, kind="standalone_from_cumulative")
    if not first.entity or not first.unit or not first.scale:
        raise NotComparable("unverified_entity_or_unit")
    first_period = period_class(first.period or "")
    cumulative_period = period_class(cumulative.period or "")
    if (not first_period or not cumulative_period
            or (cumulative.period_class, first.period_class) != ("h1_cumulative", "q1")
            or (cumulative_period["kind"], first_period["kind"]) != ("h1_cumulative", "q1")):
        raise NotComparable("requires_h1_cumulative_and_q1")
    if cumulative_period["start"] != first_period["start"]:
        raise NotComparable("different_fiscal_year_start")
    value = _subtract(cumulative.value, first.value)
    fiscal_year = first_period["fiscal_year"]

    def operand(fact):
        return {"period": fact.period, "raw": fact.raw, "status": fact.status, "evidence_id": fact.evidence_id,
                "document_id": fact.document_id, "version": fact.version, "locator": fact.locator}

    return {"id": calc_id, "operation": "h1_cumulative_minus_q1", "kind": "derived_standalone_quarter",
            "metric_id": first.metric_id, "label": first.label, "entity": first.entity,
            "before": operand(first), "after": operand(cumulative),
            "absolute": {"value": str(value), "unit": first.unit, "scale": first.scale, "places": places(value)},
            "formula": f"{cumulative.raw} − {first.raw} = {value:,.{places(value)}f}",
            "period": f"{fiscal_year - 1}.7-9", "fiscal_year": fiscal_year,
            "derived_period": "Q2 단독(7~9월) = 상반기 누적 − 1분기", "source_ids": source_ids}

def scenario_gap(calc_id, before, after, source_of):
    """Compare native percentages within one chart and period, never a time change."""
    if (before.evidence_id != after.evidence_id or before.period != after.period
            or before.metric_id != after.metric_id or before.entity != after.entity
            or before.column != after.column or before.scale != after.scale
            or before.unit != "%" or after.unit != "%" or not before.scenario or not after.scenario
            or before.scenario == after.scenario):
        raise NotComparable("incompatible_scenarios")
    delta = _subtract(after.value, before.value)
    display = Context(prec=max(1, delta.adjusted() + 4), rounding=ROUND_HALF_UP, Emin=-4096, Emax=4096, clamp=0)
    rounded = display.quantize(delta, Decimal("0.01"))
    return dict(id=calc_id, operation="scenario_difference", kind="scenario_gap",
                metric_id=after.metric_id, label=f"{after.scenario} − {before.scenario}", entity=after.entity,
                before=dict(period=before.period, raw=before.raw, column=before.scenario, status=before.status),
                after=dict(period=after.period, raw=after.raw, column=after.scenario, status=after.status),
                absolute=dict(value=str(rounded),
                              exact=str(delta), unit="%p", scale="1", places=2),
                source_ids=[source_of[before.evidence_id]])
