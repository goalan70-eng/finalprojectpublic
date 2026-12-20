"""Bind numbers in explicit claims to the approved structured packet."""

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import re

from . import registry
from .calc import percent_change


UNIT_ALIASES = {
    "USD": ("usd", "달러", "미 달러"),
    "JPY": ("엔", "yen", "jpy", "billions of yen"),
    "KRW": ("원", "krw"),
    "EUR": ("eur", "유로"),
    "%": ("%", "퍼센트", "percent"),
    "%p": ("%p", "%포인트", "퍼센트포인트", "포인트"),
    "대": ("대", "vehicles", "thousands of vehicles"),
    "개사": ("개사", "개 기업"),
    "개": ("개",),
    "곳": ("곳",),
    "점": ("점", "score (1–4 scale)"),
}
_UNIT = {alias: unit for unit, aliases in UNIT_ALIASES.items() for alias in aliases}
_PARTICLE = r"(?:에서는|에서|으로는|으로|로는|로|은|는|이|가|와|과|의|을|를|보다|입니다|이다|였다)"
_YEAR = re.compile(r"(?<![\w-])((?:19|20)\d\d)\s*년")
_YEAR_ONLY = re.compile(r"(?:19|20)\d\d")
_TABLE_HEADING = re.compile(r"#{1,6}[ \t]+(?:\d+\.[ \t]+)?([^\n]+)")
_TABLE_YEAR_UNIT = re.compile(r"((?:19|20)\d\d)\s*년?\s*(?:(?:추정|예상)\s+가격\s*|가격\s*)?\(([^()]+)\)")
_TABLE_CHANGE = re.compile(r"(.+?)\s+(변화액|변화율|감소액|감소율)\s*\(\s*((?:19|20)\d\d)\s*[−-]\s*"
                           r"((?:19|20)\d\d)\s*,\s*([^()]+)\)")
_TABLE_HEADING_PERIODS = re.compile(r"(?<![\w-])((?:19|20)\d\d)\s*년\s*대비\s*((?:19|20)\d\d)\s*년")
_TABLE_DENOMINATOR = re.compile(r"((?:19|20)\d\d)\s*년\s*(?:값\s*)?기준")
_RATE_ROUNDING = re.compile(r"ROUND_HALF_UP (\d+)dp")
_TABLE_SCALED_UNIT_LABELS = {"billions of yen", "thousands of vehicles"}
_SENTENCE = re.compile(r"(?<=[.!?。])\s+")
_GROUP = re.compile(r"\s*(?:[·ㆍ,、]|와|과|및)\s*")
_CHANGE = re.compile(r"(감소|증가|변화)(액|율)")
_CARRY = re.compile(r"(?:[\s,·ㆍ、:()]+|" + _PARTICLE + r"|및|모두|각각)*")
COMPARISON = re.compile(r"(?:감소|증가|변화)(?:액|율)[^.!?。]*?(?:동일하|동일합|같습|같다)")


def _terms(aliases):
    return "|".join(re.escape(alias) for alias in sorted(aliases, key=lambda a: (-len(a), a))) or r"(?!)"


def _alias_pattern(aliases):
    return re.compile(r"(?<![\w-])(?:" + _terms(aliases) + r")(?=$|[^\w-]|" + _PARTICLE + r"(?![\w-]))",
                      re.IGNORECASE)


_UNIT_PREFIX = re.compile(r"^(?:" + _terms(_UNIT) + r")(?=$|[^\w]|" + _PARTICLE + r"(?!\w))", re.IGNORECASE)
_SPACED_POINT = re.compile(r"^%\s+p\b", re.IGNORECASE)


def read_unit(tail):
    if point := _SPACED_POINT.match(tail):
        return "%p", point.end()
    match = _UNIT_PREFIX.match(tail)
    return (_UNIT[match[0].casefold()], match.end()) if match else (None, 0)


