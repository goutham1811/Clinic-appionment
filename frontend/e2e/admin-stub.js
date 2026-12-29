import { readFileSync } from "node:fs";
import { expect } from "@playwright/test";
import { CLINIC } from "./dashboard-stub.js";

// A stateful stand-in for the admin API, with synthetic data. Shapes follow backend/app/admin_config.py
// and backend/app/api/admin.py. `calls` records "METHOD path"; `auth` the Authorization header of
// each admin call, so a test can see what was sent and what was not.
export const T = JSON.parse(readFileSync(new URL("../src/admin/admin-text.json", import.meta.url), "utf8"));
export const A = JSON.parse(readFileSync(new URL("../src/app/app-text.json", import.meta.url), "utf8"));
const L = JSON.parse(readFileSync(new URL("../src/legal-text.json", import.meta.url), "utf8"));
export const CONTRACT = JSON.parse(readFileSync(new URL("./fixtures/admin-contract.json", import.meta.url), "utf8"));
export const fill = (text, values) => text.replace(/\{(\w+)\}/g, (_, k) => values[k]);

// Not real credentials, but still never printed: an assertion that holds one of these must compare with
// === and assert the boolean (or only key names), never toEqual or toHaveText on a value that contains it,
// because a failing assertion prints both sides.
export const CREDENTIALS = { email: "admin@example.test", password: "not-a-real-password-1", code: "000000" };
export const TOKEN = "admin-token-1";
// What the answer to a create carries once. Compared with === only, as above.
export const ENROLMENT = { totp_secret: "NOTAREALSECRETNOTAREALSECRET2222", provisioning_uri: "otpauth://totp/Not%20Real?secret=NOTAREALSECRETNOTAREALSECRET2222&issuer=Not%20Real" };

// Fields an admin screen must never show. Added to every payload when `leak` is set.
export const LEAK = {
  patient_name: "Zed Testpatient",
  patient_phone: "+910000009999",
  transcript: "I have chest pain, said the patient",
  appointments: [{ id: 9, patient_name: "Zed Testpatient", label: "Monday 2 March 2026, 10:00 IST" }],
  message_body: "please call me back about my results",
};

const validation = (msg, loc = ["body"]) => ({ status: 422, json: { detail: [{ type: "value_error", loc, msg: `Value error, ${msg}`, input: "x" }] } });
// A refusal, built from the contract: its status comes from the fixture and the extra field it
// carries must be the one the fixture names.
export const refusal = (code, message, extra = {}) => {
  const spec = CONTRACT.refusals[code];
  if (!spec) throw new Error(`${code} is not in the contract`);
  if (Object.keys(extra).join() !== (spec.extra ?? "")) throw new Error(`${code} must carry ${spec.extra ?? "nothing"}`);
  return { status: spec.status, json: { detail: { code, message, ...extra } } };
};
const reason = (name) => {
  if (!CONTRACT.missing.includes(name)) throw new Error(`${name} is not a contract reason`);
  return name;
};

const NOTHING = {
  bookings: { total: 0, confirmed: 0, completed: 0, cancelled: 0, no_show: 0 },
  utilization: { booked_minutes: 0, available_minutes: 0, rate: null },
  cancellation_rate: null,
  no_show_rate: null,
  handoffs: { total: 0, by_reason: {} },
  containment: { verified_conversations: 0, contained: 0, urgent_handoffs: 0, patient_requested_handoffs: 0, counted_in_rate: 0, rate: null },
  anonymous_faq: { answers: 0 },
  anonymous_urgent: { total: 0, by_stage: { keyword: 0, classifier: 0, model: 0 } },
};
const NORTH = {
  bookings: { total: 40, confirmed: 10, completed: 21, cancelled: 6, no_show: 3 },
  utilization: { booked_minutes: 1200, available_minutes: 4800, rate: 0.25 },
  cancellation_rate: 0.15,
  no_show_rate: 0.125,
  handoffs: { total: 9, by_reason: { patient_request: 5, urgent: 4 } },
  containment: { verified_conversations: 50, contained: 32, urgent_handoffs: 4, patient_requested_handoffs: 6, counted_in_rate: 40, rate: 0.8 },
  anonymous_faq: { answers: 17 },
  anonymous_urgent: { total: 5, by_stage: { keyword: 3, classifier: 1, model: 1 } },
};
const REPORTS = {
  branches: [
    { branch_id: 1, name: "Clinic North", ...NORTH },
    { branch_id: 2, name: "Clinic South", ...NOTHING },
  ],
  // As the backend adds them up: the branches, and the urgent messages with no known branch.
  overall: { ...NORTH, anonymous_urgent: { total: 7, by_stage: { keyword: 4, classifier: 2, model: 1 } } },
  anonymous_urgent_no_branch: { total: 2, by_stage: { keyword: 1, classifier: 1, model: 0 } },
};
const MONITORING = {
  counts: { assistant_turns: 321, assistant_turn_failures: 7, assistant_urgent_turns: 12, assistant_anonymous_urgent: 5, assistant_handoffs: 14, handoffs_by_reason_patient_request: 11, handoffs_by_reason_complaint: 3, tool_errors_create_hold_slot_taken: 2, tool_errors_find_slots_timeout: 4, otp_requests: 88, a_new_count: 999 },
  observations: { assistant_turn_ms: { count: 321, avg: 900, p95: 2100 } },
  recent_alerts: [
    { code: "handoff_spike", at: "2026-03-01T10:00:00+00:00", count: 14, window_s: 600 },
    { code: "allowlist_violation", at: "2026-03-01T18:30:00+00:00", session: "9f8e7d6c5b4a", agent: "faq", tool: "create_hold" },
  ],
  thresholds: { window_s: 600 },
  agents: null,
};
const AUDIT = [
  { id: 60, at: "2026-03-01T19:30:00+00:00", actor: "user:1", action: "admin.doctor.update", entity: "doctor", entity_id: "1", before: { shift_id: 1 }, after: { shift_id: 2 } },
  { id: 59, at: "2026-03-01T19:00:00+00:00", actor: "system", action: "staff.account_locked", entity: "user", entity_id: "2", before: { failed_logins: 4, locked_until: null }, after: { failed_logins: 5, locked_until: "2026-03-01T19:15:00+00:00" } },
  { id: 58, at: "2026-03-01T18:50:00+00:00", actor: "unknown", action: "staff.login", entity: "user", entity_id: null, before: null, after: { result: "failed" } },
  { id: 57, at: "2026-03-01T18:40:00+00:00", actor: "user:99", action: "admin.branch.update", entity: "branch", entity_id: "1", before: { staffed_hours: {}, name: "Clinic Old" }, after: { staffed_hours: { days: "daily", from: "08:00", to: "20:00" }, name: "Clinic North" } },
  { id: 56, at: "2026-03-01T18:20:00+00:00", actor: "operations:night-shift", action: "staff.break_glass_unlock", entity: "user", entity_id: "2", before: { failed_logins: 5, locked_until: "2026-03-01T18:30:00+00:00" }, after: { failed_logins: 0, locked_until: null } },
];

