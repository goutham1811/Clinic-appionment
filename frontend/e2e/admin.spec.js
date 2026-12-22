import { expect, test } from "@playwright/test";
import { CONTRACT, CREDENTIALS, LEAK, T, TOKEN, fill, signIn, stubAdmin } from "./admin-stub.js";

// Issue #171, PR A: admin sign-in, the navigation shell, Branches and Shifts. The backend is stubbed
// with synthetic data; the rules behind it are the backend's (backend/tests/test_admin_config.py).
// Test IDs: STF-17 (a new branch is offered only after activation), STF-08 and STF-16 (no patient
// identity, transcript or appointment row on any admin screen), NFR-17 (keyboard walk here; the axe
// scan is in a11y.spec.js). A screen-reader pass and the clinic-team review are human steps.

const heading = (page, name) => page.getByRole("heading", { level: 1, name });
const status = (page) => page.getByRole("status");
const alert = (page) => page.getByRole("alert");
const card = (page, name) => page.getByRole("listitem").filter({ has: page.getByRole("heading", { name, level: 2 }) });

test.describe("sign-in", () => {
  test("an admin signs in with the authenticator code and the session is a Bearer token", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page);
    await expect(heading(page, T.branches.title)).toBeVisible();
    // Key names and boolean equality only: a failing diff must never print the password or the code.
    expect(api.loginBodies).toHaveLength(1);
    expect(Object.keys(api.loginBodies[0]).sort()).toEqual(["email", "password", "totp_code"]);
    expect(api.loginBodies[0].email === CREDENTIALS.email).toBe(true);
    expect(api.loginBodies[0].password === CREDENTIALS.password).toBe(true);
    expect(api.loginBodies[0].totp_code === CREDENTIALS.code).toBe(true);
    await expect.poll(() => api.auth.length).toBeGreaterThan(0); // the list request can land after the heading shows
    expect(api.auth.every((a) => a === `Bearer ${TOKEN}`)).toBe(true);
  });

  test("a staff session is refused in plain words, nothing is stored, and the server session is ended", async ({ page }) => {
    const api = await stubAdmin(page, { role: "staff" });
    await signIn(page);
    await expect(alert(page)).toHaveText(T.login.notAdmin);
    await expect(heading(page, T.login.title)).toBeVisible();
    expect(api.calls).toEqual([]); // no admin request was made with that session
    expect(api.logouts).toHaveLength(1);
    expect(api.logouts[0] === `Bearer ${TOKEN}`).toBe(true);
  });

  test("wrong credentials show the server's refusal in the page's words", async ({ page }) => {
    await stubAdmin(page, { loginStatus: 401 });
    await signIn(page);
    await expect(alert(page)).toHaveText(T.errors.invalid_credentials);
  });

  test("the sign-in form logs nothing: no password, code or token reaches the console or an error", async ({ page }) => {
    await stubAdmin(page);
    const seen = [];
    page.on("console", (m) => seen.push(m.text()));
    page.on("pageerror", (e) => seen.push(String(e)));
    await signIn(page);
    await expect(heading(page, T.branches.title)).toBeVisible();
    expect(seen.some((s) => [CREDENTIALS.password, CREDENTIALS.code, TOKEN].some((secret) => s.includes(secret)))).toBe(false);
  });

  test("the STAFF portal still refuses an admin", async ({ page }) => {
    await stubAdmin(page, { role: "admin" });
    await page.goto("/");
    await page.getByLabel("Email").fill(CREDENTIALS.email);
    await page.getByLabel("Password").fill(CREDENTIALS.password);
    await page.getByLabel("Authenticator code").fill(CREDENTIALS.code);
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page.getByText("This portal is for front-desk staff.")).toBeVisible();
    await expect(page.getByRole("button", { name: "Inbox" })).toHaveCount(0);
  });

  test("sign out clears the screen and returns to sign-in", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page);
    await page.getByRole("button", { name: T.site.signOut }).click();
    await expect(heading(page, T.login.title)).toBeFocused();
    expect(api.logouts).toHaveLength(1);
    expect(api.logouts[0] === `Bearer ${TOKEN}`).toBe(true);
    await expect(page.getByText("Clinic North")).toHaveCount(0);
  });
});

test.describe("session end", () => {
  test("the idle sign-out uses the idle time the server returned, not a number in the page", async ({ page }) => {
    await page.clock.install();
    await stubAdmin(page, { idle: 600 });
    await signIn(page);
    await expect(heading(page, T.branches.title)).toBeVisible();
    await expect(page.getByRole("heading", { level: 2 }).first()).toBeVisible(); // the branch list has been answered
    await page.clock.fastForward(590 * 1000);
    await expect(heading(page, T.branches.title)).toBeVisible();
    await page.clock.fastForward(20 * 1000);
    await expect(heading(page, T.login.title)).toBeFocused();
    await expect(alert(page)).toHaveText(T.session.idle);
  });

  test("a request resets the idle timer", async ({ page }) => {
    await page.clock.install();
    await stubAdmin(page, { idle: 600 });
    await signIn(page);
    await expect(heading(page, T.branches.title)).toBeVisible();
    await page.clock.fastForward(500 * 1000);
    await page.getByRole("link", { name: T.nav.shifts }).click();
    await expect(heading(page, T.shifts.title)).toBeVisible();
    await page.clock.fastForward(500 * 1000);
    await expect(heading(page, T.shifts.title)).toBeVisible();
  });

  test("signing out while a request is in flight never re-arms the idle timer", async ({ page }) => {
    await page.clock.install();
    const api = await stubAdmin(page, { idle: 600 });
    await signIn(page);
    await expect(heading(page, T.branches.title)).toBeVisible();
    api.slow = 1500;
    const before = api.answered;
    await page.getByRole("link", { name: T.nav.shifts }).click(); // a request is now in flight
    await page.getByRole("button", { name: T.site.signOut }).click();
    await expect(heading(page, T.login.title)).toBeFocused();
    await expect.poll(() => api.answered, { timeout: 8000 }).toBeGreaterThan(before); // the answer has come back
    await page.clock.fastForward(1000 * 1000);
    await expect(heading(page, T.login.title)).toBeVisible();
    await expect(alert(page)).toHaveText(""); // no idle or expired notice from a timer the sign-out should have ended
  });

  test("a refused session (401) signs out with the expired notice", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page);
    await expect(heading(page, T.branches.title)).toBeVisible();
    await expect(page.getByRole("heading", { level: 2 }).first()).toBeVisible(); // the branch list has been answered
    api.expire = true;
    await page.getByRole("link", { name: T.nav.shifts }).click();
    await expect(heading(page, T.login.title)).toBeFocused();
    await expect(alert(page)).toHaveText(T.session.expired);
  });
});

