import { expect, test } from "@playwright/test";

// Sign out ends the session on the server, and always signs the browser out, even when that call
// fails. A failure is shown on the sign-in form. The backend is stubbed: test_staff_auth.py proves
// the revocation against real PostgreSQL.
const OUTCOMES = {
  "the server ends the session": { answer: (route) => route.fulfill({ status: 204 }), notice: false },
  "the session had already ended": { answer: (route) => route.fulfill({ status: 401, json: {} }), notice: false },
  "the server returns an error": { answer: (route) => route.fulfill({ status: 500, json: {} }), notice: true },
  "the network is down": { answer: (route) => route.abort(), notice: true },
  "the server never answers": { answer: () => {}, notice: false },
};

for (const [name, { answer, notice }] of Object.entries(OUTCOMES)) {
  test(`sign out returns to the sign-in form when ${name}`, async ({ page }) => {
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

    const fillForm = async () => {
      await page.getByLabel("Email").fill("desk@example.test");
      await page.getByLabel("Password").fill("not-a-real-password");
      await page.getByLabel("Authenticator code").fill("000000");
    };
    const submit = () => page.getByRole("button", { name: "Sign in" }).click();

    await page.goto("/");
    await fillForm();
    await submit();
    const logout = page.waitForRequest("**/staff/auth/logout");
    await page.getByRole("button", { name: "Sign out" }).click();

    const request = await logout;
    expect(request.method()).toBe("POST");
    expect(request.headers().authorization).toBe("Bearer t");
    await expect(page.getByRole("heading", { name: "Staff sign in" })).toBeVisible();

    await fillForm();
    await expect(page.getByText("We could not confirm the sign-out on the server.")).toHaveCount(notice ? 1 : 0);

    // The browser token is gone: the next sign-in request carries none.
    const login = page.waitForRequest("**/staff/auth/login");
    await submit();
    expect((await login).headers().authorization).toBeUndefined();
  });
}
