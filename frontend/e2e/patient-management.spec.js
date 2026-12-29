import { readFileSync } from "node:fs";
import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { CREDENTIALS, T, stubAdmin } from "./admin-stub.js";
import { stubAppointments } from "./appointments-stub.js";
import { DOCTORS as BRANCH_DOCTORS, FAULT, refusal, stubStaffAppointments } from "./staff-appointments-stub.js";

// Staff Patient Management in the unified shell (issue #238): the walk-in booking form and a link to the
// handoff inbox on one screen. Every answer is stubbed and synthetic.
const A = JSON.parse(readFileSync(new URL("../src/app/app-text.json", import.meta.url), "utf8"));
const P = A.patientManagement;
const PHONE = { width: 390, height: 844 };
const DESKTOP = { width: 1280, height: 800 };
const DOCTORS = "GET /staff/doctors";
const NAME = "Test Walkin";

const main = (page) => page.getByRole("main");
const menu = (page) => page.getByRole("navigation", { name: A.shell.navLabel });
const h1 = (page, name) => page.getByRole("heading", { level: 1, name, exact: true });
const button = (scope, name) => scope.getByRole("button", { name, exact: true });
const follow = (page, hash) => page.evaluate((to) => { window.location.hash = to; }, hash);
const form = (page) => main(page).getByRole("form", { name: "Walk-in booking" });
const inbox = (page) => main(page).getByRole("link", { name: P.inbox.open, exact: true });

// The routes of the walk-in form, beside those of the staff stub. `bookings` are answered in order.
async function stub(page, bookings = []) {
  const state = await stubStaffAppointments(page);
  state.walkIns = [];
  state.bookings = [];
  await page.route("**/services", (route) => route.fulfill({ json: { services: [{ id: 5, name: "Consultation" }] } }));
  await page.route("**/staff/walk-ins", (route) => {
    state.walkIns.push(route.request().postDataJSON());
    return route.fulfill({ status: 201, json: { account_id: 31, profile_id: 41 } });
  });
  await page.route("**/staff/bookings", (route) => {
    state.bookings.push(route.request().postDataJSON());
    return route.fulfill(bookings.shift() ?? { status: 201, json: { appointment_id: 9 } });
  });
  return state;
}

async function fillSignIn(page) {
  await page.getByLabel(T.login.email).fill(CREDENTIALS.email);
  await page.getByLabel(T.login.password).fill(CREDENTIALS.password);
  await page.getByLabel(T.login.code).fill(CREDENTIALS.code);
  await button(page, T.login.submit).click();
  await expect(h1(page, "Dashboard")).toBeVisible();
}

async function open(page, { bookings, prepare } = {}) {
  const state = await stub(page, bookings);
  prepare?.(state);
  await page.goto("/#/sign-in/staff");
  await fillSignIn(page);
  await follow(page, "#/staff/patients");
  await expect(h1(page, P.title)).toBeFocused();
  return state;
}

async function fillWalkIn(page) {
  await form(page).getByPlaceholder("Patient name").fill(NAME);
  await form(page).getByLabel("Date of birth").fill("1990-01-01");
  await form(page).getByLabel("Doctor").selectOption("7");
  await form(page).getByLabel("Service").selectOption("5");
  await form(page).getByLabel("Start").fill("2026-03-04T10:00");
}

