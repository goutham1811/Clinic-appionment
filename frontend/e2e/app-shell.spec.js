import { readFileSync } from "node:fs";
import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { CREDENTIALS, ENROLMENT, T, stubAdmin } from "./admin-stub.js";
import { stubAppointments } from "./appointments-stub.js";
import { NORTH } from "./dashboard-stub.js";

// The unified shell (issue #217, decision 59): one page, one sidebar per role, the existing staff and
// admin screens inside it. The backend is stubbed with synthetic data; that the API itself refuses the
// wrong role is proved in backend/tests/test_shell_role_access.py.
const A = JSON.parse(readFileSync(new URL("../src/app/app-text.json", import.meta.url), "utf8"));
const L = JSON.parse(readFileSync(new URL("../src/legal-text.json", import.meta.url), "utf8"));
const EMERGENCY = "If this is a medical emergency, call 112 or 108 now.";
const PHONE = { width: 390, height: 844 };
const DESKTOP = { width: 1280, height: 800 };
const MENU = {
  visitor: ["Patient Chat", "Privacy", "Patient sign-in", "Staff sign-in"],
  patient: ["Dashboard", "Patient Chat", "My Appointments", "Privacy"],
  staff: ["Dashboard", "Appointments", "Patient Management", "Staff Schedule", "Privacy"],
  admin: ["Dashboard", "Appointments", "Staff Management", "Doctor Management", "Services and Pricing", "Reports", "Privacy Management", "Settings"],
};
const PATIENT_ROW = "Wednesday 4 March 2026, 10:00 IST"; // the one appointment on the stubbed schedule

const menu = (page) => page.getByRole("navigation", { name: A.shell.navLabel });
const sections = (page, name) => page.getByRole("navigation", { name: A.shell.sectionsLabel.replace("{name}", name) });
const h1 = (page, name) => page.getByRole("heading", { level: 1, name, exact: true });
const signOut = (page) => page.getByRole("button", { name: A.shell.signOut, exact: true });
const notes = (page) => page.getByRole("region", { name: A.shell.notifications });

// Staff routes. Every request to the API is kept, so a test can say that nothing was asked.
async function stubStaff(page, { idle = 1800 } = {}) {
  const state = { calls: [], auth: [], logouts: [], hold: null, expire: false };
  const answer = (url, method, status, json) =>
    page.route(url, async (route) => {
      const request = route.request();
      if (request.method() !== method) return route.fallback();
      state.calls.push(`${method} ${new URL(request.url()).pathname}`);
      state.auth.push(request.headers().authorization);
      if (state.expire) return route.fulfill({ status: 401, json: { detail: { code: "session_expired", message: "Your session has ended." } } });
      await state.hold?.(`${method} ${new URL(request.url()).pathname}`);
      return route.fulfill(status === 204 ? { status } : { status, json });
    });
  await page.route("**/staff/auth/login", (route) =>
    route.fulfill({ json: { session_token: "staff-token-1", session_id: 1, user_id: 2, role: "staff", branch_id: 1, idle_timeout_seconds: idle } }),
  );
  await page.route("**/staff/auth/logout", (route) => {
    state.logouts.push(route.request().headers().authorization);
    return route.fulfill({ status: 204 });
  });
  await answer("**/staff/dashboard", "GET", 200, { ...NORTH, name: "Test branch" });
  await answer("**/branches/1", "GET", 200, { id: 1, name: "Test branch", timezone: "Asia/Kolkata" });
  await answer("**/staff/doctors", "GET", 200, { doctors: [{ id: 7, display_name: "Dr. Test Rao", shift_name: "Morning", working_hours: [] }] });
  await answer("**/staff/calendar**", "GET", 200, {
    appointments: [{ appointment_id: 41, doctor_id: 7, doctor_name: "Dr. Test Rao", service_name: "Consultation", label: PATIENT_ROW, status: "confirmed" }],
  });
  await answer("**/staff/appointments**", "GET", 200, { date_from: "2026-03-04", date_to: "2026-03-10", appointments: [] });
  await answer("**/staff/appointments/41/no-show", "POST", 200, {});
  await answer("**/services", "GET", 200, { services: [] });
  await answer("**/staff/handoffs", "GET", 200, {
    handoffs: [{ id: 3, status: "open", priority: "urgent", reason_code: "urgent", source_agent: "orchestrator", opened_at: "2026-03-04T17:00:00Z" }],
  });
  await answer("**/staff/handoffs/3", "GET", 200, {
    handoff: { id: 3, status: "open", priority: "urgent", reason_code: "urgent", summary: "Synthetic summary", urgent_acknowledged: true },
    messages: [],
  });
  return state;
}

async function fillStaffForm(page) {
  await page.getByLabel(T.login.email).fill(CREDENTIALS.email);
  await page.getByLabel(T.login.password).fill(CREDENTIALS.password);
  await page.getByLabel(T.login.code).fill(CREDENTIALS.code);
  await page.getByRole("button", { name: T.login.submit, exact: true }).click();
}

async function signInOnStaffForm(page) {
  await page.goto("/app.html#/sign-in/staff");
  await fillStaffForm(page);
  await expect(h1(page, "Dashboard")).toBeVisible();
}

// Fills the phone and code form, on the sign-in screen or inside the chat.
async function verifyPhone(page) {
  await page.route("**/auth/otp/request", (route) => route.fulfill({ json: {} }));
  await page.route("**/auth/otp/verify", (route) => route.fulfill({ json: { session_token: "patient-token-1", session_id: 5, expires_at: "2026-03-04T18:00:00Z" } }));
  await page.route("**/handoffs/current", (route) => route.fulfill({ json: { handoff: null, assistant_active: true, desk: null, fallback: null } })); // The top bar asks for it at sign-in.
  await page.getByLabel("Phone number").fill("+910000000000");
  await page.getByRole("button", { name: "Send code" }).click();
  await page.getByLabel("Code", { exact: true }).fill("000000");
  await page.getByRole("button", { name: "Verify" }).click();
}

async function signInPatient(page) {
  await page.goto("/app.html#/sign-in/patient");
  await verifyPhone(page);
  await expect(h1(page, "Dashboard")).toBeVisible();
}

