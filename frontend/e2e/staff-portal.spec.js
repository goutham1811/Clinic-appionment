import { readFileSync } from "node:fs";
import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { SOUTH } from "./dashboard-stub.js";

// Staff portal behaviour from the #98 review notes (A1, A3, B1, B2). The backend is stubbed with
// synthetic data; the backend's own rules are proved against real PostgreSQL in backend/tests.

async function stubPortal(page, { timezone = "Asia/Kolkata", doctors = [] } = {}) {
  await page.route("**/staff/auth/login", (route) =>
    route.fulfill({
      json: { session_token: "t", session_id: 1, user_id: 1, role: "staff", branch_id: 2, idle_timeout_seconds: 1800 },
    }),
  );
  await page.route("**/branches/2", (route) =>
    route.fulfill({ json: { id: 2, name: "Test branch", address: "Test address", timezone } }),
  );
  // The unified shell opens on the dashboard. Unstubbed, the real backend's 401 would end the session.
  await page.route("**/staff/dashboard", (route) => route.fulfill({ json: { ...SOUTH, name: "Test branch" } }));
  await page.route("**/staff/handoffs", (route) => route.fulfill({ json: { handoffs: [] } })); // The top bar asks for it too.
  await page.route("**/staff/doctors", (route) => route.fulfill({ json: { doctors } }));
  await page.route("**/staff/calendar**", (route) => route.fulfill({ json: { appointments: [] } }));
  await page.route("**/services", (route) =>
    route.fulfill({ json: { services: [{ id: 5, name: "Consultation" }] } }),
  );
}

async function signIn(page) {
  await page.goto("/");
  await page.getByLabel("Email").fill("desk@example.test");
  await page.getByLabel("Password").fill("not-a-real-password");
  await page.getByLabel("Authenticator code").fill("000000");
  await page.getByRole("button", { name: "Sign in" }).click();
}

const VISIT = JSON.parse(readFileSync(new URL("../src/app/app-text.json", import.meta.url), "utf8")).visit;
const DOCTOR = { id: 7, display_name: "Dr. A", shift_name: "Morning", working_hours: [] };

test("times are sent in the branch timezone from the server, not a fixed +05:30", async ({ page }) => {
  await stubPortal(page, { timezone: "Asia/Dubai", doctors: [DOCTOR] });
  const timeOffBodies = [];
  await page.route("**/staff/doctors/7/time-off", (route) => {
    timeOffBodies.push(route.request().postDataJSON());
    return route.fulfill({ status: 201, json: {} });
  });
  await signIn(page);

  const form = page.getByRole("form", { name: "Time off for Dr. A" });
  await form.getByLabel("From").fill("2026-03-04T09:00");
  await form.getByLabel("To").fill("2026-03-04T12:00");
  await form.getByRole("button", { name: "Block time off" }).click();
  await expect(page.getByText("Time off added.")).toBeVisible();

  // 09:00 in Dubai (UTC+4) is 05:00 UTC.
  expect(new Date(timeOffBodies[0].start_at).toISOString()).toBe("2026-03-04T05:00:00.000Z");
  expect(new Date(timeOffBodies[0].end_at).toISOString()).toBe("2026-03-04T08:00:00.000Z");
});

test("a refused walk-in booking is retried with the same walk-in person, not a new one", async ({ page }) => {
  await stubPortal(page, { doctors: [DOCTOR] });
  let walkIns = 0;
  const bookings = [];
  await page.route("**/staff/walk-ins", (route) => {
    walkIns += 1;
    return route.fulfill({ status: 201, json: { account_id: 30 + walkIns, profile_id: 40 + walkIns } });
  });
  await page.route("**/staff/bookings", (route) => {
    bookings.push(route.request().postDataJSON());
    if (bookings.length === 1) {
      return route.fulfill({ status: 409, json: { detail: { code: "slot_taken", message: "That time is taken." } } });
    }
    return route.fulfill({ status: 201, json: { appointment_id: 9 } });
  });
  await signIn(page);

  const form = page.getByRole("form", { name: "Walk-in booking" });
  await form.getByPlaceholder("Patient name").fill("Test Walkin");
  await form.getByLabel("Date of birth").fill("1990-01-01");
  await form.getByLabel("Doctor").selectOption("7");
  await form.getByLabel("Service").selectOption("5");
  await form.getByLabel("Start").fill("2026-03-04T10:00");
  await form.getByRole("button", { name: "Book walk-in" }).click();
  await expect(form.getByText("That time is taken.")).toBeVisible();

  await form.getByLabel("Start").fill("2026-03-04T11:00");
  await form.getByRole("button", { name: "Book walk-in" }).click();
  await expect(form.getByText("Walk-in booked.")).toBeVisible();

  expect(walkIns).toBe(1);
  expect(bookings).toHaveLength(2);
  expect(bookings[1]).toMatchObject({ account_id: 31, profile_id: 41 });
});