export async function stubAdmin(page, { role = "admin", idle = 1800, slow = 0, leak = false, loginStatus = 200 } = {}) {
  const state = {
    branches: [
      { id: 1, name: "Clinic North", address: "1 Test Road", phone: "+910000000001", emergency_contact: "+910000000002", timezone: "Asia/Kolkata", staffed_hours: { days: "daily", from: "00:00", to: "24:00" }, active: true },
      { id: 2, name: "Clinic South", address: "2 Test Road", phone: "+910000000003", emergency_contact: "+910000000004", timezone: "Asia/Kolkata", staffed_hours: {}, active: false },
    ],
    shifts: [
      { id: 1, name: "Morning", start_time: "06:00", end_time: "14:00", crosses_midnight: false },
      { id: 2, name: "Overnight", start_time: "22:00", end_time: "06:00", crosses_midnight: true },
    ],
    // Services, doctors and policies (#171, PR B), and the specialties a new service or doctor is
    // given (GET /admin/specialties, issue #180, merged in #183).
    specialties: [
      { id: 1, name: "General medicine" },
      { id: 2, name: "Night care" },
      { id: 3, name: "Paediatrics" },
    ],
    services: [
      { id: 1, name: "General consultation", specialty_id: 1, appointment_type: "consultation", duration_min: 30, buffer_min: 0, price: "500.00", price_version: 1, prep_instructions: null, active: true },
      { id: 2, name: "Follow-up visit", specialty_id: 1, appointment_type: "follow_up", duration_min: 15, buffer_min: 5, price: "300.00", price_version: 2, prep_instructions: "Bring earlier reports.", active: true },
      { id: 3, name: "Night check", specialty_id: 2, appointment_type: "consultation", duration_min: 20, buffer_min: 0, price: "650.00", price_version: 1, prep_instructions: null, active: false },
    ],
    doctors: [
      { id: 1, branch_id: 1, specialty_id: 1, shift_id: 1, display_name: "Dr. Test Rao", bio: "General physician.", active: true },
      { id: 2, branch_id: 1, specialty_id: 2, shift_id: 2, display_name: "Dr. Test Iyer", bio: null, active: false },
    ],
    hours: { 1: [0, 1, 2, 3, 4].map((weekday) => ({ weekday, start_time: "06:00", end_time: "14:00" })), 2: [5, 6].map((weekday) => ({ weekday, start_time: "22:00", end_time: "06:00" })) },
    links: { 1: [{ service_id: 1, price_override: null }, { service_id: 2, price_override: "450.00" }], 2: [] }, // doctor_services
    policies: [
      { key: "booking_window_days", title: "Booking window (days ahead)", body: null, value: 60, version: 1, updated_by: null },
      { key: "cancellation_terms", title: "Cancellation terms", body: "Cancel any time before the appointment starts.", value: null, version: 2, updated_by: 1 },
      { key: "min_notice_hours", title: "Minimum notice (hours)", body: null, value: 2, version: 1, updated_by: null },
    ],
    policyMinimum: { booking_window_days: 1, min_notice_hours: 0 }, // the backend's POLICY_RULES for these keys
    retention: Object.entries(CONTRACT.retentionClasses).map(([data_class, keep_days]) => ({ data_class, keep_days })),
    retentionWithoutPurger: new Set(), // classes the retention job does not delete
    doctorUpcoming: 0, // confirmed upcoming appointments that block a doctor's deactivation or an unassign
    specialtyUpcoming: 0, // confirmed upcoming appointments for the old specialty's services that block a move to another
    doctorBranches: new Set([1]), // branches with an active doctor
    shiftsInUse: new Set([1]),
    upcoming: 0, // confirmed upcoming appointments that block a deactivation
    // Staff accounts and lockout alerts (#171, PR C). The stub signs in as user 1.
    users: [
      { id: 1, role: "admin", branch_id: null, name: "First Admin", email: "first.admin@example.test", last_login_at: "2026-03-01T18:45:00+00:00", locked: false, active: true },
      { id: 2, role: "staff", branch_id: 1, name: "Test Desk", email: "desk@example.test", last_login_at: "2026-02-28T04:30:00+00:00", locked: true, active: true },
      { id: 3, role: "privacy_officer", branch_id: null, name: null, email: "privacy@example.test", last_login_at: null, locked: false, active: true },
      { id: 4, role: "agent_operator", branch_id: null, name: "Test Operator", email: "operator@example.test", last_login_at: null, locked: true, active: true },
    ],
    alerts: [
      { id: 2, kind: "account_locked", user_id: 2, created_at: "2026-03-01T19:00:00+00:00" },
      { id: 1, kind: "account_locked", user_id: 99, created_at: "2026-02-27T06:15:00+00:00" },
    ],
    // Reports, monitoring and the audit log (#171, PR D). Counts and codes only, as the backend answers.
    reports: structuredClone(REPORTS),
    monitoring: structuredClone(MONITORING),
    audit: structuredClone(AUDIT),
    dashboard: structuredClone(CLINIC),
    shiftConflicts: [], // appointments that block a doctor's shift change
    queries: [],
    hold: null, // (call) => promise: an answer already worked out waits for it, so a test can deliver it late
    calls: [],
    auth: [],
    loginBodies: [],
    bodies: [],
    logouts: [],
    expire: false,
    slow, // milliseconds each admin answer is held; a test may change it
    answered: 0, // admin answers sent
    nextId: 10,
  };
  // PostgreSQL jsonb returns object keys shorter first, then alphabetical ("to", "days", "from"),
  // not in the order they were sent. The stub answers the same way, so a page that compares
  // staffed hours by key order is caught.
  const jsonbOrder = (value) =>
    Array.isArray(value) || value === null || typeof value !== "object"
      ? value
      : Object.fromEntries(Object.keys(value).sort((a, b) => a.length - b.length || a.localeCompare(b)).map((k) => [k, jsonbOrder(value[k])]));
  const wrap = (row) => {
    const out = "staffed_hours" in row ? { ...row, staffed_hours: jsonbOrder(row.staffed_hours) } : row;
    return leak ? { ...out, ...LEAK } : out;
  };

  await page.route("**/staff/auth/login", async (route) => {
    state.loginBodies.push(route.request().postDataJSON());
    if (loginStatus === 401) return route.fulfill(refusal("invalid_credentials", "Email, password or code is wrong."));
    return route.fulfill({ json: { session_token: TOKEN, session_id: 1, user_id: 1, role, branch_id: role === "admin" ? null : 1, idle_timeout_seconds: idle } });
  });
  await page.route("**/staff/auth/logout", (route) => {
    state.logouts.push(route.request().headers().authorization);
    return route.fulfill({ status: 204 });
  });

  // Not /src/privacy/: those are the dev server's own files, which the unified app loads.
  await page.route(/\/admin\/(branches|shifts|services|doctors|policies|retention|specialties|users|reports|monitoring|audit|dashboard)|\/staff\/(users|alerts)|(?<!\/src)\/privacy\//, async (route) => {
    const req = route.request();
    const { pathname: path, searchParams: query } = new URL(req.url());
    const method = req.method();
    state.calls.push(`${method} ${path}`);
    if (query.size) state.queries.push({ path, query: Object.fromEntries(query) });
    state.auth.push(req.headers().authorization);
    const body = method === "GET" ? null : req.postDataJSON();
    if (body) state.bodies.push({ method, path, body });
    if (state.slow) await new Promise((resolve) => setTimeout(resolve, state.slow));
    state.answered += 1;
    if (state.expire) return route.fulfill(refusal("session_expired", "Your session has ended."));

    // The answer as it is now, before any hold. With `leak` a refusal carries the patient fields too.
    const reply = async ({ status = 200, json }) => {
      const answer = JSON.stringify(leak ? leakInto(json) : json);
      await state.hold?.(`${method} ${path}`);
      return route.fulfill({ status, contentType: "application/json", body: answer });
    };

    if (path === "/admin/branches" && method === "GET") return reply({ json: { branches: state.branches.map(wrap) } });
    if (path === "/admin/branches" && method === "POST") {
      if (state.branches.some((b) => b.name === body.name)) return reply(refusal("already_exists", "That name or email is already in use."));
      const branch = { id: state.nextId++, timezone: "Asia/Kolkata", staffed_hours: {}, ...body, active: false };
      state.branches.push(branch);
      return reply({ status: 201, json: wrap(branch) });
    }
    const one = /^\/admin\/branches\/(\d+)(\/activate|\/deactivate)?$/.exec(path);
    if (one) {
      const branch = state.branches.find((b) => b.id === Number(one[1]));
      if (!branch) return reply(refusal("not_found", "No such branch."));
      if (one[2] === "/activate") {
        const missing = [];
        if (!Object.keys(branch.staffed_hours).length) missing.push(reason("staffed_hours"));
        if (!state.doctorBranches.has(branch.id)) missing.push(reason("doctor"));
        if (missing.length) return reply(refusal("branch_not_ready", "Add " + missing.join(" and ") + " before activating.", { missing }));
        branch.active = true;
        return reply({ json: wrap(branch) });
      }
      if (one[2] === "/deactivate") {
        if (state.upcoming) return reply(refusal("has_upcoming_appointments", "Move or cancel upcoming appointments first.", { upcoming_appointments: state.upcoming }));
        branch.active = false;
        return reply({ json: wrap(branch) });
      }
      if (method === "PATCH") {
        Object.assign(branch, body);
        return reply({ json: wrap(branch) });
      }
    }

    if (path === "/admin/shifts" && method === "GET") return reply({ json: { shifts: state.shifts.map(wrap) } });
    if (path === "/admin/shifts" && method === "POST") {
      if (body.start_time === body.end_time) return reply(validation(CONTRACT.validation.shiftSameTime));
      const shift = { id: state.nextId++, name: body.name, start_time: body.start_time, end_time: body.end_time, crosses_midnight: body.end_time <= body.start_time };
      state.shifts.push(shift);
      return reply({ status: 201, json: wrap(shift) });
    }
    const shiftOne = /^\/admin\/shifts\/(\d+)$/.exec(path);
    if (shiftOne && method === "PATCH") {
      const shift = state.shifts.find((s) => s.id === Number(shiftOne[1]));
      if (!shift) return reply(refusal("not_found", "No such shift."));
      if (state.shiftsInUse.has(shift.id)) return reply(refusal("shift_in_use", "Doctors work this shift."));
      const next = { ...shift, ...body };
      if (next.start_time === next.end_time) return reply(refusal("invalid_shift", "A shift cannot start and end at the same time."));
      Object.assign(shift, next, { crosses_midnight: next.end_time <= next.start_time });
      return reply({ json: wrap(shift) });
    }
    const other = configRoute(state, method, path, body, query);
    if (other) return reply(other);
    return route.fulfill({ status: 404, json: {} });
  });
  return state;
}

