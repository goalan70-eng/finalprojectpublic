"""Normalize an explicit reporting period without choosing a fiscal calendar."""

from dataclasses import dataclass
from datetime import date, timedelta
import re

_YEAR = r"(?:19|20)\d{2}"
_BASIS = r"(?:calendar|fiscal|CY|FY|달력|회계)"
_PREFIX = re.compile(rf"^(?P<basis>{_BASIS})\s*(?:기준\s*)?", re.I)
_KOREAN = re.compile(rf"^(?P<year>{_YEAR})\s*(?:년|연도)?\s*(?P<q>[1-4])\s*분기$")
_FORWARD = re.compile(rf"^(?P<year>{_YEAR})\s*[ -]?\s*Q(?P<q>[1-4])$", re.I)
_REVERSE = re.compile(rf"^Q(?P<q>[1-4])\s*(?P<year>{_YEAR})$", re.I)
_SHORT = re.compile(r"^(?P<q>[1-4])Q['’]?(?P<short>\d{2})$", re.I)
_ANNUAL = re.compile(rf"^(?P<year>{_YEAR})(?:\s*(?:년|연도|년\s*연간|연간))?$")
_HALF = rf"(?:{_YEAR}\s*(?:-\s*)?(?:년\s*)?(?:H[12]|상반기|하반기)|[12]H\s*{_YEAR}|(?:first|second)\s+half\s+of\s+FY\s*{_YEAR})"
_HALF_SUFFIX = re.compile(rf"^({_YEAR})\s*(?:-\s*)?(?:년\s*)?(H[12]|상반기|하반기)$", re.I)
_HALF_PREFIX = re.compile(rf"^(first|second)\s+half\s+of\s+FY\s*({_YEAR})$", re.I)
_HALF_REVERSE = re.compile(rf"([12])H\s*({_YEAR}|\d{{2}})", re.I)
_MONTH_END = rf"(?:three|six|nine|twelve) months ended [A-Za-z]+ {_YEAR}"
_MONTH_RANGE = rf"{_YEAR}-\d{{2}}\s*[~/–]\s*{_YEAR}-\d{{2}}"
_MONTH = re.compile(rf"({_YEAR})-(\d{{2}})")
_KOREAN_MONTHS = re.compile(rf"({_YEAR})\s*년\s*(\d{{1,2}})(?:\s*월?\s*[~～–-]\s*(\d{{1,2}}))?\s*월")
_YTD = re.compile(rf"(?:(?:({_YEAR})\s*년\s*(\d{{1,2}})\s*월\s*(?:말\s*)?누계)|"
                  rf"(?:YTD\s+(?:through\s+)?([A-Za-z]+)\s+({_YEAR})))", re.I)
_DATED_FISCAL_CLOSE = re.compile(r"fiscal year ended (\d{4}-\d{2}-\d{2}|[A-Za-z]+ \d{1,2}, \d{4})", re.I)
_MONTHS = {name: i for i,name in enumerate(
    "january february march april may june july august september october november december".split(),1)}
_DURATIONS = {"three":3,"six":6,"nine":9,"twelve":12}
_FISCAL_END = re.compile(r"(?:fiscal year ended )?([A-Za-z]+) ([1-9]|[12][0-9]|3[01])", re.I)


def fiscal_calendar_close(raw):
    """Normalize an explicitly declared recurring fiscal closing day."""
    text = " ".join((raw or "").split())
    if match := _FISCAL_END.fullmatch(text):
        month, day = _MONTHS.get(match[1].casefold(), 0), int(match[2])
    elif re.fullmatch(r"\d{2}-\d{2}", text):
        month, day = map(int, text.split("-"))
    else:
        return None
    try:
        date(2001, month, day)
    except ValueError:
        return None
    return f"{month:02d}-{day:02d}"

# The source may explicitly name an annual or quarter basis. A bare period
# remains unresolved until its enclosing header or declaration supplies one.
def basis_name(text):
    value = (text or "").casefold().strip()
    if value in ("calendar", "cy", "달력", "달력 기준", "달력연도", "달력년"):
        return "calendar"
    if value in ("fiscal", "fy", "회계", "회계 기준", "회계연도", "회계년"):
        return "fiscal"
    return None