_REFERENCE_NUMBER = re.compile(r"(?<![\w.,])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?![\d,.]*\d)")
_REFERENCE_AFTER = re.compile(r"\s*(?:을|를|이|가|은|는|과|와|에)?\s*(?:보다|넘|초과|이상|이하|미만|웃돌|밑돌|상회|하회|"
                              r"못\s*미|달성|도달)")
_REFERENCE_BEFORE = re.compile(r"\b(?:exceed(?:s|ed)?|above|below|over|under|(?:more|less|greater|fewer)\s+than|"
                               r"at\s+least|at\s+most)\s*$", re.I)


def bare_reference_numbers(question):
    """Numbers the question compares against without stating their unit."""
    found = []
    for match in _REFERENCE_NUMBER.finditer(question or ""):
        number, after = match[1], question[match.end():]
        if re.fullmatch(r"(?:19|20)\d\d", number):
            continue  # a year, not a reference amount
        if re.match(r"\s*(?:분기|반기|년|연도|월|일|[QH]\b)", after):
            continue
        korean = _REFERENCE_AFTER.match(after)
        english = _REFERENCE_BEFORE.search(question[:match.start()]) and not re.match(r"\s*[^\W\d_]", after)
        if korean or english:
            found.append(number)
    return found


_UNIT_WORDS = r"[^\s,.?!()]+(?:\s+[^\s,.?!()]+){0,2}"
_BY_UNIT = re.compile(rf"(?P<unit>{_UNIT_WORDS})\s*단위로")
_INTO = re.compile(rf"(?P<unit>{_UNIT_WORDS})\s*로\s*(?:바꿔|바꾸|바꾼|보여|표시|나타내|알려|말해|비교해|비교|정리해|답해|적어|"
                   r"계산해|표기해)")
_HOW_MANY = re.compile(r"몇\s*(?P<rest>[^,.?!()\n]+)")
_CHANGE_AFTER = re.compile(r"\s*(?:[^\s,.?!]+\s+)?(?:증가|감소|늘|줄|차이|변화|올랐|내렸|많아|적어|오른|내린|상승|하락)")
# Endings after the unit word in a question, spoken forms included ("몇 대였어", "몇 엔이었나", "몇 명이지").
_ENDING = re.compile(r"(?:이었어요|이었어|이었나요|이었나|이었지요|이었지|이었을까|이었는지|였어요|였어|였나요|였나|였지요|였지|"
                     r"였을까|였는지|였니|인가요|인가|인지|인데|인지요|이지요|이지|이에요|예요|이야|일까요|일까|입니까|이나요|"
                     r"이나|나요|니|야|요|지|이|가|은|는|을|를|의|로|으로|쯤|정도|씩)")
_SCALE_WORD = re.compile(r"^(?:천|만|십만|백만|천만|억|십억|백억|천억|조|thousand|million|billion|trillion)(?:\s|$|(?=[가-힣]))",
                         re.I)
_PER = re.compile(r"(?P<bottom>.+?)\s*당\s*(?P<top>.+)")


def _unit_suffix(words, parse):
    for start in range(len(words)):
        label = " ".join(words[start:])
        if parse(label):
            return label
    return None


def _dollar_suffix(words):
    """The country-less dollar label at the end of ``words``, with a scale word before it kept ("억 달러")."""
    from ..measurements import is_generic_dollar

    for start in range(len(words)):
        if all(_SCALE_WORD.match(word) for word in words[start:-1]) and is_generic_dollar(" ".join(words[start:])):
            return " ".join(words[start:])
    return None


def question_unit(parse):
    """``parse`` widened for question wording: "X당 Y" and a currency per scaled quantity ("EUR/MWh").

    Only the question side reads these forms; extraction keeps its own unit parser unchanged.
    """
    from ..measurements import is_generic_dollar

    def read(label):
        label = " ".join((label or "").split())
        if not label or is_generic_dollar(label):
            return None
        if found := parse(label):
            return found
        if per := _PER.fullmatch(label):
            return read(f"{per['top']}/{per['bottom']}")
        parts = re.split(r"\s*/\s*|\s+per\s+", label)
        if len(parts) == 2 and all(parts):
            top, bottom = parse(parts[0]), parse(parts[1])
            if top and bottom and "/" not in top[0] + bottom[0]:
                scale = Decimal(top[1]) / Decimal(bottom[1])
                return f"{top[0]}/{bottom[0]}", format(scale.normalize(), "f")
        return None

    return read


