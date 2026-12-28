import { readFileSync } from "node:fs";
import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { CREDENTIALS, LEAK, T, fill, stubAdmin } from "./admin-stub.js";
import { CLINIC, NORTH, NO_COUNTS, SOUTH } from "./dashboard-stub.js";

// The admin's Appointments screen (issue #232): counts by branch, status and date, and never an
// appointment or a patient (decision 34, STF-08). Every answer is stubbed and synthetic. The clock is
// fixed: 4 March 2026, 11:30 in India.
const A = JSON.parse(readFileSync(new URL("../src/app/app-text.json", import.meta.url), "utf8"));
const P = A.adminAppointments;
const C = A.dashboard.chart;
const NOW = new Date("2026-03-04T06:00:00Z");
const PHONE = { width: 390, height: 844 };
const DESKTOP = { width: 1280, height: 800 };
const DAY = 86_400_000;
const STATUS_HEAD = [C.statuses.confirmed, C.statuses.completed, C.statuses.cancelled, C.statuses.no_show, C.total];
const LAST_WEEK = "From Thursday, 26 February 2026 to Wednesday, 4 March 2026, both days included.";

const main = (page) => page.getByRole("main");
const h1 = (page, name = P.title) => page.getByRole("heading", { level: 1, name, exact: true });
const follow = (page, hash) => page.evaluate((to) => { window.location.hash = to; }, hash);
const menuLink = (page, name) => page.getByRole("navigation", { name: A.shell.navLabel }).getByRole("link", { name, exact: true });
const chart = (page, name) => page.getByRole("figure", { name, exact: true });
const today = (page) => page.getByRole("region", { name: P.today.title, exact: true });
const period = (page) => page.getByRole("region", { name: P.period.title, exact: true });
const show = (page) => period(page).getByRole("button", { name: P.period.show, exact: true });
const rows = (figure) => figure.locator("tr").evaluateAll((all) => all.map((r) => [...r.cells].map((c) => c.textContent)));
const refused = { status: 500, json: { detail: { code: "internal", message: "Synthetic failure" } } };

const bookings = (confirmed, completed, cancelled, no_show) => ({ total: confirmed + completed + cancelled + no_show, confirmed, completed, cancelled, no_show });
const NONE = bookings(0, 0, 0, 0);
const WEEK = { north: bookings(40, 60, 9, 3), south: bookings(12, 20, 1, 2), overall: bookings(52, 80, 10, 5) };

// GET /admin/reports by its period: the week's figures, or for one day a figure of that day alone.
async function stubReports(page, { extra = {} } = {}) {
  const state = { asked: [], fail: false, hold: null, empty: false };
  await page.route(/\/admin\/reports\?/, async (route) => {
    const query = new URL(route.request().url()).searchParams;
    const [start, end] = [query.get("start"), query.get("end")];
    state.asked.push(Object.fromEntries(query));
    await state.hold;
    if (state.fail) return route.fulfill(refused);
    const oneDay = Date.parse(end) - Date.parse(start) === DAY;
    const dayOfMonth = Number(start.slice(8));
    const figures = state.empty ? { north: NONE, south: NONE, overall: NONE } : oneDay ? { north: bookings(dayOfMonth, 0, 0, 0), south: bookings(0, 1, 0, 0), overall: bookings(dayOfMonth, 1, 0, 0) } : WEEK;
    return route.fulfill({
      json: {
        start,
        end,
        branches: [
          { branch_id: 1, name: "Clinic North", bookings: figures.north, ...extra },
          { branch_id: 2, name: "Clinic South", bookings: figures.south, ...extra },
        ],
        overall: { bookings: figures.overall, ...extra },
        anonymous_urgent_no_branch: null,
        ...extra,
      },
    });
  });
  return state;
}

async function open(page, { leak = false, prepare = () => {} } = {}) {
  await page.clock.setFixedTime(NOW);
  const admin = await stubAdmin(page, { leak });
  admin.dashboard = structuredClone(CLINIC);
  const reports = await stubReports(page, { extra: leak ? LEAK : {} });
  prepare({ admin, reports });
  await page.goto("/app.html#/sign-in/staff");
  await page.getByLabel(T.login.email).fill(CREDENTIALS.email);
  await page.getByLabel(T.login.password).fill(CREDENTIALS.password);
  await page.getByLabel(T.login.code).fill(CREDENTIALS.code);
  await page.getByRole("button", { name: T.login.submit, exact: true }).click();
  await expect(h1(page, A.dashboard.title)).toBeVisible();
  await follow(page, "#/admin/appointments");
  await expect(h1(page)).toBeFocused();
  return { admin, reports };
}

const choose = async (page, from, to) => {
  await period(page).getByLabel(P.period.from).fill(from);
  await period(page).getByLabel(P.period.to).fill(to);
  await show(page).click();
};