test.describe("branches (STF-17)", () => {
  test("a new branch is created inactive; activation names what is missing; then it goes live", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page);
    await page.getByRole("button", { name: T.branches.add }).click();
    const form = page.getByRole("form", { name: T.branches.addTitle });
    await form.getByLabel(T.branches.fieldName).fill("Clinic East");
    await form.getByLabel(T.branches.fieldAddress).fill("3 Test Road");
    await form.getByLabel(T.branches.fieldPhone).fill("+910000000005");
    await form.getByLabel(T.branches.fieldEmergency).fill("+910000000006");
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toHaveText(fill(T.branches.created, { name: "Clinic East" }));
    const east = card(page, "Clinic East");
    await expect(east).toContainText(T.branches.statusInactive);
    expect(api.bodies.find((b) => b.method === "POST").body.staffed_hours).toBeUndefined();

    // Activation fails for both reasons, in plain words.
    await east.getByRole("button", { name: fill(T.branches.activate, { name: "Clinic East" }) }).click();
    const both = [T.missing.staffed_hours, T.missing.doctor].join(T.missing.join);
    await expect(alert(page)).toHaveText(fill(T.errors.branch_not_ready, { missing: both }));
    await expect(east).toContainText(T.branches.statusInactive);

    // Add staffed hours, add a doctor (outside this page), then activate.
    await east.getByRole("button", { name: fill(T.branches.editButton, { name: "Clinic East" }) }).click();
    const edit = page.getByRole("form", { name: fill(T.branches.editTitle, { name: "Clinic East" }) });
    await edit.getByLabel(T.branches.hoursFrom).fill("08:00");
    await edit.getByLabel(T.branches.hoursTo).fill("20:00");
    await edit.getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toHaveText(fill(T.branches.updated, { name: "Clinic East" }));
    expect(api.bodies.find((b) => b.method === "PATCH").body).toEqual({ staffed_hours: { days: "daily", from: "08:00", to: "20:00" } });
    await expect(east).toContainText(fill(T.branches.hoursRange, { days: T.branches.hoursEvery, from: "08:00", to: "20:00" }));
    await east.getByRole("button", { name: fill(T.branches.activate, { name: "Clinic East" }) }).click();
    await expect(alert(page)).toHaveText(fill(T.errors.branch_not_ready, { missing: T.missing.doctor }));
    api.doctorBranches.add(api.branches.find((b) => b.name === "Clinic East").id);
    await east.getByRole("button", { name: fill(T.branches.activate, { name: "Clinic East" }) }).click();
    await expect(status(page)).toHaveText(fill(T.branches.activated, { name: "Clinic East" }));
    await expect(east).toContainText(T.branches.statusActive);
    await expect(east.getByRole("button", { name: /Activate/ })).toHaveCount(0);
  });

  test("saving staffed hours exactly as the server sent them sends nothing, whatever order the keys come in", async ({ page }) => {
    const api = await stubAdmin(page); // the stub answers in PostgreSQL jsonb key order: to, days, from
    await signIn(page);
    const north = card(page, "Clinic North");
    expect(Object.keys(api.branches[0].staffed_hours)).toEqual(["days", "from", "to"]); // stored as sent
    await north.getByRole("button", { name: fill(T.branches.editButton, { name: "Clinic North" }) }).click();
    await page.getByRole("form", { name: fill(T.branches.editTitle, { name: "Clinic North" }) }).getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toHaveText(T.common.nothingChanged);
    expect(api.calls.filter((c) => c.startsWith("PATCH"))).toHaveLength(0);
  });

  test("changing only the name does not send the staffed hours", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page);
    await card(page, "Clinic North").getByRole("button", { name: fill(T.branches.editButton, { name: "Clinic North" }) }).click();
    const edit = page.getByRole("form", { name: fill(T.branches.editTitle, { name: "Clinic North" }) });
    await edit.getByLabel(T.branches.fieldName).fill("Clinic North 2");
    await edit.getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toHaveText(fill(T.branches.updated, { name: "Clinic North 2" }));
    expect(Object.keys(api.bodies.at(-1).body)).toEqual(["name"]);
  });

  test("chosen weekdays are sent as a list; all seven as daily", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page);
    await card(page, "Clinic South").getByRole("button", { name: fill(T.branches.editButton, { name: "Clinic South" }) }).click();
    const edit = page.getByRole("form", { name: fill(T.branches.editTitle, { name: "Clinic South" }) });
    await edit.getByLabel(T.weekdays.sat).uncheck();
    await edit.getByLabel(T.weekdays.sun).uncheck();
    await edit.getByLabel(T.branches.hoursFrom).fill("09:00");
    await edit.getByLabel(T.branches.hoursTo).fill("17:00");
    await edit.getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toHaveText(fill(T.branches.updated, { name: "Clinic South" }));
    expect(api.bodies.at(-1).body.staffed_hours).toEqual({ days: ["mon", "tue", "wed", "thu", "fri"], from: "09:00", to: "17:00" });
  });

  test("a duplicate name shows the API's refusal in plain words and keeps the form", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page);
    await page.getByRole("button", { name: T.branches.add }).click();
    const form = page.getByRole("form", { name: T.branches.addTitle });
    await form.getByLabel(T.branches.fieldName).fill("Clinic North");
    await form.getByLabel(T.branches.fieldAddress).fill("x");
    await form.getByLabel(T.branches.fieldPhone).fill("1");
    await form.getByLabel(T.branches.fieldEmergency).fill("2");
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(alert(page)).toHaveText(T.errors.already_exists);
    await expect(form).toBeVisible();
  });

  test("deactivating needs a confirm step; a refusal shows only the count", async ({ page }) => {
    const api = await stubAdmin(page);
    api.upcoming = 3;
    await signIn(page);
    const north = card(page, "Clinic North");
    await north.getByRole("button", { name: fill(T.branches.deactivate, { name: "Clinic North" }) }).click();
    expect(api.calls.filter((c) => c.includes("deactivate"))).toHaveLength(0); // one click is not enough
    await north.getByRole("button", { name: T.branches.confirmYes }).click();
    await expect(alert(page)).toHaveText(fill(T.errors.has_upcoming_appointments, { count: 3 }));
    await expect(north).toContainText(T.branches.statusActive);
    api.upcoming = 0;
    await north.getByRole("button", { name: fill(T.branches.deactivate, { name: "Clinic North" }) }).click();
    await north.getByRole("button", { name: T.branches.confirmYes }).click();
    await expect(status(page)).toHaveText(fill(T.branches.deactivated, { name: "Clinic North" }));
    await expect(north).toContainText(T.branches.statusInactive);
  });
});

