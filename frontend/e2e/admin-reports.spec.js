import { expect, test } from "@playwright/test";
import { CONTRACT, CREDENTIALS, LEAK, T, TOKEN, fill, signIn, stubAdmin } from "./admin-stub.js";

// Reports, Monitoring, the audit log and a doctor's shift change (#171, PR D). Real clicks and real
// keys, the API stubbed from the contract fixture. The clock is fixed: 2 March 2026, 11:30 in India.
const R = T.reports;
const M = T.monitoring;
const A = T.audit;
const D = T.doctors;
const RAO = "Dr. Test Rao";
const IYER = "Dr. Test Iyer";
const TODAY = "2026-03-02";
const FIRST = "2026-02-01"; // the first of the last 30 days
const DAY_AFTER = "2026-03-03"; // the API's end is the day after the last one counted
const SESSION_HASH = "9f8e7d6c5b4a"; // an alert's extra key, never shown

const heading = (page, name, level = 1) => page.getByRole("heading", { level, name, exact: true });
const status = (page) => page.getByRole("status");
const alert = (page) => page.getByRole("alert");
const card = (page, name) => page.getByRole("listitem").filter({ has: page.getByRole("heading", { name, level: 2, exact: true }) });
const button = (scope, name) => scope.getByRole("button", { name, exact: true });
const calls = (api, call) => api.calls.filter((c) => c === call).length;
const queries = (api, path) => api.queries.filter((q) => q.path === path).map((q) => q.query);
const reportForm = (page) => page.getByRole("form", { name: R.formLabel });
const auditForm = (page) => page.getByRole("form", { name: A.formLabel });
const entries = (page) => page.getByRole("list", { name: A.listLabel }).locator("> li");
const details = (page, name) => page.getByRole("region", { name: fill(D.detailsLabel, { name }) });
const shiftForm = (page, name = RAO) => page.getByRole("form", { name: fill(D.shiftTitle, { name }) });
const dayLines = (page, name = RAO) => details(page, name).getByRole("list", { name: D.daysTitle }).getByRole("listitem");
const dayLine = (day, start, end) => fill(D.dayHours, { day: T.weekdays[day], start, end });
const WEEK = ["mon", "tue", "wed", "thu", "fri"];
const OVERNIGHT = { label: fill(D.shiftOption, { name: "Overnight", start: "22:00", end: "06:00" }) };

async function start(page, route, options) {
  await page.clock.setFixedTime(new Date("2026-03-02T06:00:00Z"));
  const api = await stubAdmin(page, options);
  await signIn(page, route);
  return api;
}
async function goTo(page, route) {
  await page.getByRole("link", { name: T.nav[route], exact: true }).click();
  await expect(heading(page, T[route].title)).toBeVisible();
}
async function signInAgain(page) {
  await page.getByLabel(T.login.email).fill(CREDENTIALS.email);
  await page.getByLabel(T.login.password).fill(CREDENTIALS.password);
  await page.getByLabel(T.login.code).fill(CREDENTIALS.code);
  await button(page, T.login.submit).click();
}
async function openShift(page, name = RAO) {
  await button(page, fill(D.showDetails, { name })).click();
  await button(page, fill(D.changeShift, { name })).click();
  await expect(shiftForm(page, name)).toBeVisible();
  return shiftForm(page, name);
}
// Holds each answer to `call`, already worked out, until `release(n)` for the n-th one asked for.
function holdAnswers(api, call) {
  const gates = [];
  api.hold = (name) => (name === call ? new Promise((resolve) => gates.push(resolve)) : undefined);
  return { release: (n) => gates[n](), held: () => gates.length };
}
// Lets a held answer go and waits until the page has read it.
async function deliver(page, late, n, path) {
  const answered = page.waitForResponse((r) => new URL(r.url()).pathname === path);
  late.release(n);
  await (await answered).finished();
  await page.evaluate(() => new Promise((done) => setTimeout(done, 50)));
}
const focusName = (page) =>
  page.evaluate(() => {
    const el = document.activeElement;
    if (!el) return "";
    return (el.getAttribute("aria-label") ?? el.labels?.[0]?.textContent ?? el.textContent ?? "").trim();
  });
const tab = async (page, expected, key = "Tab") => {
  await page.keyboard.press(key);
  expect(await focusName(page)).toBe(expected);
};
// A date field has a stop for the day, the month and the year (and the calendar button).
async function tabPast(page, field, expected) {
  for (let i = 0; i < 5 && (await focusName(page)) === field; i += 1) await page.keyboard.press("Tab");
  expect(await focusName(page)).toBe(expected);
}