// The backend's checks for PR B's routes (backend/app/api/admin.py, app/admin_config.py), with the
// refusals and messages built from the contract.
const MAX_POLICY_INT = 10000;
const MAX_SERVICE_MINUTES = 1440;
const money = (value) => (typeof value === "string" && /^\d{1,8}(\.\d{1,2})?$/.test(value.trim()) ? Number(value).toFixed(2) : null);
const wholeMinutes = (value, min) => Number.isInteger(value) && value >= min && value <= MAX_SERVICE_MINUTES;
const fieldError = (field, msg = "Input should be valid") => ({ status: 422, json: { detail: [{ type: "value_error", loc: ["body", field], msg, input: "x" }] } });
const byName = (a, b) => a.name.localeCompare(b.name) || a.id - b.id;

// Every row of an answer (a service, a doctor, a policy, a doctor's service) and every refusal gets the
// patient fields.
const leakInto = (value) =>
  Array.isArray(value)
    ? value.map(leakInto)
    : value && typeof value === "object"
      ? { ...Object.fromEntries(Object.entries(value).map(([k, v]) => [k, leakInto(v)])), ...(["id", "key", "data_class", "service_id", "user_id", "branch_id", "code", "loc", "counts", "entries", "bookings", "by_stage", "keyword"].some((k) => k in value) ? LEAK : {}) }
      : value;