test("shows today's counts by branch and by status, with the date they are for", async ({ page }) => {
  await open(page);
  await expect(today(page)).toContainText("Wednesday, 4 March 2026");
  const byBranch = chart(page, C.byBranch);
  await byBranch.getByText(C.asTable).click();
  expect(await rows(byBranch)).toEqual([
    [A.dashboard.branches.branch, ...STATUS_HEAD],
    ["Clinic North", "6", "9", "4", "2", "21"],
    ["Clinic South", "1", "8", "0", "1", "10"],
  ]);
  const all = chart(page, C.allBranches);
  await expect(all.getByRole("listitem")).toHaveText(["Confirmed: 7", "Completed: 17", "Cancelled: 4", "No-show: 3"]);
});

test("gives each branch's own date when it is not the same day everywhere", async ({ page }) => {
  await open(page, { prepare: ({ admin }) => { admin.dashboard.branches = [NORTH, { ...SOUTH, date: "2026-03-03" }]; } });
  await expect(today(page)).toContainText("Clinic North. Today is Wednesday, 4 March 2026.");
  await expect(today(page)).toContainText("Clinic South. Today is Tuesday, 3 March 2026.");
});

test("opens on the last seven days: by branch, by status and by date", async ({ page }) => {
  const { reports } = await open(page);
  await expect(period(page)).toContainText(LAST_WEEK);
  const byBranch = chart(page, P.period.byBranch);
  await byBranch.getByText(C.asTable).click();
  expect(await rows(byBranch)).toEqual([
    [A.dashboard.branches.branch, ...STATUS_HEAD],
    ["Clinic North", "40", "60", "9", "3", "112"],
    ["Clinic South", "12", "20", "1", "2", "35"],
  ]);
  await expect(chart(page, P.period.allBranches).getByRole("listitem")).toHaveText(["Confirmed: 52", "Completed: 80", "Cancelled: 10", "No-show: 5"]);
  const byDate = chart(page, P.period.byDate);
  await byDate.getByText(C.asTable).click();
  const table = await rows(byDate);
  expect(table).toHaveLength(8);
  expect(table[0]).toEqual([P.period.date, ...STATUS_HEAD]);
  expect(table[1]).toEqual(["Thursday, 26 February 2026", "26", "1", "0", "0", "27"]);
  expect(table[7]).toEqual(["Wednesday, 4 March 2026", "4", "1", "0", "0", "5"]);
  // The period, and each of its days, each asked for once and for every branch.
  expect(reports.asked).toHaveLength(8);
  expect(reports.asked).toContainEqual({ start: "2026-02-26", end: "2026-03-05" });
  expect(reports.asked).toContainEqual({ start: "2026-03-04", end: "2026-03-05" });
});

test("another period can be chosen; a long one has no chart by date and says why", async ({ page }) => {
  const { reports } = await open(page);
  await expect(period(page)).toContainText(LAST_WEEK);
  reports.asked.length = 0;
  await choose(page, "2026-01-01", "2026-02-28");
  await expect(period(page)).toContainText("From Thursday, 1 January 2026 to Saturday, 28 February 2026, both days included.");
  await expect(chart(page, P.period.byBranch)).toBeVisible();
  await expect(chart(page, P.period.byDate)).toHaveCount(0);
  await expect(period(page)).toContainText(fill(P.period.byDateLimit, { max: 14 }));
  expect(reports.asked).toEqual([{ start: "2026-01-01", end: "2026-03-01" }]);

  reports.asked.length = 0;
  await choose(page, "2026-03-02", "2026-03-02"); // one day: its figures are the period's
  await expect(period(page)).toContainText("From Monday, 2 March 2026 to Monday, 2 March 2026");
  await expect(chart(page, P.period.byDate)).toHaveCount(0);
  await expect(period(page)).not.toContainText(fill(P.period.byDateLimit, { max: 14 }));
  expect(reports.asked).toEqual([{ start: "2026-03-02", end: "2026-03-03" }]);
});

test("a period that cannot be asked for is refused at the field, by keyboard, and asks nothing", async ({ page }) => {
  const { reports } = await open(page);
  await expect(period(page)).toContainText(LAST_WEEK);
  reports.asked.length = 0;
  for (const [from, to, message, field] of [
    ["2026-03-04", "2026-03-01", T.reports.datesOrder, P.period.to],
    ["", "2026-03-01", T.reports.datesFirst, P.period.from],
    ["2024-01-01", "2026-03-01", fill(T.reports.tooLong, { max: 366 }), P.period.to],
  ]) {
    await period(page).getByLabel(P.period.from).fill(from);
    await period(page).getByLabel(P.period.to).fill(to);
    await show(page).focus();
    await page.keyboard.press("Enter");
    await expect(period(page).getByRole("alert").filter({ hasText: message })).toBeVisible();
    await expect(period(page).getByLabel(field)).toBeFocused();
    await expect(period(page).getByLabel(field)).toHaveAttribute("aria-invalid", "true");
  }
  expect(reports.asked).toEqual([]);
});

