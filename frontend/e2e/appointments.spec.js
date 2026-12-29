import { readFileSync } from "node:fs";
import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { CREDENTIALS, T, fill, stubAdmin } from "./admin-stub.js";
import { FAULT, HELD, LATER, NEW_TIME, NEXT_MONTH, ROWS, VISIT, refusal, stubAppointments } from "./appointments-stub.js";

// My Appointments in the unified shell (issue #229). Every answer is stubbed and synthetic; that the
// backend returns and changes only the caller's own is proved in backend/tests/test_my_appointments.py.
const A = JSON.parse(readFileSync(new URL("../src/app/app-text.json", import.meta.url), "utf8"));
const M = A.appointments;
const W = M.waiting;
const S = A.dashboard.chart.statuses;
const PHONE = { width: 390, height: 844 };
const DESKTOP = { width: 1280, height: 800 };
const READ = ["GET /appointments", "GET /pending-action"];

const main = (page) => page.getByRole("main");
const h1 = (page, name) => page.getByRole("heading", { level: 1, name, exact: true });
const follow = (page, hash) => page.evaluate((to) => { window.location.hash = to; }, hash);
const button = (scope, name) => scope.getByRole("button", { name, exact: true });
const items = (page) => main(page).getByRole("listitem");
const item = (page, label) => items(page).filter({ hasText: label });
const act = (page, action, label = VISIT, service = "Consultation") => button(page, fill(M.about, { action, service, label }));
const asked = (page, type) => page.getByRole("group", { name: W[type].title, exact: true });
const alert = (page, text) => page.getByRole("alert").filter({ hasText: text });
const said = (page, text) => page.getByRole("status").filter({ hasText: text });
const picker = (page) => page.getByRole("group", { name: M.picker.title, exact: true });
const signOut = (page) => button(page, A.shell.signOut);
const posts = (state) => state.calls.filter((c) => c.startsWith("POST"));

async function signIn(page) {
  await page.route("**/auth/otp/request", (route) => route.fulfill({ json: {} }));
  await page.route("**/auth/otp/verify", (route) => route.fulfill({ json: { session_token: "patient-token-1", session_id: 5, expires_at: "2026-03-04T18:00:00Z" } }));
  await page.route("**/handoffs/current", (route) => route.fulfill({ json: { handoff: null, assistant_active: true, desk: null, fallback: null } })); // The top bar asks for it at sign-in.
  await page.goto("/#/sign-in/patient");
  await page.getByLabel("Phone number").fill("+910000000000");
  await button(page, "Send code").click();
  await page.getByLabel("Code", { exact: true }).fill("000000");
  await button(page, "Verify").click();
  await expect(h1(page, "Dashboard")).toBeVisible();
}

// The Dashboard, the first screen, asks for the same answers. A test starts once those are in.
async function signedIn(page, options) {
  const state = await stubAppointments(page, options);
  await signIn(page);
  await expect(page.getByRole("region", { name: A.patientDashboard.figures, exact: true })).toBeVisible();
  state.calls.length = 0;
  return state;
}

async function open(page, options) {
  const state = await signedIn(page, options);
  await follow(page, "#/patient/appointments");
  await expect(h1(page, M.title)).toBeFocused();
  return state;
}

async function chooseTime(page, label = VISIT) {
  await act(page, M.reschedule, label).click();
  await expect(picker(page).getByLabel(M.picker.date)).toBeFocused();
  await picker(page).getByLabel(M.picker.date).fill("2026-03-06");
  await button(picker(page), M.picker.show).click();
  await picker(page).getByLabel(M.picker.time).selectOption("synthetic-slot-1");
  await button(picker(page), M.picker.next).click();
}

