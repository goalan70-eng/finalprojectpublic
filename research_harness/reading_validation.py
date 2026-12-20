"""Validate a submitted answer before it can be published or used in a later turn."""
from . import answer_evidence, essential_checks, reading_tables
from .reading_arithmetic import numeric_flags, reversed_pair
from .reading_numbers import period_flags, unit_flags
from .reading_quotes import checked_quote


def _claim_flags(question, output, page_text, slots, direct, plan):
    summary, quotes = output["summary"], output["quotes"]
    flags = essential_checks.entity_flags(question, summary, quotes, page_text=page_text, slots=slots)
    flags += essential_checks.period_mismatch_flags(question, summary, quotes, page_text, slots=slots)
    flags += essential_checks.number_integrity_flags(summary, quotes, page_text, question=question)
    flags += essential_checks.source_value_flags(question, summary, quotes, slots=slots, direct=direct,
                                                 issue=getattr(plan, "requested_issue", ""))
    return flags


def _draft_flags(question, output, shelf, plan, page_text, slots, direct):
    unit_quotes = output["quotes"] or [
        {"ref": ref, "text": ""} for ref in shelf.looked.values()]
    flags = unit_flags(output["summary"], unit_quotes, page_text)
    flags += period_flags(output["summary"], output["quotes"], page_text, also=[question] + [
        shelf.title(where[0]) for quote in output["quotes"] if (where := shelf.span(quote["ref"])) is not None])
    # Essential 6-rule + multi-turn scope/integrity guards on free-text summaries (F1, F7)
    if output["summary"] and output["status"] in ("answer", "partial"):
        if not direct:
            flags += _claim_flags(question, output, page_text, slots, direct, plan)
        flags += essential_checks.basis_flags(
            question, output["summary"], output["quotes"], page_text, slots=slots
        )
        flags += essential_checks.direction_flags(output["summary"], output["quotes"])
        flags += essential_checks.comparison_scope_flags(
            question, output["summary"], output["quotes"], page_text, slots=slots
        )
        flags += essential_checks.table_column_arithmetic_flags(
            question, output["summary"], output["quotes"], page_text, slots=slots
        )
    return flags


def validate_submission(question, output, shelf, plan, *, page_text, slots, final, preserved, digest):
    """Always verify access and citations. Only the free-text Luna path delegates interpretation."""
    direct = bool(getattr(plan, "essential_only", False) and not output.get("facts"))
    assisted = direct and getattr(plan, "luna_assist", False)
    if direct and output["status"] == "clarify":
        # The server supplies the choices. Do not validate or retry a speculative answer.
        from . import clarifications
        plan.prompt = clarifications.direct_prompt(plan, shelf)
        output.update(summary=plan.prompt.text, quotes=[], program_summary=True)
        return []
    if assisted and shelf.quote_rows:
        output["quotes"] = [reading_tables.expand(shelf, q) for q in output["quotes"]]
    output["quotes"] = [dict(quote, ref=shelf.quote_ref(quote["ref"], quote["text"])) for quote in output["quotes"]]
    if assisted:
        output["quotes"] = [reading_tables.labeled_value(shelf, q, question) for q in output["quotes"]]
    flags = [] if assisted else _draft_flags(question, output, shelf, plan, page_text, slots, direct)
    answering = output["summary"] and output["status"] in ("answer", "partial")
    if answering:
        flags += essential_checks.invalid_source_flags(
            question, output["summary"], output["quotes"], page_text, shelf,
            allow_structured_revision=bool(plan and plan.review), explicit_withdrawal_only=assisted,
        )
    flags += shelf.source_flags(output)
    if plan is not None:
        checked = [checked_quote(shelf, q, output["summary"],
                                 essential_only=getattr(plan, "essential_only", False) and not assisted)
                   for q in output["quotes"]]
        flags += plan.validate(shelf, output, checked, prior_flags=flags,
                               final_submission=final,
                               preserved=preserved)
        if assisted:
            if answering and not flags:
                flags += essential_checks.assisted_scope_flags(question, output, shelf, slots)
                flags += numeric_flags(question, output["summary"], output["quotes"])
                if not flags and output["quotes"] and (facts := reversed_pair(output["summary"], question)):
                    # Keep the measurements intact. Neither the program nor another
                    # model turn should decide the comparison in place of the reader.
                    output.update(status="partial", summary=facts)
                    flags.append(dict(kind="comparison_order", ref="",
                                      note="수치와 결론이 맞지 않아 두 값만 남겼습니다. 원문에서 비교해 주세요."))
        elif direct and answering:
            # Only retained quotes may establish a company, reporting period or amount.
            flags += _claim_flags(question, output, page_text, slots, direct, plan)
    elif not flags and not digest:
        checked = [checked_quote(shelf, q, output["summary"]) for q in output["quotes"]]
        flags += answer_evidence.direct(shelf, question, output, checked)
        output["claim_rejected"] = bool(flags)
    elif not digest and any(f.get("kind") == "direction" for f in flags):
        output["claim_rejected"] = True
    return flags