const signInAs = {
  visitor: (page) => page.goto("/app.html"),
  patient: signInPatient,
  staff: async (page) => {
    await stubStaff(page);
    await signInOnStaffForm(page);
  },
  admin: async (page) => {
    await stubAdmin(page);
    await signInOnStaffForm(page);
  },
};

const turn = (...events) => ({ contentType: "application/x-ndjson", body: [...events, { type: "done" }].map((e) => JSON.stringify(e)).join("\n") + "\n" });
const reply = (delta) => turn({ type: "text", delta });
const HOLD = { type: "appointment", kind: "hold", id: 11, doctor_name: "Dr. Test Rao", label: PATIENT_ROW, profile_label: "Profile 1", patient_name: "Test Patient", actions: ["confirm", "discard"] };

// The chat's own routes. `turns` are answered in order; `sent` holds what each message carried.
async function stubChat(page, turns = []) {
  const sent = [];
  const queue = [...turns];
  await page.route("**/branches", (route) => route.fulfill({ json: { branches: [{ id: 1, name: "Clinic North" }, { id: 2, name: "Clinic South" }] } }));
  await page.route("**/assistant/turn", (route) => {
    sent.push({ ...route.request().postDataJSON(), auth: route.request().headers().authorization });
    return route.fulfill(queue.shift() ?? reply("Okay."));
  });
  return sent;
}
const accept = (page) => page.getByRole("button", { name: "I understand, start chat" }).click();
const newChat = (page) => page.getByRole("button", { name: "New chat" });
async function say(page, message) {
  await page.getByLabel("Message").fill(message);
  await page.getByRole("button", { name: "Send", exact: true }).click();
}

// The privacy screens' routes, with a stubbed patient's data. `calls` and `auth` say what was asked, and as whom.
const PRIVACY = { memory: L.memory.title, delete: L.deletion.title, sms: L.consent.title, notice: L.notice.title };
const PERSONAL = ["memory", "delete", "sms"];
const DELETED = "Your request is done: your chats and saved memory are deleted.";
async function stubPrivacy(page) {
  const state = { calls: [], auth: [], sms: true, expire: false, hold: null, facts: [{ id: 1, key: "language", value: "Hindi" }, { id: 2, key: "branch", value: "North" }] };
  await page.route("**/account/**", async (route) => {
    const request = route.request();
    const call = `${request.method()} ${new URL(request.url()).pathname}`;
    state.calls.push(call);
    state.auth.push(request.headers().authorization);
    await state.hold?.(call);
    if (state.expire) return route.fulfill({ status: 401, json: { detail: { code: "session_expired", message: "Your session has ended." } } });
    if (call === "GET /account/memory") return route.fulfill({ json: { facts: state.facts } });
    if (call === "GET /account/consent") return route.fulfill({ json: { sms: state.sms } });
    if (call.endsWith("/account/consent/sms")) {
      state.sms = call.startsWith("PUT");
      return route.fulfill({ json: { sms: state.sms } });
    }
    if (call === "POST /account/deletion-request") return route.fulfill({ json: { message: DELETED } });
    return route.fulfill({ json: { deleted: 1 } });
  });
  return state;
}
const phoneForm = (page) => page.getByRole("form", { name: "Verify your phone" });
async function deleteMyData(page) {
  await page.getByRole("button", { name: L.deletion.openButton }).click();
  await page.getByLabel(L.deletion.confirmCheckbox).check();
  await page.getByRole("button", { name: L.deletion.confirmButton }).click();
}

// Moves inside the page, as a typed or pasted link does. A page load would sign the user out.
const follow = (page, hash) => page.evaluate((to) => { window.location.hash = to; }, hash);

async function oneMainOneHeading(page) {
  await expect(page.locator("main:visible")).toHaveCount(1);
  await expect(page.locator("h1:visible")).toHaveCount(1);
}