async function stubInbox(page, { replies }) {
  await page.route("**/staff/handoffs", (route) =>
    route.fulfill({
      json: {
        handoffs: [{ id: 3, status: "open", priority: "urgent", reason_code: "urgent", source_agent: "orchestrator", opened_at: "2026-03-04T17:00:00Z" }],
      },
    }),
  );
  await page.route("**/staff/handoffs/3", (route) =>
    route.fulfill({
      json: {
        handoff: { id: 3, status: "open", priority: "urgent", reason_code: "urgent", source_agent: "orchestrator", summary: "Patient asked for a call back.", urgent_acknowledged: false },
        messages: [{ id: 1, sender: "patient", body: "Message 1", created_at: "2026-03-04T17:00:00Z" }],
      },
    }),
  );
  await page.route("**/staff/handoffs/3/reply", replies);
  await page.route("**/staff/handoffs/3/acknowledge", (route) =>
    route.fulfill({ status: 500, json: { detail: { message: "Could not acknowledge." } } }),
  );
}

test("a failed reply or acknowledge keeps the ticket and the draft on screen", async ({ page }) => {
  await stubPortal(page);
  await stubInbox(page, {
    replies: (route) => route.fulfill({ status: 500, json: { detail: { message: "Could not send the reply." } } }),
  });
  await signIn(page);
  await page.getByRole("button", { name: "Inbox" }).click();
  await page.getByRole("button", { name: /Ticket 3/ }).click();

  const ticket = page.getByRole("article", { name: "Ticket 3" });
  await ticket.getByLabel("Reply text").fill("We will call you.");
  await ticket.getByRole("button", { name: "Send" }).click();
  await expect(ticket.getByRole("alert")).toHaveText("Could not send the reply.");
  await expect(ticket.getByText("Patient asked for a call back.")).toBeVisible();
  await expect(ticket.getByLabel("Reply text")).toHaveValue("We will call you.");

  await ticket.getByRole("button", { name: "Acknowledge urgent" }).click();
  await expect(ticket.getByRole("alert")).toHaveText("Could not acknowledge.");
  await expect(ticket.getByText("Message 1", { exact: true })).toBeVisible();
});

test("switching tabs keeps the selected ticket and the reply draft", async ({ page }) => {
  await stubPortal(page);
  await stubInbox(page, { replies: (route) => route.fulfill({ json: {} }) });
  await signIn(page);
  await page.getByRole("button", { name: "Inbox" }).click();
  await page.getByRole("button", { name: /Ticket 3/ }).click();
  await page.getByRole("article", { name: "Ticket 3" }).getByLabel("Reply text").fill("Draft reply");

  await page.getByRole("button", { name: "Schedule" }).click();
  await expect(page.getByRole("heading", { name: "Branch schedule" })).toBeVisible();
  await expect(page.getByRole("article", { name: "Ticket 3" })).toBeHidden();
  await page.getByRole("button", { name: "Inbox" }).click();

  const ticket = page.getByRole("article", { name: "Ticket 3" });
  await expect(ticket).toBeVisible();
  await expect(ticket.getByLabel("Reply text")).toHaveValue("Draft reply");
});

test("inbox times are shown in the branch timezone from the server, not a fixed IST", async ({ page }) => {
  // 17:00 UTC is 21:00 in Dubai (UTC+4, no daylight saving); in India it would be 22:30.
  await stubPortal(page, { timezone: "Asia/Dubai" });
  await stubInbox(page, { replies: (route) => route.fulfill({ json: {} }) });
  await signIn(page);
  await page.getByRole("button", { name: "Inbox" }).click();

  const listed = page.getByRole("button", { name: /Ticket 3/ });
  await expect(listed).toContainText(/Opened .*4 March 2026.*09:00\s*pm/i);
  await expect(listed).not.toContainText(/10:30/);

  await listed.click();
  const message = page.getByRole("list", { name: "Messages" }).getByRole("listitem");
  await expect(message).toContainText(/4 March 2026.*09:00\s*pm/i);
  await expect(message).not.toContainText(/10:30/);
});