test.describe("the stub's rows are the contract's rows", () => {
  const sorted = (list) => [...list].sort();
  test("every branch and shift the stub serves, and creates, has exactly the contract's fields", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page);
    await page.getByRole("button", { name: T.branches.add }).click();
    const form = page.getByRole("form", { name: T.branches.addTitle });
    await form.getByLabel(T.branches.fieldName).fill("Clinic West");
    await form.getByLabel(T.branches.fieldAddress).fill("4 Test Road");
    await form.getByLabel(T.branches.fieldPhone).fill("+910000000007");
    await form.getByLabel(T.branches.fieldEmergency).fill("+910000000008");
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toHaveText(fill(T.branches.created, { name: "Clinic West" }));
    await page.getByRole("link", { name: T.nav.shifts }).click();
    await page.getByRole("button", { name: T.shifts.add }).click();
    const shift = page.getByRole("form", { name: T.shifts.addTitle });
    await shift.getByLabel(T.shifts.fieldName).fill("Evening");
    await shift.getByLabel(T.shifts.fieldStart).fill("14:00");
    await shift.getByLabel(T.shifts.fieldEnd).fill("22:00");
    await shift.getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toHaveText(fill(T.shifts.created, { name: "Evening" }));
    expect(api.branches).toHaveLength(3);
    expect(api.shifts).toHaveLength(3);
    for (const row of api.branches) expect(sorted(Object.keys(row))).toEqual(sorted(CONTRACT.branchFields));
    for (const row of api.shifts) expect(sorted(Object.keys(row))).toEqual(sorted(CONTRACT.shiftFields));
  });
});

