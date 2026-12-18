import { expect, test } from "@playwright/test";

// UI-10: staff open a ticket and see the summary plus the last 10 messages, with no search box.
// The backend is stubbed: STF-13 to STF-16 prove the 10-message cap and the audit against real
// PostgreSQL.
test("a ticket shows the summary and the last 10 messages, with no search", async ({ page }) => {
  const messages = Array.from({ length: 10 }, (_, i) => ({
    id: i + 6,
    sender: i % 2 ? "staff" : "patient",
    body: `Message ${i + 6}`,
    created_at: "2026-03-04T17:30:00Z",
  }));
  let ticketViews = 0;

  await page.route("**/staff/auth/login", (route) =>
    route.fulfill({
      json: { session_token: "t", session_id: 1, user_id: 1, role: "staff", branch_id: 1, idle_timeout_seconds: 1800 },
    }),
  );
  await page.route("**/branches/1", (route) => route.fulfill({ json: { id: 1, name: "Test branch", timezone: "Asia/Kolkata" } }));
  await page.route("**/staff/doctors", (route) => route.fulfill({ json: { doctors: [] } }));
  await page.route("**/staff/calendar**", (route) => route.fulfill({ json: { appointments: [] } }));
  await page.route("**/services", (route) => route.fulfill({ json: { services: [] } }));
  await page.route("**/staff/handoffs", (route) =>
    route.fulfill({
      json: {
        handoffs: [
          { id: 3, status: "open", priority: "urgent", reason_code: "urgent", source_agent: "orchestrator", opened_at: "2026-03-04T17:00:00Z" },
          { id: 4, status: "open", priority: "normal", reason_code: "complaint", source_agent: "faq", opened_at: "2026-03-04T16:00:00Z" },
        ],
      },
    }),
  );
  await page.route("**/staff/handoffs/3", (route) => {
    ticketViews += 1;
    return route.fulfill({
      json: {
        handoff: { id: 3, status: "open", priority: "urgent", reason_code: "urgent", source_agent: "orchestrator", summary: "Patient asked for a call back." },
        messages,
      },
    });
  });

  await page.goto("/");
  await page.getByLabel("Email").fill("desk@example.test");
  await page.getByLabel("Password").fill("not-a-real-password");
  await page.getByLabel("Authenticator code").fill("000000");
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.getByRole("button", { name: "Inbox" }).click();

  await page.getByRole("button", { name: /Ticket 3/ }).click();

  await expect(page.getByText("Patient asked for a call back.")).toBeVisible();
  await expect(page.getByRole("list", { name: "Messages" }).getByRole("listitem")).toHaveCount(10);
  await expect(page.getByText("Message 6", { exact: true })).toBeVisible();
  await expect(page.getByText("Message 15", { exact: true })).toBeVisible();
  await expect(page.getByRole("searchbox")).toHaveCount(0);
  await expect(page.getByPlaceholder(/search/i)).toHaveCount(0);
  expect(ticketViews).toBe(1);
});
