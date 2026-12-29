import { readFileSync } from "node:fs";
import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { CREDENTIALS, T, fill, stubAdmin } from "./admin-stub.js";
import { FAULT, NEW_TIME, NEXT_MONTH, NIGHT, VISIT, refusal, stubStaffAppointments } from "./staff-appointments-stub.js";

// Staff Appointments in the unified shell (issue #231). Every answer is stubbed and synthetic; that the
// backend returns only the session's own branch is proved in backend/tests/test_staff_appointments.py.
const A = JSON.parse(readFileSync(new URL("../src/app/app-text.json", import.meta.url), "utf8"));
const S = A.staffAppointments;
const MONTH = A.appointments.month;
const STATUSES = A.dashboard.chart.statuses;
const WORDS = { completed: { ...A.visit, name: A.visit.complete }, "no-show": S.noShow, move: S.move, cancel: S.cancel };
const PHONE = { width: 390, height: 844 };
const DESKTOP = { width: 1280, height: 800 };
const LIST = "GET /staff/appointments";
const POST = (action, id = 41) => `POST /staff/appointments/${id}/${action}`;

const main = (page) => page.getByRole("main");
const h1 = (page, name) => page.getByRole("heading", { level: 1, name, exact: true });
const h2 = (page) => page.getByRole("heading", { level: 2, name: S.listTitle, exact: true });
const follow = (page, hash) => page.evaluate((to) => { window.location.hash = to; }, hash);
const button = (scope, name) => scope.getByRole("button", { name, exact: true });
const items = (page) => main(page).getByRole("listitem");
const item = (page, label) => items(page).filter({ hasText: label });
const act = (page, action, label = VISIT) => item(page, label).getByRole("button", { name: `${WORDS[action].name}: ` });
const asked = (page, action) => page.getByRole("group", { name: WORDS[action].title, exact: true });
const form = (page) => page.getByRole("form", { name: S.move.form, exact: true });
const alert = (page, text) => page.getByRole("alert").filter({ hasText: text });
const said = (page, text) => page.getByRole("status").filter({ hasText: text });
const lists = (state) => state.calls.filter((c) => c.startsWith(LIST));
const posts = (state) => state.calls.filter((c) => c.startsWith("POST"));
const held = (state, match) => {
  let release;
  const reached = new Promise((there) => {
    state.hold = (call) => (match(call) ? new Promise((resolve) => { release = resolve; there(); }) : null);
  });
  return { reached, release: () => { state.hold = null; release(); } };
};

async function fillSignIn(page) {
  await page.getByLabel(T.login.email).fill(CREDENTIALS.email);
  await page.getByLabel(T.login.password).fill(CREDENTIALS.password);
  await page.getByLabel(T.login.code).fill(CREDENTIALS.code);
  await button(page, T.login.submit).click();
  await expect(h1(page, "Dashboard")).toBeVisible();
}

async function open(page, options, prepare) {
  const state = await stubStaffAppointments(page, options);
  prepare?.(state);
  await page.goto("/app.html#/sign-in/staff");
  await fillSignIn(page);
  // The first list is answered before a test goes on, so what it sets or counts next is for later requests.
  const answered = page.waitForResponse((response) => new URL(response.url()).pathname === "/staff/appointments");
  await follow(page, "#/staff/appointments");
  await expect(h1(page, S.title)).toBeFocused();
  await answered;
  return state;
}

async function chooseTime(page) {
  await act(page, "move").click();
  await expect(form(page).getByLabel(S.doctor)).toBeFocused();
  await form(page).getByLabel(S.doctor).selectOption("8");
  await form(page).getByLabel(S.move.start).fill("2026-03-06T11:00");
  await button(form(page), S.move.next).click();
  await expect(asked(page, "move")).toBeVisible();
}

