// Synthetic answers of the patient's appointment routes, in the shape of backend/app/api/appointments.py,
// bookings.py and changes.py. The stub keeps a small state, so a test sees the screen read it again.
const row = (id, status, can_change, date, time, label, more = {}) => ({
  id,
  status,
  can_change,
  branch_id: 1,
  branch_name: "Clinic North",
  doctor_name: "Dr. Test Rao",
  service_id: 3,
  service_name: "Consultation",
  start_at: `${date}T00:00:00Z`,
  end_at: `${date}T00:15:00Z`,
  date,
  time,
  label,
  ...more,
});
export const VISIT = "Wednesday 4 March 2026, 10:00 IST";
export const LATER = "Wednesday 4 March 2026, 18:30 IST";
export const NEXT_MONTH = "Thursday 2 April 2026, 09:00 IST";
export const NEW_TIME = "Friday 6 March 2026, 11:00 IST";
export const ROWS = [
  row(11, "completed", false, "2026-02-10", "09:15", "Tuesday 10 February 2026, 09:15 IST"),
  row(12, "cancelled", false, "2026-03-02", "12:00", "Monday 2 March 2026, 12:00 IST"),
  row(13, "confirmed", true, "2026-03-04", "10:00", VISIT),
  row(14, "confirmed", true, "2026-03-04", "18:30", LATER, { doctor_name: "Dr. Test Iyer", service_name: "Dental check", service_id: 4 }),
  row(15, "confirmed", true, "2026-04-02", "09:00", NEXT_MONTH, { branch_id: 2, branch_name: "Clinic South" }),
];
export const SLOTS = [
  { slot_token: "synthetic-slot-1", label: NEW_TIME, doctor_name: "Dr. Test Rao" },
  { slot_token: "synthetic-slot-2", label: "Friday 6 March 2026, 11:15 IST", doctor_name: "Dr. Test Iyer" },
];
export const HELD = { id: 90, type: "booking", service_name: "Consultation", doctor_name: "Dr. Test Rao", label: NEW_TIME };
export const refusal = (message, more = {}, status = 409) => ({ status, json: { detail: { code: "synthetic", message, ...more } } });
export const FAULT = { status: 500, json: { detail: { code: "internal", message: "Synthetic failure" } } };

// `state.answers["POST /path"]` replaces one answer, once per entry in its list; `state.hold` is awaited.
export async function stubAppointments(page, { rows = ROWS, waiting = null } = {}) {
  const state = { rows: structuredClone(rows), waiting, slots: SLOTS, calls: [], auth: [], bodies: [], answers: {}, hold: null };
  const find = (id) => state.rows.find((r) => r.id === Number(id));
  const stage = (type, id, label) => {
    const { service_name, doctor_name } = find(id);
    state.waiting = { id: 70, type, appointment: Number(id), service_name, doctor_name, label };
    return { json: state.waiting };
  };
  const settle = (message, change) => {
    change(state.waiting);
    state.waiting = null;
    return { json: { message } };
  };
  const answer = (method, path, body) => {
    const [, root, id, verb] = path.split("/");
    if (method === "GET" && path === "/appointments") return { json: { appointments: state.rows } };
    if (path === "/pending-action") return { json: state.waiting };
    if (path === "/availability") return { json: { slots: state.slots, truncated: false, coverage: { message: null } } };
    if (root === "appointments" && verb === "cancel") return stage("cancel", id, find(id).label);
    if (root === "appointments" && verb === "reschedule") return stage("reschedule", id, state.slots.find((s) => s.slot_token === body.slot_token).label);
    if (verb === "discard") {
      const json = { ...state.waiting, status: "discarded" };
      state.waiting = null;
      return { json };
    }
    if (verb === "hold-again") {
      state.waiting = HELD;
      return { status: 201, json: HELD };
    }
    if (root === "holds")
      return settle("Synthetic: your booking is confirmed.", () => state.rows.push({ ...ROWS[2], id: 16, date: "2026-03-06", time: "11:00", label: NEW_TIME }));
    return settle("Synthetic: your change is made.", (w) =>
      Object.assign(find(w.appointment), w.type === "cancel" ? { status: "cancelled", can_change: false } : { date: "2026-03-06", time: "11:00", label: w.label }),
    );
  };
  await page.route(/^[^?]*\/(appointments|availability|pending-actions?|holds)(\/[\w/-]+)?(\?.*)?$/, async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const name = `${request.method()} ${url.pathname}`;
    state.calls.push(name + url.search);
    state.auth.push(request.headers().authorization);
    const body = request.postDataJSON();
    if (body) state.bodies.push(body);
    await state.hold?.(name);
    return route.fulfill(state.answers[name]?.shift() ?? answer(request.method(), url.pathname, body));
  });
  return state;
}
