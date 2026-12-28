import { readFileSync } from "node:fs";
import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { CREDENTIALS, LEAK, T, fill, stubAdmin } from "./admin-stub.js";
import { CLINIC, NORTH, NO_COUNTS, SOUTH } from "./dashboard-stub.js";

// The admin and staff dashboards of the unified shell (issue #227), on the figures of #224. Every
// answer is stubbed and synthetic.
const A = JSON.parse(readFileSync(new URL("../src/app/app-text.json", import.meta.url), "utf8"));
const D = A.dashboard;
const S = D.chart.statuses;
const PHONE = { width: 390, height: 844 };
const DESKTOP = { width: 1280, height: 800 };
const TODAY = "Wednesday, 4 March 2026";
// One request for each kind of settings change, so that no other kind is ever asked for.
const KINDS = ["admin.branch", "admin.doctor", "admin.policy", "admin.retention", "admin.service", "admin.shift", "doctor.shift_changed", "rollout", "time_off", "working_hours"];

const main = (page) => page.getByRole("main");
const h1 = (page, name = D.title) => page.getByRole("heading", { level: 1, name, exact: true });
const signOut = (page) => page.getByRole("button", { name: A.shell.signOut, exact: true });
const follow = (page, hash) => page.evaluate((to) => { window.location.hash = to; }, hash);
const menuLink = (page, name) => page.getByRole("navigation", { name: A.shell.navLabel }).getByRole("link", { name, exact: true });
const chart = (page, name) => page.getByRole("figure", { name, exact: true });
const activity = (page) => page.getByRole("region", { name: D.activity.title });
const retry = (scope) => scope.getByRole("button", { name: D.retry });
const refused = { status: 500, json: { detail: { code: "internal", message: "Synthetic failure" } } };

// Each tile as "label: number", in the order shown.
const tiles = (page) => main(page).locator("dl > div").evaluateAll((all) => all.map((t) => `${t.querySelector("dt").textContent}: ${t.querySelector("dd").textContent}`));
// A table's rows as arrays of cell texts, the header row first.
const rows = (table) => table.locator("tr").evaluateAll((all) => all.map((r) => [...r.cells].map((c) => c.textContent)));

async function stubStaff(page, { dashboard = NORTH } = {}) {
  const state = { calls: [], auth: [], dashboard, fail: false, hold: null };
  await page.route("**/staff/auth/login", (route) =>
    route.fulfill({ json: { session_token: "staff-token-1", session_id: 1, user_id: 2, role: "staff", branch_id: 1, idle_timeout_seconds: 1800 } }),
  );
  await page.route("**/staff/auth/logout", (route) => route.fulfill({ status: 204 }));
  await page.route("**/branches/1", (route) => route.fulfill({ json: { id: 1, name: "Clinic North", timezone: "Asia/Kolkata" } }));
  await page.route("**/staff/handoffs", (route) => route.fulfill({ json: { handoffs: [] } })); // The top bar asks for it at sign-in.
  await page.route(/\/staff\/dashboard/, async (route) => {
    const url = new URL(route.request().url());
    state.calls.push(url.pathname + url.search);
    state.auth.push(route.request().headers().authorization);
    await state.hold;
    return route.fulfill(state.fail ? refused : { json: state.dashboard });
  });
  return state;
}

async function submitSignIn(page) {
  await page.getByLabel(T.login.email).fill(CREDENTIALS.email);
  await page.getByLabel(T.login.password).fill(CREDENTIALS.password);
  await page.getByLabel(T.login.code).fill(CREDENTIALS.code);
  await page.getByRole("button", { name: T.login.submit, exact: true }).click();
}

async function signIn(page) {
  await page.goto("/app.html#/sign-in/staff");
  await submitSignIn(page);
  await expect(h1(page)).toBeVisible();
}

const ADMIN_TILES = [
  "Appointments today: 31",
  "Completed today: 17",
  "Cancelled today: 4",
  "No-shows today: 3",
  "Upcoming appointments: 50",
  "Awaiting patient confirmation: 4",
  "All patient profiles: 1,240",
  "Active doctors: 11",
  "Active front-desk accounts: 19",
];
const STAFF_TILES = [
  "Appointments today: 21",
  "Completed today: 9",
  "Cancelled today: 4",
  "No-shows today: 2",
  "Upcoming appointments: 34",
  "Awaiting patient confirmation: 3",
  "Patients with an appointment here: 58",
  "Active doctors: 5",
  "Active front-desk accounts: 7",
];

