"""Documents another company published, for a question about named companies.

A question that names companies, each publishing a visible document, is answered from their own documents
or from documents no listed company published (agencies, research bodies). A document another listed
company published is not cited for it: its numbers and statements belong to that company. Value questions
had this first; the lead decided on 2026-12-06 (A3) that explanatory questions follow it as well, without
changing how a question's contract is classified; a public institution's document (kind "institution" in the
company table) and a third-party research publisher's (kind "research_publisher") keep the earlier rule and
are excluded for value questions only. The evidence list is search output and is not changed
here. A source the question names (a title or "X 자료에서") decides the documents instead, and nothing is
excluded. Only visible documents are considered.
"""

from . import companies, contracts


def resolve(question, rows, labels):
    visible = {row.document_id for row in rows}
    labels = {doc: label for doc, label in labels.items() if doc in visible}
    resolver = companies.Resolver(visible, labels, bodies=lambda: [row.text for row in rows])
    return resolver, resolver.resolve(question), labels


def other_companies(question, rows, labels):
    """Visible documents published by a company the question does not ask about (possibly empty)."""
    resolver, resolution, labels = resolve(question, rows, labels)
    targets = resolution.targets
    if resolution.issue or resolution.sources or not targets:
        return frozenset()
    # A whole title the question names decides the source. Title words alone ("현대자동차 2026년 3분기") decide it
    # only when they belong to a document no asked company published; an asked company's own document does not
    # let a third company in (D2).
    if contracts.named_documents(question, labels) or any(
            resolver.publishers.get(document) not in targets
            for document in contracts.referenced_documents(question, labels)):
        return frozenset()
    published = set(resolver.publishers.values())
    if any(target not in published for target in targets):
        return frozenset()  # a company with no document of its own may be reported in others' documents
    # An institution's document is excluded for value questions only, as before (lead decision 2026-12-06, A3).
    numeric = contracts.numeric_intent(question)
    return frozenset(doc for doc, company in resolver.publishers.items()
                     if company not in targets and (numeric or company not in resolver.institutions))


def unrelated_pages(question, rows, labels):
    """Visible pages of documents another company published that do not name any company the value question asks.

    Used only for context pages of a held answer: such a page is about its own publisher, not the asked company.
    """
    if not contracts.numeric_intent(question):
        return frozenset()
    resolver, resolution, _ = resolve(question, rows, labels)
    asked = [span for span in resolution.spans if span.role == "target"]
    if not asked:
        return frozenset()
    names = {name for span in asked for name in (span.names or {span.text.casefold()})}
    allowed = {span.company for span in asked if span.company} | set(resolution.sources)
    return frozenset(row.evidence_id for row in rows
                     if (publisher := resolver.publishers.get(row.document_id)) is not None
                     and publisher not in allowed
                     and not any(name in (row.text or "").casefold() for name in names))


def absent_subjects(question, rows, labels):
    """Companies an explanatory question asks about that publish no visible document (revision 6).

    Returns (names typed for companies named in no visible page, {company: table names} for companies
    named only in other publishers' visible pages). Both are empty when a title or a source company decides
    the documents, a name is ambiguous, or any asked company has a visible document of its own.
    """
    resolver, resolution, labels = resolve(question, rows, labels)
    if resolution.ambiguous or resolution.sources or contracts.named_documents(question, labels):
        return (), {}
    if any(company in resolver.companies for company in resolution.targets):
        return (), {}
    mentioned = {company: resolver.names_of(company) for company in resolution.targets}
    return resolver.unseen(question), mentioned


def naming_rows(rows, names):
    """Rows whose text names one of the given names as a whole name."""
    patterns = [companies._pattern(name) for name in names]
    return [row for row in rows if any(companies.names_in(pattern, row.text) for pattern in patterns)]


def own_documents(question, rows, labels):
    """Visible documents published by the companies the question asks about."""
    resolver, resolution, _ = resolve(question, rows, labels)
    return frozenset(doc for doc, company in resolver.publishers.items() if company in resolution.targets)


def missing_note(question, rows, labels):
    _, resolution, _ = resolve(question, rows, labels)
    names = ", ".join(resolution.targets)
    return (f"질문한 기업({names})이 발행한 자료에서 질문에 맞는 쪽을 찾지 못했습니다. "
            "다른 기업이 발행한 자료로 대신 인용하지 않았습니다.")


def note(question, rows, labels):
    _, resolution, _ = resolve(question, rows, labels)
    names = ", ".join(resolution.targets)
    return (f"질문한 기업({names})의 자료와 기업이 발행하지 않은 자료만 인용했습니다. "
            "다른 기업이 발행한 자료의 수치·서술은 그 기업의 것이어서 인용하지 않았습니다.")