test.describe("shifts", () => {
  test("add a shift; the overnight shift shows it ends the next day", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "shifts");
    await expect(heading(page, T.shifts.title)).toBeVisible();
    await expect(card(page, "Overnight")).toContainText(T.shifts.overnight);
    await page.getByRole("button", { name: T.shifts.add }).click();
    const form = page.getByRole("form", { name: T.shifts.addTitle });
    await form.getByLabel(T.shifts.fieldName).fill("Evening");
    await form.getByLabel(T.shifts.fieldStart).fill("14:00");
    await form.getByLabel(T.shifts.fieldEnd).fill("22:00");
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toHaveText(fill(T.shifts.created, { name: "Evening" }));
    await expect(card(page, "Evening")).toContainText(fill(T.shifts.range, { start: "14:00", end: "22:00" }));
    expect(api.bodies.at(-1).body).toEqual({ name: "Evening", start_time: "14:00", end_time: "22:00" });
  });

  test("the API's 422 for equal start and end is shown in plain words, on add and on edit", async ({ page }) => {
    const api = await stubAdmin(page);
    api.shiftsInUse.clear();
    await signIn(page, "shifts");
    await page.getByRole("button", { name: T.shifts.add }).click();
    const form = page.getByRole("form", { name: T.shifts.addTitle });
    await form.getByLabel(T.shifts.fieldName).fill("Same");
    await form.getByLabel(T.shifts.fieldStart).fill("10:00");
    await form.getByLabel(T.shifts.fieldEnd).fill("10:00");
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(alert(page)).toHaveText(T.errors.invalid_shift);
    await form.getByRole("button", { name: T.common.cancel }).click();
    await card(page, "Morning").getByRole("button", { name: fill(T.shifts.editButton, { name: "Morning" }) }).click();
    const edit = page.getByRole("form", { name: fill(T.shifts.editTitle, { name: "Morning" }) });
    await edit.getByLabel(T.shifts.fieldEnd).fill("06:00");
    await edit.getByRole("button", { name: T.common.save }).click();
    await expect(alert(page)).toHaveText(T.errors.invalid_shift);
  });

  test("a shift that doctors work cannot be edited: the 409 is explained", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "shifts");
    await card(page, "Morning").getByRole("button", { name: fill(T.shifts.editButton, { name: "Morning" }) }).click();
    const edit = page.getByRole("form", { name: fill(T.shifts.editTitle, { name: "Morning" }) });
    await edit.getByLabel(T.shifts.fieldName).fill("Early");
    await edit.getByRole("button", { name: T.common.save }).click();
    await expect(alert(page)).toHaveText(T.errors.shift_in_use);
  });

  test("a time in the wrong form (API validation) gets plain words, not the raw detail", async ({ page }) => {
    await stubAdmin(page);
    await page.route("**/admin/shifts", (route) =>
      route.request().method() === "POST"
        ? route.fulfill({ status: 422, json: { detail: [{ type: "string_pattern_mismatch", loc: ["body", "start_time"], msg: "String should match pattern '^([01]\\d|2[0-3]):[0-5]\\d$'", input: "25:00" }] } })
        : route.fallback(),
    );
    await signIn(page, "shifts");
    await page.getByRole("button", { name: T.shifts.add }).click();
    const form = page.getByRole("form", { name: T.shifts.addTitle });
    await form.getByLabel(T.shifts.fieldName).fill("Bad");
    await form.getByLabel(T.shifts.fieldStart).fill("25:00");
    await form.getByLabel(T.shifts.fieldEnd).fill("10:00");
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(alert(page)).toHaveText(T.common.timeFormat);
  });
});

test.describe("no patient-level data (STF-08, STF-16)", () => {
  test("every screen asks only admin and sign-in routes, and shows none of the patient fields an API might add", async ({ page }) => {
    const api = await stubAdmin(page, { leak: true });
    const requested = [];
    page.on("request", (r) => {
      const path = new URL(r.url()).pathname;
      if (!/\.(js|jsx|css|json|html|svg|ico|map)$/.test(path) && !path.startsWith("/@") && !path.startsWith("/src/") && !path.startsWith("/node_modules/")) requested.push(path);
    });
    await signIn(page);
    await expect(card(page, "Clinic North")).toBeVisible();
    await page.getByRole("link", { name: T.nav.shifts }).click();
    await expect(card(page, "Morning")).toBeVisible();
    for (const route of ["branches", "shifts"]) {
      await page.getByRole("link", { name: T.nav[route] }).click();
      await expect(heading(page, T[route].title)).toBeVisible();
      const text = await page.locator("body").innerText();
      for (const value of [LEAK.patient_name, LEAK.patient_phone, LEAK.transcript, LEAK.message_body, "Monday 2 March 2026"]) expect(text).not.toContain(value);
    }
    const allowed = /^\/(staff\/auth\/(login|logout)|admin\/(branches|shifts)(\/\d+(\/activate|\/deactivate)?)?)$/;
    expect(requested.filter((p) => !allowed.test(p))).toEqual([]);
    expect(api.calls.length).toBeGreaterThan(0);
  });
});

test.describe("announcements", () => {
  test("the live regions exist and are empty before any change, and the saved result lands in the status one", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page);
    await expect(heading(page, T.branches.title)).toBeVisible();
    await expect(status(page)).toBeAttached();
    await expect(alert(page)).toBeAttached();
    await expect(status(page)).toHaveText("");
    await expect(alert(page)).toHaveText("");
    await card(page, "Clinic South").getByRole("button", { name: fill(T.branches.editButton, { name: "Clinic South" }) }).click();
    await page.getByRole("form", { name: fill(T.branches.editTitle, { name: "Clinic South" }) }).getByLabel(T.branches.fieldName).fill("Clinic South 2");
    await page.getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toHaveText(fill(T.branches.updated, { name: "Clinic South 2" }));
  });
});

test("a double click on Activate or Save sends one request", async ({ page }) => {
  const api = await stubAdmin(page, { slow: 300 });
  api.doctorBranches.add(2);
  api.branches[1].staffed_hours = { days: "daily", from: "08:00", to: "20:00" };
  await signIn(page);
  await card(page, "Clinic South").getByRole("button", { name: fill(T.branches.activate, { name: "Clinic South" }) }).dblclick();
  await expect(status(page)).toHaveText(fill(T.branches.activated, { name: "Clinic South" }));
  expect(api.calls.filter((c) => c === "POST /admin/branches/2/activate")).toHaveLength(1);
  await expect(alert(page)).toHaveText("");

  await page.getByRole("link", { name: T.nav.shifts }).click();
  await page.getByRole("button", { name: T.shifts.add }).click();
  const form = page.getByRole("form", { name: T.shifts.addTitle });
  await form.getByLabel(T.shifts.fieldName).fill("Evening");
  await form.getByLabel(T.shifts.fieldStart).fill("14:00");
  await form.getByLabel(T.shifts.fieldEnd).fill("22:00");
  await form.getByRole("button", { name: T.common.save }).dblclick();
  await expect(status(page)).toHaveText(fill(T.shifts.created, { name: "Evening" }));
  expect(api.calls.filter((c) => c === "POST /admin/shifts")).toHaveLength(1);
  await expect(alert(page)).toHaveText("");
});

