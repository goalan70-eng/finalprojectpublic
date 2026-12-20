"""Execution order, repeated evidence and tool results for one reading request."""


def ordered_calls(calls, submits, result, *, last, answer_only):
    # An answer that shares its reply with other calls was written before their results were seen. The first
    # such answer of a request is sent back unjudged and the other calls run. After that, or when no further reply
    # can come, the first answer of the reply is judged before the other calls run — on what had been handed
    # over before this reply — and when it is accepted they are not run at all.
    mixed = bool(submits) and len(calls) > 1
    send_back = mixed and not last and not result.alone_returns
    result.alone_returns += send_back
    order = list(range(len(calls)))
    if mixed and not send_back:
        order = submits[:1] + [index for index in order if index != submits[0]]
    if answer_only:
        order = order[:1]   # the answer only: nothing else of this reply will be seen by the model
    return order, send_back


class ToolHistory:
    """Keep the current question's tool results private. Only external readers have a repeat limit."""

    def __init__(self, shelf, result, model, plan, *, repeat_limit):
        self.shelf = shelf
        self.result = result
        self.model = model
        self.plan = plan
        self.repeat_limit = repeat_limit
        self.external = getattr(model, "external", True) is not False
        self.seen_results: set[tuple[str, str]] = set()
        self.repeats = 0
        self.no_new_evidence_turns = 0
        self.post_return_search_turns = 0

    def _essential(self):
        return self.external and self.plan is not None and getattr(self.plan, "essential_only", False)

    def finish_only(self):
        return self.repeats >= self.repeat_limit or (
            self._essential() and (
                self.no_new_evidence_turns >= 3
                or self.post_return_search_turns >= 3
                or self.result.model_calls >= 7
            )
        )

    def evidence_counts(self):
        return len(self.shelf.read), len(self.shelf.looked)

    def observe(self, reply, texts, answers, *, submits, before):
        """Compare tool outputs independently of invocation IDs, shortening large duplicates in place."""
        if not self.external:
            return
        shelf, result = self.shelf, self.result
        fresh = False
        for index, text in texts.items():
            call_name = reply.calls[index].name
            if not isinstance(text, str):  # images are only served once by Shelf
                fresh = True
            elif (call_name, text) not in self.seen_results:
                self.seen_results.add((call_name, text))
                fresh = True
            elif call_name not in answers:
                result.duplicate_chars_sent += len(text)
                note = f"{shelf.mark} 앞서 전달한 결과와 같습니다. 기존 근거를 사용하거나 다른 쪽을 확인하세요."
                if len(text) > len(note):
                    texts[index] = note
        self.repeats = 0 if fresh else self.repeats + 1
        if self.repeats == self.repeat_limit:
            shelf.notices["repeated_results"] = 1
        if self._essential() and not submits:
            if self.evidence_counts() == before:
                self.no_new_evidence_turns += 1
            else:
                self.no_new_evidence_turns = 0
            if result.returns:
                self.post_return_search_turns += 1
        elif submits:
            self.no_new_evidence_turns = 0

    def messages(self, reply, texts, *, wrap_up, finding, repair_facts):
        """Send results in the original call order even when the answer was judged first."""
        shelf, result = self.shelf, self.result
        for text in texts.values():
            result.chars_sent += len(text) if isinstance(text, str) else sum(len(block.get("text", "")) for block in text)
        results = [{"type": "tool_result", "tool_use_id": reply.calls[index].id, "content": texts[index]}
                   for index in sorted(texts)]
        if wrap_up and results:
            # Long searches on table-heavy questions ran out of replies (3 of 35 answers, 2026-12-07): say so in time.
            # Marked like every program note: an unmarked one reads as document text (round 18 stand-in ignored it).
            note = (f"{shelf.mark} 남은 응답이 {wrap_up}번입니다. 더 찾지 말고 지금까지 읽은 내용으로 submit_answer 하세요"
                    "(값을 확인하지 못했으면 hold, 일부만 확인했으면 partial)." if wrap_up > 1 else
                    f"{shelf.mark} 마지막 응답입니다. 지금 submit_answer 하세요. 이번 답은 점검 후 되돌리지 않고 받습니다.")
            note += " 자료 목록은 submit_documents로 냅니다." if finding else ""
            final = results[-1]
            final["content"] = (f"{final['content']}\n\n{note}" if isinstance(final["content"], str)
                                else [*final["content"], {"type": "text", "text": note}])
            result.chars_sent += len(note) + 2
            shelf.notices["wrap_up"] += 1
        content = reply.content if reply.content is not None else [
            {"type": "tool_use", "id": call.id, "name": call.name, "input": call.input} for call in reply.calls]
        if repair_facts and len(reply.calls) == 1 and getattr(self.model, "compact_evidence", False) is True:
            from . import fact_inputs
            content = fact_inputs.repair_history(content, shelf)
        return [{"role": "assistant", "content": content}, {"role": "user", "content": results}]