test.describe("list and filters", () => {
  test("opens on the backend's own week and shows each visit in words, with no patient", async ({ page }) => {
    const state = await open(page);
    await expect(items(page)).toHaveCount(3);
    expect(lists(state)).toEqual([LIST]); // the backend picks the branch and the days
    await expect(page.getByLabel(S.from)).toHaveValue("2026-03-04");
    await expect(page.getByLabel(S.to)).toHaveValue("2026-03-10");
    await expect(item(page, VISIT)).toContainText(fill(S.with, { service: "Consultation", doctor: "Dr. Test Rao" }));
    await expect(item(page, VISIT)).toContainText(fill(S.statusIs, { status: STATUSES.confirmed }));
    await expect(item(page, VISIT).getByRole("button")).toHaveText(Object.values(WORDS).map((w) => w.name));
    await expect(item(page, "12:00 IST")).toContainText(fill(S.statusIs, { status: STATUSES.completed }));
    await expect(item(page, "12:00 IST").getByRole("button")).toHaveCount(0);
    await expect(said(page, "3 appointments from")).toBeVisible();
    await expect(page.getByRole("main")).toHaveCount(1);
    await expect(page.getByRole("heading", { level: 1 })).toHaveCount(1);
  });

  test("days, doctor and status are asked of the backend, and cleared together", async ({ page }) => {
    const state = await open(page);
    await page.getByLabel(S.from).fill("2026-03-01");
    await page.getByLabel(S.to).fill("2026-03-31");
    expect(lists(state)).toHaveLength(1); // nothing is asked while a date is typed
    await page.keyboard.press("Enter");
    await expect(items(page)).toHaveCount(5);
    await page.getByLabel(S.doctor).selectOption({ label: "Dr. Test Rao" });
    await expect(items(page)).toHaveCount(3);
    await page.getByLabel(S.status).selectOption({ label: STATUSES.no_show });
    await expect(items(page)).toHaveCount(1);
    expect(lists(state).at(-1)).toBe(`${LIST}?date_from=2026-03-01&date_to=2026-03-31&doctor_id=7&status=no_show`);
    await page.getByLabel(S.doctor).selectOption({ label: "Dr. Test Iyer" });
    await expect(said(page, "No appointments match from")).toBeVisible();
    await button(page, S.clear).click();
    await expect(items(page)).toHaveCount(3);
    await expect(page.getByLabel(S.from)).toHaveValue("2026-03-04");
  });

  test("dates the backend refuses are explained and can be changed", async ({ page }) => {
    const words = "Ask for at most 31 days at a time.";
    const state = await open(page);
    state.answers[LIST] = [refusal(words, 422), refusal(words, 422)];
    await page.getByLabel(S.to).fill("2026-09-01");
    await button(page, S.showDates).click();
    await expect(alert(page, words)).toBeVisible();
    await expect(items(page)).toHaveCount(0);
    await page.getByLabel(S.to).fill("2026-03-01");
    await button(page, S.showDates).click();
    await expect(alert(page, S.reversed)).toBeVisible();
    await page.getByLabel(S.to).fill("2026-03-04");
    await button(page, S.showDates).click();
    await expect(items(page)).toHaveCount(2);
    await expect(alert(page, S.reversed)).toHaveCount(0);
  });

  test("one date without the other is explained and not asked of the backend", async ({ page }) => {
    const state = await open(page);
    for (const label of [S.from, S.to]) {
      const field = page.getByLabel(label);
      const date = await field.inputValue();
      await field.fill("");
      await button(page, S.showDates).click();
      await expect(alert(page, S.oneDate)).toBeVisible();
      expect(lists(state)).toEqual([LIST]);
      await field.fill(date);
    }
    await button(page, S.showDates).click();
    await expect(alert(page, S.oneDate)).toHaveCount(0);
    await expect(items(page)).toHaveCount(3);
    expect(lists(state).at(-1)).toBe(`${LIST}?date_from=2026-03-04&date_to=2026-03-10`);
  });

  test("loading, a failure with a second try, and rows of an earlier question are never mixed", async ({ page }) => {
    const state = await open(page, {}, (s) => { s.answers[LIST] = [FAULT]; });
    await expect(alert(page, S.failed)).toBeVisible();
    await expect(page.getByText("Synthetic failure")).toHaveCount(0);
    await button(page, A.dashboard.retry).click();
    await expect(items(page)).toHaveCount(3);
    await expect(h1(page, S.title)).toBeFocused();
    const wait = held(state, (call) => call.includes("status=completed"));
    await page.getByLabel(S.status).selectOption("completed");
    await wait.reached;
    await expect(said(page, A.shell.loading)).toBeVisible();
    await expect(items(page)).toHaveCount(0);
    await page.getByLabel(S.status).selectOption("confirmed");
    await expect(items(page)).toHaveCount(2);
    wait.release(); // the late answer to the question before
    await page.waitForLoadState("networkidle");
    await expect(items(page)).toHaveCount(2);
    await expect(item(page, VISIT)).toBeVisible();
  });
});