test.describe("one request per click, and the button says it is busy", () => {
  test("sign in: a double click sends one login, and the button is aria-disabled while it runs", async ({ page }) => {
    const api = await stubAdmin(page);
    await page.route("**/staff/auth/login", async (route) => {
      await new Promise((resolve) => setTimeout(resolve, 600));
      await route.fallback();
    });
    await page.goto("/admin.html");
    await page.getByLabel(T.login.email).fill(CREDENTIALS.email);
    await page.getByLabel(T.login.password).fill(CREDENTIALS.password);
    await page.getByLabel(T.login.code).fill(CREDENTIALS.code);
    const button = page.getByRole("button", { name: T.login.submit });
    await button.dblclick();
    await expect(button).toHaveAttribute("aria-disabled", "true");
    await expect(heading(page, T.branches.title)).toBeVisible();
    expect(api.loginBodies).toHaveLength(1);
  });

  test("branch Save: a double click sends one PATCH", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page);
    await card(page, "Clinic South").getByRole("button", { name: fill(T.branches.editButton, { name: "Clinic South" }) }).click();
    const edit = page.getByRole("form", { name: fill(T.branches.editTitle, { name: "Clinic South" }) });
    await edit.getByLabel(T.branches.fieldName).fill("Clinic South 2");
    api.slow = 400;
    await edit.getByRole("button", { name: T.common.save }).dblclick();
    await expect(status(page)).toHaveText(fill(T.branches.updated, { name: "Clinic South 2" }));
    expect(api.calls.filter((c) => c === "PATCH /admin/branches/2")).toHaveLength(1);
    await expect(alert(page)).toHaveText("");
  });

  test("Add branch is aria-disabled while another action runs", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page);
    api.slow = 800;
    await card(page, "Clinic South").getByRole("button", { name: fill(T.branches.activate, { name: "Clinic South" }) }).click();
    await expect(page.getByRole("button", { name: T.branches.add })).toHaveAttribute("aria-disabled", "true");
    await expect(alert(page)).toContainText(T.missing.staffed_hours);
  });

  test("deactivate: a double click on the confirm button sends one request", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page);
    const north = card(page, "Clinic North");
    await north.getByRole("button", { name: fill(T.branches.deactivate, { name: "Clinic North" }) }).click();
    api.slow = 400;
    await north.getByRole("button", { name: T.branches.confirmYes }).dblclick();
    await expect(status(page)).toHaveText(fill(T.branches.deactivated, { name: "Clinic North" }));
    expect(api.calls.filter((c) => c === "POST /admin/branches/1/deactivate")).toHaveLength(1);
    await expect(alert(page)).toHaveText("");
  });

  test("shift edit Save: a double click sends one PATCH", async ({ page }) => {
    const api = await stubAdmin(page);
    api.shiftsInUse.clear();
    await signIn(page, "shifts");
    await card(page, "Morning").getByRole("button", { name: fill(T.shifts.editButton, { name: "Morning" }) }).click();
    const edit = page.getByRole("form", { name: fill(T.shifts.editTitle, { name: "Morning" }) });
    await edit.getByLabel(T.shifts.fieldName).fill("Early");
    api.slow = 400;
    await edit.getByRole("button", { name: T.common.save }).dblclick();
    await expect(status(page)).toHaveText(fill(T.shifts.updated, { name: "Early" }));
    expect(api.calls.filter((c) => c === "PATCH /admin/shifts/1")).toHaveLength(1);
    await expect(alert(page)).toHaveText("");
  });
});

test.describe("staffed-hours form hints", () => {
  test("unchecking every weekday gives a weekday hint and sends nothing", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page);
    await card(page, "Clinic South").getByRole("button", { name: fill(T.branches.editButton, { name: "Clinic South" }) }).click();
    const edit = page.getByRole("form", { name: fill(T.branches.editTitle, { name: "Clinic South" }) });
    for (const day of Object.keys(T.weekdays)) await edit.getByLabel(T.weekdays[day]).uncheck();
    await edit.getByLabel(T.branches.hoursFrom).fill("09:00");
    await edit.getByLabel(T.branches.hoursTo).fill("17:00");
    await edit.getByRole("button", { name: T.common.save }).click();
    await expect(alert(page)).toHaveText(T.branches.hoursNoDays);
    expect(api.calls.filter((c) => c.startsWith("PATCH"))).toHaveLength(0);
  });

  test("the API's refusal of an empty day list gets the same hint", async ({ page }) => {
    await stubAdmin(page);
    await page.route("**/admin/branches/2", (route) =>
      route.request().method() === "PATCH"
        ? route.fulfill({ status: 422, json: { detail: [{ type: "too_short", loc: ["body", "staffed_hours", "days", "list[literal]"], msg: "List should have at least 1 item after validation, not 0", input: [] }] } })
        : route.fallback(),
    );
    await signIn(page);
    await card(page, "Clinic South").getByRole("button", { name: fill(T.branches.editButton, { name: "Clinic South" }) }).click();
    const edit = page.getByRole("form", { name: fill(T.branches.editTitle, { name: "Clinic South" }) });
    await edit.getByLabel(T.branches.hoursFrom).fill("09:00");
    await edit.getByLabel(T.branches.hoursTo).fill("17:00");
    await edit.getByRole("button", { name: T.common.save }).click();
    await expect(alert(page)).toHaveText(T.branches.hoursNoDays);
  });

  test("the weekday boxes are one named group", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page);
    await page.getByRole("button", { name: T.branches.add }).click();
    await expect(page.getByRole("group", { name: T.branches.hoursDays }).getByRole("checkbox")).toHaveCount(Object.keys(T.weekdays).length);
  });
});