test.describe("reports (STF-09)", () => {
  test("opens on the last 30 days for every branch and all together, counts and rates only", async ({ page }) => {
    const api = await start(page, "reports");
    const north = card(page, "Clinic North");
    for (const line of [
      fill(R.bookings.total, { count: 40 }),
      fill(R.bookings.confirmed, { count: 10 }),
      fill(R.bookings.completed, { count: 21 }),
      fill(R.bookings.cancelled, { count: 6 }),
      fill(R.bookings.no_show, { count: 3 }),
      fill(R.cancellationRate, { rate: "15%" }),
      fill(R.noShowRate, { rate: "12.5%" }),
      fill(R.utilizationRate, { rate: "25%" }),
      fill(R.utilizationMinutes, { booked: "1,200", available: "4,800" }),
      fill(R.handoffsTotal, { count: 9 }),
      fill(R.reason, { reason: R.reasons.patient_request, count: 5 }),
      fill(R.reason, { reason: R.reasons.urgent, count: 4 }),
      fill(R.containment.verified_conversations, { count: 50 }),
      fill(R.containment.contained, { count: 32 }),
      fill(R.containment.urgent_handoffs, { count: 4 }),
      fill(R.containment.patient_requested_handoffs, { count: 6 }),
      fill(R.containment.counted_in_rate, { count: 40 }),
      fill(R.containmentRate, { rate: "80%" }),
      fill(R.anonymousAnswers, { count: 17 }),
    ])
      await expect(north.getByText(line, { exact: true })).toBeVisible();
    await expect(card(page, "Clinic South")).toBeVisible();
    await expect(card(page, R.overall).getByText(fill(R.bookings.total, { count: 40 }), { exact: true })).toBeVisible();
    await expect(page.getByText(fill(R.period, { from: "1 February 2026", to: "2 March 2026" }))).toBeVisible();
    expect(queries(api, "/admin/reports")).toEqual([{ start: FIRST, end: DAY_AFTER }]);
  });

  test("a rate with nothing to divide by is words, not 0% or null", async ({ page }) => {
    await start(page, "reports");
    const south = card(page, "Clinic South");
    await expect(south.getByText(fill(R.cancellationRate, { rate: R.noRate }), { exact: true })).toBeVisible();
    await expect(south.getByText(fill(R.containmentRate, { rate: R.noRate }), { exact: true })).toBeVisible();
    await expect(south).not.toContainText("%");
    await expect(south).not.toContainText("null");
  });

  test("one branch and other days: the chosen last day is included, and only that branch is shown", async ({ page }) => {
    const api = await start(page, "reports");
    await expect(card(page, "Clinic North")).toBeVisible();
    await reportForm(page).getByLabel(R.fieldFrom).fill("2026-01-31");
    await reportForm(page).getByLabel(R.fieldTo).fill("2026-01-31");
    await reportForm(page).getByLabel(R.fieldBranch).selectOption({ label: "Clinic South" });
    await button(page, R.show).click();
    await expect(status(page)).toHaveText(R.shown);
    await expect(card(page, "Clinic South")).toBeVisible();
    await expect(card(page, "Clinic North")).toHaveCount(0);
    await expect(card(page, R.overall)).toHaveCount(0);
    await expect(page.getByText(fill(R.period, { from: "31 January 2026", to: "31 January 2026" }))).toBeVisible();
    expect(queries(api, "/admin/reports").at(-1)).toEqual({ start: "2026-01-31", end: "2026-02-01", branch_id: "2" });
  });

  for (const [what, from, to, words, field] of [
    ["no first day", "", TODAY, R.datesFirst, "start"],
    ["no last day", FIRST, "", R.datesFirst, "end"],
    ["a last day before the first", "2026-02-10", "2026-02-09", R.datesOrder, "end"],
    ["one day more than the longest period", "2025-01-01", "2026-01-02", fill(R.tooLong, { max: CONTRACT.reportMaxDays }), "end"],
  ])
    test(`${what} is refused in plain words, on the field, and nothing is asked`, async ({ page }) => {
      const api = await start(page, "reports");
      await expect(card(page, "Clinic North")).toBeVisible();
      await reportForm(page).getByLabel(R.fieldFrom).fill(from);
      await reportForm(page).getByLabel(R.fieldTo).fill(to);
      await button(page, R.show).click();
      await expect(alert(page)).toHaveText(words);
      const label = field === "start" ? R.fieldFrom : R.fieldTo;
      await expect(reportForm(page).getByLabel(label)).toBeFocused();
      await expect(reportForm(page).getByLabel(label)).toHaveAttribute("aria-invalid", "true");
      expect(calls(api, "GET /admin/reports")).toBe(1);
    });

  test("the longest period the API takes is asked for", async ({ page }) => {
    const api = await start(page, "reports");
    await expect(card(page, "Clinic North")).toBeVisible();
    await reportForm(page).getByLabel(R.fieldFrom).fill("2025-01-01");
    await reportForm(page).getByLabel(R.fieldTo).fill("2026-01-01");
    await button(page, R.show).click();
    await expect(status(page)).toHaveText(R.shown);
    expect(queries(api, "/admin/reports").at(-1)).toEqual({ start: "2025-01-01", end: "2026-01-02" });
  });

  test("a double click asks once, and the button says it is busy", async ({ page }) => {
    const api = await start(page, "reports");
    await expect(card(page, "Clinic North")).toBeVisible();
    api.slow = 500;
    await button(page, R.show).dblclick();
    await expect(button(page, R.show)).toHaveAttribute("aria-disabled", "true");
    await expect(status(page)).toHaveText(R.shown);
    expect(calls(api, "GET /admin/reports")).toBe(2); // the one on opening, and one more
  });

  test("a report that fails says so and takes the old one away; the next try works", async ({ page }) => {
    const api = await start(page, "reports");
    await expect(card(page, "Clinic North")).toBeVisible();
    await page.route(/\/admin\/reports/, (route) => route.fulfill({ status: 500, body: "Traceback" }));
    await button(page, R.show).click();
    await expect(alert(page)).toHaveText(R.failed);
    await expect(card(page, "Clinic North")).toHaveCount(0);
    await page.unroute(/\/admin\/reports/);
    await button(page, R.show).click();
    await expect(card(page, "Clinic North")).toBeVisible();
    await expect(alert(page)).toHaveText("");
    expect(calls(api, "GET /admin/reports")).toBe(2);
  });

  test("no branch at all is said in words", async ({ page }) => {
    const api = await start(page, "branches");
    api.reports.branches = [];
    await goTo(page, "reports");
    await expect(page.getByText(R.noBranches)).toBeVisible();
  });

  test("a handoff reason the page has no words for is counted as another reason and not printed", async ({ page }) => {
    const api = await start(page, "branches");
    api.reports.branches[0].handoffs.by_reason = { patient_request: 5, brand_new_reason: 3, second_new_reason: 4 };
    await goTo(page, "reports");
    await expect(card(page, "Clinic North").getByText("Another reason: 7", { exact: true })).toBeVisible();
    await expect(page.getByRole("main")).not.toContainText("new_reason");
  });
});

// The words are written here and not taken from the wording file, so a stage can never read as its code.
const URGENT_WORDS = {
  keyword: "Found by the list of urgent words",
  classifier: "Found by the urgent-message check",
  model: "Found by the assistant while replying",
};
const URGENT_TITLE = "Urgent messages sent without signing in";
const URGENT_TOTAL = "All urgent messages";
const URGENT_NO_BRANCH = "Of these, sent with no known branch";
const urgent = (page, name) => card(page, name).locator("div").filter({ has: page.getByRole("heading", { level: 3, name: URGENT_TITLE, exact: true }) });
const urgentLines = (total, keyword, classifier, model) => [`${URGENT_TOTAL}: ${total}`, `${URGENT_WORDS.keyword}: ${keyword}`, `${URGENT_WORDS.classifier}: ${classifier}`, `${URGENT_WORDS.model}: ${model}`];

test.describe("urgent messages sent without signing in (story 46)", () => {
  test("each branch and all together show the total and how each was found, in plain words", async ({ page }) => {
    expect(Object.keys(URGENT_WORDS)).toEqual(CONTRACT.anonymousUrgentStages);
    await start(page, "reports");
    await expect(urgent(page, "Clinic North").locator("p")).toHaveText(urgentLines(5, 3, 1, 1));
    await expect(urgent(page, R.overall).locator("p")).toHaveText([...urgentLines(7, 4, 2, 1), `${URGENT_NO_BRANCH}: 2`]);
    await expect(page.getByRole("main")).not.toContainText(/keyword|classifier|by_stage|no_branch/);
  });

  test("nothing counted is zero on every line, not a gap", async ({ page }) => {
    const api = await start(page, "branches");
    api.reports.overall.anonymous_urgent = { total: 0, by_stage: { keyword: 0, classifier: 0, model: 0 } };
    api.reports.anonymous_urgent_no_branch = { total: 0, by_stage: { keyword: 0, classifier: 0, model: 0 } };
    await goTo(page, "reports");
    await expect(urgent(page, "Clinic South").locator("p")).toHaveText(urgentLines(0, 0, 0, 0));
    await expect(urgent(page, R.overall).locator("p")).toHaveText([...urgentLines(0, 0, 0, 0), `${URGENT_NO_BRANCH}: 0`]);
  });

  test("they are counts only: no share is shown, and the page says why and what is counted", async ({ page }) => {
    await start(page, "reports");
    await expect(urgent(page, "Clinic North")).toBeVisible();
    await expect(urgent(page, "Clinic North")).not.toContainText("%");
    await expect(urgent(page, R.overall)).not.toContainText("%");
    const note = page.getByText(R.urgentNote, { exact: true });
    await expect(note).toBeVisible();
    await expect(note).toContainText("messages, not people");
    await expect(note).toContainText("cannot show them as a share");
  });

  test("one branch and other days: that branch's counts for those days, and no line for an unknown branch", async ({ page }) => {
    const api = await start(page, "reports");
    await expect(urgent(page, "Clinic North")).toBeVisible();
    api.reports.branches[0].anonymous_urgent = { total: 1234, by_stage: { keyword: 1200, classifier: 30, model: 4 } };
    await reportForm(page).getByLabel(R.fieldFrom).fill("2026-01-31");
    await reportForm(page).getByLabel(R.fieldTo).fill("2026-01-31");
    await reportForm(page).getByLabel(R.fieldBranch).selectOption({ label: "Clinic North" });
    await button(page, R.show).click();
    await expect(status(page)).toHaveText(R.shown);
    await expect(urgent(page, "Clinic North").locator("p")).toHaveText(urgentLines("1,234", "1,200", 30, 4));
    await expect(page.getByRole("main")).not.toContainText(URGENT_NO_BRANCH);
    expect(queries(api, "/admin/reports").at(-1)).toEqual({ start: "2026-01-31", end: "2026-02-01", branch_id: "1" });
  });

  test("the Monitoring page keeps its own count for all branches since the server started", async ({ page }) => {
    await start(page, "monitoring");
    await expect(page.getByText("Urgent messages from people who were not signed in: 5", { exact: true })).toBeVisible();
    await expect(page.getByText("counts for all branches together, not rates, since the server last started")).toBeVisible();
  });
});

