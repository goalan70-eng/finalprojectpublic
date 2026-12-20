"""Interpret verified PDF ledger rows and matrix cells as numerical observations."""

from decimal import Decimal

from .docx_tables import NUMBER
from . import pdf_matrix
from .reporting_periods import basis_name
from .pdf_table_grid import (
    PDFCellFact, _clean, _column_unit, _CONTEXT_LABELS, _DEFAULT_UNIT_LABELS, _fiscal_end, _MARKED_SCOPE,
    _MARKED_VALUE, _MARKER_LABEL, _METRICS, _quarter, _REGIONAL_NOTE, _REGIONAL_ROWS, _REQUIRED, _SCOPE_LABELS,
    _SOURCE_LABELS, _STATUS, _unit, _UNIT_LABELS,
)


def _measure_unit(row_unit, column, table, row_box):
    row = [{"label":"unit", "text":row_unit, "bbox":row_box, "placement":"row", "raw":row_unit}] if row_unit else []
    specific = row + column
    declared = [n for n in table if n["label"] in _UNIT_LABELS]
    declared.extend({**n,"label":"unit","text":n["text"].partition("\n")[2]}
                    for n in table if n["label"] == "caption")
    defaults = [n for n in table if n["label"] in _DEFAULT_UNIT_LABELS]
    applicable = specific + declared
    default_units = {_unit(n["text"]) for n in defaults}
    units = {_unit(n["text"]) for n in applicable} if applicable else default_units
    if (None in default_units or len(default_units) > 1 or None in units or len(units) != 1
            or declared and default_units and default_units != {_unit(n["text"]) for n in declared}):
        return None, None, []
    resolved = next(iter(units))
    exception = defaults and specific and not declared and resolved not in default_units
    provenance = {"verification": "DIRECTLY_DECLARED"}
    if exception:
        provenance = {"verification": "EXPLICIT_EXCEPTION",
                      "replaces": [{key: item[key] for key in ("page", "bbox", "raw") if key in item}
                                   for item in defaults]}
    return resolved, (applicable or defaults)[0]["text"], [dict(item, **provenance) for item in specific]


def _row_scope(grid, row, column, scope):
    if not scope:
        return []
    return [dict(label="scope", text=scope, raw=scope, placement="row", bbox=grid.cells[row][column],
                 verification="DIRECTLY_DECLARED")]


def _facts(grid, fields, index, notes, seen):
    headers = grid.rows[0]
    header_proof = {role:seen.verify(grid.cells[0][col],headers[col]) for role,col in fields.items()}
    if notes is None or not all(header_proof.values()):
        return [],[dict(table=index,reason="header_or_note_unverified")]
    notes = [note for note in notes if not note["label"].startswith(_MARKER_LABEL)]
    result, refuses = [], []
    time_field = next(k for k in ("period","calendar","fiscal") if k in fields)
    closing = _fiscal_end(notes)
    value_fields = ["value"] if "value" in fields else ["actual_value","forecast_value"]
    for position, row in enumerate(grid.rows[1:],1):
        values = {role:_clean(row[col]) for role,col in fields.items()}
        present = {role:seen.verify(grid.cells[position][col],row[col])
                   for role,col in fields.items() if values[role]}
        when = _quarter(values[time_field],time_field,values.get("basis"))
        scope = values.get("qualification")
        note_scopes = {n["text"].casefold(): n["text"] for n in notes if n["label"] in _SCOPE_LABELS}
        scope_conflict = len(note_scopes)>1 or bool(scope and set(note_scopes)-{scope.casefold()})
        application = [scope or next(iter(note_scopes.values()),None)]
        application.extend(n["text"] for n in notes if n["label"] not in
                           _SCOPE_LABELS | _UNIT_LABELS | _DEFAULT_UNIT_LABELS | _SOURCE_LABELS | _CONTEXT_LABELS)
        for key in value_fields:
            status = (_STATUS.get(values["classification"].casefold()) if key=="value"
                      else None if values.get("classification") else key.removesuffix("_value"))
            c = fields[key]
            u = fields.get("unit")
            columns = _column_unit(headers[c],grid.cells[0][c])
            if u is not None:
                columns += _column_unit(headers[u],grid.cells[0][u])
            unit, raw_unit, unit_proof = _measure_unit(values.get("unit"), columns, notes,
                                                       grid.cells[position][u] if u is not None else None)
            if seen.partition is not None and seen.partition.markers_in(grid.cells[position][c]):
                refuses.append(dict(table=index,row=position+1,column=c+1,reason="footnote_scope_unverified"))
                continue
            if (scope_conflict or not when or not unit or not status or not all(values[k] for k in _REQUIRED)
                    or not NUMBER.fullmatch(values[key]) or not all(present.values())):
                refuses.append(dict(table=index,row=position+1,column=c+1,
                                    reason="unit_or_scope_conflict" if scope_conflict or not unit else "cell_fields_unverified"))
                continue
            value = Decimal(values[key].replace(",",""))
            if abs(value)>=Decimal("1e12") or value.as_tuple().exponent < -12:
                refuses.append(dict(table=index,row=position+1,column=c+1,reason="unsupported_decimal_precision"))
                continue
            result.append(PDFCellFact(entity=values["entity"],region=values["region"],period=when[0],period_basis=when[1],
                fiscal_year_end=closing if when[1].startswith("fiscal_") else None,
                label=pdf_matrix.metric_label(_METRICS.get(values["metric"].casefold(),values["metric"])),
                source_label=row[fields["metric"]],
                status=status,source_classification=row[fields["classification"]] if key=="value" else headers[c],
                source_period=row[fields[time_field]],value=value,raw=row[c],raw_unit=raw_unit,unit=unit[0],scale=unit[1],
                qualification=" / ".join(dict.fromkeys(s for s in application if s)) or None,
                scenario=values.get("scenario") or None,column_header=headers[c],row_label=values.get("row_label") or None,
                table=index,row=position+1,column=c+1,bbox=grid.cells[position][c],glyph_bbox=present[key],
                support={k:{"header":header_proof[k],"value":bounds} for k,bounds in present.items()},
                notes=notes+unit_proof+_row_scope(grid, position, fields.get("qualification"), scope),
                extraction_configuration=grid.configuration).model_dump(mode="json"))
    return result,refuses