test.describe("admin dashboard", () => {
  test("shows the figures of the whole clinic, with the day they are for", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page);
    await expect.poll(() => tiles(page)).toEqual(ADMIN_TILES);
    await expect(main(page).getByText(fill(D.sameDay, { date: TODAY }))).toBeVisible();
    await expect(h1(page)).toBeFocused();
    await expect(main(page).locator("h1")).toHaveCount(1);
  });

  test("shows every branch in a table, with its own date and patient label", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page);
    await expect(page.getByRole("table", { name: D.branches.tableLabel })).toBeVisible();
    expect(await rows(page.getByRole("table", { name: D.branches.tableLabel }))).toEqual([
      ["Branch", "Today's date", "Appointments today", "Completed today", "Cancelled today", "No-shows today", "Upcoming appointments", "Awaiting patient confirmation", "Patients with an appointment here", "Active doctors", "Active front-desk accounts"],
      ["Clinic North", TODAY, "21", "9", "4", "2", "34", "3", "58", "5", "7"],
      ["Clinic South", TODAY, "10", "8", "0", "1", "16", "1", "43", "6", "12"],
    ]);
    await expect(main(page).getByText(D.branches.note)).toBeVisible();
  });

  test("says so when it is not the same day at every branch", async ({ page }) => {
    const state = await stubAdmin(page);
    state.dashboard = { ...CLINIC, branches: [NORTH, { ...SOUTH, date: "2026-03-05" }] };
    await signIn(page);
    await expect(main(page).getByText(D.ownDay)).toBeVisible();
    await expect(page.getByRole("cell", { name: "Thursday, 5 March 2026", exact: true })).toBeVisible();
  });

  test("each chart names every status in words and has a table with the same figures", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page);
    const byBranch = chart(page, D.chart.byBranch);
    await expect(byBranch.getByRole("listitem").filter({ hasText: ":" })).toHaveText([
      "Confirmed: 6", "Completed: 9", "Cancelled: 4", "No-show: 2",
      "Confirmed: 1", "Completed: 8", "Cancelled: 0", "No-show: 1",
    ]);
    await expect(byBranch.getByRole("table")).toHaveCount(0);
    await byBranch.getByText(D.chart.asTable).focus();
    await page.keyboard.press("Enter");
    expect(await rows(byBranch.getByRole("table"))).toEqual([
      ["Branch", "Confirmed", "Completed", "Cancelled", "No-show", "Total"],
      ["Clinic North", "6", "9", "4", "2", "21"],
      ["Clinic South", "1", "8", "0", "1", "10"],
    ]);
    const all = chart(page, D.chart.allBranches);
    await expect(all.getByRole("listitem")).toHaveText(["Confirmed: 7", "Completed: 17", "Cancelled: 4", "No-show: 3"]);
    await all.getByText(D.chart.asTable).click();
    expect(await rows(all.getByRole("table"))).toEqual([["Status", "Appointments"], ["Confirmed", "7"], ["Completed", "17"], ["Cancelled", "4"], ["No-show", "3"], ["Total", "31"]]);
  });

  test("the bars are drawn to one scale, and a status with no appointment has none", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page);
    const widths = () =>
      chart(page, D.chart.byBranch).locator("svg[data-bar]").evaluateAll((all) => all.map((svg) => [...svg.querySelectorAll("rect")].map((r) => Number.parseFloat(r.getAttribute("width")))));
    await expect.poll(async () => (await widths()).map((bar) => bar.length)).toEqual([4, 3]);
    const [north, south] = (await widths()).map((bar) => bar.reduce((sum, w) => sum + w, 0));
    expect(north).toBeCloseTo(100, 1);
    expect(south).toBeCloseTo((100 * 10) / 21, 1);
  });

  test("recent activity shows settings changes only, and asks for no other kind", async ({ page }) => {
    const state = await stubAdmin(page);
    const entry = (id, action) => ({ id, at: "2026-03-04T04:30:00+00:00", actor: "user:1", action, entity: "branch", entity_id: "1", before: null, after: { name: "Zed Testpatient" } });
    // An answer that ignored the filter would still not be shown.
    const others = ["staff.login", "admin.user.create", "appointment.booked", "booking.confirmed", "handoff.claimed", "consent.recorded", "privacy.deletion_requested"].map((action, i) => entry(100 + i, action));
    const changes = ["admin.policy.update", "rollout.enable", "time_off.created", "admin.shift.create", "admin.branch.update", "admin.service.create"].map((action, i) => entry(90 - i, action));
    state.audit = [...others, ...changes];
    await page.route(/\/admin\/audit/, async (route) => {
      const url = new URL(route.request().url());
      if (url.searchParams.get("action") === "admin.branch") return route.fulfill({ json: { entries: [...others, changes[4]], next_before: null } });
      return route.fallback();
    });
    await signIn(page);
    const items = activity(page).getByRole("listitem");
    await expect(items).toHaveCount(5);
    const words = ["admin.policy.update", "rollout.enable", "time_off.created", "admin.shift.create", "admin.branch.update"].map((action) => T.audit.actions[action]);
    for (const [i, text] of words.entries()) await expect(items.nth(i)).toContainText(text);
    await expect(items.first()).toContainText("4 March 2026");
    await expect(items.first()).toContainText("IST");
    await expect(page.getByText("Zed Testpatient")).toHaveCount(0);
    const asked = state.queries.filter((q) => q.path === "/admin/audit").map((q) => q.query.action);
    expect([...asked, "admin.branch"].toSorted()).toEqual(KINDS);
    await activity(page).getByRole("link", { name: D.activity.all }).click();
    await expect(h1(page, T.audit.title)).toBeVisible();
  });

  test("shows no patient field, even if an answer carried one", async ({ page }) => {
    await stubAdmin(page, { leak: true });
    await signIn(page);
    await expect.poll(() => tiles(page)).toEqual(ADMIN_TILES);
    await expect(activity(page).getByRole("listitem").first()).toBeVisible();
    const shown = await page.locator("body").innerText();
    for (const value of [LEAK.patient_name, LEAK.patient_phone, LEAK.transcript, LEAK.message_body]) expect(shown.includes(value)).toBe(false);
  });

  test("a clinic with nothing yet says so", async ({ page }) => {
    const state = await stubAdmin(page);
    state.dashboard = { overall: NO_COUNTS, branches: [] };
    state.audit = [];
    await signIn(page);
    await expect(main(page).getByText(D.branches.none)).toBeVisible();
    await expect(activity(page).getByText(D.activity.none)).toBeVisible();
    expect((await tiles(page)).every((tile) => tile.endsWith(": 0"))).toBe(true);
    await expect(page.getByRole("figure")).toHaveCount(0);
    await expect(page.getByRole("table")).toHaveCount(0);
  });

  test("figures that cannot be loaded can be asked for again; the activity stays", async ({ page }) => {
    await stubAdmin(page);
    let fail = true;
    await page.route("**/admin/dashboard", (route) => (fail ? route.fulfill(refused) : route.fallback()));
    await signIn(page);
    await expect(main(page).getByRole("alert").filter({ hasText: D.failed })).toBeVisible();
    await expect(main(page).locator("dl")).toHaveCount(0);
    await expect(activity(page).getByRole("listitem").first()).toBeVisible();
    fail = false;
    await retry(main(page)).focus();
    await page.keyboard.press("Enter");
    await expect.poll(() => tiles(page)).toEqual(ADMIN_TILES);
    await expect(h1(page)).toBeFocused();
    await expect(main(page).getByText(D.failed)).toHaveCount(0);
  });

  test("an activity list that cannot be loaded can be asked for again; the figures stay", async ({ page }) => {
    await stubAdmin(page);
    let fail = true;
    await page.route(/\/admin\/audit\?action=rollout/, (route) => (fail ? route.fulfill(refused) : route.fallback()));
    await signIn(page);
    await expect(activity(page).getByRole("alert")).toHaveText(D.activity.failed);
    await expect(activity(page).getByRole("listitem")).toHaveCount(0);
    await expect.poll(() => tiles(page)).toEqual(ADMIN_TILES);
    fail = false;
    await retry(activity(page)).click();
    await expect(activity(page).getByRole("listitem").first()).toBeVisible();
    await expect(activity(page).getByRole("heading", { name: D.activity.title })).toBeFocused();
  });
});

