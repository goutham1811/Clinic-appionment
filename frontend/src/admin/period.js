import text, { fill } from "./text.js";
import { CLINIC_TIMEZONE } from "./when.js";

// The period of GET /admin/reports, for every screen that asks for one.
const DAY = 24 * 60 * 60 * 1000;
const MAX_DAYS = 366; // the API's own limit, said before asking; the API still checks it

// A day is a "2026-03-02" string throughout; the sums are in UTC, so no local clock change moves one.
export const addDays = (day, days) => new Date(Date.parse(day) + days * DAY).toISOString().slice(0, 10);
export const daysIn = (from, to) => (Date.parse(to) - Date.parse(from)) / DAY + 1; // both days included
export const today = () => new Intl.DateTimeFormat("en-CA", { timeZone: CLINIC_TIMEZONE, year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date());
export const lastDays = (days) => {
  const to = today();
  return { from: addDays(to, 1 - days), to };
};

export const pathFor = ({ from, to, branch_id = "" }) => {
  const query = new URLSearchParams({ start: from, end: addDays(to, 1) }); // the API's end is not included
  if (branch_id !== "") query.set("branch_id", branch_id);
  return `/admin/reports?${query}`;
};

export function problem({ from, to }) {
  if (from === "") return { field: "from", message: text.reports.datesFirst };
  if (to === "") return { field: "to", message: text.reports.datesFirst };
  if (daysIn(from, to) < 1) return { field: "to", message: text.reports.datesOrder };
  if (daysIn(from, to) > MAX_DAYS) return { field: "to", message: fill(text.reports.tooLong, { max: MAX_DAYS }) };
  return null;
}
