import text, { fill } from "./text.js";

export const count = (number) => new Intl.NumberFormat("en-IN").format(number);

// A share from the API (0 to 1) in percent; null is a share of nothing, which is not 0%.
export const percent = (rate) => (rate === null ? text.reports.noRate : new Intl.NumberFormat("en-IN", { style: "percent", maximumFractionDigits: 1 }).format(rate));

// The words for a key the API sent, or the general ones: a new key is never printed as it came.
export const wordsFor = (words, key) => (Object.hasOwn(words, key) ? words[key] : words.other);

// Handoffs by reason, in the wording file's order. Reasons it has no words for are one line together.
export function reasonLines(byReason) {
  const totals = {};
  for (const [reason, number] of Object.entries(byReason)) {
    const known = Object.hasOwn(text.reports.reasons, reason) ? reason : "other";
    totals[known] = (totals[known] ?? 0) + number;
  }
  return Object.keys(text.reports.reasons)
    .filter((reason) => totals[reason] > 0)
    .map((reason) => fill(text.reports.reason, { reason: text.reports.reasons[reason], count: count(totals[reason]) }));
}