async function scan(page) {
  const { violations } = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
  expect(violations.filter((v) => ["serious", "critical"].includes(v.impact)).map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`)).toEqual([]);
}

test.describe("menus", () => {
  for (const role of Object.keys(MENU)) {
    test(`${role} sees that role's menu and nothing else`, async ({ page }) => {
      await signInAs[role](page);
      await expect(menu(page).getByRole("link")).toHaveText(MENU[role]);
      await expect(page.getByText(A.profile[role], { exact: true })).toBeVisible();
      await expect(signOut(page)).toHaveCount(role === "visitor" ? 0 : 1);
    });

    test(`every ${role} menu entry opens a screen with one main and one h1`, async ({ page }) => {
      if (role === "patient") await stubAppointments(page);
      await signInAs[role](page);
      for (const label of MENU[role]) {
        await menu(page).getByRole("link", { name: label, exact: true }).click();
        await expect(menu(page).locator("[aria-current]")).toHaveText([label]);
        // The privacy screens, My Appointments, Patient Management, the staff and admin Appointments and the staff and admin dashboards start at their heading; the others at the content.
        const atHeading = ["Privacy", "My Appointments", "Patient Management"].includes(label) || (label === "Dashboard" && role !== "patient") || label === "Appointments";
        await expect(atHeading ? page.locator("h1:visible") : page.getByRole("main")).toBeFocused();
        await oneMainOneHeading(page);
      }
    });
  }

  test("the chat is the first screen, open without sign-in, with both sign-in entries", async ({ page }) => {
    await page.goto("/app.html");
    const main = page.getByRole("main");
    await expect(h1(page, "Patient Chat")).toBeVisible();
    await expect(main.getByRole("region", { name: "Privacy notice" })).toBeVisible();
    await expect(main.getByRole("link")).toHaveText(["Patient sign-in", "Staff sign-in"]);
    await main.getByRole("link", { name: "Staff sign-in" }).click();
    await expect(h1(page, "Staff sign-in")).toBeVisible();
    await page.goBack();
    await main.getByRole("link", { name: "Patient sign-in" }).click();
    await expect(h1(page, "Patient sign-in")).toBeVisible();
  });

  test("a screen that is not built says so and asks the API for nothing", async ({ page }) => {
    await page.route("**/account/memory", (route) => route.fulfill({ json: { facts: [] } })); // The Privacy screen asks for it.
    await signInPatient(page);
    await menu(page).getByRole("link", { name: "Privacy", exact: true }).click();
    await expect(page.locator("h1:visible")).toBeFocused();
    await page.waitForLoadState("networkidle"); // what the sign-in itself asked for is answered
    const calls = [];
    page.on("request", (request) => {
      if (["fetch", "xhr"].includes(request.resourceType())) calls.push(request.url());
    });
    await menu(page).getByRole("link", { name: "Dashboard", exact: true }).click(); // the patient's is still to come
    await expect(page.getByText(A.soon.title)).toBeVisible();
    expect(calls).toEqual([]);
  });

  test("the admin screens are reached from their menu entries, and none is dropped", async ({ page }) => {
    await signInAs.admin(page);
    const titles = { ...T.nav, notice: L.notice.title };
    const reached = [];
    for (const [entry, names] of Object.entries({
      "Staff Management": ["users"],
      "Doctor Management": ["doctors"],
      "Services and Pricing": ["services"],
      Reports: ["reports", "monitoring"],
      "Privacy Management": ["retention", "notice", "audit"],
      Settings: ["branches", "shifts", "policies", "alerts"],
    })) {
      await menu(page).getByRole("link", { name: entry, exact: true }).click();
      const links = sections(page, entry).getByRole("link");
      await expect(links).toHaveText(names.length > 1 ? names.map((n) => titles[n]) : []);
      for (const name of names) {
        if (names.length > 1) {
          await links.filter({ hasText: titles[name] }).click();
          await expect(sections(page, entry).locator('[aria-current="page"]')).toHaveText(titles[name]);
        }
        await expect(menu(page).locator("[aria-current]")).toHaveText([entry]);
        await expect(page).toHaveURL(new RegExp(`#/admin/${name}$`));
        await expect(page.getByText(A.shell.loading)).toHaveCount(0);
        await oneMainOneHeading(page);
        await expect(page.getByText(A.soon.title)).toHaveCount(0);
        reached.push(name);
      }
    }
    expect(reached.toSorted()).toEqual([...Object.keys(T.nav), "notice"].toSorted());
  });

  test("the admin reads the privacy notice there, with no break-glass access and no patient's privacy page", async ({ page }) => {
    await signInAs.admin(page);
    await menu(page).getByRole("link", { name: "Privacy Management", exact: true }).click();
    await sections(page, "Privacy Management").getByRole("link", { name: L.notice.title, exact: true }).click();
    await expect(h1(page, L.notice.title)).toBeFocused();
    await expect(page.getByRole("main")).toContainText(L.notice.paragraphs[0]);
    await expect(page.getByRole("main").locator("button, input")).toHaveCount(0);
    for (const view of ["memory", "delete", "sms"]) {
      await follow(page, `#/privacy/${view}`);
      await expect(h1(page, A.denied.title)).toBeVisible();
    }
  });

  test("Staff Schedule opens the staff schedule and inbox", async ({ page }) => {
    await signInAs.staff(page);
    await menu(page).getByRole("link", { name: "Staff Schedule", exact: true }).click();
    await expect(page).toHaveURL(/#\/staff\/schedule$/);
    await expect(page.getByText(PATIENT_ROW)).toBeVisible();
    await expect(sections(page, "Staff Schedule").getByRole("link")).toHaveText(["Schedule", "Inbox"]);
    await expect(page.getByText(A.soon.title)).toHaveCount(0);
  });
});

test.describe("a direct link to a screen of another role", () => {
  test("staff opening an admin screen see an access message and no data (STF-05)", async ({ page }) => {
    const admin = await stubAdmin(page);
    const staff = await stubStaff(page); // registered last, so its sign-in answers
    await signInOnStaffForm(page);
    await expect.poll(() => staff.calls.toSorted()).toEqual(["GET /branches/1", "GET /staff/dashboard", "GET /staff/handoffs"]); // their own dashboard, before leaving it
    for (const id of [...Object.keys(T.nav), "appointments", "notice"]) {
      await follow(page, `#/admin/${id}`);
      await expect(h1(page, A.denied.title)).toBeVisible();
      await oneMainOneHeading(page);
    }
    await expect(page.getByText("Clinic North")).toHaveCount(0);
    expect(admin.calls).toEqual([]);
    expect(staff.calls.toSorted()).toEqual(["GET /branches/1", "GET /staff/dashboard", "GET /staff/handoffs"]);
  });

  test("an admin opening a staff screen sees an access message and no appointment (STF-08)", async ({ page }) => {
    const staff = await stubStaff(page);
    await stubAdmin(page);
    await signInOnStaffForm(page);
    for (const id of ["schedule", "inbox"]) {
      await follow(page, `#/staff/${id}`);
      await expect(h1(page, A.denied.title)).toBeVisible();
    }
    await expect(page.getByText(PATIENT_ROW)).toHaveCount(0);
    expect(staff.calls).toEqual([]);
  });

  test("a patient and a visitor get no staff or admin screen", async ({ page }) => {
    const admin = await stubAdmin(page);
    const staff = await stubStaff(page);
    await page.goto("/app.html#/admin/users");
    await expect(h1(page, A.denied.title)).toBeVisible();
    await expect(page.getByText(A.denied.visitor)).toBeVisible();
    await signInPatient(page);
    for (const hash of ["#/admin/users", "#/staff/schedule"]) {
      await follow(page, hash);
      await expect(h1(page, A.denied.title)).toBeVisible();
    }
    expect([...admin.calls, ...staff.calls]).toEqual([]);
  });

  test("an address that is no screen says so", async ({ page }) => {
    for (const hash of ["#/nowhere", "#/admin/constructor", "#/__proto__"]) {
      await page.goto(`/app.html${hash}`);
      await expect(h1(page, A.notFound.title)).toBeVisible();
    }
  });
});

