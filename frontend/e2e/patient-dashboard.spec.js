import { readFileSync } from "node:fs";
import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { CREDENTIALS, T, fill, stubAdmin } from "./admin-stub.js";
import { FAULT, HELD, LATER, NEXT_MONTH, ROWS, VISIT, refusal, stubAppointments } from "./appointments-stub.js";

// The patient's Dashboard in the unified shell (issue #241). Every answer is stubbed and synthetic; that
// the backend lists only the caller's own appointments is proved in backend/tests/test_my_appointments.py.
const A = JSON.parse(readFileSync(new URL("../src/app/app-text.json", import.meta.url), "utf8"));
const D = A.patientDashboard;
const M = A.appointments;
const MINUTE = 60_000;
const READ = ["GET /appointments", "GET /pending-action"];

const main = (page) => page.getByRole("main");
const h1 = (page, name = A.dashboard.title) => page.getByRole("heading", { level: 1, name, exact: true });
const follow = (page, hash) => page.evaluate((to) => { window.location.hash = to; }, hash);
const button = (page, name) => page.getByRole("button", { name, exact: true });
const signOut = (page) => button(page, A.shell.signOut);
const region = (page, name) => main(page).getByRole("region", { name, exact: true });
const next = (page) => region(page, D.next.title);
const items = (page) => region(page, D.list.title).getByRole("listitem");
const tiles = (page) => region(page, D.figures).locator("dl > div").evaluateAll((all) => all.map((one) => [one.querySelector("dt").textContent, one.querySelector("dd").textContent]));
const figures = (upcoming, awaiting, completed, cancelled) => [
  [D.tiles.upcoming, `${upcoming}`],
  [D.tiles.awaiting, `${awaiting}`],
  [D.tiles.completed, `${completed}`],
  [D.tiles.cancelled, `${cancelled}`],
];

async function signIn(page, token = "patient-token-1") {
  await page.route("**/auth/otp/request", (route) => route.fulfill({ json: {} }));
  await page.route("**/auth/otp/verify", (route) => route.fulfill({ json: { session_token: token, session_id: 5, expires_at: "2026-03-04T18:00:00Z" } }));
  await page.route("**/handoffs/current", (route) => route.fulfill({ json: { handoff: null, assistant_active: true, desk: null, fallback: null } })); // The top bar asks for it at sign-in.
  await page.goto("/#/sign-in/patient");
  await page.getByLabel("Phone number").fill("+910000000000");
  await button(page, "Send code").click();
  await page.getByLabel("Code", { exact: true }).fill("000000");
  await button(page, "Verify").click();
  await expect(h1(page)).toBeVisible();
}

async function open(page, options) {
  const state = await stubAppointments(page, options);
  await signIn(page);
  return state;
}