test.describe("staff dashboard", () => {
  test("shows the same tiles for the session's own branch, and nothing of the admin's", async ({ page }) => {
    const admin = await stubAdmin(page);
    const staff = await stubStaff(page); // registered last, so its sign-in answers
    await signIn(page);
    await expect.poll(() => tiles(page)).toEqual(STAFF_TILES);
    await expect(main(page).getByText(fill(D.branchToday, { name: "Clinic North", date: TODAY }))).toBeVisible();
    await expect(h1(page)).toBeFocused();
    await expect(activity(page)).toHaveCount(0);
    await expect(page.getByRole("table", { name: D.branches.tableLabel })).toHaveCount(0);
    await expect(page.getByText(D.allPatients)).toHaveCount(0);
    expect(staff.calls).toEqual(["/staff/dashboard"]); // no branch parameter: the session names the branch
    expect(admin.calls).toEqual([]);
  });

  test("the chart has a table with the same figures", async ({ page }) => {
    await stubStaff(page);
    await signIn(page);
    const here = chart(page, D.chart.here);
    await expect(here.getByRole("listitem")).toHaveText(["Confirmed: 6", "Completed: 9", "Cancelled: 4", "No-show: 2"]);
    await here.getByText(D.chart.asTable).click();
    expect(await rows(here.getByRole("table"))).toEqual([["Status", "Appointments"], ["Confirmed", "6"], ["Completed", "9"], ["Cancelled", "4"], ["No-show", "2"], ["Total", "21"]]);
    expect(Object.values(S)).toEqual(["Confirmed", "Completed", "Cancelled", "No-show"]);
  });

  test("shows no patient field, even if an answer carried one", async ({ page }) => {
    await stubStaff(page, { dashboard: { ...NORTH, ...LEAK, counts: { ...LEAK, ...NORTH.counts } } });
    await signIn(page);
    await expect.poll(() => tiles(page)).toEqual(STAFF_TILES);
    const shown = await page.locator("body").innerText();
    for (const value of [LEAK.patient_name, LEAK.patient_phone, LEAK.transcript, LEAK.message_body]) expect(shown.includes(value)).toBe(false);
  });

  test("a day without appointments says so", async ({ page }) => {
    await stubStaff(page, { dashboard: { ...NORTH, counts: NO_COUNTS } });
    await signIn(page);
    await expect(main(page).getByText(D.chart.none)).toBeVisible();
    await expect(main(page).locator("svg[data-bar]")).toHaveCount(0);
    expect((await tiles(page)).every((tile) => tile.endsWith(": 0"))).toBe(true);
  });

  test("says it is loading, then that it failed, and a second try can fail too", async ({ page }) => {
    const staff = await stubStaff(page);
    let release;
    staff.hold = new Promise((resolve) => { release = resolve; });
    staff.fail = true;
    await signIn(page);
    await expect(main(page).getByRole("status")).toHaveText(A.shell.loading);
    release();
    await expect(main(page).getByRole("alert")).toHaveText(D.failed);
    await expect(main(page).getByText(A.shell.loading)).toHaveCount(0);
    await retry(main(page)).click();
    await expect.poll(() => staff.calls.length).toBe(2);
    await expect(main(page).getByRole("alert")).toHaveText(D.failed);
    await expect(retry(main(page))).toBeFocused();
    staff.fail = false;
    await retry(main(page)).click();
    await expect.poll(() => tiles(page)).toEqual(STAFF_TILES);
  });

  test("an answer that arrives does not take the focus from where the user went", async ({ page }) => {
    const staff = await stubStaff(page);
    let release;
    staff.hold = new Promise((resolve) => { release = resolve; });
    await signIn(page);
    await expect(h1(page)).toBeFocused();
    await signOut(page).focus();
    release();
    await expect.poll(() => tiles(page)).toEqual(STAFF_TILES);
    await expect(signOut(page)).toBeFocused();
  });
});