test.describe("sessions", () => {
  test("sign-out clears the screens and ends the server session", async ({ page }) => {
    const state = await stubStaff(page);
    await signInOnStaffForm(page);
    await follow(page, "#/staff/schedule");
    await expect(page.getByText(PATIENT_ROW)).toBeVisible();
    await signOut(page).click();
    await expect(h1(page, "Patient Chat")).toBeVisible();
    await expect(menu(page).getByRole("link")).toHaveText(MENU.visitor);
    await expect(page.getByText(PATIENT_ROW)).toHaveCount(0);
    await expect.poll(() => state.logouts).toEqual(["Bearer staff-token-1"]);
    await page.goBack();
    await expect(h1(page, A.denied.title)).toBeVisible();
    await expect(page.getByText(PATIENT_ROW)).toHaveCount(0);
  });

  test("a sign-out the server does not confirm is reported", async ({ page }) => {
    await stubStaff(page);
    await page.route("**/staff/auth/logout", (route) => route.fulfill({ status: 503, json: {} }));
    await signInOnStaffForm(page);
    await signOut(page).click();
    await expect(notes(page).getByRole("alert")).toHaveText(T.session.signOutFailed);
  });

  test("signing in as another role first signs out, and nothing of the first user is left", async ({ page }) => {
    const staff = await stubStaff(page);
    await signInOnStaffForm(page);
    await follow(page, "#/staff/inbox");
    await page.getByRole("button", { name: /Ticket 3/ }).click();
    await page.getByLabel("Reply text").fill("Synthetic draft");
    await follow(page, "#/sign-in/staff");
    await expect(page.getByLabel(T.login.password)).toHaveCount(0); // no form while someone is signed in
    await stubAdmin(page);
    await page.route("**/staff/auth/logout", (route) => {
      staff.logouts.push(route.request().headers().authorization);
      return route.fulfill({ status: 204 });
    });
    await page.getByRole("button", { name: A.switchUser.submit }).click();
    await fillStaffForm(page);
    await expect(menu(page).getByRole("link")).toHaveText(MENU.admin);
    await expect.poll(() => staff.logouts).toEqual(["Bearer staff-token-1"]);
    await expect(page.getByLabel("Reply text")).toHaveCount(0);
    await expect(page.getByText(/Ticket 3/)).toHaveCount(0);
  });

  test("an answer of the session before is dropped, and starts no request in the next one", async ({ page }) => {
    const staff = await stubStaff(page);
    await signInOnStaffForm(page);
    await follow(page, "#/staff/schedule");
    let release;
    staff.hold = (call) => (call.startsWith("POST") ? new Promise((resolve) => { release = resolve; }) : null);
    // The screen loads its list again after this action. By then someone else is signed in.
    await page.getByRole("button", { name: "No-show" }).click();
    await expect.poll(() => Boolean(release)).toBe(true);
    await signOut(page).click();
    const admin = await stubAdmin(page);
    await follow(page, "#/sign-in/staff");
    await fillStaffForm(page);
    await expect(menu(page).getByRole("link")).toHaveText(MENU.admin);
    const before = staff.calls.length;
    const answered = page.waitForResponse("**/staff/appointments/41/no-show");
    release();
    await answered;
    await follow(page, "#/admin/branches");
    await expect(page.getByText("Clinic North").first()).toBeVisible();
    expect(staff.calls.length).toBe(before);
    expect(staff.auth.every((value) => value === "Bearer staff-token-1")).toBe(true);
    expect(admin.auth.every((value) => value === "Bearer admin-token-1")).toBe(true);
  });

  test("a 401 of the session before does not end the next one", async ({ page }) => {
    const staff = await stubStaff(page);
    let release;
    await page.route("**/staff/calendar**", async (route) => {
      await new Promise((resolve) => { release = resolve; });
      return route.fulfill({ status: 401, json: { detail: { code: "session_expired" } } });
    });
    await signInOnStaffForm(page);
    await follow(page, "#/staff/schedule");
    await expect.poll(() => Boolean(release)).toBe(true);
    await signOut(page).click();
    await follow(page, "#/sign-in/staff");
    await fillStaffForm(page);
    await expect(h1(page, "Dashboard")).toBeVisible();
    const answered = page.waitForResponse("**/staff/calendar**");
    release();
    await answered;
    await menu(page).getByRole("link", { name: "Appointments" }).click();
    await expect(menu(page).getByRole("link")).toHaveText(MENU.staff);
    await expect.poll(() => staff.logouts).toHaveLength(1);
  });

  test("a sign-in answered after the form was left signs nobody in", async ({ page }) => {
    const staff = await stubStaff(page);
    let release;
    await page.route("**/staff/auth/login", async (route) => {
      await new Promise((resolve) => { release = resolve; });
      return route.fallback();
    });
    await page.goto("/app.html#/sign-in/staff");
    await fillStaffForm(page);
    await expect.poll(() => Boolean(release)).toBe(true);
    await follow(page, "#/");
    await expect(h1(page, "Patient Chat")).toBeVisible();
    release();
    await expect.poll(() => staff.logouts).toEqual(["Bearer staff-token-1"]);
    await expect(menu(page).getByRole("link")).toHaveText(MENU.visitor);
  });

  test("a session the server ended returns to the sign-in form with the reason", async ({ page }) => {
    const state = await stubStaff(page);
    await signInOnStaffForm(page);
    // The dashboard's own requests first: a 401 to one of them would end the session before the move below.
    await expect.poll(() => state.calls.toSorted()).toEqual(["GET /branches/1", "GET /staff/dashboard", "GET /staff/handoffs"]);
    state.expire = true;
    await follow(page, "#/staff/schedule");
    await expect(h1(page, "Staff sign-in")).toBeVisible();
    await expect(notes(page).getByRole("alert")).toHaveText(T.session.expired);
    await expect(menu(page).getByRole("link")).toHaveText(MENU.visitor);
  });

  test("an idle session is signed out", async ({ page }) => {
    await page.clock.install();
    await stubStaff(page, { idle: 900 });
    await signInOnStaffForm(page);
    await page.clock.fastForward("16:00");
    await expect(h1(page, "Staff sign-in")).toBeVisible();
    await expect(notes(page).getByRole("alert")).toHaveText(T.session.idle);
  });

  test("a role with no menu here is refused and its session is ended", async ({ page }) => {
    const state = await stubAdmin(page, { role: "privacy_officer" });
    await page.goto("/app.html#/sign-in/staff");
    await fillStaffForm(page);
    await expect(page.getByRole("main").getByRole("alert")).toHaveText(A.signIn.unsupported);
    await expect.poll(() => state.logouts).toEqual(["Bearer admin-token-1"]);
    expect(await page.getByLabel(T.login.password).inputValue()).toBe("");
    await expect(menu(page).getByRole("link")).toHaveText(MENU.visitor);
  });

  test("a refused sign-in keeps the email and clears the password", async ({ page }) => {
    await stubAdmin(page, { loginStatus: 401 });
    await page.goto("/app.html#/sign-in/staff");
    await fillStaffForm(page);
    await expect(page.getByRole("main").getByRole("alert")).toHaveText(T.errors.invalid_credentials);
    expect(await page.getByLabel(T.login.email).inputValue()).toBe(CREDENTIALS.email);
    expect(await page.getByLabel(T.login.password).inputValue()).toBe("");
  });

  test("a reload signs the user out", async ({ page }) => {
    await signInAs.staff(page);
    await page.reload();
    await expect(menu(page).getByRole("link")).toHaveText(MENU.visitor);
    expect(await page.evaluate(() => localStorage.length + sessionStorage.length)).toBe(0);
  });

  test("an inbox draft is kept while another screen is open", async ({ page }) => {
    await signInAs.staff(page);
    await follow(page, "#/staff/inbox");
    await page.getByRole("button", { name: /Ticket 3/ }).click();
    await page.getByLabel("Reply text").fill("Synthetic draft");
    await menu(page).getByRole("link", { name: "Dashboard" }).click();
    await expect(page.getByLabel("Reply text")).toBeHidden();
    await oneMainOneHeading(page);
    await follow(page, "#/staff/inbox");
    await expect(page.getByLabel("Reply text")).toHaveValue("Synthetic draft");
  });

  test("sign-out asks first while a new account's one-time secret is open", async ({ page }) => {
    const U = T.users;
    const state = await stubAdmin(page);
    await signInOnStaffForm(page);
    await follow(page, "#/admin/users");
    await page.getByRole("button", { name: U.add, exact: true }).click();
    const form = page.getByRole("form", { name: U.addTitle });
    await form.getByLabel(U.fieldName).fill("New Account");
    await form.getByLabel(U.fieldEmail).fill("new.account@example.test");
    await form.getByLabel(U.fieldPassword).fill("not-a-real-password-2");
    await form.getByLabel(U.fieldRole).selectOption({ label: U.roles.admin });
    await form.getByRole("button", { name: T.common.save, exact: true }).click();
    await expect(page.getByRole("button", { name: U.enrolShow })).toBeVisible();
    await menu(page).getByRole("link", { name: "Dashboard" }).click();
    await signOut(page).click();
    await expect(page.getByRole("button", { name: U.signOutKeep })).toBeFocused();
    expect(state.logouts).toEqual([]);
    await page.keyboard.press("Escape");
    await expect(signOut(page)).toBeFocused();
    await signOut(page).click();
    await page.getByRole("button", { name: U.signOutYes }).click();
    await expect(menu(page).getByRole("link")).toHaveText(MENU.visitor);
    await expect.poll(() => state.logouts).toHaveLength(1);
    expect((await page.content()).includes(ENROLMENT.totp_secret)).toBe(false);
  });
});

