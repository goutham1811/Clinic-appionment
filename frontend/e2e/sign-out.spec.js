import { expect, test } from "@playwright/test";

// Sign out ends the session on the server, and always signs the browser out, even when that call
// fails. The backend is stubbed: test_staff_auth.py proves the revocation against real PostgreSQL.
const OUTCOMES = {
  "the server ends the session": (route) => route.fulfill({ status: 204 }),
  "the server returns an error": (route) => route.fulfill({ status: 500, json: {} }),
  "the network is down": (route) => route.abort(),
  "the server never answers": () => {},
};

for (const [name, answer] of Object.entries(OUTCOMES)) {
  test(`sign out returns to the sign-in form when ${name}`, async ({ page }) => {
    await page.route("**/staff/auth/login", (route) =>
      route.fulfill({
        json: { session_token: "t", session_id: 1, user_id: 1, role: "staff", branch_id: 1, idle_timeout_seconds: 1800 },
      }),
    );
    await page.route("**/staff/doctors", (route) => route.fulfill({ json: { doctors: [] } }));
    await page.route("**/staff/calendar**", (route) => route.fulfill({ json: { appointments: [] } }));
    await page.route("**/services", (route) => route.fulfill({ json: { services: [] } }));
    await page.route("**/staff/auth/logout", answer);

    const signIn = async () => {
      await page.getByLabel("Email").fill("desk@example.test");
      await page.getByLabel("Password").fill("not-a-real-password");
      await page.getByLabel("Authenticator code").fill("000000");
      await page.getByRole("button", { name: "Sign in" }).click();
    };

    await page.goto("/");
    await signIn();
    const logout = page.waitForRequest("**/staff/auth/logout");
    await page.getByRole("button", { name: "Sign out" }).click();

    const request = await logout;
    expect(request.method()).toBe("POST");
    expect(request.headers().authorization).toBe("Bearer t");
    await expect(page.getByRole("heading", { name: "Staff sign in" })).toBeVisible();

    // The browser token is gone: the next sign-in request carries none.
    const login = page.waitForRequest("**/staff/auth/login");
    await signIn();
    expect((await login).headers().authorization).toBeUndefined();
  });
}