test.describe("monitoring", () => {
  test("shows each count in words, 0 for one not raised yet, and nothing it has no words for", async ({ page }) => {
    await start(page, "monitoring");
    const list = page.getByRole("list", { name: M.countsLabel });
    const values = { assistant_turns: 321, assistant_turn_failures: 7, assistant_urgent_turns: 12, assistant_anonymous_urgent: 5, assistant_delegation_timeouts: 0, assistant_handoffs: 14, otp_requests: 88, staff_lockouts: 0 };
    expect(Object.keys(values).sort()).toEqual([...CONTRACT.monitoringCounts].sort());
    for (const [name, count] of Object.entries(values)) await expect(list.getByText(fill(M.counts[name], { count }), { exact: true })).toBeVisible();
    await expect(list.getByText(fill(M.toolErrors, { count: 6 }), { exact: true })).toBeVisible();
    await expect(page.getByText(fill(R.reason, { reason: R.reasons.patient_request, count: 11 }), { exact: true })).toBeVisible();
    await expect(page.getByText(fill(R.reason, { reason: R.reasons.complaint, count: 3 }), { exact: true })).toBeVisible();
    await expect(page.getByRole("main")).not.toContainText("999");
  });

  test("the counts say what they count: failed replies are among the messages, and refused codes are not counted", async ({ page }) => {
    await start(page, "monitoring"); // app/monitoring.py counts every turn; app/auth/otp.py counts after the SMS went out
    const list = page.getByRole("list", { name: M.countsLabel });
    await expect(list.getByText("Messages the assistant handled, including those where the reply failed: 321", { exact: true })).toBeVisible();
    await expect(list.getByText("Sign-in codes sent: 88", { exact: true })).toBeVisible();
  });

  test("recent alerts are newest first with a plain word, the code and the time, and no session", async ({ page }) => {
    await start(page, "monitoring");
    const alerts = page.getByRole("list", { name: M.alertsLabel }).getByRole("listitem");
    await expect(alerts).toHaveCount(2);
    await expect(alerts.first()).toContainText(M.alerts.allowlist_violation);
    await expect(alerts.first()).toContainText(fill(M.code, { code: "allowlist_violation" }));
    await expect(alerts.first()).toContainText("Monday, 2 March 2026"); // 18:30 UTC is the next day in India
    await expect(alerts.last()).toContainText(M.alerts.handoff_spike);
    expect((await page.content()).includes(SESSION_HASH)).toBe(false);
  });

  test("an unknown code is another alert and is not printed; no alerts, no handoffs and a failure are said in words", async ({ page }) => {
    const api = await start(page, "branches");
    api.monitoring.recent_alerts = [{ code: "brand_new_code", at: "2026-03-01T10:00:00+00:00" }];
    await goTo(page, "monitoring");
    await expect(page.getByText(M.alerts.other)).toBeVisible();
    await expect(page.getByRole("main")).not.toContainText("brand_new_code");
    api.monitoring.recent_alerts = [];
    api.monitoring.counts = {};
    await goTo(page, "branches");
    await goTo(page, "monitoring");
    await expect(page.getByText(M.noAlerts)).toBeVisible();
    await expect(page.getByText(M.noHandoffs)).toBeVisible();
    await expect(page.getByText(fill(M.counts.assistant_turns, { count: 0 }), { exact: true })).toBeVisible();
    await goTo(page, "branches");
    await page.route(/\/admin\/monitoring/, (route) => route.fulfill({ status: 500, body: "Traceback" }));
    await goTo(page, "monitoring");
    await expect(page.getByText(M.failed)).toBeVisible();
  });
});

const manyLogins = (count) => Array.from({ length: count }, (_, i) => ({ id: 500 - i, at: "2026-03-01T10:00:00+00:00", actor: "user:1", action: "staff.login", entity: "user", entity_id: "1", before: null, after: { result: "success" } }));

