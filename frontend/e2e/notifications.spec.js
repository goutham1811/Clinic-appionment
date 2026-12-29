import { readFileSync } from "node:fs";
import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { CREDENTIALS, T, stubAdmin } from "./admin-stub.js";
import { stubAppointments } from "./appointments-stub.js";
import { CLINIC, NORTH } from "./dashboard-stub.js";

// The top bar's live counts (#233), with a stubbed backend and synthetic data. Each role has one source,
// from routes it already had. Every source answer below also carries PRIVATE, which must never be shown.
const A = JSON.parse(readFileSync(new URL("../src/app/app-text.json", import.meta.url), "utf8"));
const N = A.notifications;
const MINUTE = 60_000;
const PRIVATE = { patient_name: "Zed Testpatient", phone: "+910000009999", summary: "Synthetic private words" };

const bar = (page) => page.getByRole("region", { name: A.shell.notifications });
const link = (page) => bar(page).getByRole("link");
const said = (page) => bar(page).getByRole("status");
const h1 = (page, name) => page.getByRole("heading", { level: 1, name, exact: true });
const signOut = (page) => page.getByRole("button", { name: A.shell.signOut, exact: true });
const many = (role, n) => N[role].many.replace("{count}", n);
const tickets = (n) => ({ handoffs: Array.from({ length: n }, (_, i) => ({ id: i + 1, status: "open", priority: "normal", reason_code: "patient_request", source_agent: "orchestrator", opened_at: "2026-03-04T17:00:00Z", ...PRIVATE })) });
const alerts = (n) => ({ alerts: Array.from({ length: n }, (_, i) => ({ id: i + 1, kind: "account_locked", user_id: 2, created_at: "2026-03-01T19:00:00+00:00", ...PRIVATE })) });
const request = (status) => ({ handoff: status && { id: 3, status, priority: "urgent", reason_code: "urgent", source_agent: "orchestrator", branch_id: 1, opened_at: "2026-03-04T17:00:00Z", ...PRIVATE }, assistant_active: true, desk: null, fallback: null });

const ROLES = {
  admin: { path: "/staff/alerts", answer: alerts(2), shows: many("admin", 2), next: alerts(1), then: N.admin.one, lands: T.alerts.title },
  staff: { path: "/staff/handoffs", answer: tickets(2), shows: many("staff", 2), next: tickets(1), then: N.staff.one, lands: "Inbox" },
  patient: { path: "/handoffs/current", answer: request("open"), shows: N.patient.open, next: request("claimed"), then: N.patient.claimed, lands: "Patient Chat" },
};

// The source of one role. `asked` holds the Authorization header of each request; a test changes
// `answer`, sets `status`, or holds answers back with `hold`.
async function stubSource(page, role) {
  const source = { asked: [], answer: ROLES[role].answer, status: 200, hold: null };
  await page.route(`**${ROLES[role].path}`, async (route) => {
    source.asked.push(route.request().headers().authorization);
    const { answer, status } = source;
    await source.hold?.();
    await route.fulfill(status === 200 ? { json: answer } : { status, json: { detail: { code: "refused", message: "Refused." } } }).catch(() => {});
  });
  return source;
}

async function fillStaffForm(page) {
  await page.getByLabel(T.login.email).fill(CREDENTIALS.email);
  await page.getByLabel(T.login.password).fill(CREDENTIALS.password);
  await page.getByLabel(T.login.code).fill(CREDENTIALS.code);
  await page.getByRole("button", { name: T.login.submit, exact: true }).click();
}

async function stubLogin(page, role, idle = 1800) {
  await page.route("**/staff/auth/login", (route) =>
    route.fulfill({ json: { session_token: `${role}-token`, session_id: 1, user_id: 1, role, branch_id: role === "admin" ? null : 1, idle_timeout_seconds: idle } }),
  );
  await page.route("**/staff/auth/logout", (route) => route.fulfill({ status: 204 }));
  await page.route("**/admin/dashboard", (route) => route.fulfill({ json: CLINIC }));
  await page.route("**/staff/dashboard", (route) => route.fulfill({ json: { ...NORTH, name: "Test branch" } }));
  await page.route("**/branches/1", (route) => route.fulfill({ json: { id: 1, name: "Test branch", timezone: "Asia/Kolkata" } }));
}