def _matrix_facts(grid, axis, index, notes, seen):
    if notes is None:
        return [], [dict(table=index, reason="header_or_note_unverified")], []
    headers = grid.rows[0]
    verified = {
        (r,c):seen.verify(grid.cells[r][c], text)
        for r in range(axis.headers) for c,text in enumerate(grid.rows[r]) if text
    }
    if not all(verified.values()):
        return [], [dict(table=index, reason="header_or_note_unverified")], []
    metadata = {}
    for item in notes:
        metadata.setdefault(item["label"],set()).add(item["text"])
    if any(len(metadata.get(key,()))>1 for key in _CONTEXT_LABELS | _SCOPE_LABELS):
        return [], [dict(table=index, reason="ambiguous_table_context")], []
    single = {key:next(iter(values)) for key,values in metadata.items() if len(values)==1}
    declared_closing = _fiscal_end(notes, headers[0])
    closing, consistent_close = pdf_matrix.merge_values(declared_closing,axis.fiscal_year_end)
    if not consistent_close or ("fiscal year end" in single and not declared_closing
                                and (axis.fiscal_year_end or any("target" in item for item in notes))):
        return [], [dict(table=index,reason="conflicting_fiscal_calendars")], []
    caption, _, _ = single.get("caption","").partition("\n")
    table_metric = pdf_matrix.metric_label(single["metric"]) if "metric" in single else pdf_matrix.caption_metric(caption)
    known_basis = basis_name(single.get("basis"))
    if "basis" in single and known_basis is None:
        return [], [dict(table=index, reason="unresolved_period_basis")], []
    table_class = pdf_matrix.CLASSES.get(single["status"].casefold(),"unknown") if "status" in single else None
    table_scope = [item["text"] for item in notes
                   if item["label"] not in _UNIT_LABELS | _DEFAULT_UNIT_LABELS | _SOURCE_LABELS | _CONTEXT_LABELS | {"regional scope","regional source"}
                   and not item["label"].startswith(_MARKER_LABEL)]
    table_notes = [note for note in notes if note["label"] != "regional scope" and not note["label"].startswith(_MARKER_LABEL)]
    qualified_scope = [item["text"] for item in notes if item["label"] in _SCOPE_LABELS]
    result, refusals, candidates = [], [], []
    sectioned = grid.configuration == pdf_matrix.SECTIONED_FISCAL_GRID
    regional = grid.configuration == _REGIONAL_ROWS
    group = None
    for r in range(axis.headers,len(grid.rows)):
        row = grid.rows[r]
        if sectioned and not any(row[c] for c in axis.labels):
            first = next(box for box in grid.cells[r] if box)
            box = (grid.bbox[0],first[1],grid.bbox[2],first[3])
            group = dict(label="row group",text=row[0],bbox=box,placement="row group",raw=row[0]) if seen.verify(box,row[0]) else None
            continue
        if sectioned and (not group or not pdf_matrix.explicit_measure(row[0])):
            continue
        values = {role:row[c] for role,c in axis.roles.items()}
        proof = {role:seen.verify(grid.cells[r][axis.roles[role]],v) for role,v in values.items() if v}
        if not all(proof.values()):
            refusals.append(dict(table=index,row=r+1,reason="row_header_unverified"))
            continue
        # A country/region row may identify a regional aggregate, not a publisher.
        region, region_agrees = pdf_matrix.merge_values(values.get("region"),single.get("region"))
        entity, entity_agrees = pdf_matrix.merge_values(values.get("entity"),single.get("entity"))
        if not regional:
            entity = entity or (region if "region" in values else None)
        row_notes = [note for note in notes if note["label"] == "regional scope"
                     and _REGIONAL_NOTE.fullmatch(note["text"])[1] == region]
        if regional and (not region or region.casefold() in {"기타","합계","other","total"}):
            continue
        scenario, scenario_agrees = pdf_matrix.merge_values(values.get("scenario"),single.get("scenario"))
        scope = values.get("qualification")
        direct_scope = _row_scope(grid, r, axis.roles.get("qualification"), scope)
        scope_agrees = not (scope and qualified_scope and scope not in qualified_scope)
        for c, label in axis.labels.items():
            if not row[c]:
                continue
            mark = _MARKED_VALUE.fullmatch(row[c])
            labels = ([mark[2]] if mark else []) + [
                label for marker in (seen.partition.markers_in(grid.cells[r][c]) if seen.partition else ())
                for label in marker.labels]
            owned = [note for note in notes if note["label"] in {_MARKER_LABEL + label for label in labels}]
            scope_verified = (labels and len(owned) == len(set(labels))
                              and all(_MARKED_SCOPE.fullmatch(note["text"]) for note in owned))
            number = pdf_matrix.number(mark[1] if mark else row[c], single.get("number locale"))
            glyph = seen.verify(grid.cells[r][c],row[c]) if number is not None else None
            column_label, header_unit = pdf_matrix.without_unit(headers[c],_unit)
            if axis.mode in {"period_columns", "table_period"}:
                if axis.mode == "table_period":
                    original_period, head_class = pdf_matrix.period_label(single.get("period", ""))
                else:
                    _, original_period, head_class = label
                original_metric = values.get("metric") or single.get("metric") or table_metric
                metric, consistent_metric = pdf_matrix.merge_values(
                    pdf_matrix.metric_label(original_metric) if original_metric else None, table_metric)
            else:
                original_period, head_class = pdf_matrix.period_label(values["period"])
                original_metric = column_label
                metric, consistent_metric = pdf_matrix.merge_values(label, table_metric)
            header_basis = pdf_matrix.period_basis_from_header(headers[axis.roles["period"]]) if "period" in axis.roles else None
            basis, consistent_basis = pdf_matrix.merge_values(known_basis,axis.basis,header_basis,basis_name(values.get("basis")))
            period_text, cumulative = pdf_matrix.period_context(original_period)
            when = pdf_matrix.read_period(period_text,basis,single.get("year"))
            inherited_period, inherited_class, inherited_aggregation = None, None, None
            if "period" in single and axis.mode != "table_period":
                inherited_label, inherited_class = pdf_matrix.period_label(single["period"])
                inherited_label, inherited_aggregation = pdf_matrix.period_context(inherited_label)
                inherited_period = pdf_matrix.read_period(inherited_label, basis, single.get("year"))
            period_conflict = (
                (cumulative or inherited_aggregation)
                and any(pdf_matrix.STANDALONE.search(text) for text in [scope or "", *qualified_scope])
            ) or ("period" in single and axis.mode != "table_period" and (
                not inherited_period or not when or inherited_period.key != when.key
                or inherited_period.kind != when.kind
            ))
            cumulative = cumulative or inherited_aggregation
            explicit_class = pdf_matrix.CLASSES.get(values.get("classification","").casefold(),"unknown") if values.get("classification") else None
            second_class = pdf_matrix.CLASSES[grid.rows[1][c].casefold()] if axis.status_row else None
            status, consistent_class = pdf_matrix.merge_values(table_class,explicit_class,head_class,second_class,inherited_class)
            unit_declarations = []
            declared_headers = (axis.unit_headers[c] if axis.unit_headers is not None else [(0, header_unit)])
            unit_fields = [(raw, grid.rows[level][c], grid.cells[level][c], "header")
                           for level, raw in declared_headers]
            for raw, original, box, placement in [
                *unit_fields, (number[1] if number else None, row[c], grid.cells[r][c], "value"),
            ]:
                if raw:
                    unit_declarations.append(dict(label="unit",text=raw,bbox=box,placement=placement,raw=original))
            unit, raw_unit, direct_units = _measure_unit(
                values.get("unit"), unit_declarations, notes,
                grid.cells[r][axis.roles["unit"]] if values.get("unit") else None)
            reason = (
                "value_cell_unverified" if not glyph else
                "footnote_owner_unproved" if labels and len(owned) != len(set(labels)) else
                "footnote_scope_unverified" if ((labels and not scope_verified)
                                                or any(_MARKED_VALUE.fullmatch(v) for v in values.values())) else
                "period_unresolved" if not when or not when.kind or not consistent_basis
                or period_conflict or (cumulative and not (when.quarter or when.half or when.months)) else
                "unit_or_scope_conflict" if not unit or not scope_agrees or not pdf_matrix.compatible_measure(metric,unit[0]) else
                "ambiguous_cell_context" if not all((entity or sectioned or (regional and region),metric,region_agrees,entity_agrees,scenario_agrees,
                                                     consistent_metric,consistent_class)) else None
            )
            if reason:
                refusals.append(dict(table=index,row=r+1,column=c+1,reason=reason))
                if glyph:
                    candidates.append(dict(row=r+1,column=c+1,raw=row[c],bbox=grid.cells[r][c],glyph_bbox=glyph,
                                           header_path=[grid.rows[h][c] for h in range(axis.headers)],
                                           row_labels=values,entity=entity if entity_agrees else None,
                                           region=region if region_agrees else None,
                                           metric=metric if consistent_metric else None,
                                           period=when.key if when and consistent_basis else None,
                                           period_basis=when.kind if when and consistent_basis else None,
                                           unit=unit[0] if unit else None,scale=unit[1] if unit else None,
                                           classification=status if consistent_class else None,
                                           notes=table_notes+row_notes+direct_scope+unit_declarations+owned,reason=reason))
                continue
            qualification = " / ".join(dict.fromkeys(x for x in [scope,*table_scope,group["text"] if group else None,
                                                                  caption if regional else None, cumulative,
                                                                  *(note["text"] for note in [*row_notes,*owned])] if x)) or None
            headers_support = {f"header_{column+1}_level_{level+1}":box
                               for (level,column),box in verified.items() if column==c or column in axis.roles.values()}
            if axis.unit_headers is not None:
                headers_support["column_path"] = [{"text": grid.rows[level][c], "bbox": grid.cells[level][c],
                                                   "glyph_bbox": verified[level,c]}
                                                  for level in range(axis.headers) if grid.rows[level][c]]
                headers_support["row_path"] = [{"role": role, "text": values[role],
                                                "bbox": grid.cells[r][axis.roles[role]], "glyph_bbox": box}
                                               for role, box in proof.items()]
            result.append(PDFCellFact(
                entity=entity,region=region,label=metric,period=when.key,period_basis=when.kind,
                fiscal_year_end=closing if when.kind.startswith("fiscal_") else None,
                source_label=original_metric,source_period=headers[c] if axis.fiscal_year_end else original_period,
                source_classification=values.get("classification") or (grid.rows[1][c] if second_class else head_class) or single.get("status") or "unknown",
                status=status or "unknown",scenario=scenario,qualification=qualification,value=number[0],
                unit=unit[0],scale=unit[1],raw=row[c],raw_unit=raw_unit,table=index,row=r+1,column=c+1,
                row_label=values.get("metric") or values.get("entity") or values.get("region") or values.get("period"),
                column_header=" / ".join(dict.fromkeys(grid.rows[h][c] for h in range(axis.headers) if grid.rows[h][c])),
                bbox=grid.cells[r][c],glyph_bbox=glyph,
                support={**headers_support,**proof},
                notes=table_notes+row_notes+direct_scope+direct_units+owned+([group] if group else []),
                extraction_configuration=grid.configuration+"/matrix"
            ).model_dump(mode="json"))
    return result, refusals, candidates