test.describe("keyboard only (NFR-17)", () => {
  // Real key presses. Each step starts where focus is: nothing restarts at the page top.
  const name = (page) =>
    page.evaluate(() => {
      const el = document.activeElement;
      if (!el) return "";
      const labelled = el.getAttribute("aria-label") ?? (el.labels?.[0]?.textContent ?? "");
      return (labelled || el.textContent || "").trim();
    });
  const focusIs = async (page, expected) => expect(await name(page)).toBe(expected);
  const tab = async (page, expected, key = "Tab") => {
    await page.keyboard.press(key);
    await focusIs(page, expected);
  };
  const typeInto = async (page, label, value) => {
    await focusIs(page, label);
    await page.keyboard.type(value);
  };

  test("sign in, activate fails, edit, save, activate, deactivate: focus is sensible at every stop", async ({ page }) => {
    const api = await stubAdmin(page);
    await page.goto("/admin.html");
    await page.getByLabel(T.login.email).focus();
    await page.keyboard.type(CREDENTIALS.email);
    await tab(page, T.login.password);
    await page.keyboard.type(CREDENTIALS.password);
    await tab(page, T.login.code);
    await page.keyboard.type(CREDENTIALS.code);
    await tab(page, T.login.submit);
    await page.keyboard.press("Enter");
    await expect(heading(page, T.branches.title)).toBeFocused(); // landing on the new page's heading
    await expect(card(page, "Clinic South")).toBeVisible(); // the list has loaded

    const south = {
      edit: fill(T.branches.editButton, { name: "Clinic South" }),
      activate: fill(T.branches.activate, { name: "Clinic South" }),
      deactivate: fill(T.branches.deactivate, { name: "Clinic South" }),
    };
    await tab(page, T.branches.add);
    await tab(page, fill(T.branches.editButton, { name: "Clinic North" }));
    await tab(page, fill(T.branches.deactivate, { name: "Clinic North" }));
    await tab(page, south.edit);
    await tab(page, south.activate);
    await page.keyboard.press("Enter"); // fails: no hours, no doctor
    await expect(alert(page)).toContainText(T.missing.staffed_hours);
    await focusIs(page, south.activate); // the control that was used is still there and still focused

    await tab(page, south.edit, "Shift+Tab");
    await page.keyboard.press("Enter");
    await focusIs(page, T.branches.fieldName); // the form opens on its first field
    for (const label of [T.branches.fieldAddress, T.branches.fieldPhone, T.branches.fieldEmergency, T.branches.fieldTimezone]) await tab(page, label);
    for (const day of ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]) await tab(page, T.weekdays[day]);
    await tab(page, T.branches.hoursFrom);
    await page.keyboard.type("08:00");
    await tab(page, T.branches.hoursTo);
    await page.keyboard.type("20:00");
    await tab(page, T.common.save);
    await tab(page, T.common.cancel);
    await tab(page, T.common.save, "Shift+Tab");
    await page.keyboard.press("Enter");
    await expect(status(page)).toHaveText(fill(T.branches.updated, { name: "Clinic South" }));
    // Save is gone: focus moves to the branch's heading, and Tab carries on from there.
    await expect(page.getByRole("heading", { name: "Clinic South", level: 2 })).toBeFocused();
    await tab(page, south.edit);
    await tab(page, south.activate);

    api.doctorBranches.add(2);
    await page.keyboard.press("Enter");
    await expect(status(page)).toHaveText(fill(T.branches.activated, { name: "Clinic South" }));
    await expect(page.getByRole("heading", { name: "Clinic South", level: 2 })).toBeFocused(); // Activate was replaced
    await tab(page, south.edit);
    await tab(page, south.deactivate);

    await page.keyboard.press("Enter"); // opens the confirm step: initial focus is NOT the destructive button
    await focusIs(page, T.branches.confirmKeep);
    await tab(page, T.branches.confirmYes);
    await tab(page, T.branches.confirmKeep, "Shift+Tab");
    await page.keyboard.press("Escape");
    await focusIs(page, south.deactivate);
    await page.keyboard.press("Enter");
    await focusIs(page, T.branches.confirmKeep);
    await page.keyboard.press("Enter"); // keep: back to the button that opened the step
    await focusIs(page, south.deactivate);
    await page.keyboard.press("Enter");
    await tab(page, T.branches.confirmYes);
    await page.keyboard.press("Enter");
    await expect(status(page)).toHaveText(fill(T.branches.deactivated, { name: "Clinic South" }));
    await expect(page.getByRole("heading", { name: "Clinic South", level: 2 })).toBeFocused();
    await tab(page, south.edit);
    await tab(page, south.activate);
  });

  test("shifts: add by keyboard, cancel returns to Add, save lands on the new shift", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "shifts");
    await expect(heading(page, T.shifts.title)).toBeFocused();
    await expect(card(page, "Morning")).toBeVisible(); // the list has loaded
    await tab(page, T.shifts.add);
    await page.keyboard.press("Enter");
    await focusIs(page, T.shifts.fieldName);
    await tab(page, T.shifts.fieldStart);
    await tab(page, T.shifts.fieldEnd);
    await tab(page, T.common.save);
    await tab(page, T.common.cancel);
    await page.keyboard.press("Enter");
    await focusIs(page, T.shifts.add);
    await page.keyboard.press("Enter");
    await typeInto(page, T.shifts.fieldName, "Evening");
    await tab(page, T.shifts.fieldStart);
    await page.keyboard.type("14:00");
    await tab(page, T.shifts.fieldEnd);
    await page.keyboard.type("22:00");
    await tab(page, T.common.save);
    await page.keyboard.press("Enter");
    await expect(status(page)).toHaveText(fill(T.shifts.created, { name: "Evening" }));
    await expect(page.getByRole("heading", { name: "Evening", level: 2 })).toBeFocused();
    await tab(page, fill(T.shifts.editButton, { name: "Evening" }));
  });

  test("the navigation links and Sign out are reachable by Tab and work with Enter", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page);
    await page.getByRole("link", { name: T.nav.branches }).focus();
    await tab(page, T.nav.shifts);
    await page.keyboard.press("Enter");
    await expect(heading(page, T.shifts.title)).toBeFocused();
    await page.getByRole("link", { name: T.nav.audit }).focus(); // the last page in the navigation
    await tab(page, T.site.signOut);
    await page.keyboard.press("Enter");
    await expect(heading(page, T.login.title)).toBeFocused();
  });
});