_CALCULATION = re.compile(r"증가|감소|변화|차이|격차|증감|비교")


def _how_many_label(text, start, stop, parse):
    """The unit after "몇", with an optional scale word and a spoken ending, and where it ends."""
    from ..measurements import is_generic_dollar

    rest = text[start:stop]
    words = [(m.group(), m.end()) for m in re.finditer(r"\S+", rest)][:3]
    for size in range(len(words), 0, -1):
        head = [word for word, _ in words[:size - 1]]
        last, end = words[size - 1]
        for cut in range(len(last), 0, -1):
            if cut < len(last) and not _ENDING.fullmatch(last[cut:]):
                continue
            label = " ".join([*head, last[:cut]])
            if parse(label) or is_generic_dollar(label):
                return label, start + end - (len(last) - cut)
    return None, None


def requested_rate(text, parse):
    """A rate the question asks of a calculation: "몇 %", "몇 퍼센트" with a change or comparison word."""
    for match in _HOW_MANY.finditer(text):
        label, end = _how_many_label(text, *match.span("rest"), parse)
        if label and (found := parse(label)) and found[0] == "%" and (
                _CALCULATION.search(text) or _CHANGE_AFTER.match(text, end)):
            return label
    return None


def requested_unit(text, parse, *, how_many=True):
    """The unit a question asks its answer in, without a 'convert' verb.

    Reads "N 단위로", "N(으)로 바꿔/보여/알려/말해/비교해", and "몇 [배율] N[어미]". ``parse`` decides whether a
    label is a unit. An explicit "N 단위로" that does not parse is still returned, so the answer can say it was not
    applied; a dollar without its country is returned to be asked back. In a calculation, "몇 N" names the unit
    of the looked-up values, except a rate ("몇 %"), which is returned. With ``how_many`` false (a route that
    shows source units), only "몇" with an explicit scale word is read.
    """
    if match := _BY_UNIT.search(text):
        words = match["unit"].split()
        return _unit_suffix(words, parse) or _dollar_suffix(words) or words[-1]
    for match in _INTO.finditer(text):
        words = match["unit"].split()
        if words and words[-1].endswith("으") and len(words[-1]) > 1:
            words[-1] = words[-1][:-1]
        if label := _unit_suffix(words, parse) or _dollar_suffix(words):
            return label
    calculation = bool(_CALCULATION.search(text))
    for match in _HOW_MANY.finditer(text):
        label, end = _how_many_label(text, *match.span("rest"), parse)
        if label is None:
            continue
        if calculation or _CHANGE_AFTER.match(text, end):
            if how_many and (found := parse(label)) and found[0] == "%":
                return label
            continue
        if how_many or _SCALE_WORD.match(label):
            return label
    return None


def table_unit(label):
    unit, length = read_unit(label)
    if length == len(label) and label.casefold() not in _TABLE_SCALED_UNIT_LABELS:
        return unit
    return None


@dataclass(frozen=True)
class BoundValue:
    value: Decimal
    unit: str
    markers: frozenset[str]
    denominator: str | None = None
    decreased: bool = False
    operands: tuple[str, ...] = ()


@dataclass(frozen=True)
class TableColumn:
    metric: tuple[str, str]
    periods: tuple[str, ...]
    unit: str
    measure: str = "value"
    denominator: str | None = None
    decrease_magnitude: bool = False

    @property
    def identity(self):
        return self.metric, self.periods, self.measure, self.denominator, self.decrease_magnitude


