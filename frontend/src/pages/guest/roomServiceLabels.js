export function getLabel(item, lang, fallbackCode) {
  if (!item) return fallbackCode || "";
  if (typeof item.label === "string" && item.label.trim()) return item.label.trim();
  const labels = item.labels;
  if (!labels || typeof labels !== "object") return fallbackCode || "";
  if (labels[lang]) return labels[lang];
  if (labels.en) return labels.en;
  for (const key of Object.keys(labels)) {
    if (labels[key]) return labels[key];
  }
  return fallbackCode || "";
}

export function getLocalizedText(value, lang, fallback = "") {
  if (typeof value === "string") return value;
  if (value && typeof value === "object") return getLabel({ labels: value }, lang, fallback);
  return fallback;
}