function details(state, doctor) {
  const services = state.links[doctor.id]
    .map((link) => ({ link, service: state.services.find((s) => s.id === link.service_id) }))
    .sort((a, b) => byName(a.service, b.service))
    .map(({ link, service }) => ({ service_id: service.id, name: service.name, price: service.price, price_override: link.price_override }));
  return { ...doctor, working_hours: state.hours[doctor.id] ?? [], services };
}

// A 422 entry with the limit the contract gives for the field, under the ctx key its type uses. A
// limit the contract does not give is a mistake in the stub, not a default.
const limitError = (field, type) => {
  const key = CONTRACT.validationTypes[type];
  const limit = CONTRACT.limits[field]?.[key];
  if (limit === undefined) throw new Error(`the contract gives no ${key} for ${field}`);
  return { status: 422, json: { detail: [{ type, loc: ["body", field], msg: "Input is out of range", input: "x", ctx: { [key]: limit } }] } };
};
// A text field as the backend's create models read it: stripped, required or optional, at most its limit.
function textRefusal(body, field, required) {
  const value = body[field];
  if (value === undefined || value === null) return required ? fieldError(field, "Field required") : null;
  if (typeof value !== "string") return fieldError(field);
  const stripped = value.trim();
  if (required && !stripped) return limitError(field, "string_too_short");
  if (stripped.length > CONTRACT.limits[field].max_length) return limitError(field, "string_too_long");
  return null;
}
function minutesRefusal(value, field) {
  if (!Number.isInteger(value)) return fieldError(field, "Input should be a valid integer");
  const limit = CONTRACT.limits[field];
  if ("gt" in limit && value <= limit.gt) return limitError(field, "greater_than");
  if ("ge" in limit && value < limit.ge) return limitError(field, "greater_than_equal");
  if (value > limit.le) return limitError(field, "less_than_equal");
  return null;
}
const idRefusal = (body, field) => (Number.isInteger(body[field]) ? null : fieldError(field, "Input should be a valid integer"));

// POST /admin/services: the model's checks in field order, then the length of a day, then the specialty.
function createService(state, body) {
  const refused =
    textRefusal(body, "name", true) ??
    idRefusal(body, "specialty_id") ??
    textRefusal(body, "appointment_type", true) ??
    minutesRefusal(body.duration_min, "duration_min") ??
    minutesRefusal(body.buffer_min ?? 0, "buffer_min") ??
    (money(body.price) === null ? fieldError("price") : null) ??
    textRefusal(body, "prep_instructions", false);
  if (refused) return refused;
  if (body.duration_min + (body.buffer_min ?? 0) > MAX_SERVICE_MINUTES) return refusal("invalid_service", "Duration and buffer together cannot exceed 1440 minutes.");
  if (!state.specialties.some((s) => s.id === body.specialty_id)) return refusal("not_found", `No such specialty: ${body.specialty_id}.`);
  const service = {
    id: state.nextId++,
    name: body.name.trim(),
    specialty_id: body.specialty_id,
    appointment_type: body.appointment_type.trim(),
    duration_min: body.duration_min,
    buffer_min: body.buffer_min ?? 0,
    price: money(body.price),
    price_version: 1,
    prep_instructions: body.prep_instructions == null ? null : body.prep_instructions.trim(),
    active: CONTRACT.createdActive,
  };
  state.services.push(service);
  return { status: 201, json: service };
}

// POST /admin/doctors: the model's checks, then the branch, specialty and shift, then the services.
function createDoctor(state, body) {
  const weekdays = body.weekdays ?? [0, 1, 2, 3, 4, 5, 6];
  const serviceIds = body.service_ids ?? [];
  const refused =
    idRefusal(body, "branch_id") ??
    idRefusal(body, "specialty_id") ??
    idRefusal(body, "shift_id") ??
    textRefusal(body, "display_name", true) ??
    textRefusal(body, "bio", false) ??
    (Array.isArray(weekdays) && weekdays.length === 0 ? limitError("weekdays", "too_short") : null);
  if (refused) return refused;
  if (!state.branches.some((b) => b.id === body.branch_id)) return refusal("not_found", `No such branch: ${body.branch_id}.`);
  if (!state.specialties.some((s) => s.id === body.specialty_id)) return refusal("not_found", `No such specialty: ${body.specialty_id}.`);
  const shift = state.shifts.find((s) => s.id === body.shift_id);
  if (!shift) return refusal("not_found", `No such shift: ${body.shift_id}.`);
  for (const id of serviceIds) {
    const svc = state.services.find((s) => s.id === id);
    if (!svc) return refusal("not_found", `No such service: ${id}.`);
    if (!svc.active) return refusal("service_inactive", `Service ${id} is not active.`);
  }
  const doctor = {
    id: state.nextId++,
    branch_id: body.branch_id,
    specialty_id: body.specialty_id,
    shift_id: body.shift_id,
    display_name: body.display_name.trim(),
    bio: body.bio == null ? null : body.bio.trim(),
    active: CONTRACT.createdActive,
  };
  state.doctors.push(doctor);
  state.links[doctor.id] = serviceIds.map((service_id) => ({ service_id, price_override: null }));
  state.hours[doctor.id] = [...weekdays].sort((a, b) => a - b).map((weekday) => ({ weekday, start_time: shift.start_time, end_time: shift.end_time }));
  return { status: 201, json: doctor };
}