test.describe("figures", () => {
  test("tiles count the patient's own appointments, and the next one is shown in full", async ({ page }) => {
    // No-shows and past appointments nobody closed are in no tile.
    const more = [{ ...ROWS[0], id: 9, status: "no_show" }, { ...ROWS[0], id: 10, status: "confirmed" }];
    const state = await open(page, { rows: [...more, ...ROWS] });
    await expect.poll(() => tiles(page)).toEqual(figures(3, 0, 1, 1));
    await expect(h1(page)).toBeFocused();
    await expect(next(page)).toContainText(VISIT);
    await expect(next(page)).toContainText(fill(M.with, { service: "Consultation", doctor: "Dr. Test Rao" }));
    await expect(next(page)).toContainText("Clinic North");
    await expect(main(page).getByRole("link", { name: D.confirm })).toHaveCount(0);
    await expect(page.locator("main:visible")).toHaveCount(1);
    await expect(page.locator("h1:visible")).toHaveCount(1);
    expect(state.calls.toSorted()).toEqual(READ);
    expect(new Set(state.auth)).toEqual(new Set(["Bearer patient-token-1"]));
    await next(page).getByRole("link", { name: D.next.link, exact: true }).click();
    await expect(h1(page, M.title)).toBeFocused();
  });

  test("a time held in the chat is awaiting confirmation, with the way to it", async ({ page }) => {
    await open(page, { rows: [], waiting: HELD });
    await expect.poll(() => tiles(page)).toEqual(figures(0, 1, 0, 0));
    await main(page).getByRole("link", { name: D.confirm }).click();
    await expect(page.getByRole("group", { name: M.waiting.booking.title, exact: true })).toBeVisible();
  });

  test("a change request is awaiting confirmation, and its appointment is still upcoming", async ({ page }) => {
    await open(page, { waiting: { id: 70, type: "cancel", service_name: "Consultation", doctor_name: "Dr. Test Rao", label: VISIT } });
    await expect.poll(() => tiles(page)).toEqual(figures(3, 1, 1, 1));
  });

  test("each upcoming appointment leads by keyboard to itself in My Appointments", async ({ page }) => {
    await open(page);
    await expect(items(page)).toHaveCount(3);
    for (const [i, label] of [VISIT, LATER, NEXT_MONTH].entries()) await expect(items(page).nth(i)).toContainText(label);
    await expect(items(page).nth(2)).toContainText("Clinic South");
    await items(page).nth(2).getByRole("link").press("Enter");
    await expect(h1(page, M.title)).toBeVisible();
    await expect(main(page).getByRole("listitem").filter({ hasText: NEXT_MONTH })).toBeFocused();
  });

  test("an address that names an appointment the patient does not have opens the list at its heading", async ({ page }) => {
    await open(page);
    await follow(page, "#/patient/appointments?appointment=999");
    await expect(main(page).getByRole("listitem")).toHaveCount(ROWS.length);
    await expect(h1(page, M.title)).toBeFocused();
  });

  test("only the next five are listed, and it says of how many", async ({ page }) => {
    await open(page, { rows: Array.from({ length: 7 }, (_, i) => ({ ...ROWS[2], id: 20 + i })) });
    await expect(items(page)).toHaveCount(5);
    await expect(region(page, D.list.title)).toContainText(fill(D.list.shown, { shown: 5, all: 7 }));
  });

  test("with nothing upcoming it says so and leads to the chat", async ({ page }) => {
    await open(page, { rows: [] });
    await expect.poll(() => tiles(page)).toEqual(figures(0, 0, 0, 0));
    await expect(next(page)).toContainText(D.next.none);
    await expect(region(page, D.list.title)).toHaveCount(0);
    await next(page).getByRole("link", { name: D.next.book, exact: true }).click();
    await expect(h1(page, "Patient Chat")).toBeVisible();
  });

  test("a failed load says so without the server's fault, and a second try works", async ({ page }) => {
    const state = await stubAppointments(page);
    state.answers["GET /pending-action"] = [FAULT];
    await signIn(page);
    await expect(page.getByRole("alert").filter({ hasText: M.failed })).toBeVisible();
    await expect(page.getByText("Synthetic failure")).toHaveCount(0);
    await expect(main(page).locator("dl")).toHaveCount(0); // no figure is guessed
    await button(page, A.dashboard.retry).click();
    await expect.poll(() => tiles(page)).toEqual(figures(3, 0, 1, 1));
    await expect(h1(page)).toBeFocused();
  });
});

test("the figures are asked for once, and never by the clock or the pointer", async ({ page }) => {
  await page.clock.install();
  const state = await open(page);
  await expect.poll(() => tiles(page)).toEqual(figures(3, 0, 1, 1));
  const sent = [];
  page.on("request", (request) => request.headers().authorization && sent.push(request.url()));
  for (let i = 1; i <= 4; i += 1) {
    await page.clock.runFor(10 * MINUTE);
    await page.mouse.move(10 * i, 10 * i);
    await page.keyboard.press("Shift");
  }
  expect(sent).toEqual([]);
  expect(state.calls.toSorted()).toEqual(READ);
});