def _later_rate(relative, absolute, facts, scope):
    """Use a later-year denominator only when both delivered operands agree with the record."""
    if relative.get("denominator") != "before" or relative.get("unit") != "%":
        return None
    rounding = _RATE_ROUNDING.fullmatch(relative.get("rounding", ""))
    recorded = Decimal(relative["value"])
    if not rounding or int(rounding[1]) != -recorded.as_tuple().exponent:
        return None
    entity, metric, periods = scope
    operands = [{fact.value for fact in facts.get((entity, metric, period), ())
                 if fact.unit == absolute.unit and fact.markers <= absolute.markers} for period in periods]
    if any(len(values) != 1 for values in operands):
        return None
    (before,), (after,) = operands
    if not before or not after or after - before != absolute.value:
        return None
    places = int(rounding[1])
    if percent_change(absolute.value, before, places) != recorded:
        return None
    return BoundValue(percent_change(absolute.value, after, places), "%", absolute.markers,
                      "after", absolute.decreased, absolute.operands)


def _values(packet):
    markers = {source["marker"] for source in packet["sources"]}
    facts = defaultdict(list)
    for row in packet["facts"]:
        if (row.get("entity") and row.get("metric_id") and row.get("label") and row.get("marker") in markers
                and _YEAR_ONLY.fullmatch(row.get("period") or "")):
            entity, metric, period = row["entity"], (row["metric_id"], row["label"]), row["period"]
            bound = BoundValue(
                Decimal(row["value"]) * Decimal(row["scale"]),
                _UNIT.get(row["unit"].casefold(), row["unit"]), frozenset((row["marker"],)))
            facts[entity, metric, period].append(bound)
            yield (entity, metric, (period,), "value"), bound
    for calc in packet["calculations"]:
        if (calc.get("kind") != "change" or calc.get("operation") != "after_minus_before"
                or not calc.get("entity") or not calc.get("metric_id") or not calc.get("label")):
            continue
        periods = (calc["before"]["period"], calc["after"]["period"])
        cited = frozenset(calc["source_markers"])
        if not cited or not cited <= markers or not all(_YEAR_ONLY.fullmatch(p or "") for p in periods):
            continue
        scope = (calc["entity"], (calc["metric_id"], calc["label"]), periods)
        operands = tuple(raw for key in ("before", "after") if (raw := calc[key].get("raw")))
        absolute = None
        for kind in ("absolute", "relative"):
            if part := calc.get(kind):
                unit = part.get("unit", "%")
                value = Decimal(part["value"]) * Decimal(part.get("scale", "1"))
                if kind == "absolute":
                    absolute = BoundValue(value, _UNIT.get(unit.casefold(), unit), cited,
                                          decreased=value < 0, operands=operands)
                    yield (*scope, kind), absolute
                else:
                    yield (*scope, kind), BoundValue(value, _UNIT.get(unit.casefold(), unit), cited,
                                                     part.get("denominator"), bool(absolute and absolute.decreased),
                                                     operands)
                    if absolute and (later := _later_rate(part, absolute, facts, scope)):
                        yield (*scope, "relative_after"), later


def _matches(claim, expected, direction):
    if direction == "감소" or direction == "증가":
        if (expected < 0) != (direction == "감소") or not expected:
            return False
        expected, stated = abs(expected), claim["scaled"]
    else:
        stated = -claim["scaled"] if claim["raw"].startswith(("-", "−")) else claim["scaled"]
    if stated == expected:
        return True
    if claim["places"] == 0 and not claim["approx"]:
        return False
    factor = claim["scaled"] / claim["value"] if claim["value"] else Decimal(1)
    return (expected / factor).quantize(Decimal(1).scaleb(-claim["places"]), rounding=ROUND_HALF_UP) == stated / factor


