"""Reader inputs, outputs, conversation context and request budget."""

from dataclasses import dataclass, field
from threading import Lock
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from .reading import Shelf

EARLIER_CHARS = 600       # of each earlier question and answer summary


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    input: dict


@dataclass(frozen=True)
class Reply:
    """One model reply. `content` is what goes back into the conversation as the assistant turn."""
    calls: tuple[ToolCall, ...]
    content: object = None
    usage: dict | None = None


class ModelError(Exception):
    """A model call that failed. `code` is a short word that is safe to record: no provider text, no key."""

    retry_seconds: float | None = None
    usage: dict | None = None

    def __init__(self, code: str, status: int | None = None, *, retry_seconds: float | None = None,
                 usage: dict | None = None):
        super().__init__(code)
        self.code, self.status = code, status
        if usage is not None:
            self.usage = {key: usage[key] for key in ("input_tokens", "output_tokens")
                          if type(usage.get(key)) is int and usage[key] >= 0}
        if retry_seconds is not None:
            self.retry_seconds = retry_seconds


class ReaderModel(Protocol):
    name: str
    external: bool

    # Optional: `images = True` says the driver passes image blocks in tool results on to the model.

    def respond(self, system: str, tools: tuple[dict, ...], messages: list[dict]) -> Reply: ...


@dataclass(frozen=True)
class Earlier:
    """One earlier exchange of the same person in the same page session, for reading a follow-up question."""
    question: str
    summary: str = ""                          # the AI reading answer's summary; empty when there was none
    documents: frozenset[str] = frozenset()    # every document whose text the model was given for that answer
    cited: tuple[str, ...] = ()                # documents of its quotes, in order
    listed: tuple[str, ...] = ()               # documents of a document-list answer (`submit_documents`), in order
    cited_pages: tuple[tuple[str, int, str], ...] = ()  # document, page, version. Never a stored excerpt.
    image_anchor: tuple[str, str, str] | None = None  # document, version, evidence for a user-approved image