test.describe("audit log (STF-20)", () => {
  test("who, what, when, and the values before and after, newest first", async ({ page }) => {
    await start(page, "audit");
    await expect(entries(page)).toHaveCount(5);
    const first = entries(page).first();
    await expect(first.getByRole("heading", { level: 2 })).toHaveText(A.actions["admin.doctor.update"]);
    await expect(first).toContainText(fill(A.who, { who: fill(A.whoUser, { name: "First Admin", id: 1 }) }));
    await expect(first).toContainText("Monday, 2 March 2026");
    await expect(first).toContainText(fill(A.item, { entity: A.entities.doctor, id: 1 }));
    await expect(first).toContainText(fill(A.change, { field: A.fields.shift_id, before: "1", after: "2" }));

    const locked = card(page, A.actions["staff.account_locked"]);
    await expect(locked).toContainText(fill(A.who, { who: A.whoSystem }));
    await expect(locked).toContainText(fill(A.change, { field: A.fields.failed_logins, before: "4", after: "5" }));
    await expect(locked).toContainText(`${A.fields.locked_until}: from ${A.empty} to Monday, 2 March 2026`);

    const login = card(page, A.actions["staff.login"]);
    await expect(login).toContainText(fill(A.who, { who: A.whoUnknown }));
    await expect(login).toContainText(fill(A.onlyAfter, { field: A.fields.result, after: A.results.failed }));

    const branch = card(page, A.actions["admin.branch.update"]);
    await expect(branch).toContainText(fill(A.who, { who: fill(A.whoGone, { id: 99 }) }));
    await expect(branch).toContainText(fill(A.change, { field: A.fields.staffed_hours, before: A.empty, after: fill(T.branches.hoursRange, { days: T.branches.hoursEvery, from: "08:00", to: "20:00" }) }));
    await expect(branch).toContainText(fill(A.change, { field: A.fields.name, before: "Clinic Old", after: "Clinic North" }));

    await expect(card(page, A.actions["staff.break_glass_unlock"])).toContainText(fill(A.who, { who: fill(A.whoOperations, { name: "night-shift" }) }));
    await expect(page.getByRole("main")).not.toContainText("[object");
  });

  test("the page only reads: no control changes an entry, and only GET is sent", async ({ page }) => {
    const api = await start(page, "audit");
    await expect(entries(page)).toHaveCount(5);
    expect(await page.getByRole("main").getByRole("button").allInnerTexts()).toEqual([A.show]);
    expect(api.calls.filter((c) => !c.startsWith("GET ") && !c.includes("/staff/auth/"))).toEqual([]);
  });

  test("every action an admin may read has plain words", async ({ page }) => {
    for (const action of CONTRACT.auditActions) expect(typeof A.actions[action], action).toBe("string");
    const api = await start(page, "branches");
    api.audit = CONTRACT.auditActions.map((action, i) => ({ id: 100 - i, at: "2026-03-01T10:00:00+00:00", actor: "system", action, entity: "doctor", entity_id: "1", before: null, after: null }));
    await goTo(page, "audit");
    await expect(entries(page)).toHaveCount(CONTRACT.auditActions.length);
    await expect(page.getByRole("heading", { level: 2 })).toHaveText(CONTRACT.auditActions.map((a) => A.actions[a]));
  });

  test("days, lists and hours are read out in words", async ({ page }) => {
    const api = await start(page, "branches");
    const row = { at: "2026-03-01T10:00:00+00:00", actor: "user:1", entity: "doctor", entity_id: "1" };
    api.audit = [
      { ...row, id: 9, action: "working_hours.changed", before: { 0: "06:00-14:00" }, after: { 0: "22:00-06:00", 6: "22:00-06:00" } },
      { ...row, id: 8, action: "admin.doctor.create", before: null, after: { active: true, bio: null, weekdays: [0, 6], service_ids: [] } },
    ];
    await goTo(page, "audit");
    const hours = card(page, A.actions["working_hours.changed"]);
    const field = (day) => fill(A.fields.hours, { day: T.weekdays[day] });
    await expect(hours).toContainText(fill(A.change, { field: field("mon"), before: "06:00-14:00", after: "22:00-06:00" }));
    await expect(hours).toContainText(fill(A.onlyAfter, { field: field("sun"), after: "22:00-06:00" }));
    const added = card(page, A.actions["admin.doctor.create"]);
    await expect(added).toContainText(fill(A.onlyAfter, { field: A.fields.active, after: A.yes }));
    await expect(added).toContainText(fill(A.onlyAfter, { field: A.fields.bio, after: A.empty }));
    await expect(added).toContainText(fill(A.onlyAfter, { field: A.fields.weekdays, after: `${T.weekdays.mon}, ${T.weekdays.sun}` }));
    await expect(added).toContainText(fill(A.onlyAfter, { field: A.fields.service_ids, after: A.empty }));
  });

  test("an action, item, actor or field the page has no words for is named in general and its value is not shown", async ({ page }) => {
    const api = await start(page, "branches");
    api.audit = [{ id: 7, at: "2026-03-01T10:00:00+00:00", actor: "odd-actor", action: "admin.new_thing", entity: "odd_entity", entity_id: "odd-id", before: null, after: { odd_field: "odd-value", name: { odd: "odd-object" }, constructor: "odd-proto", staffed_hours: { odd: "odd-hours" }, weekdays: "odd-days" } }];
    await goTo(page, "audit");
    const row = card(page, A.actions.other);
    await expect(row).toContainText(fill(A.who, { who: A.whoOther }));
    await expect(row).toContainText(A.otherFields);
    await expect(row).toContainText(fill(A.onlyAfter, { field: A.fields.name, after: A.hidden }));
    await expect(row).not.toContainText("odd");
  });

  test("a kind narrows the list with the API's own filter, and none is said in words", async ({ page }) => {
    const api = await start(page, "audit");
    await expect(entries(page)).toHaveCount(5);
    await auditForm(page).getByLabel(A.fieldKind).selectOption({ label: A.kinds.staff });
    await button(page, A.show).click();
    await expect(status(page)).toHaveText(fill(A.shown, { count: 3 }));
    await expect(entries(page)).toHaveCount(3);
    await auditForm(page).getByLabel(A.fieldKind).selectOption({ label: A.kinds.time_off });
    await button(page, A.show).click();
    await expect(page.getByText(A.none, { exact: true })).toBeVisible();
    await expect(entries(page)).toHaveCount(0);
    expect(queries(api, "/admin/audit")).toEqual([{ action: "staff" }, { action: "time_off" }]);
  });

  test("the kind that names an admin's shift changes shows one, and the staff portal kinds say whose changes they hold", async ({ page }) => {
    const api = await start(page, "branches");
    const row = { at: "2026-03-01T10:00:00+00:00", entity: "doctor", entity_id: "1" };
    api.audit = [
      { ...row, id: 9, actor: "user:1", action: "admin.doctor.update", before: { shift_id: 1 }, after: { shift_id: 2 } },
      { ...row, id: 8, actor: "user:2", action: "doctor.shift_changed", before: { shift_id: 2 }, after: { shift_id: 3 } },
      { ...row, id: 7, actor: "user:2", action: "working_hours.changed", before: { 0: "06:00-14:00" }, after: { 0: "14:00-22:00" } },
    ];
    await goTo(page, "audit");
    for (const [label, change] of [
      ["Doctors, the services they offer, and shift changes made by an admin", "Shift number: from 1 to 2"],
      ["Doctors' shift changes made by staff in the staff portal", "Shift number: from 2 to 3"],
      ["Doctors' working hours changed by staff in the staff portal", "from 06:00-14:00 to 14:00-22:00"],
    ]) {
      await auditForm(page).getByLabel(A.fieldKind).selectOption({ label });
      await button(page, A.show).click();
      await expect(entries(page)).toHaveCount(1);
      await expect(entries(page)).toContainText(change);
    }
  });

  test("Show reads the accounts again, so an entry by an account added since names them", async ({ page }) => {
    const api = await start(page, "audit");
    await expect(entries(page)).toHaveCount(5);
    api.users.push({ id: 5, role: "admin", branch_id: null, name: "Second Admin", email: "second.admin@example.test", last_login_at: null, locked: false, active: true });
    api.audit.unshift({ id: 900, at: "2026-03-02T05:30:00+00:00", actor: "user:5", action: "admin.service.update", entity: "service", entity_id: "1", before: { active: true }, after: { active: false } });
    await button(page, A.show).click();
    await expect(entries(page)).toHaveCount(6);
    await expect(entries(page).first()).toContainText(fill(A.who, { who: fill(A.whoUser, { name: "Second Admin", id: 5 }) }));
  });

  test("older entries are added below with the filter that is shown, and focus goes to the first of them", async ({ page }) => {
    const api = await start(page, "branches");
    api.audit = manyLogins(60);
    await goTo(page, "audit");
    await auditForm(page).getByLabel(A.fieldKind).selectOption({ label: A.kinds.staff });
    await button(page, A.show).click();
    await expect(status(page)).toHaveText(fill(A.shown, { count: 50 }));
    await auditForm(page).getByLabel(A.fieldKind).selectOption({ label: A.kinds["admin.branch"] }); // chosen, not shown yet
    await button(page, A.older).click();
    await expect(entries(page)).toHaveCount(60);
    await expect(status(page)).toHaveText(fill(A.olderShown, { count: 10 }));
    await expect(entries(page).nth(50).getByRole("heading", { level: 2 })).toBeFocused();
    await expect(button(page, A.older)).toHaveCount(0);
    expect(queries(api, "/admin/audit").at(-1)).toEqual({ action: "staff", before: "451" });
  });

  test("a double click on either button asks once", async ({ page }) => {
    const api = await start(page, "branches");
    api.audit = manyLogins(60);
    await goTo(page, "audit");
    await expect(entries(page)).toHaveCount(50);
    api.slow = 500;
    await button(page, A.show).dblclick();
    await expect(button(page, A.show)).toHaveAttribute("aria-disabled", "true");
    await expect(button(page, A.older)).toHaveAttribute("aria-disabled", "true");
    await expect(status(page)).toHaveText(fill(A.shown, { count: 50 }));
    expect(calls(api, "GET /admin/audit")).toBe(2);
    await button(page, A.older).dblclick();
    await expect(entries(page)).toHaveCount(60);
    expect(calls(api, "GET /admin/audit")).toBe(3);
  });

  test("older entries that cannot be loaded are said in words and keep what is shown", async ({ page }) => {
    const api = await start(page, "branches");
    api.audit = manyLogins(60);
    await goTo(page, "audit");
    await expect(entries(page)).toHaveCount(50);
    await page.route(/\/admin\/audit/, (route) => route.fulfill({ status: 500, body: "Traceback" }));
    await button(page, A.older).click();
    await expect(alert(page)).toHaveText(A.failedAgain);
    await expect(entries(page)).toHaveCount(50);
  });

  test("accounts that cannot be loaded leave the log readable by account number, and Show brings the names back", async ({ page }) => {
    const accounts = /\/admin\/users/;
    const fail = (route) => route.fulfill({ status: 500, body: "Traceback" });
    const api = await start(page, "branches");
    api.audit = manyLogins(3);
    await page.route(accounts, fail);
    await goTo(page, "audit");
    await expect(entries(page)).toHaveCount(3);
    await expect(entries(page).first().getByText("By: account 1", { exact: true })).toBeVisible(); // not "not in the list of accounts"
    await expect(page.getByText(A.noNames, { exact: true })).toBeVisible();
    await expect(alert(page)).toHaveText("");

    await page.unroute(accounts);
    await button(page, A.show).click();
    await expect(status(page)).toHaveText(fill(A.shown, { count: 3 }));
    await expect(entries(page).first()).toContainText("(account 1)");
    await expect(page.getByText(A.noNames, { exact: true })).toHaveCount(0);

    await page.route(accounts, fail);
    await auditForm(page).getByLabel(A.fieldKind).selectOption({ label: A.kinds.staff });
    await button(page, A.show).click();
    await expect(status(page)).toHaveText(fill(A.shownNoNames, { count: 3 }));
    await expect(entries(page).first().getByText("By: account 1", { exact: true })).toBeVisible();
    await expect(page.getByText(A.noNames, { exact: true })).toBeVisible();
    expect(queries(api, "/admin/audit").at(-1)).toEqual({ action: "staff" });
  });
});

