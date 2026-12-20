"""A submitted line has a type and references into this answer's quote list only."""
from dataclasses import dataclass


KINDS = ("fact", "comparison", "increase", "decrease", "unchanged", "cause", "status", "limit")
MAX_CLAIMS = 40
RULE = """
[답변 구성] submit_answer에는 summary 대신 claims를 씁니다. 프로그램은 검증한 text를 순서대로 줄바꿈해 표시합니다.
각 항목에 하나의 판단과 그 판단에 쓴 quotes 순번(첫 인용이 1)을 sources로 넣으세요. 문서 번호나 쪽 번호가 아닙니다.
문서별 수치는 fact로 나누고 대상·기간·항목·단위를 명시합니다. 순위·차이·동률은 comparison이며 비교 대상 모두의
근거가 필요합니다. 기간별 변화는 increase, decrease, unchanged 중 하나로 두 시점의 근거를 함께 냅니다.
원인은 cause, 사업 진행 단계는 status입니다. 사실과 추측을 섞지 마세요. 사용자의 짧은 답변 형식은 text에 유지합니다.
hold 또는 clarify일 때만 limit 한 줄과 빈 sources를 쓸 수 있습니다.
통화나 기간이 달라 계산을 보류할 때는 hold를 쓰고 두 대상의 원문을 quotes에 남기세요."""


def configure(schema, quote_limit):
    """Called only on a per-request copy. Document discovery has its own contract."""
    schema["required"] = ["status", "quotes", "claims"]
    fields = schema["properties"]
    del fields["summary"]
    fields["quotes"]["maxItems"] = quote_limit
    fields["claims"] = {
        "type": "array", "minItems": 1, "maxItems": MAX_CLAIMS, "items": {
            "type": "object", "additionalProperties": False, "required": ["kind", "sources", "text"],
            "properties": {
                "kind": {"type": "string", "enum": list(KINDS)},
                "sources": {"type": "array", "maxItems": quote_limit,
                            "items": {"type": "integer", "minimum": 1, "maximum": quote_limit}},
                "text": {"type": "string"},
            }}}


@dataclass(frozen=True)
class Claim:
    kind: str
    sources: tuple[int, ...]
    text: str


def parse(items, status, quote_count, max_chars):
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_CLAIMS:
        return None
    claims = []
    for item in items:
        if not isinstance(item, dict) or item.keys() != {"kind", "sources", "text"}:
            return None
        kind, numbers, text = item["kind"], item["sources"], item["text"]
        if (kind not in KINDS or not isinstance(text, str) or not text.strip() or len(text) > max_chars
                or not isinstance(numbers, list) or len(numbers) > quote_count
                or any(type(n) is not int or not 1 <= n <= quote_count for n in numbers)
                or len(set(numbers)) != len(numbers)):
            return None
        if status in ("answer", "partial"):
            if not numbers or kind == "limit":
                return None
        elif len(items) != 1 or kind != "limit" or numbers:
            return None
        claims.append(Claim(kind, tuple(n - 1 for n in numbers), text.strip()))
    if sum(len(c.text) + 1 for c in claims) - 1 > max_chars:
        return None
    return tuple(claims)