// POST /admin/users: the model's checks, then the branch, then the email. The enrolment is in this
// answer only.
function createUser(state, body) {
  const email = String(body.email ?? "").trim();
  const password = String(body.password ?? "").trim();
  if (!CONTRACT.createUserRoles.includes(body.role)) return fieldError("role");
  if (email.length > CONTRACT.limits.email.max_length) return limitError("email", "string_too_long");
  if (!/^[^@\s]+@[^@\s]+$/.test(email)) return { status: 422, json: { detail: [{ type: CONTRACT.emailType, loc: ["body", "email"], msg: "String should match pattern", input: "x" }] } };
  if (password.length < CONTRACT.limits.password.min_length) return limitError("password", "string_too_short");
  if (password.length > CONTRACT.limits.password.max_length) return limitError("password", "string_too_long");
  const refused = textRefusal(body, "name", false);
  if (refused) return refused;
  const branch_id = body.branch_id ?? null;
  if ((body.role === "staff") !== (branch_id !== null)) return validation("the role and the branch do not agree");
  if (branch_id !== null && !state.branches.some((b) => b.id === branch_id)) return refusal("not_found", `No such branch: ${branch_id}.`);
  if (state.users.some((u) => u.email === email)) return refusal("already_exists", "That name or email is already in use.");
  const user = { id: state.nextId++, role: body.role, branch_id, name: body.name?.trim() ?? null, email, last_login_at: null, locked: false, active: true };
  state.users.push(user);
  return { status: 201, json: { user_id: user.id, role: user.role, branch_id, ...ENROLMENT } };
}

// PATCH /admin/users/{id}: the refusals in the order the backend checks them. The caller is user 1.
function updateUser(state, id, body) {
  const unknown = Object.keys(body).filter((k) => !CONTRACT.updateUserFields.includes(k));
  if (unknown.length) throw new Error(`PATCH /admin/users takes no ${unknown.join()}`);
  const user = state.users.find((u) => u.id === id && CONTRACT.createUserRoles.includes(u.role));
  if (!user) return refusal("not_found", "No such user.");
  const role = body.role ?? user.role;
  const active = body.active ?? user.active;
  const moves = role !== user.role;
  if (!moves && body.branch_id != null && body.branch_id !== user.branch_id) return refusal("branch_not_allowed", "The branch can be changed only together with the role.");
  if (!moves && active === user.active) return { json: pick(CONTRACT.userFields, user) };
  if (id === 1) return refusal("cannot_change_self", "Another admin must change your account.");
  const activeAdmin = (u) => u.role === "admin" && u.active;
  if (activeAdmin(user) && !state.users.some((u) => u.id !== id && activeAdmin(u))) return refusal("last_active_admin", "This is the last active admin.");
  if (!activeAdmin(state.users.find((u) => u.id === 1))) return { status: CONTRACT.breakGlass.status, json: { detail: { code: CONTRACT.breakGlass.code, message: "Your role cannot do this." } } };
  if (moves && role === "staff") {
    if (body.branch_id == null) return refusal("branch_required", "A staff account needs a branch.");
    if (!state.branches.some((b) => b.id === body.branch_id)) return refusal("not_found", `No such branch: ${body.branch_id}.`);
  }
  if (moves) user.branch_id = role === "staff" ? body.branch_id : null;
  Object.assign(user, { role, active });
  return { json: pick(CONTRACT.userFields, user) };
}

// GET /admin/reports: the period as the backend checks it, and a block built from the contract's fields.
const DAY = 86_400_000;
const pick = (names, row) => Object.fromEntries(names.map((name) => {
  if (!(name in row)) throw new Error(`the stub gives no ${name}`);
  return [name, row[name]];
}));
const urgentCounts = (counts) => ({ ...pick(CONTRACT.reportPartFields.anonymous_urgent, counts), by_stage: pick(CONTRACT.anonymousUrgentStages, counts.by_stage) });
const reportBlock = (block) => ({
  ...pick(CONTRACT.reportBlockFields, block),
  ...Object.fromEntries(Object.entries(CONTRACT.reportPartFields).map(([part, names]) => [part, pick(names, block[part])])),
  anonymous_urgent: urgentCounts(block.anonymous_urgent),
});
function report(state, query) {
  const [start, end] = [query.get("start"), query.get("end")];
  const days = (Date.parse(end) - Date.parse(start)) / DAY;
  if (!(days > 0 && days <= CONTRACT.reportMaxDays)) return { status: 422, json: { detail: "The period must run from one date up to a later date." } };
  const id = query.get("branch_id");
  const branches = state.reports.branches.filter((b) => id === null || b.branch_id === Number(id));
  return {
    json: {
      start,
      end,
      branches: branches.map((b) => ({ ...pick(CONTRACT.reportBranchKeys, b), ...reportBlock(b) })),
      overall: reportBlock(id === null ? state.reports.overall : (branches[0] ?? NOTHING)),
      anonymous_urgent_no_branch: id === null ? urgentCounts(state.reports.anonymous_urgent_no_branch) : null,
    },
  };
}

// GET /admin/audit: newest first, action as a prefix, before as the last id of the page before.
function auditPage(state, query) {
  const prefix = query.get("action") ?? "";
  const before = query.get("before");
  const limit = Number(query.get("limit") ?? 50);
  const rows = state.audit.filter((e) => e.action.startsWith(prefix) && (before === null || e.id < Number(before)));
  const entries = rows.slice(0, limit).map((e) => pick(CONTRACT.auditFields, e));
  return { json: { entries, next_before: rows.length > limit ? entries.at(-1).id : null } };
}

// PATCH shift_id on a doctor: the same days with the new shift's hours, every day if there were none.
function moveToShift(state, doctor, shift) {
  const days = state.hours[doctor.id]?.length ? state.hours[doctor.id].map((h) => h.weekday) : [0, 1, 2, 3, 4, 5, 6];
  state.hours[doctor.id] = days.map((weekday) => ({ weekday, start_time: shift.start_time, end_time: shift.end_time }));
}

