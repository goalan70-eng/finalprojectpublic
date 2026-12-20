// Only the selected unit is shared across tabs. Never persist questions, answers or source data.
const AMOUNT_KEY = "akasha.amountUnit";
let unitMode = "korean";
const views = new WeakMap();

function savedUnit() {
  try { return localStorage.getItem(AMOUNT_KEY) ?? history.state?.akashaAmount; }
  catch { return history.state?.akashaAmount; }
}

export function setupAmountFormat(field, note) {
  function apply(value) {
    field.value = value === "billion" ? "billion" : "korean";
    const changed = unitMode !== field.value;
    unitMode = field.value;
    note.textContent = unitMode === "billion" ? "예시  3,051.8십억 원" : "예시  3조 518억 원";
    if (!changed) return;
    // Render again from untouched values, preserving the composer, sources and active turn.
    for (const node of document.querySelectorAll("[data-amount-view]")) {
      if (node.isConnected) views.get(node)?.();
    }
  }
  apply(savedUnit());
  field.addEventListener("change", () => {
    apply(field.value);
    try { localStorage.setItem(AMOUNT_KEY, unitMode); }
    catch {
      // Some browser policies and local files allow only tab-local history.
      try { history.replaceState({ ...history.state, akashaAmount: unitMode }, ""); } catch {}
    }
  });
  window.addEventListener("storage", event => {
    if (event.key === AMOUNT_KEY || event.key === null) apply(savedUnit());
  });
  window.addEventListener("pageshow", event => {
    if (event.persisted) apply(savedUnit());
  });
}

export function watchAmounts(node, update) {
  node.dataset.amountView = "";
  views.set(node, update);
  return node;
}

export function amountView(render) {
  const node = render();
  return node && watchAmounts(node, () => node.replaceWith(amountView(render)));
}

const CURRENCY_WORDS = { 원: "원", krw: "원", won: "원", 엔: "엔", jpy: "엔", yen: "엔", "¥": "엔",
  달러: "달러", usd: "달러", dollar: "달러", dollars: "달러", "$": "달러", "us$": "달러",
  유로: "유로", eur: "유로", euro: "유로", euros: "유로", "€": "유로" };
// Power of ten each scale word stands for.
const SCALE_WORDS = { 천: 3, 만: 4, 십만: 5, 백만: 6, 천만: 7, 억: 8, 십억: 9, 백억: 10, 천억: 11, 조: 12,
  thousand: 3, thousands: 3, million: 6, millions: 6, mn: 6, m: 6, "100 million": 8,
  billion: 9, billions: 9, bn: 9, trillion: 12, trillions: 12 };
const KOREAN_UNIT = /^(천|만|십만|백만|천만|억|십억|백억|천억|조)? ?(원|엔|달러|유로)$/;
const SYMBOL_UNIT = /^([€$¥])(m|mn|bn)$/;
export const PLAIN_NUMBER = /^([-−])?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?$/;

// [power of ten, Korean currency name] for a money unit this screen can read with certainty; else null.
function moneyUnit(unit) {
  const text = String(unit ?? "").trim().toLowerCase().replace(/\bof\b/g, " ").replace(/\s+/g, " ");
  const korean = KOREAN_UNIT.exec(text);
  if (korean) return [SCALE_WORDS[korean[1]] ?? 0, korean[2]];
  const symbol = SYMBOL_UNIT.exec(text);
  if (symbol) return [SCALE_WORDS[symbol[2]], CURRENCY_WORDS[symbol[1]]];
  if (Object.hasOwn(CURRENCY_WORDS, text)) return [0, CURRENCY_WORDS[text]];
  const words = text.split(" ");
  for (const [currency, scale] of [[words.at(-1), words.slice(0, -1)], [words[0], words.slice(1)]]) {
    const power = SCALE_WORDS[scale.join(" ")];
    if (Object.hasOwn(CURRENCY_WORDS, currency) && Number.isInteger(power)) return [power, CURRENCY_WORDS[currency]];
  }
  return null;
}

const grouped = number => String(number).replace(/\B(?=(\d{3})+(?!\d))/g, ",");

// Convert with integer base units. A sub-unit amount is left as written, never rounded.
function baseUnits(number, power) {
  const fraction = (number[3] ?? "").replace(/0+$/, "");
  if (fraction.length > power) return null;
  return BigInt(number[2].replaceAll(",", "") + fraction) * 10n ** BigInt(power - fraction.length);
}

function display(amount, mode) {
  if (mode === "billion") {
    const fraction = String(amount % 1000000000n).padStart(9, "0").replace(/0+$/, "");
    return grouped(amount / 1000000000n) + (fraction ? "." + fraction : "") + "십억";
  }
  return [[amount / 10n ** 12n, "조"], [amount / 10n ** 8n % 10000n, "억"], [amount / 10000n % 10000n, "만"],
    [amount % 10000n, ""]].filter(([count]) => count > 0n).map(([count, name]) => grouped(count) + name).join(" ");
}

export function koreanAmount(raw, unit, mode = unitMode) {
  const money = moneyUnit(unit);
  const number = PLAIN_NUMBER.exec(String(raw ?? "").trim());
  if (!money || !number) return null;
  const [power, currency] = money;
  const amount = baseUnits(number, power);
  if (amount === null || amount < 10000n) return null;
  const reading = (number[1] ? "-" : "") + display(amount, mode) + " " + currency;
  const shown = String(raw).trim() + String(unit).trim();
  return reading.replace(/\s+/g, "") === shown.replace(/\s+/g, "").replace("−", "-") ? null : reading;
}

