import { ApiError } from "../api.js";
import text, { fill } from "./text.js";

const TIME_FIELDS = ["from", "to", "start_time", "end_time"];
const PRICE_FIELDS = ["price", "price_override"];
const MINUTE_FIELDS = ["duration_min", "buffer_min"];
const NAME_FIELDS = ["name", "display_name", "appointment_type"];
const POLICY_TEXT_FIELDS = ["title", "body"];

// A refused policy value names its limits ("... must be a whole number from 1 to 10000."): the page
// shows the API's limits in its own words, never the message itself.
function policyRefusal(message) {
  const range = /must be a whole number from (\d+) to (\d+)/.exec(message);
  if (range) return fill(text.policies.range, { min: range[1], max: range[2] });
  if (/carries text only/.test(message)) return text.policies.textOnly;
  return text.errors.invalid_policy;
}

// What a refused change says to the admin, in the page's own words. The server's message is never
// shown as it is: it can carry a raw validation detail. Counts and reasons are the API's. A page may
// give its own words for a code (`words`), e.g. a doctor's upcoming appointments rather than a branch's.
export function explain(error, words = {}) {
  if (!(error instanceof ApiError)) return text.common.networkError;
  const detail = error.detail;
  if (Array.isArray(detail)) {
    const first = detail[0] ?? {};
    const message = String(first.msg ?? "");
    if (/a shift cannot start and end at the same time/i.test(message)) return text.errors.invalid_shift;
    if (/staffed hours cannot start and end at the same time/i.test(message)) return text.common.hoursSame;
    if ((first.loc ?? []).includes("days")) return text.branches.hoursNoDays;
    const field = first.loc?.at(-1);
    const empty = first.type !== "string_too_long";
    if (TIME_FIELDS.includes(field)) return text.common.timeFormat;
    if (PRICE_FIELDS.includes(field)) return text.common.priceFormat;
    if (MINUTE_FIELDS.includes(field)) return text.common.minutesFormat;
    if (empty && NAME_FIELDS.includes(field)) return text.common.nameEmpty;
    if (empty && POLICY_TEXT_FIELDS.includes(field)) return text.policies.textEmpty;
    return text.common.validationFallback;
  }
  if (detail?.code === "invalid_policy") return policyRefusal(String(detail.message ?? ""));
  const template = words[detail?.code] ?? text.errors[detail?.code];
  if (!template) return text.common.genericError;
  const missing = (detail.missing ?? []).map((reason) => text.missing[reason] ?? reason).join(text.missing.join);
  return fill(template, { count: detail.upcoming_appointments, missing });
}
