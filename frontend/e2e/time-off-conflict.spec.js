import { expect, test } from "@playwright/test";

// UI-08: a staff time-off change with conflicts shows the conflict list and is not applied.
// The backend is stubbed: STF-01 and STF-04 prove the refusal itself against real PostgreSQL.
test("time off with conflicts shows the list and applies nothing", async ({ page }) => {
  let timeOffPosts = 0;

  await page.route("**/staff/auth/login", (route) =>
    route.fulfill({
      json: { session_token: "t", session_id: 1, user_id: 1, role: "staff", branch_id: 1, idle_timeout_seconds: 1800 },
    }),
  );
  await page.route("**/branches/1", (route) => route.fulfill({ json: { id: 1, name: "Test branch", timezone: "Asia/Kolkata" } }));
  await page.route("**/staff/doctors", (route) =>
    route.fulfill({ json: { doctors: [{ id: 7, display_name: "Dr. A", shift_name: "Morning", working_hours: [] }] } }),
  );
  await page.route("**/staff/calendar**", (route) => route.fulfill({ json: { appointments: [] } }));
  await page.route("**/services", (route) => route.fulfill({ json: { services: [] } }));
  await page.route("**/staff/doctors/7/time-off", (route) => {
    timeOffPosts += 1;
    return route.fulfill({
      status: 409,
      json: {
        detail: {
          code: "appointment_conflicts",
          message: "Confirmed appointments are affected.",
          conflicts: [
            { appointment_id: 41, label: "Wednesday 4 March 2026, 10:00 IST", service_name: "Consultation", doctor_name: "Dr. A" },
          ],
        },
      },
    });
  });

  await page.goto("/");
  await page.getByLabel("Email").fill("desk@example.test");
  await page.getByLabel("Password").fill("not-a-real-password");
  await page.getByLabel("Authenticator code").fill("000000");
  await page.getByRole("button", { name: "Sign in" }).click();

  const form = page.getByRole("form", { name: "Time off for Dr. A" });
  await form.getByLabel("From").fill("2026-03-04T09:00");
  await form.getByLabel("To").fill("2026-03-04T12:00");
  await form.getByRole("button", { name: "Block time off" }).click();

  const list = page.getByRole("list", { name: "Conflicting appointments" });
  await expect(list).toContainText("Wednesday 4 March 2026");
  await expect(page.getByText("Time off added.")).toHaveCount(0);
  expect(timeOffPosts).toBe(1);
});
