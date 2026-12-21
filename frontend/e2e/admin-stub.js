import { readFileSync } from "node:fs";

// A stateful stand-in for the admin API, with synthetic data. Shapes follow backend/app/admin_config.py
// and backend/app/api/admin.py. `calls` records "METHOD path"; `auth` the Authorization header of
// each admin call, so a test can see what was sent and what was not.
export const T = JSON.parse(readFileSync(new URL("../src/admin/admin-text.json", import.meta.url), "utf8"));
export const CONTRACT = JSON.parse(readFileSync(new URL("./fixtures/admin-contract.json", import.meta.url), "utf8"));
export const fill = (text, values) => text.replace(/\{(\w+)\}/g, (_, k) => values[k]);

// Not real credentials, but still never printed: an assertion that holds one of these must compare with
// === and assert the boolean (or only key names), never toEqual or toHaveText on a value that contains it,
// because a failing assertion prints both sides.
export const CREDENTIALS = { email: "admin@example.test", password: "not-a-real-password-1", code: "000000" };
export const TOKEN = "admin-token-1";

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
    doctorBranches: new Set([1]), // branches with an active doctor
    shiftsInUse: new Set([1]),
    upcoming: 0, // confirmed upcoming appointments that block a deactivation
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

  await page.route(/\/admin\/(branches|shifts)/, async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    const method = req.method();
    state.calls.push(`${method} ${path}`);
    state.auth.push(req.headers().authorization);
    const body = method === "GET" ? null : req.postDataJSON();
    if (body) state.bodies.push({ method, path, body });
    if (state.slow) await new Promise((resolve) => setTimeout(resolve, state.slow));
    state.answered += 1;
    if (state.expire) return route.fulfill(refusal("session_expired", "Your session has ended."));

    if (path === "/admin/branches" && method === "GET") return route.fulfill({ json: { branches: state.branches.map(wrap) } });
    if (path === "/admin/branches" && method === "POST") {
      if (state.branches.some((b) => b.name === body.name)) return route.fulfill(refusal("already_exists", "That name or email is already in use."));
      const branch = { id: state.nextId++, timezone: "Asia/Kolkata", staffed_hours: {}, ...body, active: false };
      state.branches.push(branch);
      return route.fulfill({ status: 201, json: wrap(branch) });
    }
    const one = /^\/admin\/branches\/(\d+)(\/activate|\/deactivate)?$/.exec(path);
    if (one) {
      const branch = state.branches.find((b) => b.id === Number(one[1]));
      if (!branch) return route.fulfill(refusal("not_found", "No such branch."));
      if (one[2] === "/activate") {
        const missing = [];
        if (!Object.keys(branch.staffed_hours).length) missing.push(reason("staffed_hours"));
        if (!state.doctorBranches.has(branch.id)) missing.push(reason("doctor"));
        if (missing.length) return route.fulfill(refusal("branch_not_ready", "Add " + missing.join(" and ") + " before activating.", { missing }));
        branch.active = true;
        return route.fulfill({ json: wrap(branch) });
      }
      if (one[2] === "/deactivate") {
        if (state.upcoming) return route.fulfill(refusal("has_upcoming_appointments", "Move or cancel upcoming appointments first.", { upcoming_appointments: state.upcoming }));
        branch.active = false;
        return route.fulfill({ json: wrap(branch) });
      }
      if (method === "PATCH") {
        Object.assign(branch, body);
        return route.fulfill({ json: wrap(branch) });
      }
    }

    if (path === "/admin/shifts" && method === "GET") return route.fulfill({ json: { shifts: state.shifts.map(wrap) } });
    if (path === "/admin/shifts" && method === "POST") {
      if (body.start_time === body.end_time) return route.fulfill(validation(CONTRACT.validation.shiftSameTime));
      const shift = { id: state.nextId++, name: body.name, start_time: body.start_time, end_time: body.end_time, crosses_midnight: body.end_time <= body.start_time };
      state.shifts.push(shift);
      return route.fulfill({ status: 201, json: wrap(shift) });
    }
    const shiftOne = /^\/admin\/shifts\/(\d+)$/.exec(path);
    if (shiftOne && method === "PATCH") {
      const shift = state.shifts.find((s) => s.id === Number(shiftOne[1]));
      if (!shift) return route.fulfill(refusal("not_found", "No such shift."));
      if (state.shiftsInUse.has(shift.id)) return route.fulfill(refusal("shift_in_use", "Doctors work this shift."));
      const next = { ...shift, ...body };
      if (next.start_time === next.end_time) return route.fulfill(refusal("invalid_shift", "A shift cannot start and end at the same time."));
      Object.assign(shift, next, { crosses_midnight: next.end_time <= next.start_time });
      return route.fulfill({ json: wrap(shift) });
    }
    return route.fulfill({ status: 404, json: {} });
  });
  return state;
}

export async function signIn(page, route = "branches") {
  await page.goto(`/admin.html#/${route}`);
  await page.getByLabel(T.login.email).fill(CREDENTIALS.email);
  await page.getByLabel(T.login.password).fill(CREDENTIALS.password);
  await page.getByLabel(T.login.code).fill(CREDENTIALS.code);
  await page.getByRole("button", { name: T.login.submit }).click();
}
