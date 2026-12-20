"""Compare already bound source claims. Never use votes, ranks or document dates as evidence."""
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256


@dataclass(frozen=True)
class EvidenceRef:
    index: int  # one-based position in this response's quotes or sources
    document_id: str
    version: str
    evidence_id: str
    kind: str
    number: int
    span_or_cell: str
    release_id: str = ""
    origin_id: str = ""


@dataclass(frozen=True)
class Claim:
    subject: str
    metric: str
    period: str
    unit: str
    value: Decimal
    evidence: EvidenceRef
    display: str
    basis: str = ""
    region: str = ""
    scenario: str = ""
    kind: str = "actual"
    precision: Decimal = Decimal(0)
    published_at: str = ""
    replaces: Decimal | None = None
    approximate: bool = False
    local_scope: str | None = ""

    @property
    def key(self):
        return self.subject, self.metric, self.period

    @property
    def scope(self):
        return self.basis, self.region, self.scenario, self.kind, self.unit, self.local_scope


MESSAGES = {
    "agree": ("수치 일치", "같은 기준으로 단위를 맞추면 값이 같습니다."),
    "single_origin": ("중복 근거", "같은 자료의 반복 인용이므로 한 건으로 봅니다."),
    "different_basis": ("기준 차이", "집계 범위, 기간 구분, 단위 또는 실적·전망 구분이 달라 직접 비교를 보류했습니다."),
    "conflict": ("수치 상충", "같은 기준으로 확인한 값이 다릅니다. 한 값으로 확정하거나 계산에 사용하지 않았습니다."),
    "uncertain": ("추가 확인 필요", "표시 정밀도나 근삿값 때문에 차이를 확정하기 어렵습니다."),
    "updated": ("전망 변경", "같은 발행처에서 다른 시점에 발표한 전망입니다."),
    "corrected": ("정정 확인", "같은 발행처의 정정문에 이전 값과 대체 값이 명시되어 있습니다."),
    "different_view": ("견해 차이", "자료마다 제시한 전망 또는 방향이 다릅니다."),
    "common_view": ("공통 요인", "양쪽 원문에 같은 요인이 명시되어 있습니다."),
    "additional_view": ("일부 자료의 설명", "한쪽에만 언급된 요인입니다. 다른 자료의 입장은 확인되지 않습니다."),
    "insufficient": ("근거 부족", "확인할 수 있는 원문만 표시합니다. 나머지 범위는 추가 확인이 필요합니다."),
}


@dataclass(frozen=True)
class Finding:
    status: str
    claims: tuple[Claim, ...]
    independent_count: int
    note: str = ""

    def public(self):
        first = self.claims[0]
        label, reason = MESSAGES[self.status]
        if self.status == "agree" and self.independent_count < 2:
            reason += " 서로 독립적인 출처인지는 확인되지 않았습니다."
        if self.status == "updated" and first.unit == "%" and len(self.claims) == 2:
            change = self.claims[1].value - first.value
            reason += f" 처음 발표한 수치 대비 {change:+f}%p입니다."
        sides = []
        for c in self.claims:
            correction = ("정정 후" if c.replaces is not None else "정정 전") if self.status == "corrected" else ""
            basis = " · ".join(filter(None, (c.evidence.origin_id, c.region, c.local_scope, c.basis, c.scenario, correction,
                                              {"forecast": "전망", "actual": "실적"}.get(c.kind))))
            sides.append(dict(display=c.display, basis=basis, published_at=c.published_at,
                              source_refs=[c.evidence.index]))
        key = repr((first.key, self.status, [(c.evidence.evidence_id, c.evidence.span_or_cell)
                                            for c in self.claims]))
        return dict(claim_id=sha256(key.encode()).hexdigest()[:20], status=self.status, label=label,
                    topic=" · ".join(filter(None, (first.subject, _period(first.period), first.metric))),
                    reason=self.note or reason, independent_count=self.independent_count, sides=sides)


def _period(period):
    return period + "년" if len(period) == 4 and period.isdigit() else period


def _judge(group):
    origins = {c.evidence.origin_id for c in group}
    releases = {c.evidence.release_id for c in group}
    docs = {c.evidence.document_id for c in group}
    same_release = bool(len(releases) == 1 and all(releases))
    same_origin = bool(len(origins) == 1 and all(origins))
    count = 1 if same_release or len(docs) == 1 else len(origins - {""})
    values = {c.value for c in group}
    details = {c.local_scope for c in group}
    if None in details or ("" in details and len(details) > 1):
        return Finding("uncertain", tuple(group), count,
                       "지역 또는 사업부 범위가 명확하지 않아 같은 기준의 수치인지 확인할 수 없습니다.")
    if len({c.scope for c in group}) > 1:
        status = "different_basis"
    elif any(c.approximate for c in group):
        status = "uncertain"
    elif len(values) == 1:
        status = "single_origin" if same_release or same_origin or len(docs) == 1 else "agree"
    elif len(values) == 2 and same_origin and len({c.value for c in group
            if c.replaces is not None and values == {c.replaces, c.value}}) == 1:
        status = "corrected"
    elif group[0].kind == "forecast":
        dates = {c.published_at for c in group}
        if same_origin and all(dates) and len(dates) > 1 and len({(c.value, c.published_at) for c in group}) == len(dates):
            status = "updated"
        else:
            status = "different_view"
    else:
        # A displayed precision is an uncertainty bound, never permission to call two values equal.
        low = max(c.value - c.precision / 2 for c in group)
        high = min(c.value + c.precision / 2 for c in group)
        status = "uncertain" if low < high else "conflict"
    return Finding(status, tuple(group), count)


def compare_claims(claims):
    groups = defaultdict(set)
    for c in claims:
        if c.subject and c.metric and c.period and c.unit and c.value.is_finite():
            groups[c.key].add(c)
    out = []
    for key in sorted(groups):
        items = sorted(groups[key], key=lambda c: (c.published_at, c.evidence.document_id,
                       c.evidence.number, c.evidence.span_or_cell, c.display, c.evidence.index))
        if len(items) < 2:
            continue
        # A third, incomparable claim must never mask a conflict in the other two.
        by_scope = defaultdict(list)
        for item in items:
            by_scope[item.scope].append(item)
        if len(by_scope) > 1:
            out.append(_judge(items))
        for same in by_scope.values():
            if len(same) > 1:
                out.append(_judge(same))
    return tuple(out)