async function signIn(page, role, { idle } = {}) {
  if (role === "admin") await stubAdmin(page);
  const source = await stubSource(page, role);
  await page.route("**/branches", (route) => route.fulfill({ json: { branches: [{ id: 1, name: "Clinic North" }] } }));
  if (role === "patient") {
    await stubAppointments(page); // The Dashboard asks for them.
    await page.route("**/auth/otp/request", (route) => route.fulfill({ json: {} }));
    await page.route("**/auth/otp/verify", (route) => route.fulfill({ json: { session_token: "patient-token", session_id: 5, expires_at: "2026-03-04T18:00:00Z" } }));
    await page.goto("/#/sign-in/patient");
    await page.getByLabel("Phone number").fill("+910000000000");
    await page.getByRole("button", { name: "Send code" }).click();
    await page.getByLabel("Code", { exact: true }).fill("000000");
    await page.getByRole("button", { name: "Verify" }).click();
  } else {
    await stubLogin(page, role, idle);
    await page.goto("/#/sign-in/staff");
    await fillStaffForm(page);
  }
  await expect(h1(page, "Dashboard")).toBeVisible();
  await expect(link(page)).toContainText(ROLES[role].shows); // the first request is answered before a test counts or changes anything
  return source;
}

// Records every text the polite region is given, so "announced once" is a count and not a guess.
async function recordSaid(page) {
  await said(page).evaluate((node) => {
    window.saidLog = [];
    new MutationObserver(() => window.saidLog.push(node.textContent)).observe(node, { childList: true, characterData: true, subtree: true });
  });
  return () => page.evaluate(() => window.saidLog);
}

// The patient's status is asked again by what they do in the chat, never by the clock.
async function openChat(page) {
  await page.route("**/assistant/turn", (route) => route.fulfill({ contentType: "application/x-ndjson", body: `${JSON.stringify({ type: "done" })}\n` }));
  await page.getByRole("navigation", { name: A.shell.navLabel }).getByRole("link", { name: "Patient Chat" }).click();
  await page.getByRole("button", { name: "I understand, start chat" }).click();
}
async function sendTurn(page) {
  const answered = page.waitForResponse("**/assistant/turn");
  await page.getByLabel("Message").fill("Hello");
  await page.getByRole("button", { name: "Send" }).click();
  await answered;
}
async function nextTurn(page, source) {
  const before = source.asked.length;
  await sendTurn(page);
  await expect.poll(() => source.asked.length).toBe(before + 1);
}

// Moves the clock one interval on, and waits until the request it causes was asked.
async function nextPoll(page, source) {
  const before = source.asked.length;
  await page.clock.runFor(MINUTE);
  await expect.poll(() => source.asked.length).toBe(before + 1);
}