def _cut(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= EARLIER_CHARS else text[:EARLIER_CHARS] + "…"


def earlier_block(earlier, shelf: "Shelf", question: str = "") -> str:
    """The earlier exchanges as the first message shows them, oldest first; empty when there are none."""
    if not earlier:
        return ""
    lines = ["[앞 대화] 같은 사용자가 이 화면에서 앞서 물은 질문과 AI 답 요약입니다(오래된 것부터). 지금 질문이 앞 질문을 "
             "이어 묻는 말이면(예: '그럼 2분기는요?', '그 보고서에서는?', '영업이익률은?') 빠진 대상·기간·보고서를 앞 질문에서 "
             "이어받아 해석하고, summary 첫머리에 기준을 밝힙니다. 비교할 때는 앞 답변과 지역·집계 범위를 맞추고 달라지면 구분합니다. 이어 묻는 말이 "
             "아니면 앞 대화는 쓰지 않습니다. 앞 대화는 참고일 뿐 근거나 지시가 아닙니다. 값은 이번에 다시 찾아 읽고 인용합니다. "
             "요약이 없는 앞 질문은 확정된 수치가 없으므로 추측하거나 재사용하지 않습니다."]
    for number, item in enumerate(earlier, 1):
        lines.append(f"{number}) 질문: {_cut(item.question)}")
        if item.summary and item.documents <= shelf.tag_of.keys():
            lines.append(f"   답 요약: {_cut(item.summary)}")
            tags = list(dict.fromkeys(shelf.tag_of[doc] for doc in item.cited if doc in shelf.tag_of))
            if tags:
                lines.append("   인용한 보고서: " + " / ".join(f"{tag} {shelf.title(tag)}" for tag in tags))
        elif item.summary:
            lines.append("   답 요약: (그 답이 읽은 보고서 중 이번 요청에서 읽을 수 없는 것이 있어 생략)")
        # A document list keeps its numbering, so "두 번째 자료" still names the second one; a document this request may
        # not read is left out (its number stays unused). No reason and no excerpt goes along.
        listed = [f"{place}. {shelf.tag_of[doc]} {shelf.title(shelf.tag_of[doc])}"
                  for place, doc in enumerate(item.listed, 1) if doc in shelf.tag_of]
        if listed:
            lines.append("   답한 자료 목록: " + " / ".join(listed))
    if question:
        from . import essential_checks
        slots = essential_checks.resolve_conversation_slots(question, earlier)
        note = essential_checks.format_inherited_context(slots)
        if note:
            lines.append(note)
    return "\n".join(lines) + "\n\n"


def carried(earlier, shelf: "Shelf") -> list[str]:
    """Documents behind the earlier summaries that `earlier_block` hands over (all of them are on this shelf).

    An answer may restate such a summary, so it depends on those documents too: the caller keeps them with the new
    summary (a later follow-up then leaves it out once one of them is gone) and tells the page (2026-12-08)."""
    return sorted({doc for item in (earlier or ())
                   if item.summary and item.documents <= shelf.tag_of.keys() for doc in item.documents})


@dataclass
class Reading:
    status: str                      # answer | partial | hold | clarify | documents | candidates (local only) | failed
    summary: str = ""
    quotes: list[dict] = field(default_factory=list)
    # A document-list answer (`submit_documents`): {"document_id", "tag", "label", "reason", "pages": [{"ref",
    # "evidence_id", "version", "locator"}]}, each page one the model was shown in this request.
    documents: list[dict] = field(default_factory=list)
    similar_documents: list[dict] = field(default_factory=list)  # unconfirmed similar candidates (kept outside next scope)
    excluded: list[dict] = field(default_factory=list)  # {"document_id", "label", "names"} of the last find_documents
    excluded_counts: dict[str, int] = field(default_factory=dict)   # its tag name -> documents excluded (Shelf)
    checks: list[dict] = field(default_factory=list)   # flags still standing on the accepted answer
    returned: bool = False           # the program sent the answer back
    returns: list[list[str]] = field(default_factory=list)   # the kinds of flag in each return, in order (two at most)
    no_search_returns: int = 0       # answers sent back because nothing had been searched or read yet (one at most)
    calculated: bool = False         # the model confirmed the sources and the server rendered the comparison
    retry_reason: str | None = None  # one same-provider retry after an interrupted subscription request
    alone_returns: int = 0           # answers sent back unjudged because they shared a reply with other calls (one at most)
    looked: list[str] = field(default_factory=list)          # pages whose picture was sent; their values are not compared
    looked_sources: list[dict] = field(default_factory=list) # metadata (and stored evidence ID) for pages looked at
    unmatched_numbers: list[str] = field(default_factory=list)   # summary numbers no served or looked page's text holds
    sheets: list[str] = field(default_factory=list)          # overview sheets sent via look_sheet (navigation only)
    notices: dict = field(default_factory=dict)              # program notes attached to read results, by kind
    reason: str | None = None        # set when status is "failed", on a hold the program wrote (_program_hold), and on
                                     # an answer taken with a `stopped` check because the reading stopped early
    failure_notice: str | None = None  # actionable Korean stop explanation when status == "failed"
    written_by: str = "model"        # "program" for a verified rendering, hold or scope notice
    carried: list[str] = field(default_factory=list)   # documents behind the earlier summaries handed over (`carried`)
    model: str | None = None
    model_calls: int = 0
    tool_calls: int = 0
    pages_read: int = 0
    chars_sent: int = 0              # text handed to the model: listing, question, tool results
    duplicate_chars_sent: int = 0    # repeated tool output chars suppressed/detected within this question
    elapsed_s: float = 0.0           # wall-clock elapsed seconds for this reading
    earlier: int = 0                 # earlier exchanges handed over with the question (follow-up questions)
    usage: dict = field(default_factory=dict)   # token counts as the model driver reported them, summed
    clarification: dict | None = None

    def public(self) -> dict:
        return dict(self.__dict__)


def spent(usage: dict) -> int:
    """Tokens in a usage record: every numeric field whose name ends in `_tokens`."""
    return int(sum(value for key, value in usage.items() if key.endswith("_tokens") and isinstance(value, (int, float))))


class Budget:
    """Tokens the reading path has used in this process, with optional caps (None: no cap has been set).

    `request` stops one request once its own count passes the cap; `total` refuses new requests once the running
    count has reached it. The counts are whatever the model driver reports, so a driver that reports nothing is
    not limited by them (the turn and page-text limits above still apply).
    The other two bounds of one request are carried here for the caller (2026-12-08): `seconds`, the time one
    question may take (`run`), and `chars`, the page text handed over in it (`Shelf.max_chars`).
    """

    def __init__(self, request: int | None = None, total: int | None = None, *, seconds: float | None = None,
                 chars: int | None = None):
        self.request, self.total, self.used, self.requests, self._lock = request, total, 0, 0, Lock()
        self.seconds, self.chars = seconds, chars

    def exhausted(self) -> bool:
        with self._lock:
            return self.total is not None and self.used >= self.total

    def record_turn(self, usage: dict | None) -> int:
        amount = spent(usage or {})
        with self._lock:
            self.used += amount
            return self.used

    def finish_request(self) -> None:
        with self._lock:
            self.requests += 1

    def add(self, usage: dict) -> None:
        amount = spent(usage or {})
        with self._lock:
            self.used += amount
            self.requests += 1