test.describe("the patient chat in the shell (issue #219)", () => {
  test("the conversation, the draft and the branch are kept while another screen is open", async ({ page }) => {
    const long = Array.from({ length: 60 }, (_, i) => `Line ${i + 1}`).join("\n");
    const sent = await stubChat(page, [reply(long)]);
    await page.goto("/app.html");
    await accept(page);
    await page.getByLabel("Branch").selectOption({ label: "Clinic South" });
    await say(page, "When are you open?");
    await expect(page.getByText("Line 60")).toBeInViewport();
    await page.getByLabel("Message").fill("Synthetic draft");
    await menu(page).getByRole("link", { name: "Staff sign-in" }).click();
    await expect(h1(page, "Staff sign-in")).toBeVisible();
    await expect(page.getByText("When are you open?")).toBeHidden();
    await oneMainOneHeading(page);
    await menu(page).getByRole("link", { name: "Patient Chat" }).click();
    await expect(page.getByLabel("Message")).toHaveValue("Synthetic draft");
    await expect(page.getByLabel("Branch")).toHaveValue("2");
    await expect(page.getByText("Line 60")).toBeInViewport(); // at the newest message, not back at the top
    expect(sent).toEqual([{ message: "When are you open?", branch_id: 2, auth: undefined }]);
  });

  test("an answer that arrives while another screen is open is in the chat afterwards", async ({ page }) => {
    await stubChat(page);
    let release;
    await page.route("**/assistant/turn", async (route) => {
      await new Promise((resolve) => { release = resolve; });
      return route.fulfill(reply("Late answer."));
    });
    await page.goto("/app.html");
    await accept(page);
    await say(page, "Hello");
    await expect.poll(() => Boolean(release)).toBe(true);
    await follow(page, "#/sign-in/patient");
    release();
    await follow(page, "#/patient/chat");
    await expect(page.getByText("Late answer.")).toBeVisible();
  });

  test("verifying the phone inside the chat signs the patient in and keeps the conversation", async ({ page }) => {
    const sent = await stubChat(page, [turn({ type: "otp_required" }), turn({ type: "text", delta: "That time is held." }, { type: "ui", component: HOLD })]);
    await page.goto("/app.html");
    await accept(page);
    await say(page, "Book me a doctor");
    await verifyPhone(page);
    await expect(page.getByText("That time is held.")).toBeVisible();
    await expect(page.getByText("Book me a doctor")).toBeVisible();
    await expect(h1(page, "Patient Chat")).toBeVisible();
    await expect(menu(page).getByRole("link")).toHaveText(MENU.patient);
    await expect(page.getByRole("main").getByRole("link", { name: "Staff sign-in" })).toHaveCount(0);
    expect(sent.map((s) => [s.message, s.auth])).toEqual([["Book me a doctor", undefined], ["Book me a doctor", "Bearer patient-token-1"]]);
    await menu(page).getByRole("link", { name: "Dashboard" }).click();
    await expect(page.getByText("That time is held.")).toBeHidden();
    await menu(page).getByRole("link", { name: "Patient Chat" }).click();
    await expect(page.getByRole("button", { name: "Confirm" })).toBeVisible();
  });

  test("New chat clears the conversation and signs the patient out", async ({ page }) => {
    const sent = await stubChat(page);
    await signInPatient(page);
    await follow(page, "#/patient/chat");
    await accept(page);
    await say(page, "First question");
    await expect(page.getByText("Okay.")).toBeVisible();
    await newChat(page).click();
    await expect(h1(page, "Patient Chat")).toBeVisible();
    await expect(menu(page).getByRole("link")).toHaveText(MENU.visitor);
    await accept(page);
    await expect(page.getByText("First question")).toHaveCount(0);
    await say(page, "Second question");
    await expect(page.getByText("Okay.")).toBeVisible();
    expect(sent.map((s) => s.auth)).toEqual(["Bearer patient-token-1", undefined]);
  });

  test("sign-out clears the conversation", async ({ page }) => {
    const sent = await stubChat(page);
    await signInPatient(page);
    await follow(page, "#/patient/chat");
    await accept(page);
    await say(page, "First question");
    await expect(page.getByText("Okay.")).toBeVisible();
    await signOut(page).click();
    await expect(page.getByRole("region", { name: "Privacy notice" })).toBeVisible();
    await expect(page.getByText("First question")).toHaveCount(0);
    await accept(page);
    await say(page, "Second question");
    await expect(page.getByText("Okay.")).toBeVisible();
    expect(sent.map((s) => s.auth)).toEqual(["Bearer patient-token-1", undefined]);
  });

  for (const [role, signIn] of Object.entries({ staff: fillStaffForm, patient: verifyPhone })) {
    test(`signing in as ${role} on the sign-in screen clears a visitor's conversation`, async ({ page }) => {
      await stubStaff(page);
      await stubChat(page);
      await page.goto("/app.html");
      await accept(page);
      await say(page, "Visitor question");
      await expect(page.getByText("Okay.")).toBeVisible();
      await follow(page, `#/sign-in/${role}`);
      await signIn(page);
      await expect(h1(page, "Dashboard")).toBeVisible();
      await expect(page.getByText("Visitor question")).toHaveCount(0);
      await signOut(page).click();
      await expect(page.getByRole("region", { name: "Privacy notice" })).toBeVisible();
      await expect(page.getByText("Visitor question")).toHaveCount(0);
    });
  }

  test("a session that ended is explained in the chat and signs the patient out", async ({ page }) => {
    await stubChat(page, [{ status: 401, json: { detail: { code: "session_expired", message: "Your session has ended." } } }]);
    await signInPatient(page);
    await follow(page, "#/patient/chat");
    await accept(page);
    await say(page, "First question");
    await expect(page.getByText("Your session has ended.")).toBeVisible();
    await expect(page.getByText("First question")).toHaveCount(0);
    await expect(menu(page).getByRole("link")).toHaveText(MENU.visitor);
  });

  test("a late 401 of a cleared chat does not end the next user's session", async ({ page }) => {
    const staff = await stubStaff(page);
    await stubChat(page);
    let release;
    await page.route("**/assistant/turn", async (route) => {
      await new Promise((resolve) => { release = resolve; });
      return route.fulfill({ status: 401, json: { detail: { code: "session_expired", message: "Your session has ended." } } });
    });
    await signInPatient(page);
    await follow(page, "#/patient/chat");
    await accept(page);
    await say(page, "First question");
    await expect.poll(() => Boolean(release)).toBe(true);
    await signOut(page).click();
    await follow(page, "#/sign-in/staff");
    await fillStaffForm(page);
    await expect(h1(page, "Dashboard")).toBeVisible();
    const answered = page.waitForResponse("**/assistant/turn");
    release();
    await answered;
    await follow(page, "#/staff/schedule");
    await expect(page.getByText(PATIENT_ROW)).toBeVisible();
    await expect(menu(page).getByRole("link")).toHaveText(MENU.staff);
    expect(staff.auth.every((value) => value === "Bearer staff-token-1")).toBe(true);
  });
});