for (const [role, { path, shows, next, then, lands }] of Object.entries(ROLES)) {
  const askAgain = role === "patient" ? nextTurn : nextPoll;
  test.describe(role, () => {
    test("shows the count as text in a link that the keyboard can use", async ({ page }) => {
      const source = await signIn(page, role);
      await expect(link(page)).toHaveAccessibleName(shows + N[role].goTo);
      await expect(link(page)).toContainText(shows);
      expect(source.asked).toHaveLength(1);
      await link(page).focus();
      await page.keyboard.press("Enter");
      await expect(h1(page, lands)).toBeVisible();
      for (const value of Object.values(PRIVATE)) await expect(bar(page)).not.toContainText(value);
    });

    test("a change is announced once, and the same answer again is not", async ({ page }) => {
      await page.clock.install();
      const source = await signIn(page, role);
      if (role === "patient") await openChat(page);
      await expect(link(page)).toContainText(shows);
      const log = await recordSaid(page);
      await askAgain(page, source);
      expect(await log()).toEqual([]);
      source.answer = next;
      await askAgain(page, source);
      await expect(link(page)).toContainText(then);
      await askAgain(page, source);
      await askAgain(page, source);
      expect(await log()).toEqual([then]);
    });

    test("an error shows nothing, and the same count after it is not announced", async ({ page }) => {
      await page.clock.install();
      const source = await signIn(page, role);
      if (role === "patient") await openChat(page);
      await expect(link(page)).toContainText(shows);
      const log = await recordSaid(page);
      source.status = 500;
      await askAgain(page, source);
      await expect(link(page)).toHaveCount(0);
      await expect(bar(page)).toHaveText("");
      source.status = 200;
      await askAgain(page, source);
      await expect(link(page)).toContainText(shows);
      expect(await log()).toEqual([]);
    });

    test("sign-out clears it and stops asking", async ({ page }) => {
      await page.clock.install();
      const source = await signIn(page, role);
      await expect(link(page)).toContainText(shows);
      await signOut(page).click();
      await expect(signOut(page)).toHaveCount(0);
      await expect(bar(page)).toHaveText("");
      const asked = source.asked.length;
      await page.clock.runFor(3 * MINUTE);
      expect(source.asked).toHaveLength(asked);
      await expect(bar(page)).toHaveText("");
    });

    for (const [size, viewport] of Object.entries({ phone: { width: 390, height: 844 }, desktop: { width: 1280, height: 800 } })) {
      test(`has no serious accessibility problem at ${size} width, and fits`, async ({ page }) => {
        await page.setViewportSize(viewport);
        await signIn(page, role);
        await expect(link(page)).toBeInViewport({ ratio: 1 });
        const { violations } = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
        expect(violations.map((v) => v.id)).toEqual([]);
        expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBe(0);
      });
    }
  });
}

for (const role of ["admin", "staff"]) {
  const { shows } = ROLES[role];
  test.describe(`${role} polling`, () => {
    test("a refused session stops asking and shows nothing", async ({ page }) => {
      await page.clock.install();
      const source = await signIn(page, role);
      await expect(link(page)).toContainText(shows);
      source.status = 401;
      await nextPoll(page, source);
      await expect(link(page)).toHaveCount(0);
      const asked = source.asked.length;
      await page.clock.runFor(3 * MINUTE);
      expect(source.asked).toHaveLength(asked);
      await expect(h1(page, "Dashboard")).toBeVisible();
    });

    test("a page nobody uses stops asking and shows nothing until it is used", async ({ page }) => {
      await page.clock.install();
      const source = await signIn(page, role);
      await expect(link(page)).toContainText(shows);
      await page.keyboard.press("Shift"); // the last use, just after the first request
      for (let i = 1; i <= 5; i += 1) await nextPoll(page, source); // each one seen, so none is still on its way below
      await page.clock.runFor(MINUTE);
      await expect(link(page)).toHaveCount(0);
      const asked = source.asked.length;
      await page.clock.runFor(10 * MINUTE);
      expect(source.asked).toHaveLength(asked);
      await page.keyboard.press("Shift");
      await expect(link(page)).toContainText(shows);
      expect(source.asked).toHaveLength(asked + 1);
    });
  });
}

test("a visitor sees nothing and nothing is asked", async ({ page }) => {
  await page.clock.install();
  const sources = [];
  for (const role of Object.keys(ROLES)) sources.push(await stubSource(page, role));
  await page.route("**/branches", (route) => route.fulfill({ json: { branches: [] } }));
  await page.goto("/");
  await expect(bar(page)).toHaveText("");
  await page.clock.runFor(3 * MINUTE);
  await expect(link(page)).toHaveCount(0);
  expect(sources.map((s) => s.asked.length)).toEqual([0, 0, 0]);
});