function configRoute(state, method, path, body, query) {
  if (path === "/admin/reports" && method === "GET") return report(state, query);
  if (path === "/admin/monitoring" && method === "GET") return { json: pick(CONTRACT.monitoringFields, state.monitoring) };
  if (path === "/admin/dashboard" && method === "GET") return { json: state.dashboard };
  if (path === "/admin/audit" && method === "GET") return auditPage(state, query);
  if (method === "POST" && CONTRACT.breakGlass.routes.includes(path.replace(/\/\d+/, "/{id}")))
    return { status: CONTRACT.breakGlass.status, json: { detail: { code: CONTRACT.breakGlass.code, message: "Your role cannot do this." } } };
  if (path === "/admin/users" && method === "GET") return { json: { users: state.users } };
  if (path === "/admin/users" && method === "POST") return createUser(state, body);
  const account = /^\/admin\/users\/(\d+)$/.exec(path);
  if (account && method === "PATCH") return updateUser(state, Number(account[1]), body);
  if (path === "/staff/alerts" && method === "GET") return { json: { alerts: state.alerts } };
  const unlock = /^\/staff\/users\/(\d+)\/unlock$/.exec(path);
  if (unlock && method === "POST") {
    if (Number(unlock[1]) === 1) return refusal("cannot_unlock_self", "Another admin must unlock your account.");
    const user = state.users.find((u) => u.id === Number(unlock[1]));
    if (!user) return refusal("not_found", "No such user.");
    user.locked = false;
    return { json: CONTRACT.unlockAnswer };
  }
  if (path === "/admin/specialties" && method === "GET") return { json: { specialties: [...state.specialties].sort(byName) } };
  if (path === "/admin/services" && method === "GET") return { json: { services: [...state.services].sort(byName) } };
  if (path === "/admin/services" && method === "POST") return createService(state, body);
  const service = /^\/admin\/services\/(\d+)$/.exec(path);
  if (service && method === "PATCH") {
    const row = state.services.find((s) => s.id === Number(service[1]));
    if (!row) return refusal("not_found", "No such service.");
    const next = { ...row };
    for (const [key, value] of Object.entries(body)) {
      if (key === "price") {
        if (money(value) === null) return fieldError("price");
        next.price = money(value);
      } else if (key === "duration_min" || key === "buffer_min") {
        if (!wholeMinutes(value, key === "duration_min" ? 1 : 0)) return fieldError(key);
        next[key] = value;
      } else if (key === "name" || key === "appointment_type") {
        if (typeof value !== "string" || !value.trim()) return fieldError(key);
        next[key] = value.trim();
      } else next[key] = value;
    }
    if (next.duration_min + next.buffer_min > MAX_SERVICE_MINUTES) return refusal("invalid_service", "Duration and buffer together cannot exceed 1440 minutes.");
    if (next.price !== row.price) next.price_version = row.price_version + 1;
    Object.assign(row, next);
    return { json: row };
  }

  if (path === "/admin/doctors" && method === "GET") return { json: { doctors: [...state.doctors].sort((a, b) => a.display_name.localeCompare(b.display_name) || a.id - b.id) } };
  if (path === "/admin/doctors" && method === "POST") return createDoctor(state, body);
  const doctorOne = /^\/admin\/doctors\/(\d+)$/.exec(path);
  if (doctorOne) {
    const doctor = state.doctors.find((d) => d.id === Number(doctorOne[1]));
    if (!doctor) return refusal("not_found", "No such doctor.");
    if (method === "GET") return { json: details(state, doctor) };
    if (method === "PATCH") {
      if (body.display_name !== undefined && !String(body.display_name).trim()) return fieldError("display_name");
      if (body.active === false && doctor.active && state.doctorUpcoming)
        return refusal("has_upcoming_appointments", "Move or cancel this doctor's upcoming appointments first.", { upcoming_appointments: state.doctorUpcoming });
      if (body.specialty_id !== undefined && body.specialty_id !== doctor.specialty_id) {
        if (!state.specialties.some((s) => s.id === body.specialty_id)) return refusal("not_found", `No such specialty: ${body.specialty_id}.`);
        if (state.specialtyUpcoming)
          return refusal("has_upcoming_appointments", "Move or cancel this doctor's upcoming appointments for the current specialty's services first.", { upcoming_appointments: state.specialtyUpcoming });
        const assigned = details(state, doctor).services.filter((l) => state.services.find((s) => s.id === l.service_id).specialty_id === doctor.specialty_id);
        if (assigned.length) return refusal("specialty_services_assigned", "Unassign this doctor's services of the current specialty first.", { services: assigned.map((l) => pick(CONTRACT.specialtyServiceFields, l)) });
      }
      if (body.shift_id !== undefined) {
        const shift = state.shifts.find((s) => s.id === body.shift_id);
        if (!shift) return refusal("not_found", `No such shift: ${body.shift_id}.`);
        if (body.shift_id !== doctor.shift_id) {
          if (state.shiftConflicts.length) return refusal("appointment_conflicts", "Appointments fall outside the new hours.", { conflicts: state.shiftConflicts });
          moveToShift(state, doctor, shift);
        }
      }
      Object.assign(doctor, body);
      return { json: doctor };
    }
  }
  const link = /^\/admin\/doctors\/(\d+)\/services\/(\d+)$/.exec(path);
  if (link) {
    const doctorId = Number(link[1]);
    const serviceId = Number(link[2]);
    if (!state.doctors.some((d) => d.id === doctorId)) return refusal("not_found", "No such doctor.");
    const links = state.links[doctorId];
    const current = links.find((l) => l.service_id === serviceId);
    if (method === "PUT") {
      const price = body.price_override;
      if (price !== null && money(price) === null) return fieldError("price_override");
      const svc = state.services.find((s) => s.id === serviceId);
      if (!svc) return refusal("not_found", "No such service.");
      if (!svc.active) return refusal("service_inactive", `Service ${serviceId} is not active.`);
      const stored = price === null ? null : money(price);
      if (current) current.price_override = stored;
      else links.push({ service_id: serviceId, price_override: stored });
      return { json: { doctor_id: doctorId, service_id: serviceId, price_override: stored } };
    }
    if (method === "DELETE") {
      if (!current) return refusal("not_found", "No such doctor service.");
      if (state.doctorUpcoming)
        return refusal("has_upcoming_appointments", "Move or cancel this doctor's upcoming appointments for this service first.", { upcoming_appointments: state.doctorUpcoming });
      links.splice(links.indexOf(current), 1);
      return { json: { doctor_id: doctorId, service_id: serviceId, assigned: false } };
    }
  }

  if (path === "/admin/policies" && method === "GET") return { json: { policies: state.policies } };
  const policy = /^\/admin\/policies\/([a-z0-9_]+)$/.exec(path);
  if (policy && method === "PUT") {
    const key = policy[1];
    const row = state.policies.find((p) => p.key === key);
    for (const name of ["title", "body"]) if (name in body && (typeof body[name] !== "string" || !body[name].trim())) return fieldError(name, "String should have at least 1 character");
    if ("value" in body) {
      const minimum = state.policyMinimum[key];
      if (minimum === undefined) return refusal("invalid_policy", fill(CONTRACT.policyMessages.textOnly, { key }));
      const value = body.value;
      if (!(Number.isInteger(value) && value >= minimum && value <= MAX_POLICY_INT)) return refusal("invalid_policy", fill(CONTRACT.policyMessages.range, { key, min: minimum, max: MAX_POLICY_INT }));
    }
    if (!row) return refusal("not_found", "No such policy.");
    const changed = Object.entries(body).filter(([name, value]) => row[name] !== value);
    if (changed.length) Object.assign(row, Object.fromEntries(changed), { version: row.version + 1, updated_by: 1 });
    return { json: row };
  }
  if (path === "/admin/retention" && method === "GET") return { json: { retention: state.retention.map((row) => pick(CONTRACT.retentionFields, { ...row, editable: !notEditable(state, row.data_class) })) } };
  const retention = /^\/admin\/retention\/([a-z0-9_]+)$/.exec(path);
  if (retention && method === "PUT") return setRetention(state, retention[1], body);
  return null;
}

