"""Domain Metric Registry: verified definitions and question matching (no values)."""

from functools import lru_cache
import json
from pathlib import Path
import re

from . import regional_sales

REGISTRY = Path(__file__).with_name("metrics.json")
REQUIRED = ("metric_id", "label_ko", "question_terms", "unit", "scale", "entity", "geography", "period_basis",
            "status_by_period", "scenario", "aggregation_basis", "unknowns", "conflicts", "verified_locator", "reader")


@lru_cache(maxsize=1)
def metrics() -> dict[str, dict]:
    data = json.loads(REGISTRY.read_text(encoding="utf-8"))
    result = {}
    for metric in data["metrics"]:
        missing = [key for key in REQUIRED if key not in metric]
        if missing or metric["metric_id"] in result:
            raise ValueError(f"Invalid metric definition: {metric.get('metric_id')} {missing}")
        result[metric["metric_id"]] = metric
    return result


def has(question: str, term: str) -> bool:
    q, t = question.casefold(), term.casefold()
    if re.fullmatch(r"[a-z0-9]{2,5}", t):  # short Latin acronyms need word boundaries (EV, SW, BEV)
        return re.search(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", q) is not None
    return t in q


def any_term(question: str, terms) -> bool:
    return any(has(question, term) for term in terms)


def _occurrences(question: str, term: str):
    q, t = question.casefold(), term.casefold()
    if re.fullmatch(r"[a-z0-9]{2,5}", t):
        return [m.span() for m in re.finditer(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", q)]
    return [m.span() for m in re.finditer(re.escape(t), q)]


def _expanded(terms):
    """A metric word also counts as any name of its group in the draft term table."""
    from . import metric_terms

    return tuple(dict.fromkeys(name for term in terms for name in (term, *metric_terms.question_aliases(term))))


def term_outside_other_names(question: str, terms, spans=()) -> bool:
    """A term counts unless it lies inside a company name that the term does not name (longest name wins).

    A company resolved for this request satisfies a term that is one of its names, however the question
    wrote it (another registered alias of the same company).
    """
    folded = {term.casefold() for term in terms}
    if any(span.names and folded & span.names for span in spans):
        return True
    terms = _expanded(terms)
    if not spans:
        return any_term(question, terms)
    for term in terms:
        for start, end in _occurrences(question, term):
            owner = next((span for span in spans if span.start <= start and end <= span.end), None)
            if owner is None or term.casefold() in owner.names:
                return True
    return False


def match(question: str, spans=()) -> list[dict]:
    """Metrics whose question terms all occur; ``spans`` are company names resolved for this request."""
    if regional_sales.explicit(question):
        return [metrics()[regional_sales.METRIC]]
    found = [m for m in metrics().values()
             if m["metric_id"] != regional_sales.METRIC
             and all(term_outside_other_names(question, group, spans) for group in m["question_terms"])
             and not any_term(question, m.get("exclude_terms", []))]
    sourced = [m for m in found if m.get("source_terms") and term_outside_other_names(question, m["source_terms"], spans)]
    if sourced:  # the question names sources: keep metrics of those sources and source-agnostic ones
        found = [m for m in found if not m.get("source_terms") or m in sourced]
    return found


GEOGRAPHY_TERMS = {
    "United States": ("미국", "United States", "US", "U.S."),
    "European Union": ("유럽연합", "EU", "European Union"),
    "Europe": ("유럽", "Europe"), "Global": ("글로벌", "세계", "Global"),
    "China": ("중국", "China"),
}


def requested_geographies(question: str, metric: dict) -> list[str]:
    wanted = [g for g in metric["geography"] if any_term(question, GEOGRAPHY_TERMS.get(g, (g,)))]
    return wanted or list(metric["geography"])


def requested_years(question: str) -> list[str]:
    """Years the question asks about; titles in 「」/『』 and codes such as AEO2023 or FY2027 are not requests."""
    text = re.sub(r"「[^」]*」|『[^』]*』", " ", question)
    return sorted(set(re.findall(r"(?<![\w-])(20\d\d)(?![\d])", text)))