@dataclass(frozen=True)
class Period:
    year: str
    quarter: str | None
    basis: str | None
    half: int | None = None
    months: tuple[str,str] | None = None

    @property
    def key(self):
        if self.months:
            return "/".join(self.months)
        if self.half:
            return self.year+f"-H{self.half}"
        return self.year + ("-Q"+self.quarter if self.quarter else "")

    @property
    def kind(self):
        if self.months:
            return "explicit_month_range"
        if self.half:
            return self.basis + "_half" if self.basis else None
        return self.basis + ("_quarter" if self.quarter else "_year") if self.basis else None


def parse_period(text, basis=None, *, reference_year=None):
    text = " ".join(text.strip().split())
    if prefix := _PREFIX.match(text):
        declared = basis_name(prefix["basis"])
        if basis and basis != declared:
            return None
        basis, text = declared, text[prefix.end():].lstrip()
    if match := _HALF_PREFIX.fullmatch(text):
        return Period(match[2],None,"fiscal",half=1 if match[1].lower()=="first" else 2) if basis in (None,"fiscal") else None
    if match := _HALF_SUFFIX.fullmatch(text):
        return Period(match[1],None,basis,half=1 if match[2].lower() in ("h1","상반기") else 2)
    if match := _HALF_REVERSE.fullmatch(text):
        year = match[2]
        if len(year) == 2:
            if not reference_year or not re.fullmatch(_YEAR, reference_year) or reference_year[-2:] != year:
                return None
            year = reference_year
        return Period(year, None, basis, half=int(match[1]))
    if re.fullmatch(_MONTH_END,text,re.I) and basis is None:
        duration, _, _, name, year = text.lower().split()
        if end := _MONTHS.get(name):
            start_year,start_month = divmod(int(year)*12+end-_DURATIONS[duration],12)
            return Period(year,None,None,months=(f"{start_year:04d}-{start_month+1:02d}",f"{year}-{end:02d}"))
    if basis in (None, "calendar"):
        if re.fullmatch(_MONTH_RANGE, text):
            start, end = (part.strip() for part in re.split("[~/–]", text, 1))
            return _month_period(start, end)
        if _MONTH.fullmatch(text):
            return _month_period(text, text)
        if match := _KOREAN_MONTHS.fullmatch(text):
            year, start, end = match.groups()
            return _month_period(f"{year}-{int(start):02d}", f"{year}-{int(end or start):02d}")
    if match := (_FORWARD.fullmatch(text) or _REVERSE.fullmatch(text) or _KOREAN.fullmatch(text)):
        return Period(match["year"], match["q"], basis)
    if (match := _SHORT.fullmatch(text)) and reference_year and re.fullmatch(_YEAR, reference_year):
        if reference_year[-2:] == match["short"]:
            return Period(reference_year, match["q"], basis)
    if match := _ANNUAL.fullmatch(text):
        return Period(match["year"], None, basis)
    return None


def _month_period(start, end):
    try:
        left, right = (date.fromisoformat(value + "-01") for value in (start, end))
    except ValueError:
        return None
    if left <= right:
        return Period(end[:4], None, None, months=(start, end))
    return None


def _shift_month(start, offset):
    year, month = divmod(start.year * 12 + start.month - 1 + offset, 12)
    return date(year, month + 1, 1)


@dataclass(frozen=True)
class PeriodWindow:
    raw: str
    key: str
    kind: str
    start: date
    end: date
    aggregation: str
    fiscal_year_end: str | None = None


def _closing_date(value):
    try:
        if value[0].isdigit():
            return date.fromisoformat(value)
        month, day, year = value.replace(",", "").split()
        return date(int(year), _MONTHS.get(month.casefold(), 0), int(day))
    except ValueError:
        return None