test("none open is said in words, and a full list of alerts is not called exact", async ({ page }) => {
  await page.clock.install();
  const source = await signIn(page, "admin");
  source.answer = alerts(0);
  await nextPoll(page, source);
  await expect(link(page)).toContainText(many("admin", 0));
  source.answer = alerts(100);
  await nextPoll(page, source);
  await expect(link(page)).toContainText(many("admin", "100+"));
});

test("a patient with no open request sees nothing, and hears when one ends", async ({ page }) => {
  await page.clock.install();
  const source = await signIn(page, "patient");
  await expect(link(page)).toContainText(N.patient.open);
  source.answer = request(null);
  await link(page).click(); // opening it asks again
  await expect(h1(page, "Patient Chat")).toBeVisible();
  await expect(link(page)).toHaveCount(0);
  await expect(said(page)).toHaveText(N.patient.none);
  expect(source.asked).toHaveLength(2);
});

// The server counts any request of the patient's as an open chat, and then sends no SMS for a staff reply.
test("the patient's status is never asked for by the clock or the pointer", async ({ page }) => {
  await page.clock.install();
  const source = await signIn(page, "patient");
  await expect(link(page)).toContainText(N.patient.open);
  const sent = [];
  page.on("request", (request) => request.headers().authorization && sent.push(request.url()));
  for (let i = 1; i <= 4; i += 1) {
    await page.clock.runFor(10 * MINUTE);
    await page.mouse.move(10 * i, 10 * i);
    await page.keyboard.press("Shift");
  }
  await page.clock.runFor(MINUTE);
  expect(sent).toEqual([]);
  expect(source.asked).toHaveLength(1);
  await expect(link(page)).toContainText(N.patient.open);
});

test("a patient session the server refused is not asked for again by the chat", async ({ page }) => {
  const source = await signIn(page, "patient");
  await openChat(page);
  source.status = 401;
  await nextTurn(page, source);
  await expect(link(page)).toHaveCount(0);
  const asked = source.asked.length;
  await sendTurn(page);
  await expect(page.getByRole("button", { name: "Send" })).toBeEnabled();
  expect(source.asked).toHaveLength(asked);
});

test("an alert counts only while its account is locked, and an unlock lowers the count at once", async ({ page }) => {
  const source = { answer: { alerts: [2, 4, 1, 99].map((user_id, i) => ({ id: 4 - i, kind: "account_locked", user_id, created_at: "2026-03-01T19:00:00+00:00" })) } };
  const api = await stubAdmin(page); // accounts 2 and 4 are locked, 1 is not, 99 is not in the list
  await stubLogin(page, "admin");
  await page.route("**/staff/alerts", (route) => route.fulfill({ json: source.answer }));
  await page.goto("/#/sign-in/staff");
  await fillStaffForm(page);
  await expect(link(page)).toContainText(many("admin", 2));
  await link(page).click();
  await expect(page.getByText(T.alerts.stillLocked)).toHaveCount(2); // the screen and the bar agree

  await page.goto("/#/admin/users");
  await page.getByRole("button", { name: T.users.unlock.replace("{email}", "desk@example.test") }).click();
  await page.getByRole("button", { name: T.users.confirmYes }).click();
  await expect(link(page)).toContainText(N.admin.one);
  await expect(said(page)).toHaveText(N.admin.one);
  expect(api.users.find((u) => u.id === 2).locked).toBe(false);
});

test("a failed users list shows no alert count", async ({ page }) => {
  await page.clock.install();
  const source = await signIn(page, "admin");
  await expect(link(page)).toContainText(many("admin", 2));
  await page.route("**/admin/users", (route) => route.fulfill({ status: 500, json: {} }));
  await nextPoll(page, source);
  await expect(link(page)).toHaveCount(0);
});

