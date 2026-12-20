// Compare the next question with the document labels, registered tags and source excerpts.
const FILLER = new Set([
  "자료", "문서", "보고서", "내용", "관련", "결과", "항목", "부분", "근거", "값", "수치", "질문", "대해",
  "그중", "이중", "다시", "더", "어떤", "어디", "어떻게", "얼마", "알려줘", "알려", "찾아줘", "찾아",
  "보여줘", "보여", "주세요", "확인", "확인해줘", "설명", "설명해줘", "비교", "해줘",
  "있나요", "인가요", "얼마인가요", "알려주세요", "찾아주세요", "설명해주세요", "요약해줘",
  "the", "is", "what", "which", "show", "find", "report", "document", "please",
]);
const words = text => String(text ?? "").normalize("NFKC").toLowerCase().match(/[\p{L}\p{N}]+/gu) ?? [];

// The same noun phrase can limit search results or qualify an existing selection.
// Only an explicit document count should trigger a selection mismatch.
const quantities = { 한: 1, 두: 2, 세: 3, 네: 4, 다섯: 5, 여섯: 6, 일곱: 7, 여덟: 8, 아홉: 9, 열: 10 };
const countWord = Object.keys(quantities).join("|");
const counter = /(?:개(?!월|년)|건|부(?!터|문))/.source;
const noun = /(?:문서|보고서|자료|파일)(?:들)?/.source;
const before = String.raw`(?<!\S)(${countWord}|\d{1,2}|\d+(?=\s*${counter}))\s*${counter}?(?:의)?\s*${noun}`;
const after = String.raw`${noun}(?:을|를)?\s*(${countWord}|\d+)\s*${counter}`;
const counted = new RegExp(`(?:${before}|${after})`, "u");
const documents = `(?:${counted.source}|${noun})`;
// "이 두 개를 비교" can refer to results. In "매출과 판매량, 이 두 개를" it refers to metrics.
const referring = /^(?:이|그)\s*(두|세|네|\d+)\s*개(?:를|만|로|에서|(?=\s*(?:비교|요약|정리|$)))/u;
const findEnding = /(?:을|를|만|가|이|는|은)?\s*(?:좀\s*)?(?:찾아|골라|알려|추천해?|보여|검색해?|찾고\s*싶어(?:요)?|뭐야|뭔가요|뭐가\s*있어|있어|있나|있나요|있을까|어떤\s*게\s*있어)\s*(?:줘|주세요|주실래요|주시겠어요)?[.!?\s]*$/u;
const findRequest = new RegExp(documents + findEnding.source, "u");
const summaryDocuments = new RegExp(documents + "(?:에서|의|을|를|만|도|마다|로|별로?)?", "gu");
const amount = String.raw`(${countWord}|\d+)`;
const summaryLength = new RegExp(String.raw`(?<![\p{L}\d])${amount}\s*(?:줄|문장)(?:씩)?(?:\s*(?:이내|정도))?(?:으로|로)?(?:만)?(?=\s|요약|$)`, "u");
// Only document ordinals. Keep "첫 번째 분기", "두 번째 문장" and similar terms in the query.
const ordinal = /(?:(?:첫|두|세|네|다섯|여섯|일곱|여덟|아홉|열|\d+)\s*번째|\d+\s*번(?!째|역|호))/gu;
const ordinalList = new RegExp(
  String.raw`(?<![\p{L}\d])${ordinal.source}(?:(?:\s*${noun})?\s*(?:와|과|,|및|하고|랑|·)\s*${ordinal.source})*`
  + String.raw`(?:만|도|를|을|의)?(?=\s*(?:${noun}|요약|정리|비교|$))`, "gu");

const numericPassages = new RegExp(String.raw`(?:중요한|핵심|주요)?\s*수치(?:를)?\s*${amount}\s*개(?!월|년)(?:씩)?(?:만|를|로)?`, "u");

function withoutLength(text) {
  return text.replace(summaryLength, " ").replace(numericPassages, " ");
}

export function documentPositions(question) {
  const groups = withoutLength(question).match(ordinalList) ?? [];
  return [...new Set(groups.flatMap(group => group.match(ordinal)).map(item => {
    const word = item.replace(/\s*번(?:째)?$/u, "");
    return word === "첫" ? 1 : quantities[word] ?? Number(word);
  }))];
}

export function refersToSingleDocument(question) {
  return !requestedDocumentCount(question) && !refersToResults(question)
    && /(?:^|\s)(?:이|그|위의?|해당)\s*(?:문서|보고서|자료|파일)(?!들|별)/u.test(question);
}

export function summaryOptions(question) {
  const numeric = question.match(numericPassages);
  const length = countOf(question.match(summaryLength) ?? numeric);
  return { limit: length ? Math.min(3, length) : undefined, numeric: numeric ? true : undefined };
}

export function refersToResults(question) {
  return /(?:찾은|찾아준|검색한|추천한|추천해\s*준|검색\s*결과)/u.test(question);
}

function countOf(match) {
  const word = match?.[1] ?? match?.[2];
  return word ? quantities[word] ?? Number(word) : null;
}

export function requestedDocumentCount(question) {
  return countOf(question.match(counted) ?? question.match(referring));
}

export function documentSearch(question) {
  const match = question.match(findRequest);
  if (!match) return null;
  const subject = question.slice(0, match.index).trim()
    .replace(/(?:을|를)?\s*(?:다룬|다루는|담긴|관련된?|에\s*(?:대한|관한)|포함된|포함한|나오는|있는)$/u, "").trim();
  return { subject, limit: countOf(match) };
}

