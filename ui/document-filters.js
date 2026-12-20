// Shared rules for the library and question scope. Drafts own their sets so cancelling cannot mutate applied filters.
export const formatLabel = (format) => String(format || "").toUpperCase();
export const reportedTopics = source => [...new Set([...(source.tags || []), ...(source.autoTags?.topic || []).map(topic => topic.name)])];
export const appliedTopic = topic => topic.source === "manual" || topic.indexed === true;
export const indexedTopic = source => source?.autoTags?.topic?.find(tag => tag.indexed === true);
export const sourceOrder = (first, second) => first.localeCompare(second, "ko", { numeric: true });

// Basic search can be available while a report is still being processed.
export function registrationPhase(source) {
  if (source.state === "pending") return "pending";
  if (source.state !== "ready") return null;
  if (source.indexing?.state === "indexing") return "text";
  if (["queued", "waiting_for_text", "indexing"].includes(source.semantic?.state)) return "embedding";
  return null;
}

export function makeFilters({ tag = "", excluded = [], topics = [], type = "", format = "" } = {}) {
  return { tag, excluded: new Set(excluded), topics: new Set(topics), type, format };
}
export const filterCount = filters => filters.topics.size + filters.excluded.size
  + Number(Boolean(filters.tag)) + Number(Boolean(filters.type)) + Number(Boolean(filters.format));

export const AXES = [["doc_type", "유형"], ["topic", "주제"], ["year", "발행 연도"], ["language", "언어"]];
export const AUTO_TITLE = "프로그램이 자동으로 붙인 태그입니다. 틀릴 수 있습니다.";
export const EXCLUDABLE = new Set(["topic", "doc_type"]);
export const MAX_EXCLUDED = 5;
export const chipAxis = (key) => key.split(":")[0];
export const chipValue = (key) => key.split(":").slice(1).join(":");

// The free tags first, then the axes in a fixed order. A value is "auto" only when none of its occurrences is manual.
export function scopeGroups(offered) {
  const groups = [];
  const free = [...new Set(offered.flatMap(source => source.tags || []))].sort((a, b) => a.localeCompare(b, "ko"));
  if (free.length) {
    groups.push({ axis: "manual-free", label: "직접 붙인 태그", chips: free.map(tag => ({
      key: `manual-free:${tag}`, name: tag, auto: false,
      count: offered.filter(source => (source.tags || []).includes(tag)).length })) });
  }
  for (const [axis, label] of AXES) {
    const values = new Map();
    for (const source of offered) {
      const seen = new Set();
      for (const tag of (source.autoTags || {})[axis] || []) {
        const entry = values.get(tag.value) || { key: `${axis}:${tag.value}`, name: tag.name, count: 0, auto: true };
        if (!seen.has(tag.value)) entry.count += 1;
        seen.add(tag.value);
        if (tag.source !== "rule" && tag.source !== "ai") entry.auto = false;
        values.set(tag.value, entry);
      }
    }
    if (values.size) {
      groups.push({ axis, label, chips: [...values.values()].sort((a, b) => a.name.localeCompare(b.name, "ko")) });
    }
  }
  return groups;
}

// The server's axis tags: only well-formed entries are kept; an absent key means the document has none.
export function cleanAutoTags(raw) {
  const clean = {};
  if (!raw || typeof raw !== "object") return clean;
  for (const [axis] of AXES) {
    const entries = Array.isArray(raw[axis]) ? raw[axis].filter(tag => tag && typeof tag.value === "string"
      && typeof tag.name === "string" && typeof tag.source === "string") : [];
    if (entries.length) clean[axis] = entries;
  }
  return clean;
}

function sourceHasChip(source, key) {
  const [axis, ...rest] = key.split(":");
  const value = rest.join(":");
  if (axis === "manual-free") return (source.tags || []).includes(value);
  return ((source.autoTags || {})[axis] || []).some(tag => tag.value === value);
}

export const tagName = key => key === "none" ? "태그 없음" : chipValue(key);

export function matchesClassification(source, filters) {
  if (filters.format && filters.format !== formatLabel(source.format)) return false;
  if (filters.type && !sourceHasChip(source, "doc_type:" + filters.type)) return false;
  if (filters.tag && !sourceHasChip(source, filters.tag)) return false;
  for (const key of filters.excluded) if (sourceHasChip(source, key)) return false;
  return true;
}

export function matchesFilters(source, filters, filterTopics) {
  if (!matchesClassification(source, filters)) return false;
  if (!filters.topics.size) return true;
  const names = filterTopics(source);
  return names.length ? names.some(name => filters.topics.has(`tag:${name}`)) : filters.topics.has("none");
}

export function activeFilters(scopeFilters, groups) {
  const filters = [];
  for (const key of scopeFilters.topics) {
    filters.push({ name: tagName(key), remove: () => scopeFilters.topics.delete(key) });
  }
  if (scopeFilters.format) filters.push({ name: scopeFilters.format, remove: () => { scopeFilters.format = ""; } });
  if (scopeFilters.type) filters.push({ name: groups.find(group => group.axis === "doc_type")?.chips
    .find(chip => chip.key === "doc_type:" + scopeFilters.type)?.name || scopeFilters.type,
    remove: () => { scopeFilters.type = ""; } });
  if (scopeFilters.tag || scopeFilters.excluded.size) {
    const names = new Map(groups.flatMap(group => group.chips.map(chip => [chip.key, chip.name])));
    const displayName = key => {
      const name = names.get(key) || chipValue(key);
      const axis = chipAxis(key);
      return name === "미상" && ["year", "language"].includes(axis)
        ? AXES.find(([id]) => id === axis)[1] + " " + name : name;
    };
    if (scopeFilters.tag) filters.push({ name: displayName(scopeFilters.tag), remove: () => { scopeFilters.tag = ""; } });
    for (const key of scopeFilters.excluded) filters.push({ name: displayName(key) + " 제외",
      remove: () => scopeFilters.excluded.delete(key) });
  }
  return filters;
}
