import { readFileSync } from "node:fs";
import { expect, test } from "@playwright/test";
import { signInStaff } from "./staff-stub.js";

// Sign out ends the session on the server, and always signs the browser out, even when that call
// fails. A failure is shown in the top bar. The backend is stubbed: test_staff_auth.py proves
// the revocation against real PostgreSQL.
const TEXT = JSON.parse(readFileSync(new URL("../src/admin/admin-text.json", import.meta.url), "utf8")).session;
const OUTCOMES = {
  "the server ends the session": { answer: (route) => route.fulfill({ status: 204 }), notice: false },
  "the session had already ended": { answer: (route) => route.fulfill({ status: 401, json: {} }), notice: false },
  "the server returns an error": { answer: (route) => route.fulfill({ status: 500, json: {} }), notice: true },
  "the network is down": { answer: (route) => route.abort(), notice: true },
  "the server never answers": { answer: () => {}, notice: false, silent: true },
};

for (const [name, { answer, notice, silent }] of Object.entries(OUTCOMES)) {
  test(`sign out returns to a visitor's first screen when ${name}`, async ({ page }) => {
    await page.route("**/staff/auth/login", (route) =>
      route.fulfill({
        json: { session_token: "t", session_id: 1, user_id: 1, role: "staff", branch_id: 1, idle_timeout_seconds: 1800 },
      }),
    );
    await page.route("**/branches/1", (route) => route.fulfill({ json: { id: 1, name: "Test branch", timezone: "Asia/Kolkata" } }));
    await page.route("**/staff/doctors", (route) => route.fulfill({ json: { doctors: [] } }));
    await page.route("**/staff/calendar**", (route) => route.fulfill({ json: { appointments: [] } }));
    await page.route("**/services", (route) => route.fulfill({ json: { services: [] } }));
    await page.route("**/staff/auth/logout", answer);

    await page.route("**/staff/handoffs", (route) => route.fulfill({ json: { handoffs: [] } }));

    await signInStaff(page);
    await expect(page.getByRole("heading", { name: "Branch schedule" })).toBeVisible();
    const logout = page.waitForRequest("**/staff/auth/logout");
    await page.getByRole("button", { name: "Sign out" }).click();

    const request = await logout;
    expect(request.method()).toBe("POST");
    expect(request.headers().authorization).toBe("Bearer t");
    await expect(page.getByRole("heading", { level: 1, name: "Patient Chat" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Branch schedule" })).toHaveCount(0);
    if (!silent) await request.response(); // null when the network is down
    await expect(page.getByRole("region", { name: "Notifications" }).getByRole("alert")).toHaveText(notice ? TEXT.signOutFailed : "");

    // The browser token is gone: the next sign-in request carries none.
    const login = page.waitForRequest("**/staff/auth/login");
    await signInStaff(page);
    expect((await login).headers().authorization).toBeUndefined();
  });
}