test("an answer for a period left behind never replaces the newer one", async ({ page }) => {
  const { reports } = await open(page);
  await expect(period(page)).toContainText(LAST_WEEK);
  let release;
  reports.hold = new Promise((resolve) => { release = resolve; });
  await choose(page, "2026-01-01", "2026-02-28");
  await expect.poll(() => reports.asked.length).toBe(9);
  reports.hold = null;
  await choose(page, "2026-03-02", "2026-03-02");
  await expect(period(page)).toContainText("From Monday, 2 March 2026");
  const late = page.waitForResponse(/start=2026-01-01/);
  release();
  await late;
  await expect(period(page)).toContainText("From Monday, 2 March 2026");
});

test("each part that cannot be loaded can be asked for again, and the other stays", async ({ page }) => {
  const { reports } = await open(page, { prepare: ({ reports }) => { reports.fail = true; } });
  await expect(period(page).getByRole("alert").filter({ hasText: P.period.failed })).toBeVisible();
  await expect(chart(page, C.byBranch)).toBeVisible();
  await expect(chart(page, P.period.byBranch)).toHaveCount(0);
  reports.fail = false;
  await period(page).getByRole("button", { name: A.dashboard.retry }).click();
  await expect(chart(page, P.period.byBranch)).toBeVisible();
  await expect(period(page).getByRole("heading", { level: 2 })).toBeFocused();
});

test("a clinic with no appointments, or no branches, says so", async ({ page }) => {
  await open(page, {
    prepare: ({ admin, reports }) => {
      admin.dashboard = { overall: NO_COUNTS, branches: [] };
      reports.empty = true;
    },
  });
  await expect(today(page)).toContainText(A.dashboard.branches.none);
  await expect(chart(page, P.period.byBranch)).toContainText(P.period.none);
  await expect(chart(page, P.period.byDate)).toContainText(P.period.none);
  await expect(page.locator("[data-bar]")).toHaveCount(0);
});

test("shows counts only: no appointment, no patient field and no way to one (STF-08)", async ({ page }) => {
  const { admin, reports } = await open(page, { leak: true });
  await expect(chart(page, P.period.byDate)).toBeVisible();
  for (const summary of await page.getByText(C.asTable).all()) await summary.click();
  const html = await page.content();
  for (const [key, value] of Object.entries(LEAK)) {
    expect(html, key).not.toContain(typeof value === "string" ? value : JSON.stringify(value));
  }
  await expect(main(page).getByRole("link")).toHaveCount(0);
  await expect(main(page).getByRole("button")).toHaveText([P.period.show]);
  // Asked for: the two counted answers, and nothing with rows. The top bar asks for the alerts and users it counts.
  const own = new Set(admin.calls.filter((c) => !/\/auth\/|\/admin\/audit$/.test(c)));
  expect([...own].toSorted()).toEqual(["GET /admin/dashboard", "GET /admin/users", "GET /staff/alerts"]);
  expect(reports.asked.length).toBe(8);
});

test("sign-out clears the figures, and the address then shows no data", async ({ page }) => {
  const { reports } = await open(page);
  await expect(chart(page, P.period.byBranch)).toBeVisible();
  const before = reports.asked.length;
  await page.getByRole("button", { name: A.shell.signOut, exact: true }).click();
  await expect(menuLink(page, "Staff sign-in")).toBeVisible();
  await expect(page.getByText("Clinic North")).toHaveCount(0);
  await follow(page, "#/admin/appointments");
  await expect(h1(page, A.denied.title)).toBeVisible();
  await expect(page.getByRole("figure")).toHaveCount(0);
  expect(reports.asked).toHaveLength(before);
});

for (const [size, viewport] of Object.entries({ phone: PHONE, desktop: DESKTOP })) {
  test.describe(`accessibility at ${size} width (NFR-17)`, () => {
    test.use({ viewport });

    test("the figures and their tables, then a refused period", async ({ page }) => {
      await open(page, { prepare: ({ admin }) => { admin.dashboard.branches[0].name = "Clinic North with a rather long synthetic branch name"; } });
      await expect(page.getByRole("figure")).toHaveCount(5);
      for (const summary of await page.getByText(C.asTable).all()) await summary.click();
      const check = async () => {
        await expect(page.getByRole("main")).toHaveCount(1);
        await expect(page.locator("h1:visible")).toHaveCount(1);
        const { violations } = await new AxeBuilder({ page }).analyze();
        expect(violations.filter((v) => ["serious", "critical"].includes(v.impact)).map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`)).toEqual([]);
        expect(await page.evaluate(() => [document.documentElement, document.querySelector("main")].map((el) => el.scrollWidth > el.clientWidth))).toEqual([false, false]);
      };
      await check();
      await choose(page, "2026-03-04", "2026-03-01");
      await expect(period(page).getByRole("alert").filter({ hasText: T.reports.datesOrder })).toBeVisible();
      await check();
    });
  });
}
