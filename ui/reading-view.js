import { copyAction, el, locationLabel } from "./dom.js";
import { amountView, formatAnswerAmounts } from "./amount-format.js";

// ---- AI reading answer ---------------------------------------------------------
// The summary may regroup large amounts. Quotes carry the program's comparison with the stored text, and each quote
// from a page handed over in the request opens that page through the citation endpoint (access is checked again).

export const READING_STATUS = { answer: "답", partial: "일부만 답", hold: "자료에서 확인하지 못함", clarify: "질문 확인 필요",
  documents: "자료 추천", candidates: "관련 자료", failed: "답을 만들지 못함" };
// Why a reading failed, for the reasons a person can act on; any other code is shown as is.
// The provider's own words about a failed call go to the operator's console only (reading.py); the page gets a code.
export const READING_FAILURE = { token_budget_exhausted: "AI 사용량 상한에 도달했습니다.", token_limit: "한 질문의 AI 사용량 한도를 넘었습니다.",
  model_timeout: "모델 응답 시간이 초과되었습니다. 문서 수를 줄여 다시 질문해 보세요.",
  model_subscription: "서버의 로그인 상태를 확인하세요.",
  model_busy: "다른 AI 요청을 처리하고 있습니다. 잠시 후 다시 질문하세요.",
  model_invalid_response: "답변 형식을 확인할 수 없습니다. 다시 질문하세요.",
  no_progress: "새 근거 없이 같은 결과가 반복되어 읽기를 중단했습니다. 문서나 질문 범위를 좁혀 다시 시도해 주세요.",
  time_limit: "한 질문에 쓸 수 있는 시간이 지났습니다. 문서 범위를 줄이거나 확인한 원문을 열어 다시 시도해 주세요.", cancelled: "요청이 취소되었습니다.",
  model_connection_failed: "AI 모델 서버에 연결하지 못했습니다.", model_key_rejected: "AI 모델 키가 거부되었습니다. 운영자에게 알려 주세요.",
  model_forbidden: "이 키로는 이 AI 모델을 쓸 수 없습니다. 운영자에게 알려 주세요.",
  model_rate_limited: "AI 모델 서버가 요청을 잠시 제한했습니다. 조금 뒤 다시 물어 주세요.",
  model_quota_exhausted: "AI 서비스 사용 한도가 다 찼습니다. 운영자에게 알려 주세요.",
  model_bad_request: "AI 서비스가 요청을 받아들이지 않았습니다. 운영자에게 알려 주세요.",
  model_not_found: "설정된 AI 모델을 찾지 못했습니다. 운영자에게 알려 주세요.",
  model_request_too_large: "보낸 내용이 너무 길어 AI 서비스가 받지 않았습니다.",
  model_provider_error: "AI 서비스 쪽에 문제가 있었습니다. 조금 뒤 다시 물어 주세요.",
  model_http_error: "AI 서비스가 알 수 없는 응답을 보냈습니다.", model_unreadable_reply: "AI의 응답을 읽지 못했습니다.",
  model_empty_reply: "AI가 빈 응답을 보냈습니다.", model_refused: "AI가 이 요청에 답하기를 거절했습니다.",
  model_output_cut: "AI의 답이 길이 제한에 걸려 중간에 끊겼습니다.",
  model_malformed_call: "AI가 도구를 잘못된 형식으로 불러 답을 받지 못했습니다.",
  model_driver_fault: "AI 연결 프로그램에 오류가 있었습니다. 운영자에게 알려 주세요.",
  no_answer_submitted: "AI가 답을 제출하지 않았습니다.",
  // HTML version (html/engine.js) without a key: only the recorded example questions have an AI answer.
  not_recorded: "미리 받아 둔 예시 질문이 아닙니다. 새 질문은 소개 06장 ‘AI 연결’에서 AI 회사 키를 넣은 뒤 물으세요." };
export function quoteWarning(item) {
  if (item.match === "exact" || item.match === "spacing") return "";
  return item.match === "not_read" ? "이번 요청에서 읽지 않은 쪽" : "저장된 원문에서 찾지 못함";
}

function passageParts(context, fallback) {
  if (!context?.focus || ![context.before, context.focus, context.after].every(value => typeof value === "string")) {
    return ["", fallback, ""];
  }
  return [context.before, context.focus, context.after];
}