async function scan(page) {
  const { violations } = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
  expect(violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`)).toEqual([]);
}

test.describe("list and filters", () => {
  test("shows each appointment's doctor, service, branch, date, time and status in words", async ({ page }) => {
    const state = await open(page);
    await expect(items(page)).toHaveCount(ROWS.length);
    for (const row of ROWS) {
      const one = item(page, row.label);
      await expect(one).toContainText(fill(M.with, { service: row.service_name, doctor: row.doctor_name }));
      await expect(one).toContainText(row.branch_name);
      await expect(one).toContainText(fill(M.statusIs, { status: S[row.status] }));
      await expect(one.getByRole("button")).toHaveCount(row.can_change ? 2 : 0);
    }
    await expect(page.getByRole("region", { name: M.upcoming, exact: true }).getByRole("listitem")).toHaveCount(3);
    await expect(page.getByRole("region", { name: M.earlier, exact: true }).getByRole("listitem")).toHaveCount(2);
    await expect(page.locator("main:visible")).toHaveCount(1);
    await expect(page.locator("h1:visible")).toHaveCount(1);
    expect(state.calls.toSorted()).toEqual(READ);
    expect(new Set(state.auth)).toEqual(new Set(["Bearer patient-token-1"]));
  });

  test("filters by status and by a date range that includes both ends", async ({ page }) => {
    await open(page);
    await page.getByLabel(M.status, { exact: true }).selectOption("cancelled");
    await expect(items(page)).toHaveCount(1);
    await expect(said(page, fill(M.shown, { shown: 1, all: 5 }))).toBeVisible();
    await button(page, M.clear).click();
    await expect(items(page)).toHaveCount(5);
    await page.getByLabel(M.from).fill("2026-03-02");
    await page.getByLabel(M.to).fill("2026-03-04");
    await expect(items(page)).toHaveCount(3);
    await page.getByLabel(M.status, { exact: true }).selectOption("no_show");
    await expect(said(page, M.noMatch)).toBeVisible();
    await expect(items(page)).toHaveCount(0);
  });

  test("with no appointments it says so and leads to the chat", async ({ page }) => {
    await open(page, { rows: [] });
    await expect(main(page).getByText(M.none)).toBeVisible();
    await expect(button(page, M.calendar)).toHaveCount(0);
    await main(page).getByRole("link", { name: M.book }).click();
    await expect(h1(page, "Patient Chat")).toBeVisible();
  });

  test("a failed load says so without the server's fault, and a second try works", async ({ page }) => {
    const state = await signedIn(page);
    state.answers["GET /appointments"] = [FAULT];
    await follow(page, "#/patient/appointments");
    await expect(alert(page, M.failed)).toBeVisible();
    await expect(page.getByText("Synthetic failure")).toHaveCount(0);
    await button(page, A.dashboard.retry).click();
    await expect(items(page)).toHaveCount(5);
    await expect(h1(page, M.title)).toBeFocused();
  });
});

test.describe("calendar", () => {
  test("a month table by keyboard, with the same appointments as text", async ({ page }) => {
    await open(page);
    await button(page, M.calendar).press("Enter");
    await expect(button(page, M.calendar)).toHaveAttribute("aria-pressed", "true");
    const table = page.getByRole("table", { name: "March 2026" });
    await expect(table.getByRole("columnheader")).toHaveCount(7);
    // 1 March 2026 is a Sunday, the last column.
    await expect(table.getByRole("row").nth(1).getByRole("cell")).toHaveText(["", "", "", "", "", "", "1"]);
    await expect(items(page)).toHaveCount(3);
    const fourth = table.getByRole("button", { name: /4 March 2026: 2 appointments$/ });
    await fourth.press("Space");
    await expect(fourth).toHaveAttribute("aria-pressed", "true");
    await expect(items(page)).toHaveCount(2);
    await fourth.press("Space");
    await expect(items(page)).toHaveCount(3);
    await button(page, M.month.next).press("Enter");
    await expect(page.getByRole("table", { name: "April 2026" })).toBeVisible();
    await expect(items(page)).toHaveText([new RegExp(NEXT_MONTH)]);
    await button(page, M.month.next).press("Enter");
    await expect(main(page).getByText(fill(M.month.none, { month: "May 2026" }))).toBeVisible();
  });

  test("moves to a month with matches when a filter or a new time empties the shown one", async ({ page }) => {
    await open(page);
    await button(page, M.calendar).click();
    const month = (name) => page.getByRole("table", { name });
    await expect(month("March 2026")).toBeVisible();
    await page.getByLabel(M.from).fill("2026-04-01");
    await expect(month("April 2026")).toBeVisible();
    await expect(items(page)).toHaveText([new RegExp(NEXT_MONTH)]);
    await button(page, M.clear).click();
    await expect(month("April 2026")).toBeVisible();
    await chooseTime(page, NEXT_MONTH);
    await button(asked(page, "reschedule"), W.reschedule.yes).click();
    await expect(month("March 2026")).toBeVisible();
    await expect(item(page, NEW_TIME)).toHaveCount(1);
  });

  test("obeys the filters and shows a cancellation made from it", async ({ page }) => {
    await open(page);
    await page.getByLabel(M.status, { exact: true }).selectOption("confirmed");
    await button(page, M.calendar).click();
    await expect(items(page)).toHaveCount(2);
    await act(page, M.cancel).click();
    await button(asked(page, "cancel"), W.cancel.yes).click();
    await expect(said(page, "Synthetic: your change is made.")).toBeVisible();
    await expect(page.getByRole("button", { name: /4 March 2026: 1 appointment$/ })).toBeVisible();
    await expect(items(page)).toHaveText([new RegExp(LATER)]);
  });
});

test.describe("cancel and reschedule", () => {
  test("cancel changes nothing until Confirm, then the list is read again", async ({ page }) => {
    const state = await open(page);
    await act(page, M.cancel).click();
    await expect(asked(page, "cancel")).toContainText(VISIT);
    await expect(button(asked(page, "cancel"), W.cancel.keep)).toBeFocused();
    await expect(item(page, VISIT)).toContainText(S.confirmed);
    expect(posts(state)).toEqual(["POST /appointments/13/cancel"]);
    state.calls.length = 0;
    await button(asked(page, "cancel"), W.cancel.yes).click();
    await expect(said(page, "Synthetic: your change is made.")).toBeVisible();
    await expect(item(page, VISIT)).toContainText(S.cancelled);
    await expect(asked(page, "cancel")).toHaveCount(0);
    await expect(page.getByRole("heading", { name: M.listTitle, exact: true })).toBeFocused();
    expect(state.calls[0]).toBe("POST /pending-actions/70/confirm");
    expect(state.calls.slice(1).toSorted()).toEqual(READ);
  });

  test("keeping the appointment discards the request, also with Escape", async ({ page }) => {
    const state = await open(page);
    for (const leave of [() => button(page, W.cancel.keep).click(), () => page.keyboard.press("Escape")]) {
      await act(page, M.cancel).click();
      await expect(button(page, W.cancel.keep)).toBeFocused();
      await leave();
      await expect(said(page, W.cancel.discarded)).toBeVisible();
      await expect(item(page, VISIT)).toContainText(S.confirmed);
    }
    expect(posts(state).filter((c) => c.endsWith("/discard"))).toHaveLength(2);
    expect(posts(state).filter((c) => c.endsWith("/confirm"))).toHaveLength(0);
  });

  for (const type of ["cancel", "reschedule", "booking"]) {
    test(`letting go of a ${type} already confirmed elsewhere does not claim it was undone`, async ({ page }) => {
      const waiting = { ...HELD, type };
      const state = await open(page, { waiting });
      await expect(asked(page, type)).toBeVisible();
      state.waiting = null;
      state.answers[`POST /${type === "booking" ? "holds" : "pending-actions"}/90/discard`] = [{ json: { ...waiting, status: "confirmed" } }];
      await button(asked(page, type), W[type].keep).click();
      await expect(said(page, W.alreadyConfirmed)).toBeVisible();
      await expect(page.getByText(W[type].discarded)).toHaveCount(0);
      await expect(asked(page, type)).toHaveCount(0);
    });
  }

  test("reschedule sends only the backend's slot token and moves after Confirm", async ({ page }) => {
    const state = await open(page);
    await chooseTime(page);
    expect(state.calls).toContain("GET /availability?branch_id=1&service_id=3&date_from=2026-03-06&date_to=2026-03-06&limit=200");
    await expect(asked(page, "reschedule")).toContainText(NEW_TIME);
    expect(state.bodies).toEqual([{ slot_token: "synthetic-slot-1" }]);
    await expect(item(page, VISIT)).toHaveCount(1);
    await button(asked(page, "reschedule"), W.reschedule.yes).click();
    await expect(item(page, NEW_TIME)).toContainText(S.confirmed);
    await expect(item(page, VISIT)).toHaveCount(0);
  });

  test("a date with no free time says so, and closing goes back to the button", async ({ page }) => {
    const state = await open(page);
    state.slots = [];
    await act(page, M.reschedule).click();
    await button(picker(page), M.picker.show).click();
    await expect(picker(page).getByRole("status")).toContainText("There are no free times on Wednesday, 4 March 2026");
    await page.keyboard.press("Escape");
    await expect(picker(page)).toHaveCount(0);
    await expect(act(page, M.reschedule)).toBeFocused();
  });

  test("a second press while one runs does nothing", async ({ page }) => {
    const state = await open(page);
    let release;
    const held = new Promise((done) => (release = done));
    state.hold = (name) => name.startsWith("POST") && held;
    await act(page, M.cancel).click();
    await expect(act(page, M.cancel)).toHaveAttribute("aria-disabled", "true");
    await act(page, M.cancel).press("Enter");
    await act(page, M.cancel, LATER, "Dental check").press("Enter");
    release();
    await expect(asked(page, "cancel")).toBeVisible();
    expect(posts(state)).toEqual(["POST /appointments/13/cancel"]);
  });
});

test.describe("refusals", () => {
  test("the backend's reason is shown and the list is read again", async ({ page }) => {
    const state = await open(page);
    state.answers["POST /appointments/13/cancel"] = [refusal("Synthetic: too late to cancel online.")];
    state.calls.length = 0;
    await act(page, M.cancel).click();
    await expect(alert(page, "Synthetic: too late to cancel online.")).toBeVisible();
    await expect(asked(page, "cancel")).toHaveCount(0);
    expect(state.calls.slice(1).toSorted()).toEqual(READ);
  });

  test("a server fault and a rejected field are told in plain words", async ({ page }) => {
    const state = await open(page);
    state.answers["POST /appointments/13/cancel"] = [FAULT, { status: 422, json: { detail: [{ loc: ["path"], msg: "Synthetic raw error" }] } }];
    for (let i = 0; i < 2; i++) {
      await act(page, M.cancel).click();
      await expect(alert(page, M.actionFailed)).toBeVisible();
      await expect(page.getByText(/Synthetic (failure|raw error)/)).toHaveCount(0);
    }
  });

  test("a time that has gone is refused and the times are read again", async ({ page }) => {
    const state = await open(page);
    state.answers["POST /appointments/13/reschedule"] = [refusal("Synthetic: that time has gone.")];
    await chooseTime(page);
    await expect(alert(page, "Synthetic: that time has gone.")).toBeVisible();
    await expect(picker(page).getByLabel(M.picker.time)).toHaveValue("");
    await expect.poll(() => state.calls.filter((c) => c.startsWith("GET /availability")).length).toBe(2);
  });
});

test.describe("a booking held in the chat", () => {
  test("can be confirmed here", async ({ page }) => {
    const state = await open(page, { waiting: HELD });
    await expect(asked(page, "booking")).toContainText(NEW_TIME);
    await button(page, W.booking.yes).click();
    await expect(said(page, "Synthetic: your booking is confirmed.")).toBeVisible();
    await expect(item(page, NEW_TIME)).toHaveCount(1);
    expect(posts(state)).toEqual(["POST /holds/90/confirm"]);
  });

  test("can be released", async ({ page }) => {
    const state = await open(page, { waiting: HELD });
    await button(page, W.booking.keep).click();
    await expect(said(page, W.booking.discarded)).toBeVisible();
    await expect(asked(page, "booking")).toHaveCount(0);
    expect(posts(state)).toEqual(["POST /holds/90/discard"]);
  });

  test("that ran out can be held again, then confirmed", async ({ page }) => {
    const state = await open(page, { waiting: HELD });
    state.answers["POST /holds/90/confirm"] = [refusal("Synthetic: the time ran out.", { hold_again_available: true })];
    state.waiting = null; // the backend no longer lists a hold that ran out
    await button(page, W.booking.yes).click();
    await expect(alert(page, "Synthetic: the time ran out.")).toBeVisible();
    await expect(button(page, W.booking.yes)).toHaveCount(0);
    await button(page, W.booking.holdAgain).click();
    await expect(button(page, W.booking.yes)).toBeFocused();
    await button(page, W.booking.yes).click();
    await expect(said(page, "Synthetic: your booking is confirmed.")).toBeVisible();
  });
});

test.describe("sessions and roles", () => {
  test("an answer that arrives after sign-out shows nothing", async ({ page }) => {
    const state = await signedIn(page);
    let release;
    const held = new Promise((done) => (release = done));
    state.hold = () => held;
    await follow(page, "#/patient/appointments");
    await expect(said(page, A.shell.loading)).toBeVisible();
    await signOut(page).click();
    await expect(signOut(page)).toHaveCount(0);
    const late = page.waitForResponse("**/appointments");
    release();
    await late;
    await expect(page.getByText(VISIT)).toHaveCount(0);
  });

  test("sign-out clears the list, and the address then shows no appointment", async ({ page }) => {
    const state = await open(page);
    await expect(items(page)).toHaveCount(5);
    await signOut(page).click();
    await expect(page.getByText(VISIT)).toHaveCount(0);
    state.calls.length = 0;
    await follow(page, "#/patient/appointments");
    await expect(h1(page, M.title)).toHaveCount(0);
    expect(state.calls).toEqual([]);
  });

  test("a session that ended leads to sign-in", async ({ page }) => {
    const state = await open(page);
    state.answers["POST /appointments/13/cancel"] = [refusal("Synthetic: your session has ended.", {}, 401)];
    await act(page, M.cancel).click();
    await expect(h1(page, "Patient sign-in")).toBeVisible();
    await expect(page.getByText(VISIT)).toHaveCount(0);
  });

  test("an admin and a visitor cannot open it", async ({ page }) => {
    const state = await stubAppointments(page);
    await page.goto("/#/patient/appointments");
    await expect(page.getByRole("main")).toBeVisible();
    await expect(h1(page, M.title)).toHaveCount(0);
    await stubAdmin(page);
    await follow(page, "#/sign-in/staff");
    await page.getByLabel(T.login.email).fill(CREDENTIALS.email);
    await page.getByLabel(T.login.password).fill(CREDENTIALS.password);
    await page.getByLabel(T.login.code).fill(CREDENTIALS.code);
    await button(page, T.login.submit).click();
    await expect(h1(page, "Dashboard")).toBeVisible();
    await follow(page, "#/patient/appointments");
    await expect(h1(page, A.denied.title)).toBeVisible();
    expect(state.calls).toEqual([]);
  });
});

for (const [name, size] of Object.entries({ phone: PHONE, desktop: DESKTOP })) {
  test(`no accessibility violation and no sideways scroll at ${name} width`, async ({ page }) => {
    await page.setViewportSize(size);
    const fits = async () => {
      await scan(page);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    };
    await open(page);
    await expect(items(page)).toHaveCount(5);
    await fits();
    await act(page, M.reschedule).click();
    await button(picker(page), M.picker.show).click();
    await expect(picker(page).getByLabel(M.picker.time)).toBeVisible();
    await fits();
    await button(picker(page), M.picker.close).click();
    await button(page, M.calendar).click();
    await page.getByRole("button", { name: /4 March 2026: 2 appointments$/ }).click();
    await fits();
    await act(page, M.cancel).click();
    await expect(asked(page, "cancel")).toBeVisible();
    await fits();
  });
}
