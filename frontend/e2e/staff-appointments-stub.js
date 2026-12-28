import { SOUTH } from "./dashboard-stub.js";

// Synthetic answers of the staff routes, in the shape of backend/app/api/staff_schedule.py. The stub
// filters and keeps a small state, so a test sees the screen ask the backend again after an action.
const row = (appointment_id, status, date, label, more = {}) => ({
  appointment_id,
  doctor_id: 7,
  doctor_name: "Dr. Test Rao",
  service_id: 3,
  service_name: "Consultation",
  start_at: `${date}T04:30:00+00:00`,
  end_at: `${date}T04:45:00+00:00`,
  label,
  status,
  date,
  ...more,
});
export const VISIT = "Wednesday 4 March 2026, 10:00 IST";
export const NIGHT = "Thursday 5 March 2026, 00:15 IST";
export const NEXT_MONTH = "Thursday 2 April 2026, 09:00 IST";
export const NEW_TIME = "Friday 6 March 2026, 11:00 IST";
const IYER = { doctor_id: 8, doctor_name: "Dr. Test Iyer" };
export const ROWS = [
  row(41, "confirmed", "2026-03-04", VISIT),
  row(42, "completed", "2026-03-04", "Wednesday 4 March 2026, 12:00 IST", IYER),
  row(43, "confirmed", "2026-03-05", NIGHT, { ...IYER, service_name: "Dental check", service_id: 4 }),
  row(44, "cancelled", "2026-03-20", "Friday 20 March 2026, 09:00 IST"),
  row(45, "no_show", "2026-03-21", "Saturday 21 March 2026, 09:00 IST"),
  row(46, "confirmed", "2026-04-02", NEXT_MONTH),
];
const doctor = (id, display_name, active = true) => ({ id, display_name, active, shift_id: 1, shift_name: "Morning", working_hours: [] });
export const DOCTORS = [doctor(7, "Dr. Test Rao"), doctor(8, "Dr. Test Iyer"), doctor(9, "Dr. Test Gone", false)];
export const refusal = (message, status = 409) => ({ status, json: { detail: { code: "synthetic", message } } });
export const FAULT = { status: 500, json: { detail: { code: "internal", message: "Synthetic failure" } } };
const STATUS_OF = { cancel: "cancelled", "no-show": "no_show", completed: "completed", move: "confirmed" };

// `state.answers["POST /path"]` replaces one answer, once per entry in its list; `state.hold` is awaited.
export async function stubStaffAppointments(page, { rows = ROWS, timezone = "Asia/Kolkata", notified = true } = {}) {
  const state = { rows: structuredClone(rows), calls: [], auth: [], bodies: [], answers: {}, hold: null };
  const list = (params) => {
    const from = params.get("date_from") ?? "2026-03-04"; // the stubbed today
    const to = params.get("date_to") ?? new Date(Date.parse(`${from}T00:00:00Z`) + 6 * 86400000).toISOString().slice(0, 10);
    const has = (name, value) => !params.has(name) || params.get(name) === String(value);
    const appointments = state.rows.filter((r) => r.date >= from && r.date <= to && has("doctor_id", r.doctor_id) && has("status", r.status));
    return { json: { date_from: from, date_to: to, appointments } };
  };
  const answer = (method, url, body) => {
    const [, , , id, action] = url.pathname.split("/");
    if (url.pathname === "/staff/doctors") return { json: { doctors: DOCTORS } };
    if (method === "GET") return list(url.searchParams);
    const found = state.rows.find((r) => r.appointment_id === Number(id));
    found.status = STATUS_OF[action];
    if (action === "move") Object.assign(found, { date: "2026-03-06", label: NEW_TIME, start_at: body.start_at, doctor_id: body.doctor_id, doctor_name: DOCTORS.find((d) => d.id === body.doctor_id).display_name });
    const { appointment_id, status, start_at, label } = found;
    return { json: { appointment_id, status, start_at, label, patient_notified: notified } };
  };
  await page.route("**/staff/auth/login", (route) =>
    route.fulfill({ json: { session_token: "staff-token-1", session_id: 1, user_id: 2, role: "staff", branch_id: 2, idle_timeout_seconds: 1800 } }),
  );
  await page.route("**/staff/auth/logout", (route) => route.fulfill({ status: 204 }));
  await page.route("**/branches/2", (route) => route.fulfill(state.answers.branch ?? { json: { id: 2, name: "Clinic South", timezone } }));
  await page.route("**/staff/dashboard", (route) => route.fulfill({ json: SOUTH }));
  await page.route("**/staff/handoffs", (route) => route.fulfill({ json: { handoffs: [] } })); // The top bar asks for it at sign-in.
  await page.route(/\/staff\/(appointments(\/\d+\/[a-z-]+)?|doctors)(\?.*)?$/, async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const name = `${request.method()} ${url.pathname}`;
    state.calls.push(name + url.search);
    state.auth.push(request.headers().authorization);
    const body = request.postDataJSON();
    if (body) state.bodies.push(body);
    await state.hold?.(name + url.search);
    return route.fulfill(state.answers[name]?.shift() ?? answer(request.method(), url, body));
  });
  return state;
}
