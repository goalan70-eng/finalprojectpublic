"""A single, server-authored clarification within an authorized guest turn."""
from dataclasses import dataclass
import re

from . import annual_comparison, fact_evidence, guest_figures


@dataclass(frozen=True)
class Choice:
    label: str
    reply: str = ""
    documents: tuple[str, ...] = ()
    action: str = ""


@dataclass(frozen=True)
class Prompt:
    kind: str
    text: str
    choices: tuple[Choice, ...] = ()

    def public(self):
        return {"kind": self.kind, "choices": [c.label for c in self.choices]}

    def resolve(self, reply):
        # Ordinals refer to the visible choices, never to the shelf's D numbers.
        ordinal = re.fullmatch(r"([1-4]|첫|두|세|네)\s*(?:번(?:째)?)?(?:\s*(?:문서|보고서))?", reply)
        if ordinal:
            n = ordinal[1]
            index = int(n) - 1 if n.isdigit() else "첫두세네".index(n)
            if self.kind == "document":
                return next((c for c in self.choices if c.label.startswith(f"{index+1}. ")), Choice(reply))
            if index < len(self.choices):
                return self.choices[index]
        if re.fullmatch(r"(?:둘\s*다|모두|전부)(?:\s*(?:비교|보기|보여\s*줘))?", reply):
            all_choices = [c for c in self.choices if c.label in ("모두 비교", "둘 다 보기", "모두 보기")]
            if all_choices:
                return all_choices[0]
        if self.kind == "period" and re.fullmatch(r"(?:19|20)\d{2}", reply):
            reply += "년"
        for choice in self.choices:
            if reply == choice.label:
                return choice
        named = [c for c in self.choices if c.documents and reply == c.reply]
        if len(named) == 1:
            return named[0]
        return Choice(reply)


@dataclass(frozen=True)
class Pending:
    original: str
    prompt: Prompt
    scope: tuple[str, ...]
    results: tuple[str | None, ...]
    provider: str
    selected: tuple[str, ...]


_FINANCIAL = ("매출액", "영업이익", "순이익")
_PERSON_LABELS = {
    "방문객": r"visitors?", "입장객": r"admissions?", "관람객": r"spectators?",
    "이용객": r"passengers?", "이용자": r"users?", "직원": r"(?:employees?|staff)",
}
_MEASURES = (*_FINANCIAL, "영업이익률", "판매량", "생산량", *_PERSON_LABELS, "행사 수")
_RANK = re.compile(r"가장|최고|최저|순위|상위|하위|제일|더\s*(?:높|낮|많|적)")
_YEAR = re.compile(r"(?<!\d)((?:19|20)\d{2})\s*년")
_BASIS = ("연결", "별도")
_GROWTH = re.compile(r"성장률|증가율|증감률")
_FIND = re.compile(r"(?:문서|보고서|파일|자료)(?:들)?(?:을|를)?\s*(?:찾|추천|검색|보여)")


def asks_ranking(text):
    return bool(_RANK.search(text) or re.search(r"최대|최소|최다|\b(?:highest|lowest|largest|smallest|most|least|rankings?)\b", text, re.I))


def person_measures(text):
    """A person count has to identify the population, even in translated questions."""
    return {name for name, alias in _PERSON_LABELS.items()
            if name in text or re.search(rf"\b{alias}\b", text, re.I)}


def measures(text):
    found = annual_comparison.metrics(text) | person_measures(text)
    flat = text.replace(" ", "")
    return [name for name in _MEASURES if name in found or (
        name not in _FINANCIAL and name.replace(" ", "") in flat)]


def _metric(names, growth=False):
    choices = tuple(Choice(name) for name in names[:4])
    if growth and tuple(names) == _FINANCIAL:
        choices += (Choice("모두 비교", "매출액, 영업이익, 순이익의 성장률을 각각 계산해 줘."),)
    return Prompt("metric", "어떤 지표의 성장률을 볼까요?" if growth else "어떤 지표를 기준으로 볼까요?",
                  choices if len(choices) >= 2 else ())


