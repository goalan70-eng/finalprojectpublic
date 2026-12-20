import { el } from "./dom.js";

export const azureErrors = {
  azure_endpoint: "Azure 리소스의 HTTPS 엔드포인트를 확인하세요. openai.azure.com 또는 services.ai.azure.com 주소를 입력하세요.",
  azure_deployment: "Azure에 등록한 배포 이름을 확인하세요. 모델 이름과 다를 수 있습니다.",
  azure_profile: "배포 모델 설정을 다시 선택하세요.",
  model_not_found: "이 리소스에서 배포를 찾지 못했습니다. 엔드포인트와 배포 이름을 확인하세요.",
  key_rejected: "이 Azure 리소스에서 발급한 API 키인지 확인하세요.",
  forbidden: "Azure 리소스의 접속 권한과 네트워크 설정을 확인하세요.",
  bad_request: "배포 모델의 Responses API와 도구 호출 지원 여부를 확인하세요.",
};

export function azureFields(company, agree, refresh) {
  const prefix = company.id.replace("key-provider", "azure-");
  const input = (key, placeholder, maxlength) => el("input", { type: "text", id: prefix + key,
    placeholder, maxlength, autocomplete: "off", autocapitalize: "off", spellcheck: "false" });
  const endpoint = input("endpoint", "https://리소스명.openai.azure.com", 160);
  const deployment = input("deployment", "Azure에서 지정한 배포 이름", 64);
  const profile = el("select", { id: prefix + "profile" },
    new Option("배포 기본값", "default"), new Option("GPT Luna", "gpt-6-luna"));
  const field = (text, control) => el("div", { class: "field" }, el("label", { for: control.id }, text), control);
  const panel = el("div", { class: "azure-fields", hidden: "" },
    field("Azure 엔드포인트", endpoint), field("배포 이름", deployment),
    field("배포 모델", profile), el("p", { class: "note" },
      "GPT Luna를 배포했다면 선택해 주세요. 기능별 추론 수준을 설정할 수 있습니다."));
  company.closest(".field").after(panel);
  panel.addEventListener("input", () => {
    agree.checked = false;
    refresh();
  });
  return {
    sync(enabled) {
      panel.hidden = !enabled;
      return !enabled || Boolean(endpoint.value.trim() && deployment.value.trim());
    },
    payload() {
      return { endpoint: endpoint.value.trim(), deployment: deployment.value.trim(), profile: profile.value };
    },
  };
}
