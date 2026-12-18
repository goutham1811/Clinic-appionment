import { expect, test } from "@playwright/test";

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
