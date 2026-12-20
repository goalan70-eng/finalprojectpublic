import { auditTopics } from "./api.js";
import { el } from "./dom.js";

// Topic names typed by a person: split at commas, trimmed, each once.
export function topicNames(text) {
  return [...new Set(String(text || "").split(/[,，]/).map(name => name.trim()).filter(Boolean))];
}

export function topicAuditPanel(doc, names, isCurrent, { connection, model }) {
  const context = el("input", { type: "text", maxlength: "160", autocomplete: "off",
    placeholder: "예: 원료의약품(API) 순도 분석", "aria-label": "태그 검수 문맥 (선택)" });
  const output = el("div", { role: "status", class: "note" });
  const button = el("button", { type: "button", class: "secondary" }, "검수할 내용 확인");
  let generation = 0;
  function reset() {
    generation++;
    output.replaceChildren();
    button.disabled = !topicNames(names.value).length || topicNames(names.value).length > 6;
  }
  names.addEventListener("input", reset);
  context.addEventListener("input", reset);
  reset();
  button.addEventListener("click", async () => {
    const request = ++generation;
    const current = () => request === generation && isCurrent() && output.isConnected;
    const body = { names: topicNames(names.value), context: context.value.trim() };
    const failed = error => {
      if (!current()) return;
      button.disabled = false;
      output.textContent = ({
        public_only: "직접 등록한 문서 중 외부 전송이 허용된 문서만 검수할 수 있습니다.",
        audit_changed: "AI 연결이나 문서가 변경됐습니다. 태그 관리를 다시 열어 전송할 내용을 확인하세요.",
        audit_budget: "태그 검토 한도에 도달했습니다.",
      })[error.code] || "검수하지 못했습니다. 입력을 확인하거나 검수 없이 저장할 수 있습니다.";
    };
    button.disabled = true;
    output.textContent = "비교할 태그를 찾고 있습니다.";
    try {
      const initial = await auditTopics(doc.id, body);
      if (!current()) return;
      if (initial.connection !== connection) return failed({ code: "audit_changed" });
      let { rows, revision } = initial;
      let stage = initial.weak?.length ? "combined" : "review";
      let extraTokens = 0;
      const send = el("button", { type: "button", class: "secondary" },
        stage === "combined" ? "표시한 내용으로 풀이와 검수 한 번에 요청" : "표시한 내용만 AI로 전송해 검수");
      let expand;
      const show = () => {
        output.replaceChildren(el("p", {}, model + "에 아래 내용만 전송합니다. API 사용료가 발생할 수 있습니다."),
          el("p", {}, "문맥 · " + (body.context || "없음")),
          ...rows.map(row => el("p", {}, row.candidate + (row.hint ? " (로컬 풀이 후보 · " + row.hint + ")" : "") +
            (row.expansion?.length ? " (AI 풀이 후보 · " + row.expansion.join(" / ") + ")" : "") +
            " ↔ " + (row.existing.join(", ") || "비교 대상 없음"))), send);
      };
      show();
      button.disabled = false;
      if (initial.weak?.length) {
        expand = el("button", { type: "button", class: "secondary" }, "약어와 문맥만 먼저 보내 후보 다시 찾기");
        const targets = initial.weak.map(i => rows[i].candidate).join(", ");
        output.append(el("p", {}, "비교 후보가 불확실한 약어 · " + targets +
          ". 한 번에 요청하면 풀이로 다시 찾은 이름은 기기에서만 대조합니다. " +
          "새 후보까지 AI로 검수하려면 먼저 다시 찾은 뒤 목록을 확인하세요. 최대 두 번 호출합니다."), expand);
        expand.addEventListener("click", async () => {
          if (!current()) return;
          button.disabled = send.disabled = expand.disabled = true;
          expand.textContent = "약어를 풀어 다시 찾는 중…";
          try {
            const next = await auditTopics(doc.id, { ...body, revision, stage: "expand", consent: true });
            if (!current()) return;
            ({ rows, revision } = next);
            stage = "expanded";
            send.textContent = "표시한 내용만 AI로 전송해 검수";
            extraTokens = (next.usage.input_tokens || 0) + (next.usage.output_tokens || 0);
            show();
            output.prepend(el("p", {}, "다시 찾은 비교 목록을 확인하세요. " +
              (next.cached ? "저장된 풀이 사용" : extraTokens ? "약어 풀이에 " + extraTokens.toLocaleString() + "토큰 사용" : "")));
            send.disabled = button.disabled = false;
          } catch (error) { failed(error); }
        });
      }
      send.addEventListener("click", async () => {
        if (!current()) return;
        send.disabled = button.disabled = true;
        if (expand) expand.disabled = true;
        send.textContent = "검수 중…";
        try {
          const result = await auditTopics(doc.id, { ...body, revision, stage, consent: true });
          const { reviews, cached, usage, rows: checked, pending } = result;
          if (!current()) return;
          const wording = { GOOD: "표현 적절", FRAGMENT: "문장이 끊겼거나 조사가 남아 있습니다",
            GENERIC: "더 구체적인 주제어가 필요합니다", NOISY: "불필요한 기호를 확인하세요",
            AMBIGUOUS: "뜻을 구분할 문맥이 필요합니다" };
          const meaning = { RELATED: "관련 개념이지만 구분 권장", DISTINCT: "비교 목록에서 중복 없음",
            UNSURE: "중복 여부 판단 보류" };
          output.replaceChildren(...reviews.map(({ id, same, relation, expression }) => {
            const row = checked?.[id] || rows[id];
            const local = same >= 0 && !rows[id].existing.includes(row.existing[same]);
            const base = expression === "FRAGMENT" && same < 0 &&
              row.existing.find(name => row.candidate === name + "을" || row.candidate === name + "를");
            const match = base ? "조사를 빼면 일치하는 기존 태그 · " + base :
              same >= 0 ? (local ? "풀이와 일치하는 기존 태그 「" : "중복 후보 「") + row.existing[same] + "」" :
              row.existing.length ? meaning[relation] : "비교 대상 없음";
            const gloss = checked && row.expansion?.length ? " (" + row.expansion.join(" / ") + ")" : "";
            const feedback = result.feedback?.[id];
            const line = el("p", {}, row.candidate + gloss + " · " + match + " · " + wording[expression]);
            if (!feedback) return line;
            const choices = { clear: "판단 기록 안 함", same: "같은 개념", different: "별개 개념",
              narrower: "입력한 태그가 더 구체적", broader: "입력한 태그가 더 포괄적" };
            const select = el("select", { "aria-label": row.candidate + "와 " + feedback.target + "의 관계" },
              ...Object.entries(choices).map(([value, label]) => el("option", { value }, label)));
            const render = () => {
              select.value = feedback.decision || "clear";
              const relationLabel = select.value === "clear" ? "중복 후보" : choices[select.value];
              line.textContent = row.candidate + gloss + " · " + relationLabel + " 「" + feedback.target + "」 · " + wording[expression];
            };
            if (feedback.decision) render();
            const message = el("small", { role: "status" }, "이 문서의 같은 문맥에서만 기억합니다. 태그와 별칭은 바뀌지 않습니다.");
            select.addEventListener("change", async () => {
              if (!current()) return;
              select.disabled = true;
              try {
                const saved = await auditTopics(doc.id, { ...body, stage: "feedback",
                  ticket: feedback.ticket, decision: select.value });
                feedback.decision = saved.decision;
                message.textContent = saved.decision === "clear" ? "판단 기록을 지웠습니다." : "이 문서에 판단을 기록했습니다.";
              } catch {
                message.textContent = "기록하지 못했습니다. 검수 내용을 다시 확인하세요.";
              } finally {
                select.disabled = false;
                render();
              }
            });
            return el("div", {}, line, el("label", {}, "내 판단 ", select), message);
          }), el("p", {}, "검수 의견은 자동으로 반영되지 않습니다. " + (cached && !extraTokens ? "저장된 검수 결과" :
            cached || usage.input_tokens ? (extraTokens + (usage.input_tokens || 0) +
              (usage.output_tokens || 0)).toLocaleString() + "토큰 사용" : "")));
          if (pending?.length) {
            rows = checked;
            revision = result.revision;
            stage = "verify";
            extraTokens += (usage.input_tokens || 0) + (usage.output_tokens || 0);
            send.disabled = false;
            send.textContent = "보류한 항목만 AI로 다시 검수";
            output.append(el("p", {}, "새 후보가 있어 판단을 보류했습니다. 아래 내용만 추가로 한 번 전송할 수 있습니다."),
              el("p", {}, "문맥 · " + (body.context || "없음")),
              ...pending.map(i => el("p", {}, rows[i].candidate +
                (rows[i].hint ? " · " + rows[i].hint : "") + " · " + rows[i].expansion.join(" / ") +
                " ↔ " + (rows[i].existing.join(", ") || "비교 대상 없음"))), send);
          }
          button.disabled = false;
        } catch (error) { failed(error); }
      });
    } catch (error) { failed(error); }
  });
  return el("details", {}, el("summary", {}, "AI로 새 태그 검수하기"),
    el("p", { class: "note" }, "외부 전송이 허용된 문서만 검수합니다. 새 태그마다 기존 태그 최대 6개와 비교하며 본문은 보내지 않습니다."),
    el("label", { class: "doc-topic-names" }, "문맥 (선택)", context), button, output);
}