// Reports and the audit log offer a retry when their first load fails: no reload, so no new sign-in.
for (const [route, path, words, loaded, next] of [
  ["reports", "/admin/reports", { failed: R.failed, shown: R.shown }, (page) => card(page, "Clinic North"), R.fieldFrom],
  ["audit", "/admin/audit", { failed: A.failed, shown: fill(A.shown, { count: 5 }) }, (page) => entries(page).first(), A.fieldKind],
])
  test.describe(`${route}: the first load failed`, () => {
    const pattern = new RegExp(path);
    const retry = (page) => button(page, "Try again");
    async function openBroken(page) {
      const api = await start(page, "branches");
      await page.route(pattern, (r) => r.fulfill({ status: 500, body: "Traceback" }));
      await goTo(page, route);
      await expect(alert(page)).toHaveText(words.failed);
      await expect(alert(page)).not.toContainText("Reload");
      return api;
    }

    test("keyboard only: Try again fails and keeps focus, then loads the page, and Tab goes on into it", async ({ page }) => {
      await openBroken(page);
      await expect(heading(page, T[route].title)).toBeFocused();
      await tab(page, "Try again");
      const failed = page.waitForResponse(pattern);
      await page.keyboard.press("Enter");
      await failed;
      await expect(alert(page)).toHaveText(words.failed);
      await expect(retry(page)).toBeFocused();
      await expect(retry(page)).toHaveAttribute("aria-disabled", "false");
      await page.unroute(pattern);
      await page.keyboard.press("Enter");
      await expect(loaded(page)).toBeVisible();
      await expect(status(page)).toHaveText(words.shown);
      await expect(alert(page)).toHaveText("");
      await expect(retry(page)).toHaveCount(0);
      await expect(heading(page, T[route].title)).toBeFocused();
      await tab(page, next);
    });

    test("a double click asks once, the button says it is busy, and focus moved elsewhere stays there", async ({ page }) => {
      const api = await openBroken(page);
      await page.unroute(pattern);
      const late = holdAnswers(api, `GET ${path}`);
      await retry(page).dblclick();
      await expect(retry(page)).toHaveAttribute("aria-disabled", "true");
      await expect(page.getByText(T.common.loading)).toBeVisible();
      const link = page.getByRole("link", { name: T.nav[route], exact: true });
      await link.focus();
      late.release(0);
      await expect(loaded(page)).toBeVisible();
      await expect(status(page)).toHaveText(words.shown);
      await expect(link).toBeFocused();
      expect(calls(api, `GET ${path}`)).toBe(1); // the failed one never reached the stub
    });

    test("a session that ends during the retry leaves no alert after signing in again", async ({ page }) => {
      const api = await openBroken(page);
      await page.unroute(pattern);
      api.expire = true;
      await retry(page).click();
      await expect(heading(page, T.login.title)).toBeFocused();
      await expect(alert(page)).toHaveText(T.session.expired);
      api.expire = false;
      await signInAgain(page);
      await goTo(page, route);
      await expect(loaded(page)).toBeVisible();
      await expect(alert(page)).toHaveText("");
    });
  });