// Merge only verified, overlapping ranges of the same citation. Keep the original
// items for access checks, and retain the first-ranked excerpt as the viewer target.
export function groupPassages(items) {
  const groups = new Map();
  const output = [];
  items.forEach((item, rank) => {
    const start = item.context_start;
    if (!Number.isSafeInteger(start) || start < 0 || !item.context?.focus || !item.evidence_id
        || !item.citation_url || !item.version || (!item.excerpt && quoteWarning(item))) {
      output.push({ rank, item });
      return;
    }
    const key = JSON.stringify([item.document_id, item.version, item.evidence_id, item.citation_url, item.locator]);
    if (!groups.has(key)) groups.set(key, []);
    const [before, focus, after] = passageParts(item.context, item.excerpt || item.text);
    const left = [...before].length;
    const right = left + [...focus].length;
    // The server's offsets count Unicode code points, including non-BMP characters.
    const chars = [...(before + focus + after)].map((text, i) => ({ text, highlight: i >= left && i < right }));
    groups.get(key).push({ rank, start, item, chars });
  });
  for (const ranges of groups.values()) {
    let current;
    for (const range of ranges.sort((a, b) => a.start - b.start)) {
      const offset = current ? range.start - current.start : 0;
      if (!current || offset >= current.chars.length ||
          range.chars.some((c, i) => current.chars[i + offset] && current.chars[i + offset].text !== c.text)) {
        output.push(range);
        current = range;
        continue;
      }
      range.chars.forEach((c, i) => {
        const prior = current.chars[i + offset];
        if (!prior) current.chars.push(c);
        else if (c.highlight) prior.highlight = true;
      });
      if (range.rank < current.rank) {
        current.rank = range.rank;
        current.item = range.item;
      }
      current.merged = true;
    }
  }
  return output.sort((a, b) => a.rank - b.rank).map(({ item, merged, chars }) => {
    if (!merged) return item;
    const segments = [];
    for (const { text, highlight } of chars) {
      if (segments.at(-1)?.highlight === highlight) segments.at(-1).text += text;
      else segments.push({ text, highlight });
    }
    return { ...item, segments };
  });
}

export function passageText(item, fallback) {
  return item.segments ? item.segments.map(segment => segment.text).join("")
    : passageParts(item.context, fallback).join("");
}

export function passageNodes(item, fallback) {
  const mark = text => el("mark", { class: "passage-focus" }, text);
  if (item.segments) return item.segments.map(segment => segment.highlight ? mark(segment.text) : segment.text);
  const [before, focus, after] = passageParts(item.context, fallback);
  return [before, mark(focus), after];
}

export function extraLookedSources(quotes, lookedSources) {
  return (lookedSources || []).filter(source => !quotes.some(quote => quote.citation_url
    && quote.document_id === source.document_id && quote.locator?.number === source.locator?.number));
}

export function readingStatus(state) {
  if (state === "answer" || state === "failed") return null;
  return el("p", { class: "note reading-status" }, READING_STATUS[state] || state);
}

// Text citations always include their passage. Image-only references open in the original viewer.
export function passageCopy(item, title, where, text) {
  return copyAction("copy-passage", "발췌문 복사", () =>
    passageText(item, text) + "\n— " + title + ", " + where);
}