test.describe("privacy in the shell (issue #221)", () => {
  test("PRV-10: a visitor reads the notice and the complaint contact without signing in", async ({ page }) => {
    const api = await stubPrivacy(page);
    await page.goto("/app.html");
    await menu(page).getByRole("link", { name: "Privacy", exact: true }).click();
    await expect(page).toHaveURL(/#\/privacy\/notice$/);
    await expect(h1(page, L.notice.title)).toBeFocused();
    for (const words of [...L.notice.paragraphs, L.complaint.contact, L.draftLabel]) await expect(page.getByRole("main").getByText(words, { exact: true })).toBeVisible();
    await expect(phoneForm(page)).toHaveCount(0);
    await oneMainOneHeading(page);
    expect(api.calls).toEqual([]);
  });

  test("the personal pages ask a visitor for the phone code, then open the page that was asked for", async ({ page }) => {
    const api = await stubPrivacy(page);
    await page.goto("/app.html");
    for (const view of PERSONAL) {
      await follow(page, `#/privacy/${view}`);
      await expect(h1(page, PRIVACY[view])).toBeFocused();
      await expect(phoneForm(page)).toContainText(L.site.signInPrompt);
      await oneMainOneHeading(page);
    }
    expect(api.calls).toEqual([]);
    await verifyPhone(page);
    await expect(page.getByRole("switch", { name: L.consent.onLabel })).toBeChecked();
    await expect(page).toHaveURL(/#\/privacy\/sms$/);
    await expect(h1(page, L.consent.title)).toBeFocused();
    await expect(menu(page).getByRole("link")).toHaveText(MENU.patient);
    expect(api.auth).toEqual(["Bearer patient-token-1"]);
  });

  test("PRV-08, PRV-11: a signed-in patient opens every privacy page and signs in only once", async ({ page }) => {
    const api = await stubPrivacy(page);
    await signInPatient(page);
    await menu(page).getByRole("link", { name: "Privacy", exact: true }).click();
    await expect(sections(page, "Privacy").getByRole("link")).toHaveText(Object.values(PRIVACY));
    await expect(h1(page, L.memory.title)).toBeFocused();
    await page.getByRole("button", { name: `${L.memory.deleteOne}language` }).click();
    await expect(page.getByText("Hindi")).toHaveCount(0);
    await expect(page.getByText("North")).toBeVisible();
    await sections(page, "Privacy").getByRole("link", { name: L.consent.title }).click();
    const toggle = page.getByRole("switch", { name: L.consent.onLabel });
    await toggle.click();
    await expect(toggle).not.toBeChecked();
    for (const [view, title] of Object.entries(PRIVACY)) {
      await sections(page, "Privacy").getByRole("link", { name: title }).click();
      await expect(page).toHaveURL(new RegExp(`#/privacy/${view}$`));
      await expect(sections(page, "Privacy").locator('[aria-current="page"]')).toHaveText(title);
      await expect(h1(page, title)).toBeFocused();
      await expect(phoneForm(page)).toHaveCount(0);
      await oneMainOneHeading(page);
    }
    expect(api.calls).toContain("DELETE /account/memory/1");
    expect(api.calls).toContain("DELETE /account/consent/sms");
    expect(new Set(api.auth)).toEqual(new Set(["Bearer patient-token-1"]));
  });

  test("PRV-05: a deletion signs the patient out, clears the chat, and leaves the server's confirmation up", async ({ page }) => {
    const api = await stubPrivacy(page);
    await stubChat(page);
    await signInPatient(page);
    await follow(page, "#/patient/chat");
    await accept(page);
    await say(page, "First question");
    await expect(page.getByText("Okay.")).toBeVisible();
    await follow(page, "#/privacy/delete");
    await deleteMyData(page);
    const done = page.getByRole("main").getByRole("status");
    await expect(done).toContainText(DELETED);
    await expect(done).toContainText(L.deletion.signedOut);
    await expect(menu(page).getByRole("link")).toHaveText(MENU.visitor);
    await expect(h1(page, L.deletion.title)).toBeFocused();
    await oneMainOneHeading(page);
    await expect(page.getByText("First question")).toHaveCount(0);
    await sections(page, "Privacy").getByRole("link", { name: L.notice.title }).click();
    await sections(page, "Privacy").getByRole("link", { name: L.deletion.title }).click();
    await expect(phoneForm(page)).toBeVisible();
    await expect(page.getByText(DELETED)).toHaveCount(0);
    expect(api.calls).toEqual(["POST /account/deletion-request"]);
  });

  test("a deletion answered on another screen still signs the patient out and says so", async ({ page }) => {
    const api = await stubPrivacy(page);
    await signInPatient(page);
    await follow(page, "#/privacy/delete");
    let release;
    api.hold = () => new Promise((resolve) => { release = resolve; });
    await deleteMyData(page);
    await expect.poll(() => Boolean(release)).toBe(true);
    await follow(page, "#/patient/dashboard");
    await expect(h1(page, "Dashboard")).toBeVisible();
    release();
    await expect(h1(page, "Patient sign-in")).toBeVisible();
    await expect(notes(page).getByRole("alert")).toHaveText(L.deletion.signedOut);
    await expect(menu(page).getByRole("link")).toHaveText(MENU.visitor);
  });

  test("a session the server ended clears the page and asks for the phone code there", async ({ page }) => {
    const api = await stubPrivacy(page);
    await signInPatient(page);
    await follow(page, "#/privacy/memory");
    await expect(page.getByText("Hindi")).toBeVisible();
    api.expire = true;
    await page.getByRole("button", { name: `${L.memory.deleteOne}language` }).click();
    await expect(phoneForm(page)).toBeVisible();
    await expect(h1(page, L.memory.title)).toBeVisible();
    await expect(notes(page).getByRole("alert")).toHaveText("Your session has ended.");
    await expect(page.getByText("Hindi")).toHaveCount(0);
    await expect(menu(page).getByRole("link")).toHaveText(MENU.visitor);
  });

  test("sign-out clears the page, and going back shows nothing of the patient", async ({ page }) => {
    const api = await stubPrivacy(page);
    await signInPatient(page);
    await follow(page, "#/privacy/memory");
    await expect(page.getByText("Hindi")).toBeVisible();
    await signOut(page).click();
    await expect(h1(page, "Patient Chat")).toBeVisible();
    await expect(page.getByText("Hindi")).toHaveCount(0);
    await page.goBack();
    await expect(phoneForm(page)).toBeVisible();
    await expect(page.getByText("Hindi")).toHaveCount(0);
    expect(api.calls).toEqual(["GET /account/memory"]);
  });

  test("a role switch clears the page, and staff see only the notice", async ({ page }) => {
    const api = await stubPrivacy(page);
    await stubStaff(page);
    await signInPatient(page);
    let release;
    api.hold = () => new Promise((resolve) => { release = resolve; });
    await follow(page, "#/privacy/memory"); // its answer comes when a staff member is signed in
    await expect.poll(() => Boolean(release)).toBe(true);
    await follow(page, "#/sign-in/staff");
    await page.getByRole("button", { name: A.switchUser.submit }).click();
    await fillStaffForm(page);
    await expect(menu(page).getByRole("link")).toHaveText(MENU.staff);
    const answered = page.waitForResponse("**/account/memory");
    release();
    await answered;
    for (const view of PERSONAL) {
      await follow(page, `#/privacy/${view}`);
      await expect(h1(page, A.denied.title)).toBeVisible();
    }
    await expect(page.getByText("Hindi")).toHaveCount(0);
    await menu(page).getByRole("link", { name: "Privacy", exact: true }).click();
    await expect(h1(page, L.notice.title)).toBeFocused();
    await expect(sections(page, "Privacy")).toHaveCount(0);
    await expect(page.getByRole("main").locator("a, button, input")).toHaveCount(0);
    await oneMainOneHeading(page);
    expect(api.calls).toEqual(["GET /account/memory"]);
  });
});

test.describe("phone", () => {
  test.use({ viewport: PHONE });
  const toggle = (page) => page.getByRole("button", { name: A.shell.menu, exact: true });

  test("the drawer works by keyboard alone", async ({ page }) => {
    await signInAs.staff(page);
    await expect(menu(page)).toBeHidden();
    await toggle(page).focus();
    await page.keyboard.press("Enter");
    await expect(toggle(page)).toHaveAttribute("aria-expanded", "true");
    await expect(menu(page).getByRole("link").first()).toBeFocused();
    await expect(page.getByText(EMERGENCY, { exact: true })).toBeInViewport();
    await page.keyboard.press("Escape");
    await expect(menu(page)).toBeHidden();
    await expect(toggle(page)).toBeFocused();
    await expect(toggle(page)).toHaveAttribute("aria-expanded", "false");
    await page.keyboard.press("Enter");
    await page.keyboard.press("Tab");
    await page.keyboard.press("Enter");
    await expect(h1(page, "Appointments")).toBeFocused();
    await expect(menu(page)).toBeHidden();
  });

  test("while the drawer is open the page behind it cannot be reached", async ({ page }) => {
    await signInAs.staff(page);
    await toggle(page).click();
    await expect(page.locator("main")).toHaveAttribute("inert", "");
    await page.setViewportSize(DESKTOP);
    await expect(page.locator("main")).not.toHaveAttribute("inert", "");
    await expect(menu(page)).toBeVisible();
    await expect(toggle(page)).toBeHidden();
  });
});

for (const [size, viewport] of Object.entries({ phone: PHONE, desktop: DESKTOP })) {
  test.describe(`accessibility at ${size} width (NFR-17)`, () => {
    test.use({ viewport });

    for (const [role, screens] of Object.entries({
      visitor: ["#/", "#/privacy/notice", "#/privacy/memory", "#/sign-in/patient", "#/sign-in/staff", "#/admin/users", "#/nowhere"],
      patient: ["#/patient/dashboard", ...Object.keys(PRIVACY).map((view) => `#/privacy/${view}`)],
      staff: ["#/staff/dashboard", "#/staff/schedule", "#/staff/inbox", "#/privacy/notice", "#/sign-in/staff"],
      admin: ["#/admin/dashboard", "#/admin/appointments", "#/admin/notice", ...Object.keys(T.nav).map((id) => `#/admin/${id}`)],
    })) {
      test(`${role} screens: no serious violation, emergency line shown, no sideways scroll`, async ({ page }) => {
        test.slow();
        await stubPrivacy(page);
        await signInAs[role](page);
        for (const hash of screens) {
          await follow(page, hash);
          await expect(page.locator("h1:visible")).toHaveCount(1);
          await expect(page.getByText(A.shell.loading)).toHaveCount(0);
          if (role === "patient" && hash === "#/privacy/memory") await expect(page.getByText("Hindi")).toBeVisible();
          if (role === "patient" && hash === "#/privacy/sms") await expect(page.getByRole("switch")).toBeVisible();
          if (role === "patient" && hash === "#/privacy/delete") await page.getByRole("button", { name: L.deletion.openButton }).click();
          await expect(page.getByText(EMERGENCY, { exact: true })).toBeInViewport();
          await expect(page).toHaveTitle(/ · Clinic Management System$/);
          await scan(page);
          expect(await page.evaluate(() => [document.documentElement, document.querySelector("main")].map((el) => el.scrollWidth > el.clientWidth)), hash).toEqual([false, false]);
        }
      });
    }

    test("the chat fills the content area, with one main, one h1, the emergency line and no serious violation", async ({ page }) => {
      const long = Array.from({ length: 60 }, (_, i) => `Line ${i + 1}`).join("\n");
      await stubChat(page, [turn({ type: "emergency", text: "Synthetic emergency card" }, { type: "text", delta: long }, { type: "chips", items: ["Clinic hours"] }, { type: "ui", component: HOLD }, { type: "otp_required" })]);
      await page.goto("/app.html");
      await scan(page);
      await accept(page);
      await say(page, "Hello");
      await expect(page.getByLabel("Phone number")).toBeInViewport();
      await oneMainOneHeading(page);
      await expect(h1(page, "Patient Chat")).toBeInViewport();
      await expect(page.getByText(EMERGENCY, { exact: true })).toBeInViewport();
      await expect(newChat(page)).toBeInViewport({ ratio: 1 });
      await expect(page.getByRole("button", { name: "Send", exact: true })).toBeInViewport({ ratio: 1 });
      // Only the conversation scrolls, and the message box sits at the bottom of the content area.
      const gaps = await page.evaluate(() => {
        const main = document.querySelector("main");
        const box = main.getBoundingClientRect();
        const form = document.querySelector('[aria-label="Message"]').form.getBoundingClientRect();
        return { overflow: main.scrollHeight - main.clientHeight, below: box.bottom - form.bottom, left: form.left - box.left, right: box.right - form.right };
      });
      expect(gaps.overflow).toBe(0);
      for (const side of ["below", "left", "right"]) expect(gaps[side], side).toBeLessThanOrEqual(20);
      await scan(page);
      if (size === "phone") {
        await page.getByRole("button", { name: A.shell.menu, exact: true }).click();
        await expect(menu(page)).toBeVisible();
        const line = page.getByText(EMERGENCY, { exact: true });
        await expect(line).toBeInViewport({ ratio: 1 });
        // Nothing is drawn over it: the point in its middle belongs to it.
        expect(await line.evaluate((el) => {
          const r = el.getBoundingClientRect();
          return document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2) === el;
        })).toBe(true);
        await scan(page);
      }
    });

    test("the skip link is the first stop and moves to the content without changing the address", async ({ page }) => {
      await page.goto("/app.html");
      await page.keyboard.press("Tab");
      await expect(page.getByRole("link", { name: A.shell.skip })).toBeFocused();
      await page.keyboard.press("Enter");
      await expect(page.getByRole("main")).toBeFocused();
      expect(new URL(page.url()).hash).toBe("");
    });
  });
}

test("the open drawer has no serious accessibility violation", async ({ page }) => {
  await page.setViewportSize(PHONE);
  await signInAs.admin(page);
  await page.getByRole("button", { name: A.shell.menu, exact: true }).click();
  await scan(page);
});