export function amountText(raw, unit, mode = unitMode) {
  const written = (String(raw ?? "").trim() + " " + String(unit ?? "").trim()).trim();
  const reading = koreanAmount(raw, unit, mode);
  return reading ? { main: reading, original: written } : { main: written, original: null };
}

// Read a complete group before formatting any part of it. Only scoped answer prose goes
// through this path. Quoted text, unit headers, unlabelled cells and shared ranges stay literal.
const NUMBER = "(?:\\d{1,3}(?:,\\d{3}){1,7}|\\d{1,24})(?:\\.\\d+)?";
const GAP = "[ \\t\\u00a0]*";
const CURRENCY = "(?:원(?!칙|문)|달러|엔|유로)";
// Compact thousands such as 2천500 and 5천9백13 belong to the same 억 group.
const COUNT = "(?:[1-9]천" + GAP + "(?:[1-9]백\\d{0,2}|\\d{1,3})|[1-9]백" + GAP + "\\d{1,2}|" + NUMBER + ")";

function countNumber(value) {
  const digits = value.replace(/\s/g, "").replace(/^([1-9])천(?:([1-9])백)?(\d*)$/u,
    (_, thousands, hundreds, rest) => thousands + (hundreds || "") + rest.padStart(hundreds ? 2 : 3, "0"))
    .replace(/^([1-9])백(\d+)$/u, (_, hundreds, rest) => hundreds + rest.padStart(2, "0"));
  return PLAIN_NUMBER.exec(digits);
}

const MONEY = new RegExp("(?<![\\w.,])(?<raw>" + COUNT + ")(?<bold>\\*\\*)?" + GAP +
  "(?:(?<scale>[십백천]?억|조)" +
    "(?:" + GAP + "(?<eok>" + COUNT + ")" + GAP + "(?<eokScale>[십백천]?억))?" +
    "(?:" + GAP + "(?<man>" + NUMBER + ")" + GAP + "(?<manScale>[십백천]?만))?" +
    "(?:" + GAP + "(?<rest>\\d{1,4}|\\d,\\d{3})(?=" + GAP + CURRENCY + "))?" +
    "|(?=" + CURRENCY + "))" +
  "(?<endBold>\\*\\*)?(?:" + GAP + "(?<currency>" + CURRENCY + "))?" +
  "(?<particle>으로|은|을|과|이(?=\\s|$|[.,!?]))?", "gu");
const AFTER_JO = { 으로: "로", 은: "는", 을: "를", 과: "와", 이: "가" };

function regroup(mode, match, ...args) {
  const [offset, line, groups] = args.slice(-3);
  const { raw, bold = "", endBold = "", scale, eok, eokScale, man, manScale, rest, currency = "", particle = "" } = groups;
  const before = line.slice(0, offset), after = line.slice(offset + match.length);
  if (/\d\s*[~∼–—-]\s*$/u.test(before) || (bold && !before.endsWith("**"))) return match;
  // Do not reformat a fragment of an unsupported compound, or a count with another unit.
  if (/\d\s*[십백천만억조]\s*$/u.test(before) || (!currency && !particle && /^\s*\d[\d,.]*\s*[십백천만억조]/u.test(after))) return match;
  if (!currency && !particle && /^\s*[\p{L}%㎡]/u.test(after)
      && !/^(?:에서|이다|입니다|이었다|으로|까지|부터)(?=\s|[.,!?]|$)/u.test(after)) return match;
  if (/[천백]/u.test(raw) && scale !== "억" && scale !== "조") return match;
  if (eok && /[천백]/u.test(eok) && eokScale !== "억") return match;
  if (scale === "조" && (mode !== "billion" || /제\s*$/.test(before)
      || (!currency && !eok && !man && line.trim() !== match))) return match;
  if ((eok && scale !== "조") || (raw.includes(".") && (eok || man || rest))) return match;

  let amount = baseUnits(countNumber(raw), SCALE_WORDS[scale] ?? 0);
  if (amount === null) return match;
  for (const [digits, power, group] of [[eok, SCALE_WORDS[eokScale], 8], [man, SCALE_WORDS[manScale], 4], [rest, 0, 0]]) {
    if (!digits) continue;
    const part = baseUnits(countNumber(digits), power);
    if (part === null || part >= 10000n * 10n ** BigInt(group)) return match;
    amount += part;
  }
  if (amount < (scale ? 10000n : 100000000n) || (mode === "korean" && scale === "억" && amount < 1000000000000n)) return match;
  const value = display(amount, mode);
  const suffix = !currency && value.endsWith("조") ? AFTER_JO[particle] ?? particle : particle;
  return value + bold + endBold + (currency ? " " + currency : "") + suffix;
}

export function formatAnswerAmounts(text, mode = unitMode) {
  if (typeof text !== "string" || !/[억조원엔]|달러|유로/u.test(text)) return text;
  return text.split(/(“[^”\n]*”|‘[^’\n]*’|"[^"\n]*")/u)
    .map((part, i) => i % 2 ? part : part.replace(MONEY, (...args) => regroup(mode, ...args))).join("");
}