class BindingIndex:
    def __init__(self, packet):
        self.values = defaultdict(list)
        entities, metrics = defaultdict(set), defaultdict(set)
        for key, value in _values(packet):
            self.values[key].append(value)
            entity, metric, _, _ = key
            for term in (entity, *registry.GEOGRAPHY_TERMS.get(entity, ())):
                entities[term.casefold()].add(entity)
            spec = registry.metrics().get(metric[0], {})
            row = spec.get("reader", {}).get("rows", {}).get(metric[1], {})
            for term in (metric[1], *row.get("question_terms", ())):
                metrics[term.casefold()].add(metric)
        self.entity_aliases, self.metric_aliases = entities, metrics
        self.entities, self.metrics = _alias_pattern(entities), _alias_pattern(metrics)

    def _check(self, claim, entities, metric, periods, kind, direction, markers, *, change_column=None):
        if not (entities and metric and periods and claim["unit"]):
            yield {"raw": claim["raw"], "code": "numeric_binding_unverified", "reason": "incomplete_claim_binding"}
            return
        for entity in entities:
            row = {"raw": claim["raw"], "entity": entity, "metric_id": metric[0], "metric": metric[1],
                   "periods": list(periods), "measure": kind, "unit": claim["unit"]}
            denominator = change_column.denominator if change_column else None
            magnitude = change_column.decrease_magnitude if change_column else False
            lookup = "relative_after" if denominator == "after" else kind
            candidates = self.values.get((entity, metric, periods, lookup), ())
            if denominator is not None:
                candidates = [value for value in candidates if value.denominator == denominator]
            compatible = [value for value in candidates if value.unit == claim["unit"]]
            required_operands = self.values.get((entity, metric, periods, "absolute"), ()) if change_column else ()
            if not candidates:
                row.update(code="numeric_binding_unverified", reason="no_structured_binding")
            elif not compatible:
                row.update(code="binding_unit_mismatch", expected_units=sorted({v.unit for v in candidates}))
            elif change_column and (not required_operands or any(len(v.operands) != 2 for v in required_operands)):
                row.update(code="numeric_binding_unverified", reason="incomplete_claim_binding")
            elif (len({(v.value, v.unit, v.operands) for v in required_operands}) > 1
                  or len({value.value for value in compatible}) > 1):
                row.update(code="numeric_binding_unverified", reason="conflicting_structured_values")
            elif magnitude and (not compatible[0].decreased or compatible[0].value > 0):
                row.update(code="binding_value_mismatch", reason="decrease_not_supported_by_operands")
            else:
                expected = compatible[0].value.copy_abs() if magnitude else compatible[0].value
                if (magnitude and claim["raw"].startswith(("-", "−"))) or not _matches(claim, expected, direction):
                    row.update(code="binding_value_mismatch", expected_value=str(expected))
                else:
                    row.update(code="binding_verified",
                               binding_markers=sorted({m for value in compatible for m in value.markers}),
                               citation_support=any(value.markers <= markers for value in compatible) if markers else None)
            yield row

    def _metric_hits(self, text):
        return {m for hit in self.metrics.finditer(text) for m in self.metric_aliases[hit[0].casefold()]}

    def _metric_label(self, label):
        hits = self._metric_hits(label)
        if len(hits) == 1 and re.fullmatch(r"[\s()]*", self.metrics.sub("", label)):
            return next(iter(hits))
        return None

    def table_metric(self, heading):
        match = _TABLE_HEADING.fullmatch(heading)
        return self._metric_label(match[1].removeprefix("**").removesuffix("**").strip()) if match else None

    def table_column(self, header, heading, metric):
        if change := _TABLE_CHANGE.fullmatch(header):
            return self._table_change(change, heading)
        match = _TABLE_YEAR_UNIT.fullmatch(header)
        if metric and match and (unit := table_unit(match[2].strip())):
            return TableColumn(metric, (match[1],), unit)
        return None

    def _table_change(self, change, heading):
        label, measure, first, second, options = change.groups()
        metric = self._metric_label(label)
        heading_metrics = self._metric_hits(heading)
        if not metric or (heading_metrics and heading_metrics != {metric}):
            return None
        magnitude = measure.startswith("감소")
        before, after = (first, second) if magnitude else (second, first)
        heading_periods = set(_TABLE_HEADING_PERIODS.findall(heading))
        if before >= after or (heading_periods and heading_periods != {(before, after)}):
            return None
        fields = [part.strip() for part in options.split(",")]
        unit = table_unit(fields[-1])
        if measure.endswith("액") and len(fields) == 1 and unit and unit != "%":
            return TableColumn(metric, (before, after), unit, "absolute", decrease_magnitude=magnitude)
        if measure.endswith("율") and unit == "%" and len(fields) == 2:
            denominator = _TABLE_DENOMINATOR.fullmatch(fields[0])
            if denominator and denominator[1] in (before, after):
                basis = "before" if denominator[1] == before else "after"
                return TableColumn(metric, (before, after), unit, "relative", basis, magnitude)
        return None

    def check_table_cell(self, claim, label, column, markers):
        entities = self.entity_aliases.get(label.casefold(), ())
        row = next(self._check({**claim, "unit": column.unit}, entities if len(entities) == 1 else (),
                               column.metric, column.periods, column.measure, None, markers,
                               change_column=column if column.measure != "value" else None))
        if column.measure != "value":
            row["sign_convention"] = "decrease_magnitude" if column.decrease_magnitude else "signed_change"
            if column.denominator:
                row["denominator_period"] = column.periods[column.denominator == "after"]
        return row

    def check(self, body, claims, markers):
        cursor = 0
        metric, entities, year, timeline = None, (), None, []
        for claim in claims:
            fragments = _SENTENCE.split(body[cursor:claim["span"][0]])
            cursor = claim["unit_end"]
            fragment = fragments[-1]
            if len(fragments) > 1:
                entities, year, timeline = (), None, []
                if len(fragments) > 2:
                    metric = None
            named = list(self.entities.finditer(fragment))
            region_set = tuple(dict.fromkeys(
                entity for hit in named for entity in sorted(self.entity_aliases[hit[0].casefold()])))
            grouped = all(_GROUP.fullmatch(fragment[a.end():b.start()]) for a, b in zip(named, named[1:]))
            if not grouped or any(len(self.entity_aliases[hit[0].casefold()]) != 1 for hit in named):
                region_set = ()
            named_metrics = list(self.metrics.finditer(fragment))
            metric_hits = {m for hit in named_metrics for m in self.metric_aliases[hit[0].casefold()]}
            declaration = claim.get("unit_declaration_start")
            if declaration is not None:
                offset = declaration - claim["span"][0] + len(fragment)
                if not any(hit.end() <= offset and not fragment[hit.end():offset].strip()
                           for hit in named_metrics):
                    metric_hits.clear()
            periods = tuple(dict.fromkeys(_YEAR.findall(fragment)))
            change = _CHANGE.search(fragment)
            # Reuse context only across short parallel clauses after removing explicit dimensions.
            residue = _CHANGE.sub("", _YEAR.sub("", self.metrics.sub("", self.entities.sub("", fragment))))
            carry = bool(_CARRY.fullmatch(residue))
            if named:
                if entities != region_set:
                    year = year if not periods and len(timeline) == 1 else None
                    timeline = [year] if year else []
                entities = region_set
            elif not carry:
                entities = ()
            if metric_hits or declaration is not None:
                metric = next(iter(metric_hits)) if len(metric_hits) == 1 else None
            elif not carry:
                metric = None
            if periods:
                year = periods[0] if len(periods) == 1 else None
                timeline.extend(p for p in periods if p not in timeline)
            elif not carry:
                year = None
            if change:
                direction, measure = change.groups()
                kind = "absolute" if measure == "액" else "relative"
                scope = tuple(timeline) if len(timeline) == 2 else ()
            else:
                direction, kind = None, "value"
                scope = (year,) if year else ()
            yield from self._check(claim, entities, metric, scope, kind, direction, markers)
