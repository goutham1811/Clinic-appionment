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
  return fill(template, { count: detail.upcoming_appointments ?? detail.conflicts?.length, missing, services: (detail.services ?? []).map((s) => s.name).join(", ") });
}

// The limit words for a refused field of a new service or doctor, by the 422 type, with the ctx key
// that carries the limit (fixtures/admin-contract.json, validationTypes). A price keeps its own words.
const LIMITS = {
  string_too_long: ["tooLong", "max_length"],
  string_too_short: ["empty", "min_length"],
  less_than_equal: ["atMost", "le"],
  greater_than: ["moreThan", "gt"],
  greater_than_equal: ["atLeast", "ge"],
};

// What a refused create says, and the field it is about (null when it names none), so the form can
// mark that field and move focus to it. The limits are the ones the API's refusal names.
export function explainCreate(error, words = {}) {
  const first = error instanceof ApiError && Array.isArray(error.detail) ? (error.detail[0] ?? {}) : null;
  if (!first) return { field: null, message: explain(error, words) };
  const loc = first.loc ?? [];
  const field = loc.length > 1 && typeof loc.at(-1) === "string" ? loc.at(-1) : null;
  if (field === "weekdays") return { field, message: text.doctors.daysFirst };
  if (field === "email" && first.type === "string_pattern_mismatch") return { field, message: text.users.emailFormat };
  const [named, key] = LIMITS[first.type] ?? [];
  const label = text.create.fields[field];
  const limit = first.ctx?.[key];
  const kind = named === "empty" && limit > 1 ? "tooShort" : named; // a minimum above one is not about emptiness
  if (kind && label && limit !== undefined) return { field, message: fill(text.create[kind], { field: label, max: limit, min: limit }) };
  return { field, message: explain(error, words) };
}
