import { ApiError } from "../api.js";
import text, { fill } from "./text.js";

const TIME_FIELDS = ["from", "to", "start_time", "end_time"];

// What a refused change says to the admin, in the page's own words. The server's message is never
// shown as it is: it can carry a raw validation detail. Counts and reasons are the API's.
export function explain(error) {
  if (!(error instanceof ApiError)) return text.common.networkError;
  const detail = error.detail;
  if (Array.isArray(detail)) {
    const first = detail[0] ?? {};
    const message = String(first.msg ?? "");
    if (/a shift cannot start and end at the same time/i.test(message)) return text.errors.invalid_shift;
    if (/staffed hours cannot start and end at the same time/i.test(message)) return text.common.hoursSame;
    if ((first.loc ?? []).includes("days")) return text.branches.hoursNoDays;
    if (TIME_FIELDS.includes(first.loc?.at(-1))) return text.common.timeFormat;
    return text.common.validationFallback;
  }
  const template = text.errors[detail?.code];
  if (!template) return text.common.genericError;
  const missing = (detail.missing ?? []).map((reason) => text.missing[reason] ?? reason).join(text.missing.join);
  return fill(template, { count: detail.upcoming_appointments, missing });
}