def normalize_period(text: str, basis: str | None = None, *, reference_year: str | None = None,
                     fiscal_start: date | None = None, fiscal_label: str | None = None,
                     aggregation: str | None = None) -> PeriodWindow | None:
    """Resolve a verified source label to an inclusive interval and a D0 filter key.

    The caller establishes the basis, any month-aligned fiscal calendar and the
    aggregation declared by the source. A bare quarter does not establish scope.
    """
    if basis not in (None, "calendar", "fiscal"):
        return None
    raw = text
    text = " ".join(text.split())
    closing_label = _DATED_FISCAL_CLOSE.fullmatch(text)
    ytd_text = text
    ytd_basis = basis
    if prefix := _PREFIX.match(text):
        ytd_basis = basis_name(prefix["basis"])
        if basis and basis != ytd_basis:
            return None
        ytd_text = text[prefix.end():].strip()
    ytd = _YTD.fullmatch(ytd_text)
    if closing_label:
        if basis == "calendar" or not fiscal_label:
            return None
        period = parse_period(fiscal_label, "fiscal")
    elif ytd:
        if not ytd_basis or aggregation not in (None, "cumulative"):
            return None
        year, month, name, end_year = ytd.groups()
        try:
            end_month = date(int(year or end_year), int(month) if month else _MONTHS.get(name.casefold(), 0), 1)
        except ValueError:
            return None
        label = fiscal_label if ytd_basis == "fiscal" else str(end_month.year)
        period = parse_period(label, ytd_basis) if label else None
    else:
        period = parse_period(text, basis, reference_year=reference_year)
    if not period or not period.kind:
        return None
    if period.months:
        if aggregation not in (None, "window", "standalone", "cumulative"):
            return None
        start, last = (date.fromisoformat(month + "-01") for month in period.months)
        return PeriodWindow(raw, period.key, period.kind, start, _shift_month(last, 1) - timedelta(days=1),
                            aggregation or "window")

    close = None
    if period.basis == "fiscal":
        if type(fiscal_start) is not date or fiscal_start.day != 1 or fiscal_label != period.year:
            return None
        if fiscal_start.year not in (int(period.year), int(period.year) - 1):
            return None
        start = fiscal_start
        close = _shift_month(start, 12) - timedelta(days=1)
        if int(period.year) not in (start.year, close.year):
            return None
        if closing_label and _closing_date(closing_label[1]) != close:
            return None
    else:
        start = date(int(period.year), 1, 1)
    if ytd:
        if not start <= end_month < _shift_month(start, 12):
            return None
        key = f"{start:%Y-%m}/{end_month:%Y-%m}"
        return PeriodWindow(raw, key, "explicit_month_range", start, _shift_month(end_month, 1) - timedelta(days=1),
                            "cumulative", close.strftime("%m-%d") if close else None)
    if period.quarter:
        if aggregation not in ("standalone", "cumulative"):
            return None
        length = 3
        through = int(period.quarter) * length
    elif period.half:
        if aggregation not in (None, "window", "standalone", "cumulative"):
            return None
        aggregation = aggregation or "window"
        length = 6
        through = period.half * length
    else:
        if aggregation not in (None, "annual"):
            return None
        aggregation, length, through = "annual", 12, 12
    left = _shift_month(start, 0 if aggregation == "cumulative" else through - length)
    right = _shift_month(start, through) - timedelta(days=1)
    return PeriodWindow(raw, period.key, period.kind, left, right, aggregation,
                        close.strftime("%m-%d") if close else None)


_DEICTIC = re.compile(
    r"(?<!\w)(?:재작년|작년|지난\s*해|올\s*해|금년|내년|최근|요즘|현재|지금|"
    r"(?:이번|지난|다음)\s*(?:분기|반기|달|연도|해|회계연도))|"
    r"\b(?:(?:last|this|next)\s+(?:year|quarter|month|fiscal\s+year)|recent(?:ly)?|current(?:ly)?)\b", re.I)


def deictic_terms(text):
    """Relative time words whose period depends on an unstated reference date."""
    return list(dict.fromkeys(" ".join(match[0].split()) for match in _DEICTIC.finditer(text or "")))


@dataclass(frozen=True)
class PeriodSpan:
    """Where a question states a period; behaves like the match object it replaces."""
    span_start: int
    span_end: int
    text: str

    def start(self):
        return self.span_start

    def end(self):
        return self.span_end

    def __getitem__(self, index):
        if index != 0:
            raise IndexError(index)
        return self.text