test("the patient dashboard is still a placeholder and asks for no figures", async ({ page }) => {
  const admin = await stubAdmin(page);
  const staff = await stubStaff(page);
  await page.route("**/auth/otp/request", (route) => route.fulfill({ json: {} }));
  await page.route("**/auth/otp/verify", (route) => route.fulfill({ json: { session_token: "patient-token-1", session_id: 5, expires_at: "2026-03-04T18:00:00Z" } }));
  await page.route("**/handoffs/current", (route) => route.fulfill({ json: { handoff: null, assistant_active: true, desk: null, fallback: null } })); // The top bar asks for it at sign-in.
  await page.goto("/app.html#/sign-in/patient");
  await page.getByLabel("Phone number").fill("+910000000000");
  await page.getByRole("button", { name: "Send code" }).click();
  await page.getByLabel("Code", { exact: true }).fill("000000");
  await page.getByRole("button", { name: "Verify" }).click();
  await expect(h1(page)).toBeVisible();
  await expect(main(page).getByText(A.soon.title)).toBeVisible();
  await expect(main(page).locator("dl")).toHaveCount(0);
  expect([...admin.calls, ...staff.calls]).toEqual([]);
});

test.describe("switching users", () => {
  test("after an admin signs out, staff see only their own branch, and a late admin answer is dropped", async ({ page }) => {
    const admin = await stubAdmin(page);
    await signIn(page);
    await expect.poll(() => tiles(page)).toEqual(ADMIN_TILES);
    // The admin leaves while a second answer is on its way.
    await menuLink(page, "Reports").click();
    let release;
    admin.hold = (call) => (call === "GET /admin/dashboard" ? new Promise((resolve) => { release = resolve; }) : null);
    await menuLink(page, "Dashboard").click();
    await expect.poll(() => Boolean(release)).toBe(true);
    await expect(main(page).locator("dl")).toHaveCount(0); // figures of the visit before are not kept
    await signOut(page).click();
    await expect(page.getByText("Clinic South")).toHaveCount(0);

    const staff = await stubStaff(page);
    const before = admin.calls.length;
    await follow(page, "#/sign-in/staff");
    await submitSignIn(page);
    await expect.poll(() => tiles(page)).toEqual(STAFF_TILES);
    const answered = page.waitForResponse("**/admin/dashboard");
    release();
    await answered;
    expect(await tiles(page)).toEqual(STAFF_TILES);
    await expect(page.getByText("Clinic South")).toHaveCount(0);
    await expect(activity(page)).toHaveCount(0);
    expect(admin.calls.length).toBe(before);
    expect(staff.auth).toEqual(["Bearer staff-token-1"]);
  });

  test("after staff sign out, their figures are gone and the admin gets the admin's own", async ({ page }) => {
    const staff = await stubStaff(page);
    await signIn(page);
    await expect.poll(() => tiles(page)).toEqual(STAFF_TILES);
    await signOut(page).click();
    await expect(page.locator("dl")).toHaveCount(0);
    const admin = await stubAdmin(page);
    await follow(page, "#/sign-in/staff");
    await submitSignIn(page);
    await expect.poll(() => tiles(page)).toEqual(ADMIN_TILES);
    expect(staff.calls).toHaveLength(1);
    expect(admin.auth.every((value) => value === "Bearer admin-token-1")).toBe(true);
  });
});