test.describe("a doctor's shift", () => {
  test("changes to another shift: same days, the new hours, shown as the API has them", async ({ page }) => {
    const api = await start(page, "doctors");
    const form = await openShift(page);
    await expect(form.getByLabel(D.fieldShift)).toBeFocused();
    await expect(form.getByLabel(D.fieldShift)).toHaveValue("1"); // the shift they work now
    await expect(form).toContainText(D.shiftHelp);
    await form.getByLabel(D.fieldShift).selectOption(OVERNIGHT);
    await button(form, T.common.save).click();
    await expect(status(page)).toHaveText(fill(D.shiftChanged, { doctor: RAO, shift: "Overnight" }));
    await expect(form).toHaveCount(0);
    await expect(dayLines(page)).toHaveText(WEEK.map((d) => dayLine(d, "22:00", "06:00")));
    await expect(card(page, RAO)).toContainText(fill(D.shift, { name: "Overnight", start: "22:00", end: "06:00" }));
    expect(api.bodies.at(-1)).toEqual({ method: "PATCH", path: "/admin/doctors/1", body: { shift_id: 2 } });
  });

  test("the same shift sends nothing, and no shift is asked for in words", async ({ page }) => {
    const api = await start(page, "doctors");
    const form = await openShift(page);
    await form.getByLabel(D.fieldShift).selectOption("");
    await button(form, T.common.save).click();
    await expect(alert(page)).toHaveText(D.shiftFirst);
    await expect(form.getByLabel(D.fieldShift)).toBeFocused();
    await form.getByLabel(D.fieldShift).selectOption("1");
    await button(form, T.common.save).click();
    await expect(status(page)).toHaveText(T.common.nothingChanged);
    await expect(form).toHaveCount(0);
    await expect(button(page, fill(D.changeShift, { name: RAO }))).toBeFocused();
    expect(calls(api, "PATCH /admin/doctors/1")).toBe(0);
  });

  test("appointments in the way refuse it: how many, and nothing about them (STF-04)", async ({ page }) => {
    const api = await start(page, "doctors");
    api.shiftConflicts = [1, 2].map((n) => Object.fromEntries(CONTRACT.conflictFields.map((f) => [f, `Zed ${f} ${n}`])));
    const form = await openShift(page);
    await form.getByLabel(D.fieldShift).selectOption(OVERNIGHT);
    await button(form, T.common.save).click();
    await expect(alert(page)).toHaveText(fill(T.errors.appointment_conflicts, { count: 2 }));
    await expect(form.getByLabel(D.fieldShift)).toHaveValue("2"); // still open, as chosen
    await expect(dayLines(page)).toHaveText(WEEK.map((d) => dayLine(d, "06:00", "14:00")));
    expect((await page.content()).includes("Zed ")).toBe(false);
  });

  test("a shift that is gone, and a server that is away, are said in words", async ({ page }) => {
    const api = await start(page, "doctors");
    const form = await openShift(page);
    await form.getByLabel(D.fieldShift).selectOption(OVERNIGHT);
    api.shifts = api.shifts.filter((s) => s.id !== 2);
    await button(form, T.common.save).click();
    await expect(alert(page)).toHaveText(D.shiftGone);
    await page.route(/\/admin\/doctors\/1$/, (route) => route.abort());
    await button(form, T.common.save).click();
    await expect(alert(page)).toHaveText(T.common.networkError);
    await expect(form).toBeVisible();
  });

  test("a double click saves once, and Cancel waits while it runs", async ({ page }) => {
    const api = await start(page, "doctors");
    const form = await openShift(page);
    await form.getByLabel(D.fieldShift).selectOption(OVERNIGHT);
    api.slow = 500;
    await button(form, T.common.save).dblclick();
    await expect(button(form, T.common.save)).toHaveAttribute("aria-disabled", "true");
    await expect(button(form, T.common.cancel)).toHaveAttribute("aria-disabled", "true");
    await button(form, T.common.cancel).click({ force: true });
    await expect(form).toBeVisible();
    await expect(status(page)).toHaveText(fill(D.shiftChanged, { doctor: RAO, shift: "Overnight" }));
    expect(calls(api, "PATCH /admin/doctors/1")).toBe(1);
  });

  test("the change is saved but the hours cannot be read again: both are said, and focus is not lost", async ({ page }) => {
    await start(page, "doctors");
    const form = await openShift(page);
    await form.getByLabel(D.fieldShift).selectOption(OVERNIGHT);
    await page.route(/\/admin\/doctors\/1$/, (route) => (route.request().method() === "GET" ? route.abort() : route.fallback()));
    await button(form, T.common.save).click();
    await expect(status(page)).toHaveText(fill(D.shiftChanged, { doctor: RAO, shift: "Overnight" }));
    await expect(card(page, RAO)).toContainText(T.common.loadFailed);
    await expect(heading(page, RAO, 2)).toBeFocused();
  });

  test("focus waits on the working days while the new hours load, and is not pulled away once the details are hidden", async ({ page }) => {
    const api = await start(page, "doctors");
    const form = await openShift(page);
    await form.getByLabel(D.fieldShift).selectOption(OVERNIGHT);
    let fail;
    await page.route(/\/admin\/doctors\/1$/, async (route) => {
      if (route.request().method() !== "GET") return route.fallback();
      await new Promise((resolve) => (fail = resolve));
      return route.abort();
    });
    await button(form, T.common.save).click();
    await expect.poll(() => typeof fail).toBe("function");
    await expect(details(page, RAO).getByRole("heading", { name: D.daysTitle })).toBeFocused();
    await button(page, fill(D.hideDetails, { name: RAO })).click();
    fail();
    await page.evaluate(() => new Promise((done) => setTimeout(done, 100)));
    await expect(button(page, fill(D.showDetails, { name: RAO }))).toBeFocused();
    expect(calls(api, "PATCH /admin/doctors/1")).toBe(1);
  });

  test("hours asked for after the change are not overwritten by the older answer", async ({ page }) => {
    const api = await start(page, "doctors");
    const form = await openShift(page);
    await form.getByLabel(D.fieldShift).selectOption(OVERNIGHT);
    const late = holdAnswers(api, "GET /admin/doctors/1");
    await button(form, T.common.save).click();
    await expect.poll(late.held).toBe(1); // the hours after the change, on their way
    await button(page, fill(D.hideDetails, { name: RAO })).click();
    api.hours[1] = [{ weekday: 0, start_time: "09:00", end_time: "10:00" }];
    await button(page, fill(D.showDetails, { name: RAO })).click();
    await expect.poll(late.held).toBe(2);
    await deliver(page, late, 1, "/admin/doctors/1");
    await expect(dayLines(page)).toHaveText([dayLine("mon", "09:00", "10:00")]);
    await deliver(page, late, 0, "/admin/doctors/1");
    await expect(dayLines(page)).toHaveText([dayLine("mon", "09:00", "10:00")]);
  });
});