test.describe("sessions and roles", () => {
  test("the next patient sees only their own figures, and a late answer of the first is dropped", async ({ page }) => {
    const state = await stubAppointments(page);
    let release;
    const held = new Promise((done) => (release = done));
    state.hold = () => held;
    await signIn(page);
    await expect(page.getByRole("status").filter({ hasText: A.shell.loading })).toBeVisible();
    await signOut(page).click();
    await expect(signOut(page)).toHaveCount(0);
    // The second patient's answers are the later routes, so the held ones stay the first patient's.
    const second = await stubAppointments(page, { rows: [{ ...ROWS[4], id: 40 }] });
    await follow(page, "#/sign-in/patient");
    await page.unroute("**/auth/otp/verify");
    await page.route("**/auth/otp/verify", (route) => route.fulfill({ json: { session_token: "patient-token-2", session_id: 6, expires_at: "2026-03-04T18:00:00Z" } }));
    await page.getByLabel("Phone number").fill("+910000000001");
    await button(page, "Send code").click();
    await page.getByLabel("Code", { exact: true }).fill("000000");
    await button(page, "Verify").click();
    await expect.poll(() => tiles(page)).toEqual(figures(1, 0, 0, 0));
    const late = page.waitForResponse("**/appointments");
    release();
    await late;
    await expect(next(page)).toContainText(NEXT_MONTH);
    await expect(page.getByText(VISIT)).toHaveCount(0);
    expect(await tiles(page)).toEqual(figures(1, 0, 0, 0));
    expect(new Set(second.auth)).toEqual(new Set(["Bearer patient-token-2"]));
  });

  test("sign-out clears it, and an admin who signs in next asks for none of it", async ({ page }) => {
    const state = await open(page);
    await expect(next(page)).toContainText(VISIT);
    await signOut(page).click();
    await expect(page.getByText(VISIT)).toHaveCount(0);
    state.calls.length = 0;
    const admin = await stubAdmin(page);
    await follow(page, "#/sign-in/staff");
    await page.getByLabel(T.login.email).fill(CREDENTIALS.email);
    await page.getByLabel(T.login.password).fill(CREDENTIALS.password);
    await page.getByLabel(T.login.code).fill(CREDENTIALS.code);
    await button(page, T.login.submit).click();
    await expect(h1(page)).toBeVisible();
    await expect(region(page, A.dashboard.groups.clinic)).toBeVisible();
    await follow(page, "#/patient/dashboard");
    await expect(h1(page, A.denied.title)).toBeVisible();
    await expect(page.getByText(VISIT)).toHaveCount(0);
    expect(state.calls).toEqual([]);
    expect(admin.calls.length).toBeGreaterThan(0);
  });

  test("the patient's asks for no staff or clinic figures", async ({ page }) => {
    const admin = await stubAdmin(page);
    const asked = [];
    await page.route("**/staff/**", (route) => { asked.push(route.request().url()); return route.fulfill({ status: 403, json: {} }); });
    await open(page);
    await expect.poll(() => tiles(page)).toEqual(figures(3, 0, 1, 1));
    expect([...admin.calls, ...asked]).toEqual([]);
  });

  test("a session that ended leads to sign-in", async ({ page }) => {
    const state = await stubAppointments(page);
    await signIn(page);
    await expect(next(page)).toContainText(VISIT);
    await follow(page, "#/patient/chat");
    await expect(h1(page, "Patient Chat")).toBeVisible();
    state.answers["GET /appointments"] = [refusal("Synthetic: your session has ended.", {}, 401)];
    await follow(page, "#/patient/dashboard");
    await expect(h1(page, "Patient sign-in")).toBeVisible();
    await expect(page.getByText(VISIT)).toHaveCount(0);
  });
});

for (const [name, viewport] of Object.entries({ phone: { width: 390, height: 844 }, desktop: { width: 1280, height: 800 } })) {
  test(`has no accessibility violation and no sideways scroll at ${name} width`, async ({ page }) => {
    await page.setViewportSize(viewport);
    const state = await open(page, { waiting: HELD });
    const check = async () => {
      const { violations } = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
      expect(violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`)).toEqual([]);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    };
    await expect(items(page)).toHaveCount(3);
    await check();
    const again = async () => {
      await follow(page, "#/patient/chat");
      await expect(h1(page, "Patient Chat")).toBeVisible();
      await follow(page, "#/patient/dashboard");
    };
    state.rows = [];
    await again();
    await expect(next(page)).toContainText(D.next.none);
    await check();
    state.answers["GET /appointments"] = [FAULT];
    await again();
    await expect(button(page, A.dashboard.retry)).toBeVisible();
    await check();
  });
}