test.describe("calendar", () => {
  test("shows the whole month with counts, and a day narrows the list, by keyboard", async ({ page }) => {
    const state = await open(page);
    await button(page, S.calendar).focus();
    await page.keyboard.press("Enter");
    await expect(items(page)).toHaveCount(5);
    expect(lists(state).at(-1)).toBe(`${LIST}?date_from=2026-03-01&date_to=2026-03-31`);
    await expect(page.getByLabel(S.from)).toHaveCount(0); // the month is the range
    const day = page.getByRole("button", { name: /4 March 2026: 2 appointments$/ });
    await day.focus();
    await page.keyboard.press("Enter");
    await expect(day).toHaveAttribute("aria-pressed", "true");
    await expect(items(page)).toHaveCount(2);
    // The night visit just after midnight stands on its own local day.
    await page.getByRole("button", { name: /5 March 2026: 1 appointment$/ }).click();
    await expect(items(page)).toHaveText([new RegExp(NIGHT)]);
    await button(page, MONTH.next).click();
    await expect(items(page)).toHaveText([new RegExp(NEXT_MONTH)]);
    expect(lists(state).at(-1)).toBe(`${LIST}?date_from=2026-04-01&date_to=2026-04-30`);
    await button(page, MONTH.next).click();
    await expect(page.getByText(fill(MONTH.none, { month: "May 2026" }))).toBeVisible();
  });

  test("the filters hold in the calendar, and a month on its way is not called empty", async ({ page }) => {
    const state = await open(page);
    await page.getByLabel(S.doctor).selectOption({ label: "Dr. Test Iyer" });
    await button(page, S.calendar).click();
    await expect(items(page)).toHaveCount(2);
    const wait = held(state, (call) => call.includes("2026-04-01"));
    await button(page, MONTH.next).click();
    await wait.reached;
    await expect(said(page, A.shell.loading)).toBeVisible();
    await expect(page.getByText(/^No appointments/)).toHaveCount(0);
    wait.release();
    await expect(page.getByText(fill(MONTH.none, { month: "April 2026" }))).toBeVisible();
    await button(page, S.list).click();
    await expect(page.getByLabel(S.from)).toHaveValue("2026-03-04");
    await expect(items(page)).toHaveCount(2);
  });
});