// null is an ordinary question. An empty focus means a summary of the whole report.
export function summaryFocus(question) {
  const summary = question.match(/^(.*?)(?:요약|핵심\s*정리|간단히\s*정리)\s*(?:해\s*(?:줘|주세요)?|부탁해요?)?[.!?\s]*$/su);
  if (!summary) return null;
  let subject = withoutLength(summary[1]);
  if (subject.match(ordinalList)) {
    subject = subject.replace(ordinalList, " ").replace(/(?:^|\s)(?:그럼|그러면|이번에는|이번엔|중에서|중)(?=\s|$)/gu, " ");
  }
  return subject
    .replace(summaryDocuments, " ")
    .replace(referring, " ")
    .replace(/(?:선택한|선택된|고른|해당|각각|(?:방금\s*)?(?:찾은|찾아준|검색한|추천한|추천해\s*준|검색\s*결과(?:를|에서)?)|간단하게|간단히|간략하게|간략히|짧게|중심으로|에\s*대해|관련(?:된)?)/gu, " ")
    .replace(/(?:핵심|주요|전체|내용)(?:을|를|만)?|하나씩|^\s*(?:이|그|위의?)\s+/gu, " ")
    .replace(/([가-힣\d]{2,})(?:을|를|만|에|로)(?=\s|$)/gu, "$1")
    .replace(/\s+/gu, " ").trim();
}

export function isDocumentFollowUp(question) {
  return /^(?:(?:그|이|해당)\s*(?:값|수치|결과|내용)(?:을|를)?\s*)?(?:그래프|차트|표)로\s*(?:보여\s*(?:줘|주세요)|그려\s*(?:줘|주세요)|만들어\s*(?:줘|주세요))$/.test(words(question).join(" "));
}

function questionTerms(question) {
  return [...new Set(words(question).flatMap(word => {
    if (FILLER.has(word)) return [];
    const period = /^(\d{4})(?:년|년도)$/.exec(word);
    const surface = word.length >= 3 ? word.replace(/(?<=[가-힣]{2})(?:에서|으로|까지|부터|는|은|을|를|의|에|만)$/u, "") : word;
    const term = period?.[1] ?? surface;
    return term.length >= 2 && !FILLER.has(term) ? [term] : [];
  }))];
}

function matches(token, textWord) {
  return token === textWord || (/^[가-힣]{2,}$/u.test(token) && textWord.startsWith(token))
    || (/^\d{4}$/.test(token) && [`${token}년`, `${token}년도`].includes(textWord));
}

function hits(terms, values) {
  const tokens = values.flatMap(words);
  return terms.filter(term => tokens.some(token => matches(term, token)));
}

function mentions(question, label) {
  const query = words(question);
  const name = words(label);
  const joined = name.join("");
  if (joined.length < 2) return false;
  const korean = /^[가-힣]+$/u.test(joined);
  return query.some((_, i) => {
    if (name.every((term, at) => matches(term, query[i + at] ?? ""))) return true;
    if (!korean) return false;
    let part = "";
    for (let at = i; at < query.length && part.length < joined.length; at += 1) {
      part += query[at];
      if (part.startsWith(joined)) return true;
      if (!joined.startsWith(part)) return false;
    }
    return false;
  });
}

function tagNames(source) {
  return [...new Set([
    ...(source?.tags ?? []),
    ...Object.values(source?.autoTags ?? {}).flat().map(tag => tag.name),
  ])];
}

// Preselect by tags before asking the existing finder for verified original locations.
export function metadataCandidateIds(question, sources) {
  const mentionsAny = labels => labels.some(label => mentions(question, label));
  const named = sources.filter(source => mentions(question, source.label));
  if (named.length) return named.map(source => source.id);
  const topical = sources.filter(source => mentionsAny([
    ...(source.tags ?? []), ...(source.autoTags?.topic ?? []).map(tag => tag.name),
  ]));
  return (topical.length ? topical : sources.filter(source => mentionsAny(tagNames(source)))).map(source => source.id);
}

export function rankDocumentCandidates(question, listing, sources) {
  const terms = questionTerms(question);
  return listing.flatMap(item => {
    const source = sources.get(item.source_id);
    if (!source || source.documentId !== item.document_id || !item.pages.length) return [];
    const tags = [...new Set([...tagNames(source), ...item.matched])].filter(name => mentions(question, name));
    const title = hits(terms, [item.label]);
    const excerpts = hits(terms, item.pages.map(page => page.excerpt));
    const fullTitle = mentions(question, item.label);
    if (!fullTitle && !tags.length && !title.length && !excerpts.length) return [];
    return [{ item: { ...item, matched: tags }, title, excerpts, fullTitle }];
  }).sort((a, b) => Number(b.fullTitle) - Number(a.fullTitle)
    || b.item.matched.length - a.item.matched.length || b.title.length - a.title.length || b.excerpts.length - a.excerpts.length);
}

// A shared broad tag is not enough to break a tie. Compare all qualifiers found in the previous candidates.
export function refineDocumentCandidates(ranked, previousQuestion) {
  const named = ranked.filter(hit => hit.fullTitle);
  if (named.length === 1) return named[0].item;
  if (named.length > 1) return null;
  const earlier = new Set(questionTerms(previousQuestion));
  const scores = ranked.map(hit => {
    const newTerms = new Set([...hit.title, ...hit.excerpts].filter(term => !earlier.has(term)));
    const tagMatches = hit.item.matched.filter(tag => !mentions(previousQuestion, tag));
    return { item: hit.item, score: newTerms.size + tagMatches.length };
  }).sort((a, b) => b.score - a.score);
  const first = scores[0];
  return first?.score > (scores[1]?.score ?? 0) ? first.item : null;
}