test.describe("mobile width", () => {
  test.use({ viewport: { width: 360, height: 640 } });
  test("nothing scrolls sideways on Branches, the add form or Shifts", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page);
    await page.getByRole("button", { name: T.branches.add }).click();
    const overflow = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(await overflow()).toBeLessThanOrEqual(0);
    await page.getByRole("link", { name: T.nav.shifts }).click();
    await expect(heading(page, T.shifts.title)).toBeVisible();
    expect(await overflow()).toBeLessThanOrEqual(0);
  });
});

// ---- every word on screen comes from admin-text.json or from the API ----

const textLeaves = (node) => (typeof node === "string" ? [node] : Object.entries(node).filter(([k]) => !k.startsWith("_")).flatMap(([, v]) => textLeaves(v)));
const WORDING = textLeaves(T).map((t) => new RegExp(`^${t.trim().replace(/[.*+?^$()|[\]\\]/g, "\\$&").replace(/\{\w+\}/g, ".+?")}$`));
const dataStrings = (api) => new Set([...api.branches, ...api.shifts].flatMap((row) => Object.values(row).flatMap((v) => (typeof v === "object" && v ? Object.values(v).flat() : [v]))).map(String));

// Every visible text node and text attribute on the page, trimmed.
const onScreen = (page) =>
  page.evaluate(() => {
    const found = [];
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      const el = n.parentElement;
      if (el && !["SCRIPT", "STYLE"].includes(el.tagName) && n.textContent.trim()) found.push(n.textContent.trim());
    }
    for (const el of document.body.querySelectorAll("[aria-label],[title],[placeholder],[alt],[aria-description]"))
      for (const attr of ["aria-label", "title", "placeholder", "alt", "aria-description"]) if (el.getAttribute(attr)) found.push(el.getAttribute(attr).trim());
    return found;
  });

// What is on screen that is neither wording from the file nor data the API supplied.
const strangers = async (page, api) => {
  const data = dataStrings(api);
  return (await onScreen(page)).filter((t) => !WORDING.some((re) => re.test(t)) && !data.has(t) && ![...data].some((d) => t.split(/[,\s]+(?:to)?\s*/).every((p) => !p || data.has(p))));
};