test.describe("the grouped flows", () => {
  test("the menu entry opens one screen with the walk-in form and the inbox link, and no patient data", async ({ page }) => {
    const state = await stub(page);
    await page.goto("/#/sign-in/staff");
    await fillSignIn(page);
    await menu(page).getByRole("link", { name: "Patient Management", exact: true }).click();
    await expect(page).toHaveURL(/#\/staff\/patients$/);
    await expect(h1(page, P.title)).toBeFocused();
    await expect(page.getByRole("main")).toHaveCount(1);
    await expect(page.getByRole("heading", { level: 1 })).toHaveCount(1);
    await expect(main(page).getByRole("heading", { level: 2 })).toHaveText([P.walkIn.title, P.inbox.title]);
    await expect(form(page)).toBeVisible();
    await expect(inbox(page)).toBeVisible();
    // No list, search or phone field: the only fields are those of the walk-in form.
    await expect(main(page).locator("input, select")).toHaveCount(5);
    await expect(main(page).locator('input[type="search"], input[type="tel"], table, li')).toHaveCount(0);
    expect(state.calls).toEqual([DOCTORS]);
  });

  test("a walk-in is booked by keyboard, in branch time, and the name is not shown again", async ({ page }) => {
    const state = await open(page);
    await fillWalkIn(page);
    await form(page).getByLabel("Start").press("Enter");
    await expect(form(page).getByRole("status")).toHaveText("Walk-in booked.");
    expect(state.walkIns).toEqual([{ name: NAME, date_of_birth: "1990-01-01" }]);
    expect(state.bookings).toHaveLength(1);
    expect(state.bookings[0]).toMatchObject({ account_id: 31, profile_id: 41, doctor_id: 7, service_id: 5 });
    expect(new Date(state.bookings[0].start_at).toISOString()).toBe("2026-03-04T04:30:00.000Z");
    await expect(form(page).getByPlaceholder("Patient name")).toHaveValue("");
    await expect(main(page)).not.toContainText(NAME);
  });

  test("a deactivated doctor is not offered", async ({ page }) => {
    await open(page);
    await expect(form(page).getByLabel("Doctor").getByRole("option")).toHaveText(["Doctor", "Dr. Test Rao", "Dr. Test Iyer"]);
  });

  test("a refused booking is explained, and a retry books the same person", async ({ page }) => {
    const state = await open(page, { bookings: [refusal("That time is taken.")] });
    await fillWalkIn(page);
    await button(form(page), "Book walk-in").click();
    await expect(form(page).getByText("That time is taken.")).toBeVisible();
    await form(page).getByLabel("Start").fill("2026-03-04T11:00");
    await button(form(page), "Book walk-in").click();
    await expect(form(page).getByText("Walk-in booked.")).toBeVisible();
    expect(state.walkIns).toHaveLength(1);
    expect(state.bookings).toHaveLength(2);
  });

  test("the inbox link opens the existing inbox by keyboard", async ({ page }) => {
    await open(page);
    await inbox(page).focus();
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/#\/staff\/inbox$/);
    await expect(h1(page, "Inbox")).toBeVisible();
    await expect(form(page)).toHaveCount(0);
  });
});

test.describe("loading, failure and empty", () => {
  test("loading is said, and a failure has a second try that lands on the section", async ({ page }) => {
    let release;
    const state = await open(page, {
      prepare: (s) => {
        s.answers[DOCTORS] = [FAULT];
        s.hold = () => new Promise((resolve) => { release = resolve; });
      },
    });
    await expect(main(page).getByRole("status").filter({ hasText: A.shell.loading })).toBeVisible();
    await expect(form(page)).toHaveCount(0);
    await expect.poll(() => Boolean(release)).toBe(true);
    state.hold = null;
    release();
    await expect(main(page).getByRole("alert").filter({ hasText: P.walkIn.failed })).toBeVisible();
    await expect(inbox(page)).toBeVisible(); // the other section does not depend on it
    await button(main(page), A.dashboard.retry).focus();
    await page.keyboard.press("Enter");
    await expect(form(page)).toBeVisible();
    await expect(page.getByRole("heading", { level: 2, name: P.walkIn.title })).toBeFocused();
    expect(state.calls).toEqual([DOCTORS, DOCTORS]);
  });

  test("a branch with no doctors says so instead of showing the form", async ({ page }) => {
    await open(page, { prepare: (s) => { s.answers[DOCTORS] = [{ json: { doctors: [] } }]; } });
    await expect(main(page).getByText(P.walkIn.none)).toBeVisible();
    await expect(form(page)).toHaveCount(0);
  });

  test("a branch whose doctors are all deactivated says so instead of showing the form", async ({ page }) => {
    const doctors = BRANCH_DOCTORS.map((d) => ({ ...d, active: false }));
    await open(page, { prepare: (s) => { s.answers[DOCTORS] = [{ json: { doctors } }]; } });
    await expect(main(page).getByText(P.walkIn.none)).toBeVisible();
    await expect(form(page)).toHaveCount(0);
  });

  test("without the branch's timezone nothing can be booked", async ({ page }) => {
    await open(page, { prepare: (s) => { s.answers.branch = FAULT; } });
    await expect(main(page).getByRole("alert").filter({ hasText: A.branchError })).toBeVisible();
    await expect(button(form(page), "Book walk-in")).toBeDisabled();
  });
});

test.describe("sessions and roles", () => {
  test("a sign-out clears a half-filled form, and an admin then sees neither the entry nor the screen", async ({ page }) => {
    const state = await open(page);
    await fillWalkIn(page);
    await button(page, A.shell.signOut).click();
    await expect(form(page)).toHaveCount(0);
    const admin = await stubAdmin(page);
    await follow(page, "#/sign-in/staff");
    await fillSignIn(page);
    await expect(menu(page).getByRole("link", { name: "Patient Management" })).toHaveCount(0);
    await follow(page, "#/staff/patients");
    await expect(h1(page, A.denied.title)).toBeVisible();
    await expect(form(page)).toHaveCount(0);
    expect(state.calls).toEqual([DOCTORS]); // nothing more was asked after the staff session
    expect(state.walkIns).toEqual([]);
    expect(admin.auth.every((value) => value === "Bearer admin-token-1")).toBe(true);
  });

  test("the next staff session starts with an empty form", async ({ page }) => {
    await open(page);
    await fillWalkIn(page);
    await button(page, A.shell.signOut).click();
    await expect(form(page)).toHaveCount(0);
    await follow(page, "#/sign-in/staff");
    await fillSignIn(page);
    await follow(page, "#/staff/patients");
    await expect(form(page).getByPlaceholder("Patient name")).toHaveValue("");
    await expect(form(page).getByLabel("Date of birth")).toHaveValue("");
  });

  test("a patient sees neither the entry nor the screen", async ({ page }) => {
    const state = await stub(page);
    await page.route("**/auth/otp/request", (route) => route.fulfill({ json: {} }));
    await page.route("**/auth/otp/verify", (route) => route.fulfill({ json: { session_token: "patient-token-1", session_id: 5, expires_at: "2026-03-04T18:00:00Z" } }));
    await page.route("**/handoffs/current", (route) => route.fulfill({ json: { handoff: null, assistant_active: true, desk: null, fallback: null } })); // The top bar asks for it at sign-in.
    await stubAppointments(page); // The Dashboard asks for them.
    await page.goto("/#/sign-in/patient");
    await page.getByLabel("Phone number").fill("+910000000000");
    await button(page, "Send code").click();
    await page.getByLabel("Code", { exact: true }).fill("000000");
    await button(page, "Verify").click();
    await expect(h1(page, "Dashboard")).toBeVisible();
    await expect(menu(page).getByRole("link", { name: "Patient Management" })).toHaveCount(0);
    await follow(page, "#/staff/patients");
    await expect(h1(page, A.denied.title)).toBeVisible();
    await expect(form(page)).toHaveCount(0);
    expect(state.calls).toEqual([]);
  });

  test("a visitor is not shown the screen", async ({ page }) => {
    const state = await stub(page);
    await page.goto("/#/staff/patients");
    await expect(h1(page, A.denied.title)).toBeVisible();
    await expect(form(page)).toHaveCount(0);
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
    await open(page, { prepare: (s) => { s.answers[DOCTORS] = [FAULT]; } });
    await expect(main(page).getByRole("alert").filter({ hasText: P.walkIn.failed })).toBeVisible();
    await fits();
    await button(main(page), A.dashboard.retry).click();
    await expect(form(page)).toBeVisible();
    await fits();
    await fillWalkIn(page);
    await button(form(page), "Book walk-in").click();
    await expect(form(page).getByText("Walk-in booked.")).toBeVisible();
    await fits();
  });
}