for (const [size, viewport] of Object.entries({ phone: PHONE, desktop: DESKTOP })) {
  test.describe(`accessibility at ${size} width (NFR-17)`, () => {
    test.use({ viewport });

    async function check(page) {
      for (const summary of await page.getByText(D.chart.asTable).all()) await summary.click();
      const { violations } = await new AxeBuilder({ page }).analyze();
      expect(violations.filter((v) => ["serious", "critical"].includes(v.impact)).map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`)).toEqual([]);
      // Only the branch table scrolls sideways, inside its own box.
      expect(await page.evaluate(() => [document.documentElement, document.querySelector("main")].map((el) => el.scrollWidth > el.clientWidth))).toEqual([false, false]);
    }

    test("admin dashboard", async ({ page }) => {
      const state = await stubAdmin(page);
      state.dashboard = { ...CLINIC, branches: [{ ...NORTH, name: "Clinic North with a rather long synthetic branch name" }, SOUTH] };
      await signIn(page);
      await expect(activity(page).getByRole("listitem").first()).toBeVisible();
      await expect(page.getByRole("figure")).toHaveCount(2);
      await check(page);
      const box = page.getByRole("region", { name: D.branches.tableLabel });
      await box.focus();
      await expect(box).toBeFocused();
    });

    test("staff dashboard", async ({ page }) => {
      await stubStaff(page);
      await signIn(page);
      await expect(page.getByRole("figure")).toHaveCount(1);
      await check(page);
    });

    test("figures that could not be loaded", async ({ page }) => {
      const staff = await stubStaff(page);
      staff.fail = true;
      await signIn(page);
      await expect(retry(main(page))).toBeVisible();
      await check(page);
    });
  });
}