const notEditable = (state, dataClass) => CONTRACT.retentionNotEditable.includes(dataClass) || state.retentionWithoutPurger.has(dataClass);

// PUT /admin/retention/{data_class}: the model's check of the number, then the refusals in the
// backend's order (set_retention in app/admin_config.py).
function setRetention(state, dataClass, body) {
  const invalid = minutesRefusal(body.keep_days, "keep_days");
  if (invalid) return invalid;
  const row = state.retention.find((r) => r.data_class === dataClass);
  if (!row) return refusal("not_found", `No such data class: ${dataClass}.`);
  if (dataClass === "memory_fact") return refusal("kept_until_deleted", `${dataClass} is kept until the patient deletes it, so it takes no period.`);
  if (state.retentionWithoutPurger.has(dataClass)) return refusal("retention_not_enforced", `The retention job does not delete ${dataClass}, so it takes no period.`);
  const limit = (name) => (name === dataClass ? body.keep_days : (state.retention.find((r) => r.data_class === name)?.keep_days ?? Infinity));
  if (dataClass.startsWith("handoff_") && limit("handoff_text") > limit("handoff_metadata"))
    return refusal("handoff_text_outlives_metadata", "Handoff text is deleted with its ticket, so handoff_text cannot be kept longer than handoff_metadata.");
  const before = row.keep_days;
  row.keep_days = body.keep_days;
  const shortened = before === null || body.keep_days < before;
  const message = shortened ? `The period was shortened from ${before ?? "no limit"} to ${body.keep_days} days. Nothing was deleted now; the next retention run deletes what is past the new period.` : null;
  return { json: pick(CONTRACT.retentionChangeFields, { ...row, shortened, message }) };
}

// The content of the one page. Its top bar has an alert and a status of its own, for the shell's notices.
export const status = (page) => page.getByRole("main").getByRole("status");
export const alert = (page) => page.getByRole("main").getByRole("alert");
const heading = (page, name) => page.getByRole("main").getByRole("heading", { level: 1, name, exact: true });

// The server ended the session: the sign-in form, with the reason in the top bar and focus at the content.
export async function expectSessionOver(page, message = T.session.expired) {
  await expect(heading(page, A.signIn.staff)).toBeVisible();
  await expect(page.getByRole("main")).toBeFocused();
  await expect(page.getByRole("region", { name: A.shell.notifications }).getByRole("alert")).toHaveText(message);
}

// A move to another screen leaves focus at the content, which is named after the screen, so that Tab goes
// on from the top of it: first through the section links, if the menu entry has several screens.
export async function expectArrived(page, title) {
  await expect(heading(page, title)).toBeVisible();
  await expect(page.getByRole("main")).toBeFocused();
}
export async function pastSections(page) {
  const links = page.getByRole("main").getByRole("navigation").getByRole("link");
  const count = await links.count();
  for (let i = 0; i < count; i += 1) await page.keyboard.press("Tab");
  await expect(links.last()).toBeFocused();
}

// The user signed out: the first screen of a visitor, with no notice and focus at the content.
export async function expectSignedOut(page) {
  await expect(heading(page, "Patient Chat")).toBeVisible();
  await expect(page.getByRole("main")).toBeFocused();
  await expect(page.getByRole("region", { name: A.shell.notifications }).getByRole("alert")).toHaveText("");
}

// Also signs in again on a page already open: only the part after "#" changes, so nothing is loaded anew.
export async function signIn(page, route = "branches") {
  await page.goto(`/#/sign-in/staff?next=admin/${route}`);
  await page.getByLabel(T.login.email).fill(CREDENTIALS.email);
  await page.getByLabel(T.login.password).fill(CREDENTIALS.password);
  await page.getByLabel(T.login.code).fill(CREDENTIALS.code);
  await page.getByRole("button", { name: T.login.submit }).click();
}