test.describe("keyboard only (NFR-17)", () => {
  test("reports: type the days, choose the branch, show it, and Tab goes on", async ({ page }) => {
    await start(page, "reports");
    await expect(heading(page, R.title)).toBeFocused();
    await expect(card(page, "Clinic North")).toBeVisible();
    await tab(page, R.fieldFrom);
    await tabPast(page, R.fieldFrom, R.fieldTo);
    await tabPast(page, R.fieldTo, R.fieldBranch);
    await page.keyboard.type("Clinic South");
    await tab(page, R.show);
    await page.keyboard.press("Enter");
    await expect(status(page)).toHaveText(R.shown);
    await expect(card(page, "Clinic North")).toHaveCount(0);
    await expect(urgent(page, "Clinic South").locator("p")).toHaveText(urgentLines(0, 0, 0, 0));
    expect(await focusName(page)).toBe(R.show); // focus stays, to choose again
    await tab(page, R.fieldBranch, "Shift+Tab");
  });

  test("audit: filter, then older entries, and Shift+Tab goes back into the page", async ({ page }) => {
    const api = await start(page, "branches");
    api.audit = manyLogins(120);
    await goTo(page, "audit");
    await expect(entries(page)).toHaveCount(50);
    await expect(heading(page, A.title)).toBeFocused();
    await tab(page, A.fieldKind);
    await page.keyboard.type(A.kinds.staff);
    await tab(page, A.show);
    await page.keyboard.press("Enter");
    await expect(status(page)).toHaveText(fill(A.shown, { count: 50 }));
    await tab(page, A.older);
    await page.keyboard.press("Enter");
    await expect(entries(page).nth(50).getByRole("heading", { level: 2 })).toBeFocused();
    await tab(page, A.older); // the next page of them
    await page.keyboard.press("Enter");
    await expect(entries(page)).toHaveCount(120);
    await expect(entries(page).nth(100).getByRole("heading", { level: 2 })).toBeFocused();
    await tab(page, A.show, "Shift+Tab");
  });

  test("shift: open, choose, save, and Tab goes on from the working days", async ({ page }) => {
    await start(page, "doctors");
    await button(page, fill(D.showDetails, { name: RAO })).click();
    await expect(dayLines(page)).toHaveCount(5);
    await button(page, fill(D.changeShift, { name: RAO })).focus();
    await page.keyboard.press("Enter");
    await expect(shiftForm(page).getByLabel(D.fieldShift)).toBeFocused();
    await page.keyboard.type("Overnight");
    await tab(page, T.common.save);
    await page.keyboard.press("Enter");
    await expect(details(page, RAO).getByRole("heading", { name: D.daysTitle })).toBeFocused();
    await tab(page, fill(D.changeShift, { name: RAO }));
    await page.keyboard.press("Enter");
    await tab(page, T.common.save);
    await tab(page, T.common.cancel);
    await page.keyboard.press("Enter");
    await expect(button(page, fill(D.changeShift, { name: RAO }))).toBeFocused();
    await tab(page, fill(D.changeSpecialty, { name: RAO }));
    await tab(page, fill(D.setPrice, { name: "Follow-up visit" }));
  });
});

test.describe("session end and late answers", () => {
  for (const [what, route, act] of [
    ["a report", "reports", async (page, api) => {
      await expect(card(page, "Clinic North")).toBeVisible();
      api.expire = true;
      await button(page, R.show).click();
    }],
    ["an audit filter", "audit", async (page, api) => {
      await expect(entries(page)).toHaveCount(5);
      api.expire = true;
      await button(page, A.show).click();
    }],
    ["a shift change", "doctors", async (page, api) => {
      const form = await openShift(page);
      await form.getByLabel(D.fieldShift).selectOption(OVERNIGHT);
      api.expire = true;
      await button(form, T.common.save).click();
    }],
    ["the monitoring page", "monitoring", async (page, api) => {
      await goTo(page, "branches");
      api.expire = true;
      await page.getByRole("link", { name: T.nav.monitoring, exact: true }).click();
    }],
  ])
    test(`a session that ends during ${what} leaves no stale alert or form after signing in again`, async ({ page }) => {
      const api = await start(page, route);
      await act(page, api);
      await expect(heading(page, T.login.title)).toBeFocused();
      await expect(alert(page)).toHaveText(T.session.expired);
      api.expire = false;
      await signInAgain(page);
      await goTo(page, route);
      await expect(alert(page)).toHaveText("");
      await expect(status(page)).toHaveText("");
      await expect(shiftForm(page)).toHaveCount(0);
      await expect(page.getByText(T.common.loadFailed)).toHaveCount(0);
    });

  for (const [what, route, call, act] of [
    ["a report", "reports", "/admin/reports", (page) => button(page, R.show).click()],
    ["an audit list", "audit", "/admin/audit", (page) => button(page, A.show).click()],
  ])
    test(`${what} answered after the admin left the page and came back changes nothing there`, async ({ page }) => {
      const api = await start(page, route);
      await expect(route === "reports" ? card(page, "Clinic North") : entries(page).first()).toBeVisible();
      const late = holdAnswers(api, `GET ${call}`);
      await act(page);
      await expect.poll(late.held).toBe(1);
      await goTo(page, "alerts");
      api.audit = api.audit.slice(0, 1);
      api.reports.branches = api.reports.branches.slice(1);
      await page.getByRole("link", { name: T.nav[route], exact: true }).click();
      await expect.poll(late.held).toBe(2);
      await deliver(page, late, 1, call);
      const newer = async () => {
        if (route === "audit") await expect(entries(page)).toHaveCount(1);
        else await expect(card(page, "Clinic North")).toHaveCount(0);
        if (route === "reports") await expect(card(page, "Clinic South")).toBeVisible();
      };
      await newer();
      await deliver(page, late, 0, call);
      await newer();
      await expect(status(page)).toHaveText("");
      await expect(alert(page)).toHaveText("");
      await expect(button(page, route === "reports" ? R.show : A.show)).not.toHaveAttribute("aria-disabled", "true");
    });

  test("a shift change answered on another page announces nothing there", async ({ page }) => {
    const api = await start(page, "doctors");
    const form = await openShift(page);
    await form.getByLabel(D.fieldShift).selectOption(OVERNIGHT);
    const late = holdAnswers(api, "PATCH /admin/doctors/1");
    await button(form, T.common.save).click();
    await expect.poll(late.held).toBe(1);
    await goTo(page, "monitoring");
    await expect(heading(page, M.title)).toBeFocused();
    await deliver(page, late, 0, "/admin/doctors/1");
    await expect(status(page)).toHaveText("");
    await expect(heading(page, M.title)).toBeFocused();
  });

  test("a notice already shown, saved or error, is gone on the next page and does not come back", async ({ page }) => {
    await start(page, "reports");
    await expect(card(page, "Clinic North")).toBeVisible();
    await button(page, R.show).click();
    await expect(status(page)).toHaveText(R.shown);
    await goTo(page, "monitoring");
    await expect(status(page)).toHaveText("");
    await goTo(page, "reports");
    await expect(card(page, "Clinic North")).toBeVisible();
    await expect(status(page)).toHaveText("");
    await reportForm(page).getByLabel(R.fieldFrom).fill("");
    await button(page, R.show).click();
    await expect(alert(page)).toHaveText(R.datesFirst);
    await goTo(page, "audit");
    await expect(alert(page)).toHaveText("");
  });
});