# One grammar for periods written in a question. Basis words may precede or follow the year.
_Q_BASIS = r"(?:fiscal\s+year|calendar\s+year|회계\s*연도|회계\s*년도|달력\s*연도|FY|CY|회계|달력|fiscal|calendar)"
_LEAD = rf"(?:(?P<lb>{_Q_BASIS})\s*(?:기준\s*)?)?"
_TRAIL = rf"(?:\s*(?P<tb>{_Q_BASIS})(?:\s*기준)?)?"
_Y4 = r"(?:19|20)\d\d"
_SHORT_YEAR = r"['’]\d\d"
_YEAR_WORD = r"(?:\s*(?:년도|년|연도))?"
_RANGE = r"\s*(?:~|～|–|-|부터)\s*"
_QUESTION_FORMS = [
    # year ranges, each year; a following partial marker leaves the range unresolved
    ("years", rf"{_LEAD}(?P<y1>{_Y4}){_YEAR_WORD}{_RANGE}(?:(?P<lb2>{_Q_BASIS})\s*)?(?P<y2>{_Y4}|\d\d)(?![\d])"
              rf"{_YEAR_WORD}(?:\s*까지)?{_TRAIL}"),
    # months
    ("months", rf"(?P<y>{_Y4})\s*년\s*(?P<m1>\d{{1,2}})\s*월?{_RANGE}(?:(?P<y2>{_Y4})\s*년\s*)?(?P<m2>\d{{1,2}})\s*월"
               r"(?:\s*까지)?"),
    ("ytd", rf"(?P<y>{_Y4})\s*년\s*(?P<m2>\d{{1,2}})\s*월\s*(?:말\s*)?(?:누계|누적)"),
    ("month", rf"(?P<y>{_Y4})\s*년\s*(?P<m2>\d{{1,2}})\s*월(?!\s*(?:누계|누적))"),
    # halves, including both halves written after one year
    ("halves", rf"{_LEAD}(?P<y>{_Y4}|{_SHORT_YEAR}){_YEAR_WORD}{_TRAIL}\s*"
               r"(?:상\s*[·ㆍ,/]\s*하\s*반기|상반기\s*(?:와|과|및|,|·|ㆍ)\s*하반기|H1\s*(?:[·ㆍ,/&]|와|과|및)\s*H2)"),
    ("half", rf"{_LEAD}(?P<y>{_Y4}|{_SHORT_YEAR}){_YEAR_WORD}{_TRAIL}\s*(?P<h>상반기|하반기|H[12])(?![A-Za-z0-9])"),
    ("half", r"(?P<h>[12])H\s*(?P<y>(?:19|20)\d\d|['’]?\d\d)(?![\d])"),
    ("half", rf"(?P<h>first|second)\s+half\s+of\s+(?P<lb>FY)\s*(?P<y>{_Y4})"),
    # quarters
    ("quarter", rf"{_LEAD}(?P<y>{_Y4}|{_SHORT_YEAR}|\d\d(?=\s*년)){_YEAR_WORD}{_TRAIL}\s*(?P<q>[1-4])\s*(?:분기|Q)"
                r"(?![A-Za-z0-9])"),
    ("quarter", rf"{_LEAD}(?P<y>{_Y4})\s*-?\s*Q(?P<q>[1-4])(?![A-Za-z0-9])"),
    ("quarter", rf"Q(?P<q>[1-4])\s*(?:(?P<tb>FY|CY)\s*)?(?P<y>{_Y4}|{_SHORT_YEAR})(?![\d])"),
    ("quarter", rf"(?P<q>[1-4])Q\s*(?:(?P<tb>FY|CY)\s*)?(?P<y>{_Y4}|['’]?\d\d)(?![\d])"),
    # source-style labels kept from the earlier query grammar
    ("label", _MONTH_END),
    ("label", _MONTH_RANGE),
    # annual
    ("year", rf"(?P<lb>{_Q_BASIS})\s*(?:기준\s*)?(?P<y>{_Y4}|\d\d(?![\d]))(?:\s*(?:년도|년|연도))?{_TRAIL}"),
    ("year", rf"(?P<y>{_Y4})(?:\s*(?:년도|년|연도){_TRAIL}|\s*(?P<tb2>{_Q_BASIS})(?:\s*기준)?)"),
]
_QUESTION_PATTERNS = [(kind, re.compile(r"(?<![\w'’])(?:" + form + r")(?![A-Za-z0-9])", re.I))
                      for kind, form in _QUESTION_FORMS]