// The menu entry that holds each admin screen, and its screens in order, as src/app/menu.js has them. The
// entry's link opens the first; the others are section links above the content.
const ENTRIES = {
  "Staff Management": ["users"],
  "Doctor Management": ["doctors"],
  "Services and Pricing": ["services"],
  Reports: ["reports", "monitoring"],
  "Privacy Management": ["retention", "notice", "audit"],
  Settings: ["branches", "shifts", "policies", "alerts"],
};
const entryOf = (route) => Object.entries(ENTRIES).find(([, screens]) => screens.includes(route));
const menu = (page) => page.getByRole("navigation", { name: A.shell.navLabel });
export const menuLink = (page, route) => menu(page).getByRole("link", { name: entryOf(route)[0], exact: true });
export const sectionLink = (page, route) =>
  page.getByRole("main").getByRole("navigation").getByRole("link", { name: T.nav[route], exact: true });

// Goes to an admin screen by the links an admin has: from the open drawer on a phone, then the section.
export async function visit(page, route) {
  const [, screens] = entryOf(route);
  if (!screens.some((screen) => page.url().endsWith(`#/admin/${screen}`)) || screens.length === 1) {
    const drawer = page.getByRole("button", { name: A.shell.menu, exact: true });
    if (await drawer.isVisible()) await drawer.click();
    await menuLink(page, route).click();
    if (route === screens[0]) return;
  }
  await sectionLink(page, route).click();
}

// What the shell itself asks for, on any screen: the page, the branches for a visitor's chat, and the two
// lists that the top bar counts locked accounts from.
export const SHELL_PATHS = ["/", "/branches", "/staff/alerts", "/admin/users"];

// ---- every word on screen comes from a wording file or from the API ----

// The menus, which src/app/menu.js names in place: a visitor's, seen at sign-in, and the admin's.
const VISITOR_MENU = ["Patient Chat", "Privacy"];
export const MENU = ["Dashboard", "Appointments", "Staff Management", "Doctor Management", "Services and Pricing", "Reports", "Privacy Management", "Settings"];

const PLACEHOLDER = /\{(\w+)\}/;
const NUMBER = /^\d[\d,]*(\.\d+)?%?$/; // a count, a price, a share or an account number
const TIME = /^\d{2}:\d{2}$/;
const LONG_DAY = "\\d{1,2} (January|February|March|April|May|June|July|August|September|October|November|December),? \\d{4}";
const DATE = new RegExp(`^${LONG_DAY}$`);
const WHEN = new RegExp(`^\\w+day,? ${LONG_DAY}(,| at) \\d{2}:\\d{2} [ap]m (IST|GMT\\+5:30)$`, "i");
const NAMES = ["name", "doctor", "service", "specialty", "from", "field"]; // filled with words, so never a bare number
const textLeaves = (node) => (typeof node === "string" ? [node.trim()] : Object.entries(node).flatMap(([k, v]) => (k.startsWith("_") ? [] : textLeaves(v))));
const LINKS = ["one", "many"].map((n) => A.notifications.admin[n] + A.notifications.admin.goTo); // a notice's accessible name
const WORDING = [...textLeaves(T), ...textLeaves(A), ...textLeaves(L), ...VISITOR_MENU, ...MENU, ...LINKS];
const LITERALS = new Set(WORDING.filter((t) => !PLACEHOLDER.test(t)));
const TEMPLATES = WORDING.filter((t) => PLACEHOLDER.test(t)).map((t) => t.split(/\{(\w+)\}/)); // words, placeholder, words, …
const values = (v) => (v && typeof v === "object" ? Object.values(v).flatMap(values) : v === null || v === undefined ? [] : [String(v).trim()]);

// Whether a text is a wording-file sentence, an API value, or a sentence whose every filled-in part is one
// of these in turn. "Error 409: refused" has the shape of "{field}: {after}", and is still reported.
const checker = (data) => {
  const known = (t) => LITERALS.has(t) || data.has(t);
  const list = (t) => [", ", T.missing.join].some((by) => t.includes(by) && t.split(by).every(known));
  const filled = (t, [words, name, ...rest]) => {
    if (!t.startsWith(words)) return false;
    if (name === undefined) return t === words;
    const after = t.slice(words.length);
    for (let end = 1; end <= after.length; end += 1) {
      if (rest[0] && !after.startsWith(rest[0], end)) continue;
      if (filled(after.slice(end), rest) && part(after.slice(0, end), name)) return true;
    }
    return false;
  };
  const sentence = (t) => TEMPLATES.some((template) => filled(t, template));
  const part = (t, name) => known(t) || list(t) || TIME.test(t) || DATE.test(t) || WHEN.test(t) || (NUMBER.test(t) && !NAMES.includes(name)) || (!t.includes("\n") && sentence(t));
  return (t) => known(t) || list(t) || sentence(t);
};

// What the page shows (a visitor's chat is kept, hidden, behind other screens), as text or as a text attribute, that is neither the
// wording files' nor the API's. `secrets` are left out inside the page, so a failure can never print them;
// what a field holds is the admin's own typing and is not looked at.
export async function strangers(page, api, { secrets = [] } = {}) {
  const found = await page.locator("body").evaluate((el, hidden) => {
    const out = [];
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    for (let n = walker.nextNode(); n; n = walker.nextNode()) if (!["SCRIPT", "STYLE", "TEXTAREA"].includes(n.parentElement?.tagName) && !n.parentElement?.closest("[hidden]")) out.push(n.textContent.trim());
    const attributes = ["aria-label", "title", "placeholder", "alt", "aria-description"];
    for (const node of [el, ...el.querySelectorAll("*")]) if (!node.closest("[hidden]")) for (const a of attributes) out.push((node.getAttribute(a) ?? "").trim());
    return out.filter((t) => t && !hidden.some((s) => t.includes(s)));
  }, secrets);
  const { branches, shifts, services, doctors, policies, specialties, users, monitoring, audit } = api;
  const shown = [...monitoring.recent_alerts.map((a) => a.code), ...audit.flatMap((e) => [e.before?.name, e.after?.name, e.actor.replace("operations:", "")])]; // the codes and names those pages show as they came
  const ok = checker(new Set(values([branches, shifts, services, doctors, policies, specialties, users, shown])));
  return found.filter((t) => !ok(t));
}