def documents(plan, shelf, message=None, *, source=None, action=""):
    if source is None:
        source = plan.results or plan.scope
    available = [(i, doc, shelf.title(shelf.tag_of[doc])) for i, doc in enumerate(source, 1)
                 if doc in shelf.tag_of and doc in plan.scope]
    options = []
    for i, doc, title in available[:4]:
        title = " ".join(title.split())
        short = title[:77] + "…" if len(title) > 80 else title
        options.append(Choice(f"{i}. {short}", title[:180], (doc,), action))
    if 1 < len(available) <= 3 and not message:
        options.append(Choice("모두 보기", "위 문서를 모두 대상으로 해 줘.", tuple(d for _, d, _ in available), action))
    question = "어떤 문서를 요약할까요?" if action == "summarize" else "어떤 보고서를 말씀하시나요?"
    return Prompt("document", message or question, tuple(options))


def before(plan, shelf, question, action, hint):
    """Only actual ambiguity changes a normal request. Never display model-supplied option text."""
    if action == "discover" or (action == "clarify" and _FIND.search(question)):
        return None
    growth = bool(_GROWTH.search(question))
    if not measures(question) and not re.search(r"요약|추이|정리|가정|전망|시장|인구|경제|산업", question):
        if growth and (re.search(r"회사|기업|재무|실적", question) or hint == "metric"):
            return _metric(_FINANCIAL, True)
        if _RANK.search(question) and re.search(r"그\s*중|이\s*중|그중|위에서|앞서", question):
            if len(plan.prior_measures) > 1:
                return _metric(plan.prior_measures)
            if not plan.prior_measures and action != "clarify":
                return None
    if action != "clarify":
        return None
    if _RANK.search(question) and hint not in ("period", "basis"):
        hint = "metric"
    return for_intent(plan, shelf, hint, "results" if plan.results else "scope", growth=growth)


def for_intent(plan, shelf, hint, target, *, growth=False):
    """Translate a model's clarification type into server-owned options within the consented scope."""
    if hint == "period":
        return Prompt("period", "어느 기간을 확인할까요? 연도나 분기를 알려 주세요.")
    if hint == "basis":
        return _basis()
    if hint == "metric":
        return _metric(plan.prior_measures or (_FINANCIAL if growth else ()), growth)
    if hint == "task":
        return Prompt("task", "어떻게 살펴볼까요?", (Choice("문서 찾기", action="discover"),
                                                   Choice("문서 요약", action="summarize")))
    return documents(plan, shelf, source=plan.results if target == "results" and plan.results else plan.scope)


def _basis():
    return Prompt("basis", "어느 기준으로 볼까요?", (Choice("연결 기준"), Choice("별도 기준"),
                  Choice("둘 다 보기", "연결 기준과 별도 기준을 각각 보여 줘.")))


def basis_limit(shelf, question, quotes):
    """Explain the difference evidenced by the citations, without computing a rate."""
    metrics = annual_comparison.metrics(question)
    entity = fact_evidence.possessive(question)
    if (not entity or fact_evidence.bases(question) or len(metrics) != 1
            or len(quotes) != 2 or quotes[0]["document_id"] != quotes[1]["document_id"]
            or not re.search(r"비교|대비|전년|증감|증가|감소|성장률|늘었|줄었", question)):
        return None
    years, scopes = set(), set()
    for quote in quotes:
        try:
            text, = fact_evidence._quoted(shelf, quote)
        except ValueError:
            return None
        dated = set(_YEAR.findall(annual_comparison.without_filing_dates(text)))
        scope = fact_evidence.bases(text)
        if (not fact_evidence._label(entity[1], text) or len(dated) != 1 or len(scope) != 1
                or annual_comparison.metrics(text) != metrics or len(list(annual_comparison.amount_mentions(text))) != 1):
            return None
        years.update(dated)
        scopes.update(scope)
    expected = set(_YEAR.findall(question))
    if "전년" in question and len(expected) == 1:
        expected.add(str(int(next(iter(expected))) - 1))
    if len(years) == 2 and len(scopes) == 2 and expected <= years:
        return Prompt("basis", "인용한 두 시점의 수치가 연결과 별도 기준으로 달라 계산을 보류했습니다. "
                      "같은 기준의 두 시점 자료가 필요합니다. 어느 기준으로 비교할까요?",
                      (Choice("연결 기준"), Choice("별도 기준")))
    return None