test("a switch from staff to admin drops the staff count and its late answer", async ({ page }) => {
  await page.clock.install();
  const staff = await signIn(page, "staff");
  await expect(link(page)).toContainText(many("staff", 2));
  let release;
  const held = new Promise((resolve) => { release = resolve; });
  staff.hold = () => held;
  staff.answer = tickets(7);
  await nextPoll(page, staff);
  await signOut(page).click();
  await expect(bar(page)).toHaveText("");

  await stubAdmin(page);
  await stubLogin(page, "admin");
  const admin = await stubSource(page, "admin");
  await page.goto("/#/sign-in/staff");
  await fillStaffForm(page);
  await expect(link(page)).toContainText(many("admin", 2));
  const late = page.waitForResponse("**/staff/handoffs");
  release();
  await late;
  await expect(bar(page)).toHaveText(many("admin", 2));
  expect(admin.asked).toEqual(["Bearer admin-token"]);
  expect(staff.asked.every((header) => header === "Bearer staff-token")).toBe(true);
});

test("the inbox's own list sets the count, and an older poll cannot put it back", async ({ page }) => {
  await page.clock.install();
  const source = await signIn(page, "staff");
  await expect(link(page)).toContainText(many("staff", 2));
  let release;
  const held = new Promise((resolve) => { release = resolve; });
  source.hold = () => held;
  await nextPoll(page, source); // answers 2, late
  source.hold = null;
  source.answer = tickets(1);
  await link(page).click();
  await expect(h1(page, "Inbox")).toBeVisible();
  await expect(link(page)).toContainText(N.staff.one);
  await expect(said(page)).toHaveText(N.staff.one);
  const late = page.waitForResponse("**/staff/handoffs");
  release();
  await late;
  await page.clock.runFor(1000);
  await expect(link(page)).toContainText(N.staff.one);
});

test("asking the clinic for contact in the chat refreshes the patient's status at once", async ({ page }) => {
  await page.route("**/assistant/turn", (route) =>
    route.fulfill({
      contentType: "application/x-ndjson",
      body: `${JSON.stringify({ type: "ui", component: { type: "handoff_offer", branch_id: 1, reason_code: "patient_request" } })}\n${JSON.stringify({ type: "done" })}\n`,
    }),
  );
  const source = await signIn(page, "patient");
  source.answer = request(null);
  await page.getByRole("navigation", { name: A.shell.navLabel }).getByRole("link", { name: "Patient Chat" }).click();
  await page.getByRole("button", { name: "I understand, start chat" }).click();
  await page.getByLabel("Message").fill("Please call me");
  await page.getByRole("button", { name: "Send" }).click();
  const ask = page.getByRole("button", { name: "Ask the clinic to contact me" });
  await expect(link(page)).toHaveCount(0); // the turn's own refresh
  await page.route("**/handoffs", (route) => {
    source.answer = request("open");
    return route.fulfill({ status: 201, json: { handoff: { id: 3 } } });
  });
  await ask.click();
  await expect(link(page)).toContainText(N.patient.open);
  await expect(said(page)).toHaveText(N.patient.open);
});

test("the count does not keep an unused staff session open", async ({ page }) => {
  await page.clock.install();
  const source = await signIn(page, "staff", { idle: 240 }); // shorter than the time the count keeps asking
  await expect(page.getByText(/^Test branch\. Today is/)).toBeVisible(); // the last request of the user's own
  await expect(link(page)).toContainText(many("staff", 2));
  await nextPoll(page, source);
  await page.clock.runFor(3 * MINUTE + 1000);
  await expect(page.getByRole("alert").filter({ hasText: T.session.idle })).toBeVisible();
  await expect(link(page)).toHaveCount(0);
});

test("following the link to the screen already open puts focus on the screen", async ({ page }) => {
  await signIn(page, "staff");
  await link(page).click();
  await expect(h1(page, "Inbox")).toBeVisible();
  await link(page).click();
  await expect(page.getByRole("main")).toBeFocused();
});