_PARTIAL_AFTER = re.compile(r"\s*(?:\d{1,2}\s*(?:[~～–-]\s*\d{1,2}\s*)?(?:월|분기)|[1-4]\s*(?:분기|Q)|상반기|하반기|"
                            r"반기|누적|누계|[~～–/-]|H[12](?![A-Za-z0-9]))", re.I)
_PARTIAL = re.compile(r"(?:\d{1,2}\s*[~～–-]\s*)?\d{1,2}\s*월(?!\s*발표)|"
                      r"(?:[1-4]\s*(?:[~～–·ㆍ,]|와|과|및)\s*)?[1-4]\s*분기(?!\s*(?:발표|보고|실적\s*발표))|"
                      r"상\s*[·ㆍ,/]\s*하\s*반기|상반기|하반기|(?<![A-Za-z])반기|"
                      r"(?<![A-Za-z0-9])(?:[QH][1-4]|[1-4][QH])(?![A-Za-z0-9])", re.I)


def _year(text):
    digits = re.sub(r"\D", "", text)
    return digits if len(digits) == 4 else "20" + digits


def _basis_of(*words):
    bases = {("fiscal" if re.search(r"회계|fiscal|FY", w, re.I) else "calendar") for w in words if w}
    return "conflicting" if len(bases) > 1 else next(iter(bases), None)


def _question_periods(kind, match, text):
    groups = match.groupdict()
    basis = _basis_of(groups.get("lb"), groups.get("lb2"), groups.get("tb"), groups.get("tb2"))
    if kind == "years":
        first, last = int(match["y1"]), int(_year(match["y2"]))
        if not 0 < last - first <= 30:
            return []
        if after := _PARTIAL_AFTER.match(text, match.end()):
            return after.end()  # a range of years with a part of each year: leave the whole phrase unread
        return [Period(str(year), None, basis) for year in range(first, last + 1)]
    if kind in ("months", "ytd", "month"):
        start_year = match["y"]
        first = int(match["m1"]) if kind == "months" else 1 if kind == "ytd" else int(match["m2"])
        period = _month_period(f"{start_year}-{first:02d}", f"{groups.get('y2') or start_year}-{int(match['m2']):02d}")
        return [period] if period else []
    if kind == "halves":
        return [Period(_year(match["y"]), None, basis, half=half) for half in (1, 2)]
    if kind == "half":
        half = 1 if match["h"].casefold() in ("상반기", "h1", "1", "first") else 2
        return [Period(_year(match["y"]), None, basis, half=half)]
    if kind == "quarter":
        return [Period(_year(match["y"]), match["q"], basis)]
    if kind == "label":
        period = parse_period(match[0])
        return [period] if period else []
    if _PARTIAL_AFTER.match(text, match.end()):
        return []  # an annual figure is not a request for a part of the year
    return [Period(_year(match["y"]), None, basis)]


def _question_spans(text):
    found = []
    for order, (kind, pattern) in enumerate(_QUESTION_PATTERNS):
        for match in pattern.finditer(text):
            found.append((match.start(), -(match.end() - match.start()), order, kind, match))
    taken, result = [], []
    for start, _, _, kind, match in sorted(found, key=lambda item: item[:3]):
        end = match.end()
        if any(start < b and a < end for a, b in taken):
            continue
        periods = _question_periods(kind, match, text)
        if isinstance(periods, int):
            taken.append((start, periods))
        elif periods:
            taken.append((start, end))
            result.append((PeriodSpan(start, end, match[0]), kind, periods))
    return result


def query_periods(text, *, annual=False):
    """Explicit periods in a question, in order. Without ``annual`` only quarters are returned."""
    result = []
    for span, kind, periods in _question_spans(text or ""):
        for period in periods:
            if annual or period.quarter:
                result.append((span, period))
    return result


def unresolved_partial_periods(text):
    """Month, quarter or half markers left after the explicit periods are read: never widen these to a year."""
    text = text or ""
    for span, _, _ in reversed(_question_spans(text)):
        text = text[:span.start()] + " " * (span.end() - span.start()) + text[span.end():]
    return [" ".join(match[0].split()) for match in _PARTIAL.finditer(text)]