def after(plan, shelf):
    """Check observations actually delivered, including conflicting readings not selected by the model."""
    question = plan.question
    if plan.action != "answer" or plan.review or plan.reply:
        return None
    if not re.search(r"요약|비교|각각|모두", question):
        targets = fact_evidence.scenario_targets(question, shelf.delivered.values())
        if len(targets) > 1:
            return Prompt("metric", "같은 가정에 여러 대상의 수치가 있습니다. 어느 대상을 확인할까요?",
                          tuple(Choice(name) for name in targets[:4]))
    if re.search(r"요약|비교|정리|각각|모두|추이|변화|전년|대비|증감|증가|감소|성장률|최신|최근|이유|왜|원인", question):
        return None
    requested = measures(question)
    if len(requested) > 1 or (not requested and not _RANK.search(question)):
        return None
    years = set(_YEAR.findall(question))
    basis = {name for name in _BASIS if name in question}
    entity = fact_evidence.possessive(question)
    options = set()
    periods = set()
    dated_bases = set()
    observed = set()
    for body in shelf.delivered.values():
        for line in re.split(r"(?<=[.!?。])\s+|[\r\n;]+", body):
            if entity and fact_evidence.names_another_subject(entity[1], line):
                continue
            if not guest_figures.mentions(line):
                continue
            dated = set(_YEAR.findall(annual_comparison.without_filing_dates(line)))
            if years and dated and not years & dated:
                continue
            labels = measures(line)
            if not requested:
                observed.update(labels)
                continue
            if requested[0] not in labels:
                continue
            keys = {name for name in _BASIS if name in line}
            if basis and keys and not basis & keys:
                continue
            if requested[0] in _FINANCIAL:
                options.update(keys)
                if len(dated) == 1 and len(keys) == 1:
                    dated_bases.add((next(iter(dated)), next(iter(keys))))
            periods.update(dated)
    missing_year = not years and len(periods) > 1 and not re.search(r"올해|작년|지난|연도별|매년|분기|반기|월별", question)
    if not basis and len(options) == 2:
        if missing_year:
            # Never form a Cartesian product of years and bases that may not exist together.
            choices = tuple(Choice(f"{y}년 {b} 기준") for y, b in sorted(dated_bases, reverse=True)[:4])
            return Prompt("basis", "어느 연도와 기준으로 볼까요?", choices if len(choices) >= 2 else ())
        return _basis()
    if missing_year:
        return Prompt("period", "어느 연도의 자료를 볼까요?",
                      tuple(Choice(year+"년") for year in sorted(periods, reverse=True)[:4]))
    if not requested and len(observed) > 1 and _RANK.search(question):
        return _metric([name for name in _MEASURES if name in observed])
    return None


def direct_prompt(plan, shelf):
    """Offer only authorized document titles, never the model's guesses at possible answers."""
    if plan.prompt:
        return plan.prompt
    available = tuple(d for d in plan.scope if d in shelf.tag_of)
    if len(available) > 4:
        available = tuple(dict.fromkeys(r.document_id for r in shelf.read.values()
                                        if r.document_id in available))
    if len(available) > 1:
        return documents(plan, shelf, "기준이 될 문서를 고르거나, 대상과 기간을 직접 적어 주세요.",
                          source=available)
    return Prompt("detail", "어떤 대상이나 기간을 기준으로 볼까요? 확인할 조건을 적어 주세요.")


def finish(plan, shelf, result):
    """Do not publish an unverified model explanation, or loop on the same missing information."""
    if result.status != "clarify":
        return
    if plan.essential_only:
        result.written_by = "program"
        result.quotes = []
        if not plan.reply and plan.action:
            plan.prompt = direct_prompt(plan, shelf)
    if plan.reply:
        result.status, result.reason = "hold", "clarification_unresolved"
        result.summary = "추가로 알려 주신 내용만으로는 답을 확정하기 어렵습니다. 문서와 기준을 함께 적어 다시 질문해 주세요."
        result.quotes = []
        return
    if not plan.prompt:
        if result.quotes:
            plan.prompt = Prompt("record", result.summary)
        elif not plan.action:
            plan.prompt = documents(plan, shelf, result.summary)
        else:
            plan.prompt = Prompt("detail", "확인할 대상이나 기간을 조금 더 알려 주시겠어요?")
    result.summary = plan.prompt.text
    result.clarification = plan.prompt.public()