export function setupReadingView({ titleOf, openReadingQuote, opens, openEvidence }) {
  function readingEvidence(quotes, extraLooked) {
    const passages = groupPassages(quotes);
    const count = passages.length + extraLooked.length;
    if (!count) return null;
    const unchecked = passages.filter(item => quoteWarning(item)).length;
    const label = [
      passages.length > unchecked && `원문 인용 ${passages.length - unchecked}건`,
      unchecked && `확인 필요 ${unchecked}건`,
      extraLooked.length && `추가 열람 ${extraLooked.length}건`,
    ].filter(Boolean).join(" · ");
    const toggle = passages.some(item => item.text && !quoteWarning(item)) ? el("button", {
      type: "button", class: "link show-quotations", "aria-expanded": "false",
      onclick: event => {
        const button = event.currentTarget;
        const open = button.getAttribute("aria-expanded") !== "true";
        button.setAttribute("aria-expanded", String(open));
        button.textContent = open ? "인용문 접기" : "인용문 펼치기";
      },
    }, "인용문 펼치기") : null;
    return el("div", { class: "reading-sources" },
      el("p", { class: "reading-counts" }, label), toggle,
      el("ol", { class: "reading-evidence reading-quotes", "aria-label": label },
        ...passages.map((quote, i) => readingSourceLine(quote, i + 1)),
        ...extraLooked.map((source, i) => readingSourceLine(source, passages.length + i + 1, true))));
  }

  function readingSourceLine(item, index, looked = false) {
    const where = item.locator ? locationLabel(item.locator) : item.ref;
    const title = item.label || titleOf(item) || item.ref;
    const warning = looked ? "" : quoteWarning(item);
    return el("li", { "data-document": item.document_id || "" },
      el("div", { class: "reading-source-row" },
        el("span", { class: "source-number" }, String(index)),
        el("span", { class: "location" }, looked ? el("small", { class: "looked-source" }, "열람") : null,
          el("strong", {}, title), " · ", el("span", {}, where),
          warning ? el("span", { class: "source-check error" }, warning)
            : !looked && item.text ? el("small", { class: "citation-match" },
              item.match === "spacing" ? "공백을 제외하고 원문과 일치" : "원문과 일치") : null),
        el("span", { class: "source-tools" },
          !looked && !warning && item.text ? passageCopy(item, title, where, item.text) : null,
          item.citation_url ? opens(el("button", { type: "button", class: "link open-source", "aria-controls": "viewer-panel",
            "aria-label": `${title} ${where} 원문 보기`, onclick: () => openReadingQuote(item) }, "원문 보기"), item) : null)),
      !looked && item.text ? el("blockquote", { class: "prewrap" },
        ...(warning ? [item.text] : passageNodes(item, item.text))) : null);
  }

  function renderVisualReadResult(vr, source) {
    if (vr.mode === "capture_summary") {
      return el("div", { class: "visual-read-result capture-summary-result", "data-mode": vr.mode },
        el("h3", {}, vr.summary ? "핵심 요약" : "이미지 확인 필요",
          vr.summary ? el("span", { class: "vr-badge interpretation" }, "AI 요약") : null),
        vr.summary ? amountView(() => el("p", {}, formatAnswerAmounts(vr.summary))) : null,
        vr.uncertainty ? amountView(() => el("p", { class: "note" }, formatAnswerAmounts(vr.uncertainty))) : null,
        source?.citation_url ? el("div", { class: "row", "data-document": source.document_id },
          el("span", { class: "note" }, source.label || titleOf(source), " · ", locationLabel(source.locator)),
          opens(el("button", { type: "button", class: "link open-source",
            "aria-controls": "viewer-panel", onclick: () => openEvidence(source) }, "해당 위치로 이동"), source)) : null);
    }
    const parts = [];
    if (vr.automatic && Number.isInteger(vr.page) && vr.page > 0) {
      parts.push(el("p", { class: "note" }, `그래프를 읽기 위해 PDF ${vr.page}쪽을 자동으로 선택했습니다.`));
    }
    const observations = vr.observations || [];
    let unreadable = null;
    if (observations.length) {
      const table = el("div", { class: "visual-read-table-wrap" },
        el("table", { class: "visual-read-table" },
          el("thead", {}, el("tr", {},
            el("th", {}, "항목"), el("th", {}, "값 · 상태"), el("th", {}, "근거와 처리"))),
          el("tbody", {}, ...observations.map(obs => {
            const norm = (s) => String(s || "").trim().toLowerCase().replace(/\s+/g, "");
            const subj = String(obs.subject || "").trim();
            const field = String(obs.field || "").trim();
            const series = String(obs.series || "").trim();
            const period = String(obs.period || "").trim();
            const showSubj = subj
              && !["전체", "total", "all", "overall"].includes(norm(subj))
              && !norm(field).includes(norm(subj))
              && !norm(series).includes(norm(subj));
            const showPeriod = period && !norm(field).includes(norm(period));
            const heading = [
              showSubj ? subj : "",
              showPeriod ? period : "",
              field,
              series && norm(series) !== norm(field) ? `(${series})` : "",
            ].filter(Boolean).join(" ");
            const valText = obs.value_text !== null && obs.value_text !== undefined
              ? obs.value_text + (obs.unit && !String(obs.value_text).includes(obs.unit) ? ` ${obs.unit}` : "")
              : "판독 불가";
            const badge = el("span", { class: `vr-badge ${obs.verification_status || "ai_unverified"}` },
              obs.verification_label || "확인 필요");
            const openBtn = obs.citation_url ? opens(el("button", {
              type: "button", class: "link open-source", "aria-controls": "viewer-panel",
              onclick: () => openEvidence(obs),
            }, obs.citation_label || (obs.geometry_stale ? "원문 쪽만 확인 가능" : "원문 보기")), obs) : null;
            const nativeBtn = obs.native_citation_url && obs.native_citation_url !== obs.citation_url
              ? opens(el("button", {
                type: "button", class: "link open-source", "aria-controls": "viewer-panel",
                onclick: () => openEvidence({ ...obs, citation_url: obs.native_citation_url }),
              }, "대조 표·본문 보기"), { ...obs, citation_url: obs.native_citation_url }) : null;
            return el("tr", { "data-document": obs.document_id || "" },
              el("td", {}, el("strong", {}, heading || "항목"),
                obs.label ? el("div", { class: "note" }, obs.label) : null),
              el("td", {}, el("div", {}, amountView(() => el("strong", {}, formatAnswerAmounts(valText))), " ", badge)),
              el("td", {},
                obs.verification_note ? el("div", {}, obs.verification_note) : null,
                el("div", { class: "row" }, openBtn, nativeBtn)));
          }))));
      if (vr.automatic && observations.length > 1 && observations.every(item =>
        item.verification_status === "unreadable" && item.value_text == null && !item.geometry_stale)) {
        unreadable = el("details", { class: "answer-gaps" },
          el("summary", {}, "정확한 값을 읽지 못한 항목 " + observations.length + "건"), table);
      } else {
        parts.push(table);
      }
    }
    const calculations = vr.calculations || [];
    if (calculations.length) {
      parts.push(el("div", { class: "visual-read-block" },
        el("h3", {}, "원문 확인값 기준 계산"),
        el("ul", {}, ...calculations.map(calc => el("li", {},
          amountView(() => el("strong", {}, `${calc.metric}: ${formatAnswerAmounts(calc.summary)}`)),
          ` (${calc.from_label} → ${calc.to_label})`,
          calc.note ? el("div", { class: "note" }, calc.note) : null)))));
    }
    const refusals = vr.calculation_refusals || [];
    if (refusals.length) {
      parts.push(el("div", { class: "visual-read-block" },
        el("h3", {}, "계산 보류"),
        el("ul", {}, ...refusals.map(ref => el("li", {}, el("strong", {}, `${ref.metric}: `), ref.reason)))));
    }
    const interpretations = vr.interpretations || [];
    if (interpretations.length) {
      parts.push(el("div", { class: "visual-read-block" },
        el("h3", {}, el("span", { class: "vr-badge interpretation" }, "AI 해석"), " (원문 사실과 분리 표시)"),
        el("ul", {}, ...interpretations.map(item => el("li", {}, amountView(() => el("span", {}, formatAnswerAmounts(item.text))), " ",
          ...(item.citations || []).map(cite => opens(el("button", {
            type: "button", class: "link open-source", "aria-controls": "viewer-panel",
            onclick: () => openEvidence(cite),
          }, cite.citation_label || (cite.geometry_stale ? "원문 쪽만 확인 가능" : "원문 보기")), cite)))))));
    }
    const missing = vr.missing || [];
    if (unreadable) parts.push(unreadable);
    if (missing.length) {
      parts.push(el("div", { class: "visual-read-block" },
        el("h3", {}, "확인하지 못한 항목"),
        el("ul", {}, ...missing.map(m => el("li", {}, el("strong", {}, `${m.item}: `), m.reason)))));
    }
    return el("div", { class: "visual-read-result", "data-mode": vr.mode || "scoped_pdf_page" }, ...parts);
  }

  return { readingEvidence, renderVisualReadResult };
}
