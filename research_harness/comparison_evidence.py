"""Collect and check supporting pages inside the already-restricted guest shelf."""
from dataclasses import dataclass, field
import re

from . import annual_comparison

# A correction is a reason to read a page, never authority to replace a figure by itself.
_REVISION = re.compile(
    r"\b(?:errat(?:a|um)|corrigend(?:um|a)|restat(?:ement|ed)|correction|corrected|supersedes?)\b"
    r"|정정(?:문|공시|사항|보고서|합니다|한|된)?|오류\s*수정|수정\s*공시|바로잡", re.I)
_PAGE = re.compile(r"(?:\bpage\s*|\bp\.?\s*)([0-9]{1,5})\b|([0-9]{1,5})\s*(?:쪽|페이지)", re.I)
_COMPARE = re.compile(r"비교|어느\s*회사|어디가|더\s*(?:크|커|높|많|작|낮)|차이|차액|격차|앞서|각각|대비|compare|difference", re.I)
_YEAR = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")
_MAX_EXTRA = 2


def asks_leader_share(question):
    """A published leader's share can be a fact within one series."""
    return bool(re.search(r"가장\s*(?:많|높|큰)|최다", question)
                and re.search(r"점유율|비중|차지하는\s*비율", question)
                and not re.search(r"비교|차이|격차|각각|중에서|(?:문서|자료|보고서|기업|회사|지역|후보)\s*(?:들|간|중)|"
                                  r"어느\s*회사|상위|하위|순위|[0-9]+\s*위|두\s*(?:곳|개|회사|지역)|합계|증감", question))


def is_pair(action, question, count):
    if action == "answer" and asks_leader_share(question):
        return False
    if (action == "answer" and count >= 2
            and re.search(r"순위|상위|하위|[1-9]\d?\s*위(?!치)|가장\s*(?:많|높|낮|큰|적|작|길|긴|짧)|최다|최저", question)):
        return True
    return action == "compare" or bool(action == "answer" and count == 2 and _COMPARE.search(question)
                                       and re.search(r"와\s|과\s|각각|두\s*(?:회사|보고서|문서|지역)|양사|어느\s*회사|"
                                                     r"및\s|[,&]|그리고|\band\b|\bvs\b", question, re.I))


def named_targets(shelf, question, scope):
    """Resolve explicit subjects before a model's selection can remove one of them."""
    if not (_COMPARE.search(question) or annual_comparison.requests_math(question)):
        return set()
    names = {name.casefold() for doc in scope if doc in shelf.tag_of
             and (name := annual_comparison.named_company(question, shelf, doc))}
    return names if len(names) >= 2 else set()


def _references(text):
    return {int(a or b) for a, b in _PAGE.findall(text)}


def _related(text, primary, number, question):
    """Follow a direct reference or a shared metric. Disjoint dates/metrics do not suffice."""
    if not _REVISION.search(text):
        return False
    years = set(map(str, annual_comparison.periods(question))) or set(_YEAR.findall(question)) or set(_YEAR.findall(primary))
    stated = set(_YEAR.findall(annual_comparison.without_filing_dates(text)))
    if years and stated and years.isdisjoint(stated):
        return False
    metrics = annual_comparison.metrics(question) or annual_comparison.metrics(primary)
    mentioned = annual_comparison.metrics(text)
    if metrics and mentioned and metrics.isdisjoint(mentioned):
        return False
    links = _references(text)
    if links:
        return text == primary or number in links
    if metrics & mentioned:
        return True
    words = set(re.findall(r"[a-z]{4,}|[가-힣]{2,}", question.lower()))
    return any(word in text.lower() and word in primary.lower() for word in words)