// Issue #223, on the old staff page and in the unified shell: the same screen.
const WHEN = "Monday 2 March 2026, 08:00 IST";
for (const [where, open] of Object.entries({
  "the staff page": signIn,
  "the unified shell": async (page) => {
    await page.goto("/app.html#/sign-in/staff");
    await page.getByLabel("Email").fill("desk@example.test");
    await page.getByLabel("Password").fill("not-a-real-password");
    await page.getByLabel("Authenticator code").fill("000000");
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Dashboard" })).toBeVisible();
    await page.evaluate(() => { window.location.hash = "#/staff/schedule"; });
  },
})) {
  test.describe(`mark a visit completed on ${where} (issue #223)`, () => {
    const button = (page) => page.getByRole("button", { name: VISIT.complete, exact: true });
    const question = (page) => page.getByRole("group", { name: VISIT.title });
    const yes = (page) => question(page).getByRole("button", { name: VISIT.yes });
    const keep = (page) => question(page).getByRole("button", { name: VISIT.keep });
    const announced = (page) => page.getByRole("status").filter({ hasText: VISIT.done.replace("{when}", WHEN) });

    // `refuse` is the backend's answer to the action, when it is not a success.
    async function openSchedule(page, { refuse } = {}) {
      const state = { status: "confirmed", posts: [], hold: null };
      await stubPortal(page);
      await page.route("**/staff/calendar**", (route) =>
        route.fulfill({ json: { appointments: [{ appointment_id: 41, doctor_id: 7, doctor_name: "Dr. A", service_name: "Consultation", label: WHEN, status: state.status, created_via: "portal" }] } }),
      );
      await page.route("**/staff/appointments/41/*", async (route) => {
        state.posts.push({ path: new URL(route.request().url()).pathname, body: route.request().postData() });
        await state.hold;
        if (refuse) return route.fulfill({ status: 409, json: { detail: refuse } });
        state.status = "completed";
        return route.fulfill({ json: { appointment_id: 41, status: "completed" } });
      });
      await open(page);
      await expect(button(page)).toBeVisible();
      return state;
    }

    test("asks first, sends one request while busy, and announces the result", async ({ page }) => {
      const state = await openSchedule(page);
      await button(page).click();
      await expect(question(page)).toContainText(`Consultation with Dr. A, ${WHEN}`);
      await expect(keep(page)).toBeFocused();
      expect(state.posts).toEqual([]);

      let release;
      state.hold = new Promise((resolve) => { release = resolve; });
      await yes(page).click();
      await expect(yes(page)).toHaveAttribute("aria-disabled", "true");
      // Pressed again, and the other actions pressed, while the first is still running.
      await yes(page).press("Enter");
      await keep(page).press("Enter");
      await page.getByRole("button", { name: "No-show" }).press("Enter");
      await expect(question(page)).toBeVisible();
      release();

      await expect(announced(page)).toBeVisible();
      await expect(page.getByRole("cell", { name: "completed", exact: true })).toBeVisible();
      await expect(question(page)).toHaveCount(0);
      await expect(button(page)).toHaveCount(0);
      expect(state.posts).toEqual([{ path: "/staff/appointments/41/completed", body: null }]);
    });

    test("works with the keyboard alone, and keeping the visit sends nothing", async ({ page }) => {
      const state = await openSchedule(page);
      await button(page).focus();
      await page.keyboard.press("Enter");
      await expect(keep(page)).toBeFocused();
      await page.keyboard.press("Escape");
      await expect(question(page)).toHaveCount(0);
      await expect(button(page)).toBeFocused();
      await page.keyboard.press("Enter");
      await expect(keep(page)).toBeFocused();
      await page.keyboard.press("Enter");
      await expect(button(page)).toBeFocused();
      expect(state.posts).toEqual([]);

      await page.keyboard.press("Enter");
      await expect(keep(page)).toBeFocused();
      await page.keyboard.press("Tab");
      await expect(yes(page)).toBeFocused();
      await page.keyboard.press("Enter");
      await expect(announced(page)).toBeVisible();
      await expect(page.getByRole("region", { name: "Appointments" })).toBeFocused();
      expect(state.posts).toHaveLength(1);
    });

    test("a visit that has not started is refused in words, and the row stays", async ({ page }) => {
      const message = "That appointment has not started yet.";
      await openSchedule(page, { refuse: { code: "not_started", message } });
      await button(page).click();
      await yes(page).click();
      await expect(page.getByRole("alert").filter({ hasText: message })).toBeVisible();
      await expect(question(page)).toHaveCount(0);
      await expect(button(page)).toBeFocused();
      await expect(announced(page)).toHaveCount(0);
      // Asking again clears the old error.
      await button(page).click();
      await expect(page.getByText(message)).toHaveCount(0);
    });

    for (const [size, viewport] of Object.entries({ phone: { width: 390, height: 844 }, desktop: { width: 1280, height: 800 } })) {
      test(`the question is in view and has no serious violation at ${size} width`, async ({ page }) => {
        await page.setViewportSize(viewport);
        await openSchedule(page);
        await button(page).click();
        await expect(keep(page)).toBeInViewport({ ratio: 1 });
        await expect(yes(page)).toBeInViewport({ ratio: 1 });
        const { violations } = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
        expect(violations.filter((v) => ["serious", "critical"].includes(v.impact)).map((v) => v.id)).toEqual([]);
      });
    }
  });
}