test("no patient field an API might add is shown on the new screens, only admin routes are asked, and nothing secret is logged (STF-08, STF-16)", async ({ page }) => {
  const logged = [];
  const requested = [];
  page.on("console", (m) => logged.push(m.text()));
  page.on("pageerror", (e) => logged.push(String(e)));
  page.on("request", (r) => ["fetch", "xhr"].includes(r.resourceType()) && requested.push(new URL(r.url()).pathname));
  const api = await start(page, "reports", { leak: true });
  const values = [LEAK.patient_name, LEAK.patient_phone, LEAK.transcript, LEAK.message_body, SESSION_HASH, "Zed Testpatient"];
  const clean = async () => {
    const html = await page.content();
    expect(values.some((v) => html.includes(v))).toBe(false);
  };
  await expect(card(page, "Clinic North")).toBeVisible();
  await expect(urgent(page, "Clinic North").locator("p")).toHaveText(urgentLines(5, 3, 1, 1));
  await clean();
  await goTo(page, "monitoring");
  await expect(page.getByText(M.alerts.handoff_spike)).toBeVisible();
  await clean();
  api.audit[0].after = { ...api.audit[0].after, ...LEAK };
  await goTo(page, "audit");
  await expect(entries(page).first()).toContainText(A.otherFields);
  await clean();
  await goTo(page, "doctors");
  api.shiftConflicts = [{ ...LEAK, label: "Zed Testpatient" }];
  const form = await openShift(page);
  await form.getByLabel(D.fieldShift).selectOption(OVERNIGHT);
  await button(form, T.common.save).click();
  await expect(alert(page)).toHaveText(fill(T.errors.appointment_conflicts, { count: 1 }));
  await expect(alert(page)).not.toContainText("1 upcoming appointments"); // the words fit a count of one too
  await clean();
  const allowed = /^\/(staff\/auth\/login|admin\/(reports|monitoring|audit|users|branches|shifts|services|specialties|doctors(\/\d+)?))$/;
  expect(requested.length).toBeGreaterThan(7);
  expect(requested.filter((p) => !allowed.test(p))).toEqual([]);
  expect(logged.some((line) => [...values, TOKEN, CREDENTIALS.password].some((v) => line.includes(v)))).toBe(false);
});

const textLeaves = (node) => (typeof node === "string" ? [node] : Object.values(node).flatMap(textLeaves));
const WORDING = textLeaves(T).map((t) => new RegExp(`^${t.trim().replace(/[.*+?^$()|[\]\\]/g, "\\$&").replace(/\{\w+\}/g, ".+?")}$`, "s"));
// The text on screen that is neither in the wording file nor the API's data.
async function strangers(page, api) {
  const data = [...api.branches, ...api.doctors.map((d) => ({ name: d.display_name })), ...api.services].map((x) => x.name);
  const found = await page.evaluate(() => {
    const out = [];
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let n = walker.nextNode(); n; n = walker.nextNode()) if (!["SCRIPT", "STYLE"].includes(n.parentElement?.tagName) && n.textContent.trim()) out.push(n.textContent.trim());
    for (const el of document.body.querySelectorAll("[aria-label],[title],[placeholder]")) for (const a of ["aria-label", "title", "placeholder"]) if (el.getAttribute(a)) out.push(el.getAttribute(a).trim());
    return out;
  });
  return found.filter((t) => !WORDING.some((re) => re.test(t)) && !data.includes(t));
}

test("every word on the new screens is in the wording file or the API's data, and the check can fail", async ({ page }) => {
  const api = await start(page, "reports");
  await expect(card(page, "Clinic North")).toBeVisible();
  expect(await strangers(page, api)).toEqual([]);
  await goTo(page, "monitoring");
  await expect(page.getByText(M.alerts.handoff_spike)).toBeVisible();
  expect(await strangers(page, api)).toEqual([]);
  await goTo(page, "audit");
  await expect(entries(page)).toHaveCount(5);
  expect(await strangers(page, api)).toEqual([]);
  await goTo(page, "doctors");
  await openShift(page);
  expect(await strangers(page, api)).toEqual([]);
  await heading(page, D.title).evaluate((el) => (el.textContent = "Hard-coded"));
  expect(await strangers(page, api)).toEqual(["Hard-coded"]);
});

// What each code and reason must read as, written here and not taken from the wording file.
const ALERT_WORDS = {
  otp_volume_spike: "Unusually many sign-in codes were requested",
  otp_ip_cap_hits: "The sign-in code limit for one network was reached many times",
  otp_phone_cap_hits: "The sign-in code limit for one phone was reached many times",
  staff_lockout: "A staff account was locked",
  urgent_classifier_outage: "The urgent-message check was not answering",
  allowlist_violation: "An assistant agent tried to use a tool it may not use",
  delegation_timeout_spike: "Assistant agents took too long many times",
  handoff_spike: "Unusually many chats were handed to staff",
  error_rate_high: "The assistant failed too often",
  rollout_state_unreadable: "The assistant's release settings could not be read",
};
const REASON_WORDS = {
  not_in_data: "The answer was not in the clinic's information",
  patient_request: "The patient asked for a person",
  complaint: "A complaint",
  repeated_failure: "The assistant failed more than once",
  urgent: "An urgent message",
  distress: "The patient was distressed",
  agent_error: "An assistant error",
};

test("every alert code and handoff reason the API can send reads as its own plain words", async ({ page }) => {
  const api = await start(page, "branches");
  api.monitoring.recent_alerts = CONTRACT.alertCodes.map((code) => ({ code, at: "2026-03-01T10:00:00+00:00" }));
  api.monitoring.counts = Object.fromEntries(CONTRACT.handoffReasons.map((reason, i) => [`handoffs_by_reason_${reason}`, i + 21]));
  api.reports.branches[0].handoffs.by_reason = Object.fromEntries(CONTRACT.handoffReasons.map((reason, i) => [reason, i + 41]));
  await goTo(page, "monitoring");
  const alerts = page.getByRole("list", { name: M.alertsLabel }).getByRole("listitem");
  await expect(alerts).toHaveCount(CONTRACT.alertCodes.length);
  for (const code of CONTRACT.alertCodes) {
    const row = alerts.filter({ has: page.getByText(fill(M.code, { code }), { exact: true }) });
    await expect(row.getByRole("heading"), code).toHaveText(ALERT_WORDS[code] ?? `no words expected for ${code}`);
  }
  for (const [i, reason] of CONTRACT.handoffReasons.entries()) await expect(page.getByText(`${REASON_WORDS[reason]}: ${i + 21}`, { exact: true }), reason).toBeVisible();
  await goTo(page, "reports");
  for (const [i, reason] of CONTRACT.handoffReasons.entries()) await expect(card(page, "Clinic North").getByText(`${REASON_WORDS[reason]}: ${i + 41}`, { exact: true }), reason).toBeVisible();
});

test.describe("mobile width", () => {
  test.use({ viewport: { width: 360, height: 640 } });
  test("nothing scrolls sideways on the new screens", async ({ page }) => {
    const api = await start(page, "reports");
    const overflow = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    await expect(card(page, "Clinic North")).toBeVisible();
    expect(await overflow()).toBeLessThanOrEqual(0);
    await goTo(page, "monitoring");
    await expect(page.getByText(M.alerts.handoff_spike)).toBeVisible();
    expect(await overflow()).toBeLessThanOrEqual(0);
    api.audit[3].after.name = "Longname".repeat(12);
    await goTo(page, "audit");
    await expect(entries(page)).toHaveCount(5);
    expect(await overflow()).toBeLessThanOrEqual(0);
    await goTo(page, "doctors");
    await openShift(page, IYER);
    expect(await overflow()).toBeLessThanOrEqual(0);
  });
});