@dataclass
class Review:
    documents: tuple[str, ...]
    question: str = ""
    links: dict[str, str | None] = field(default_factory=dict)
    superseded: dict[str, set] = field(default_factory=dict)
    calculation: annual_comparison.Calculation | None = None

    @property
    def corrections(self):
        return self.links.keys()

    def recalculate(self, shelf):
        self.calculation = annual_comparison.calculate(self.question, shelf, self.documents, revisions=self.links)

    def inspect(self, shelf, question, primary):
        """Identify required links on the authorized shelf without delivering more text."""
        self.question = question
        supplements = {}
        for doc, number in primary.items():
            tag, rows = shelf.tag_of[doc], shelf.pages[doc]
            base = rows[number].text
            other_periods = annual_comparison.missing_periods(question, rows, number)
            anchors = [number, *other_periods]
            related = [n for n, row in rows.items() if row.text and any(
                _related(row.text, rows[anchor].text, anchor, question) for anchor in anchors)]
            if number in related:
                # The correction itself may outrank the original.
                originals = sorted(_references(base).intersection(rows) - {number})
            else:
                originals = []
            for n in related:
                source = rows[n].text
                ref = f"{tag}:p{n}"
                self.links[ref] = None
                links = _references(source)
                if len(links) == 1:
                    original, = links
                    if original in rows and original != n:
                        self.links[ref] = f"{tag}:p{original}"
                        self.superseded[ref] = (annual_comparison.amounts(rows[original].text)
                                                - annual_comparison.amounts(source))
            extras = [n for n in related if n != number] + originals
            # Follow a second reporting period even when it ranks below another company's pages.
            extras.extend(other_periods)
            supplements[doc] = list(dict.fromkeys(extras))
        return supplements

    def collect(self, shelf, question, primary):
        """All first pages are read before any supplement. Never enlarge the document scope."""
        additions = []
        for doc, extras in self.inspect(shelf, question, primary).items():
            tag, rows = shelf.tag_of[doc], shelf.pages[doc]
            for n in extras[:_MAX_EXTRA]:
                if shelf.read_chars + len(rows[n].text) > shelf.max_chars:
                    break
                additions.append(shelf.read_pages(f"{tag}:p{n}"))

        if self.corrections:
            refs = ", ".join(sorted(self.corrections)[:6])
            additions.append(f"{shelf.mark} 정정 후보 {refs}. 기존 내용과 대상·기간·단위 및 대체 관계를 확인하세요. "
                             "정정 수치와 근거 문장을 인용하고, 상충을 해소할 수 없으면 비교를 보류하세요.")
        self.recalculate(shelf)
        if self.calculation:
            additions.append(f"{shelf.mark} 원문 수치로 프로그램이 계산한 결과입니다. 각 회사의 모든 연도와 수치를 "
                             "원문 그대로 인용하세요. 요청과 근거가 맞으면 answer로 승인하세요. "
                             "검증이 완료되면 프로그램이 계산 문장을 표시합니다. 근거가 불분명하면 보류하세요.\n"
                             + self.calculation.summary)
        return additions

    def explain_limit(self, shelf, output, valid):
        """Require both cited reports even when the model has declined to compute."""
        return (not self.corrections and not self.calculation
                and {q["document_id"] for q in valid} == set(self.documents)
                and annual_comparison.limited_disclosure(self.question, shelf, self.documents, valid, output))

    def flags(self, shelf, output, valid):
        """Check corrections and operands using only the verified quotes from the plan."""
        # The model may have opened more pages after the first plan or on retry.
        self.recalculate(shelf)
        complete = output["status"] == "answer"
        flags = []
        if output.get("program_summary"):
            return flags
        if self.corrections and (complete or re.search(r"\d", output["summary"])):
            missing = self.corrections - {q["ref"] for q in valid if q["evidence_id"] in shelf.read}
            reported = annual_comparison.amounts(output["summary"])
            for ref in self.corrections - missing:
                source = shelf.row(ref).text
                revised = annual_comparison.amounts(source)
                passages = "\n".join(q["text"] for q in valid if q["ref"] == ref)
                if revised and not revised.intersection(annual_comparison.amounts(passages)):
                    missing.add(ref)
                if reported & self.superseded.get(ref, set()) and not reported & revised:
                    missing.add(ref)
            if missing:
                flags.append(dict(kind="revision", ref="", note=(
                    "정정 후보의 수치를 확인하고 해당 원문을 인용하세요. " + ", ".join(sorted(missing)[:6])
                    + " 확인할 수 없다면 금액과 순위를 단정하지 말고 hold로 답하세요.")))
        if flags:
            return flags
        if self.calculation and not self.calculation.supported(valid):
            flags.append(dict(kind="calculation", ref="", note="회사명, 기간, 지표와 금액이 함께 있는 원문을 각 문서에서 인용하세요."))
        elif self.calculation:
            # The publication decision belongs to this submission, including a
            # partial answer and the last reply at a time or token limit.
            output["verified_calculation"] = self.calculation
        elif {q["document_id"] for q in valid} == set(self.documents):
            if self.explain_limit(shelf, output, valid):
                return flags
            if (annual_comparison.requests_math(self.question)
                    and (annual_comparison.metrics(self.question) or annual_comparison.margin_change(self.question))
                    and (annual_comparison.claims_comparison(output["summary"]) or
                         (complete and not re.search(r"확인할 수 없|불가|미공시|보류|근거가 부족", output["summary"])))):
                return [dict(kind="calculation", ref="", detail="같은 기준의 원문 수치로 비교 결과를 검산할 수 없습니다.",
                             note="요청한 각 회사와 기간에 대해 같은 기준의 수치와 정정 근거를 확인하거나 비교를 보류하세요.")]
            missing = annual_comparison.missing_subjects(self.question, shelf, self.documents, valid, output["summary"])
            if missing:
                detail = f"{', '.join(missing)}의 해당 연도 실적을 인용문에서 확인하지 못했습니다."
                flags.append(dict(kind="calculation", ref="", detail=detail, note=(
                    detail + " 회사명·기간·지표·금액이 함께 있는 원문을 인용하거나 비교 결론을 보류하세요.")))
        return flags