test.describe("actions", () => {
  for (const [action, status] of [["completed", "completed"], ["no-show", "no_show"], ["cancel", "cancelled"]]) {
    test(`${action} is asked first, sent once, and read again from the backend`, async ({ page }) => {
      const state = await open(page);
      await act(page, action).click();
      await expect(button(asked(page, action), WORDS[action].keep)).toBeFocused();
      await expect(asked(page, action)).toContainText(VISIT);
      await page.keyboard.press("Escape");
      await expect(act(page, action)).toBeFocused();
      expect(posts(state)).toEqual([]);

      await act(page, action).click();
      const wait = held(state, (call) => call.startsWith("POST"));
      const yes = button(asked(page, action), WORDS[action].yes);
      await yes.click();
      await wait.reached;
      await expect(yes).toHaveAttribute("aria-disabled", "true");
      await yes.click({ force: true }); // a second press, and another row's action, do nothing meanwhile
      await act(page, action, NIGHT).click({ force: true });
      await expect(asked(page, action)).toHaveCount(1);
      const before = lists(state).length;
      wait.release();
      await expect(said(page, fill(WORDS[action].done, { when: VISIT }))).toBeVisible();
      await expect(item(page, VISIT)).toContainText(fill(S.statusIs, { status: STATUSES[status] }));
      await expect(item(page, VISIT).getByRole("button")).toHaveCount(0);
      await expect(h2(page)).toBeFocused();
      expect(posts(state)).toEqual([POST(action)]);
      expect(lists(state)).toHaveLength(before + 1);
      await expect(page.getByText(S.notified)).toHaveCount(action === "cancel" ? 1 : 0);
    });

    test(`a refused ${action} is explained in the backend's words, and the list is read again`, async ({ page }) => {
      const state = await open(page);
      state.answers[POST(action)] = [refusal("That appointment has not started yet.")];
      const before = lists(state).length;
      await act(page, action).click();
      await button(asked(page, action), WORDS[action].yes).click();
      await expect(alert(page, "That appointment has not started yet.")).toBeVisible();
      await expect(asked(page, action)).toHaveCount(0);
      await expect(act(page, action)).toBeVisible();
      expect(lists(state)).toHaveLength(before + 1);
      state.answers[POST(action)] = [FAULT];
      await act(page, action).click();
      await expect(alert(page, "That appointment")).toHaveCount(0);
      await button(asked(page, action), WORDS[action].yes).click();
      await expect(alert(page, S.actionFailed)).toBeVisible();
      await expect(page.getByText("Synthetic failure")).toHaveCount(0);
    });
  }

  test("a move is sent in the branch's timezone after its confirm step", async ({ page }) => {
    const state = await open(page, { timezone: "Asia/Dubai", notified: false });
    await act(page, "move").click();
    await expect(form(page).getByLabel(S.doctor)).toHaveValue("7");
    await expect(form(page).getByRole("option")).toHaveText([S.move.choose, "Dr. Test Rao", "Dr. Test Iyer"]); // active ones
    await page.keyboard.press("Escape");
    await expect(act(page, "move")).toBeFocused();
    await chooseTime(page);
    await expect(button(asked(page, "move"), S.move.keep)).toBeFocused();
    await expect(asked(page, "move")).toContainText(VISIT);
    await expect(asked(page, "move")).toContainText(/6 March 2026, 11:00 branch time, with Dr\. Test Iyer/);
    expect(posts(state)).toEqual([]);
    await button(asked(page, "move"), S.move.yes).click();
    await expect(said(page, `${fill(S.move.done, { when: NEW_TIME })} ${S.notNotified}`)).toBeVisible();
    await expect(item(page, NEW_TIME)).toContainText("Dr. Test Iyer");
    await expect(item(page, VISIT)).toHaveCount(0);
    expect(posts(state)).toEqual([POST("move")]);
    expect(state.bodies).toEqual([{ doctor_id: 8, start_at: "2026-03-06T07:00:00.000Z" }]); // UTC+4
  });

  test("a mistyped year is explained by the browser, and a corrected one goes on", async ({ page }) => {
    await open(page);
    await act(page, "move").click();
    const start = form(page).getByLabel(S.move.start);
    await start.fill("20260-03-06T11:00");
    await button(form(page), S.move.next).click();
    expect(await start.evaluate((input) => input.validity.rangeOverflow)).toBe(true);
    await expect(start).toBeFocused();
    await expect(asked(page, "move")).toHaveCount(0);
    await start.fill("2026-03-06T11:00");
    await button(form(page), S.move.next).click();
    await expect(asked(page, "move")).toBeVisible();
  });

  test("a refused move is explained and the form stays, to choose another time", async ({ page }) => {
    const state = await open(page);
    state.answers[POST("move")] = [refusal("That time is not available.")];
    await chooseTime(page);
    await button(asked(page, "move"), S.move.yes).click();
    await expect(alert(page, "That time is not available.")).toBeVisible();
    await expect(form(page).getByLabel(S.move.start)).toHaveValue("2026-03-06T11:00");
    await expect(item(page, VISIT)).toHaveCount(1);
    await form(page).getByLabel(S.move.start).fill("2026-03-06T12:00");
    await button(form(page), S.move.next).click();
    await button(asked(page, "move"), S.move.yes).click();
    await expect(said(page, fill(S.move.done, { when: NEW_TIME }))).toBeVisible();
    expect(state.bodies).toHaveLength(2);
  });

  test("without the branch's timezone no time can be chosen", async ({ page }) => {
    await open(page, {}, (state) => { state.answers.branch = FAULT; });
    await act(page, "move").click();
    await expect(form(page)).toContainText(A.branchError);
    await expect(form(page).getByLabel(S.move.start)).toHaveCount(0);
    await button(form(page), S.move.close).click();
    await expect(act(page, "move")).toBeFocused();
  });

  test("an action in the calendar updates its month and keeps the chosen day", async ({ page }) => {
    await open(page);
    await button(page, S.calendar).click();
    await page.getByRole("button", { name: /4 March 2026: 2 appointments$/ }).click();
    await act(page, "cancel").click();
    await button(asked(page, "cancel"), S.cancel.yes).click();
    await expect(item(page, VISIT)).toContainText(fill(S.statusIs, { status: STATUSES.cancelled }));
    await expect(items(page)).toHaveCount(2);
  });
});