test.describe("wording in one file", () => {
  test("every screen and state shows only the wording file's text or the API's data", async ({ page }) => {
    const api = await stubAdmin(page);
    api.upcoming = 2;
    const seen = [];
    const check = async () => seen.push(...(await strangers(page, api)));
    await page.goto("/admin.html#/branches");
    await check(); // sign-in
    await signIn(page);
    await expect(heading(page, T.branches.title)).toBeVisible();
    await check(); // branches list, active and inactive
    const north = card(page, "Clinic North");
    await north.getByRole("button", { name: fill(T.branches.deactivate, { name: "Clinic North" }) }).click();
    await check(); // deactivate confirm
    await north.getByRole("button", { name: T.branches.confirmYes }).click();
    await expect(alert(page)).toHaveText(fill(T.errors.has_upcoming_appointments, { count: 2 }));
    await check(); // error notice
    await card(page, "Clinic South").getByRole("button", { name: fill(T.branches.activate, { name: "Clinic South" }) }).click();
    await expect(alert(page)).toContainText(T.missing.staffed_hours);
    await check(); // not ready, with reasons
    await card(page, "Clinic South").getByRole("button", { name: fill(T.branches.editButton, { name: "Clinic South" }) }).click();
    await expect(page.getByRole("form", { name: fill(T.branches.editTitle, { name: "Clinic South" }) })).toBeVisible();
    await check(); // edit form
    await page.getByRole("button", { name: T.common.cancel }).click();
    await page.getByRole("button", { name: T.branches.add }).click();
    await check(); // add form
    const form = page.getByRole("form", { name: T.branches.addTitle });
    await form.getByLabel(T.branches.fieldName).fill("Clinic East");
    await form.getByLabel(T.branches.fieldAddress).fill("3 Test Road");
    await form.getByLabel(T.branches.fieldPhone).fill("+910000000005");
    await form.getByLabel(T.branches.fieldEmergency).fill("+910000000006");
    await form.getByLabel(T.branches.hoursFrom).fill("08:00");
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(alert(page)).toHaveText(T.branches.hoursBoth);
    await check(); // validation message
    await form.getByLabel(T.branches.hoursTo).fill("20:00");
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toHaveText(fill(T.branches.created, { name: "Clinic East" }));
    await check(); // saved notice

    await page.getByRole("link", { name: T.nav.shifts }).click();
    await expect(heading(page, T.shifts.title)).toBeVisible();
    await check(); // shifts list
    await card(page, "Morning").getByRole("button", { name: fill(T.shifts.editButton, { name: "Morning" }) }).click();
    const edit = page.getByRole("form", { name: fill(T.shifts.editTitle, { name: "Morning" }) });
    await edit.getByLabel(T.shifts.fieldName).fill("Early");
    await edit.getByRole("button", { name: T.common.save }).click();
    await expect(alert(page)).toHaveText(T.errors.shift_in_use);
    await check(); // shift form with an error
    await page.getByRole("button", { name: T.common.cancel }).click();
    await page.getByRole("button", { name: T.shifts.add }).click();
    await check(); // add shift form
    expect(seen).toEqual([]);
  });

  test("the empty list and a load failure use the file's wording", async ({ page }) => {
    const api = await stubAdmin(page);
    api.branches.length = 0;
    await signIn(page);
    await expect(page.getByText(T.common.empty)).toBeVisible();
    expect(await strangers(page, api)).toEqual([]);
    await page.route("**/admin/shifts", (route) => route.fulfill({ status: 500, json: {} }));
    await page.getByRole("link", { name: T.nav.shifts }).click();
    await expect(page.getByText(T.common.loadFailed)).toBeVisible();
    expect(await strangers(page, api)).toEqual([]);
  });

  test("the check can fail: a word that is in neither the file nor the data is reported", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page);
    await expect(heading(page, T.branches.title)).toBeVisible();
    await page.evaluate(() => {
      const p = document.createElement("p");
      p.textContent = "A hard-coded sentence";
      p.setAttribute("aria-label", "A hard-coded label");
      document.body.append(p);
    });
    expect(await strangers(page, api)).toEqual(["A hard-coded sentence", "A hard-coded label"]);
  });
});

// ---- the page and the backend agree (the contract is checked by backend/tests/test_admin_contract.py) ----

test.describe("the contract's refusals are worded by the page", () => {
  test("every refusal code and 'missing' reason in the contract has words, and no more", async () => {
    expect(Object.keys(T.errors).sort()).toEqual(Object.keys(CONTRACT.refusals).filter((c) => c !== "session_expired").sort());
    expect(Object.keys(T.missing).filter((k) => k !== "join").sort()).toEqual([...CONTRACT.missing].sort());
    expect(Object.keys(T.weekdays)).toEqual(CONTRACT.weekdays);
  });

  test("a contract refusal shows its words on screen: branch not ready names each reason", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page);
    await card(page, "Clinic South").getByRole("button", { name: fill(T.branches.activate, { name: "Clinic South" }) }).click();
    const reasons = CONTRACT.missing.map((r) => T.missing[r]).join(T.missing.join);
    await expect(alert(page)).toHaveText(fill(T.errors.branch_not_ready, { missing: reasons }));
  });

  test("the weekday checkboxes are the contract's, in its order", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page);
    await card(page, "Clinic South").getByRole("button", { name: fill(T.branches.editButton, { name: "Clinic South" }) }).click();
    const form = page.getByRole("form", { name: fill(T.branches.editTitle, { name: "Clinic South" }) });
    const boxes = await form.getByRole("checkbox").evaluateAll((els) => els.map((el) => el.labels[0].textContent.trim()));
    expect(boxes).toEqual(CONTRACT.weekdays.map((d) => T.weekdays[d]));
  });

  test("equal times on a new shift: the contract's validation message is worded as invalid_shift", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "shifts");
    await page.getByRole("button", { name: T.shifts.add }).click();
    const form = page.getByRole("form", { name: T.shifts.addTitle });
    await form.getByLabel(T.shifts.fieldName).fill("Same");
    await form.getByLabel(T.shifts.fieldStart).fill("10:00");
    await form.getByLabel(T.shifts.fieldEnd).fill("10:00");
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(alert(page)).toHaveText(T.errors.invalid_shift);
  });

  test("equal staffed hours: the contract's validation message is worded as hoursSame", async ({ page }) => {
    await stubAdmin(page);
    await page.route("**/admin/branches/2", (route) =>
      route.request().method() === "PATCH"
        ? route.fulfill({ status: 422, json: { detail: [{ type: "value_error", loc: ["body", "staffed_hours"], msg: `Value error, ${CONTRACT.validation.hoursSameTime}`, input: {} }] } })
        : route.fallback(),
    );
    await signIn(page);
    await card(page, "Clinic South").getByRole("button", { name: fill(T.branches.editButton, { name: "Clinic South" }) }).click();
    const form = page.getByRole("form", { name: fill(T.branches.editTitle, { name: "Clinic South" }) });
    await form.getByLabel(T.branches.hoursFrom).fill("08:00");
    await form.getByLabel(T.branches.hoursTo).fill("20:00");
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(alert(page)).toHaveText(T.common.hoursSame);
  });
});