test.describe("sessions and roles", () => {
  test("a sign-out clears the screen, and its late answer reaches nobody", async ({ page }) => {
    const state = await open(page);
    await expect(items(page)).toHaveCount(3);
    const wait = held(state, (call) => call.startsWith("POST"));
    await act(page, "cancel").click();
    await button(asked(page, "cancel"), S.cancel.yes).click();
    await wait.reached;
    await button(page, A.shell.signOut).click();
    await expect(page.getByText(VISIT)).toHaveCount(0);
    const admin = await stubAdmin(page);
    await follow(page, "#/sign-in/staff");
    await fillSignIn(page);
    const before = state.calls.length;
    const answered = page.waitForResponse("**/staff/appointments/41/cancel");
    wait.release();
    await answered;
    await follow(page, "#/staff/appointments");
    await expect(h1(page, A.denied.title)).toBeVisible();
    await expect(page.getByText(VISIT)).toHaveCount(0);
    expect(state.calls).toHaveLength(before); // an admin's page asks for no staff appointments
    expect(state.auth.every((value) => value === "Bearer staff-token-1")).toBe(true);
    expect(admin.auth.every((value) => value === "Bearer admin-token-1")).toBe(true);
  });

  test("a visitor is not shown the screen", async ({ page }) => {
    const state = await stubStaffAppointments(page);
    await page.goto("/app.html#/staff/appointments");
    await expect(main(page)).toBeVisible();
    await expect(h1(page, S.title)).toHaveCount(0);
    expect(state.calls).toEqual([]);
  });
});

for (const [name, size] of Object.entries({ phone: PHONE, desktop: DESKTOP })) {
  test(`no accessibility violation and no sideways scroll at ${name} width`, async ({ page }) => {
    await page.setViewportSize(size);
    const fits = async () => {
      const { violations } = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
      expect(violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`)).toEqual([]);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    };
    await open(page);
    await expect(items(page)).toHaveCount(3);
    await fits();
    await act(page, "move").click();
    await fits();
    await button(form(page), S.move.close).click();
    await button(page, S.calendar).click();
    await page.getByRole("button", { name: /4 March 2026: 2 appointments$/ }).click();
    await fits();
    await act(page, "cancel").click();
    await expect(asked(page, "cancel")).toBeVisible();
    await fits();
  });
}
