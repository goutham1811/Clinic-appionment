import { readFileSync } from "node:fs";
import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { CREDENTIALS, T, stubAdmin } from "./admin-stub.js";
import { stubAppointments } from "./appointments-stub.js";
import { CLINIC, NORTH } from "./dashboard-stub.js";

// The switch-over (issue #237): `/` is the one entry point, and each address the four older pages had
// leads to the matching screen. What a role may see is still the menu's and the server's to say.
const A = JSON.parse(readFileSync(new URL("../src/app/app-text.json", import.meta.url), "utf8"));
const L = JSON.parse(readFileSync(new URL("../src/legal-text.json", import.meta.url), "utf8"));
const SIZES = { phone: { width: 390, height: 844 }, desktop: { width: 1280, height: 800 } };

const h1 = (page, name) => page.getByRole("heading", { level: 1, name, exact: true });
const address = (page) => page.evaluate(() => window.location.pathname + window.location.search + window.location.hash);
const menu = (page) => page.getByRole("navigation", { name: A.shell.navLabel });

async function stubLogin(page, role) {
  await stubAdmin(page);
  await page.route("**/admin/dashboard", (route) => route.fulfill({ json: CLINIC }));
  if (role === "admin") return;
  await page.route("**/staff/auth/login", (route) =>
    route.fulfill({ json: { session_token: "staff-token-1", session_id: 1, user_id: 2, role, branch_id: 1, idle_timeout_seconds: 1800 } }),
  );
  await page.route("**/staff/dashboard", (route) => route.fulfill({ json: NORTH }));
  await page.route("**/staff/handoffs", (route) => route.fulfill({ json: { handoffs: [] } }));
  await page.route("**/branches/1", (route) => route.fulfill({ json: { id: 1, name: "Clinic North", timezone: "Asia/Kolkata" } }));
}

async function signIn(page) {
  await page.getByLabel(T.login.email).fill(CREDENTIALS.email);
  await page.getByLabel(T.login.password).fill(CREDENTIALS.password);
  await page.getByLabel(T.login.code).fill(CREDENTIALS.code);
  await page.getByRole("button", { name: T.login.submit, exact: true }).click();
}

async function verifyPhone(page) {
  await page.route("**/auth/otp/request", (route) => route.fulfill({ json: {} }));
  await page.route("**/auth/otp/verify", (route) => route.fulfill({ json: { session_token: "patient-token-1", session_id: 5, expires_at: "2026-03-04T18:00:00Z" } }));
  await page.route("**/handoffs/current", (route) => route.fulfill({ json: { handoff: null, assistant_active: true, desk: null, fallback: null } }));
  await stubAppointments(page); // The first screen, the Dashboard, asks for them.
  await page.getByLabel("Phone number").fill("+910000000000");
  await page.getByRole("button", { name: "Send code" }).click();
  await page.getByLabel("Code", { exact: true }).fill("000000");
  await page.getByRole("button", { name: "Verify" }).click();
}

test.describe("old addresses", () => {
  const MOVED = [
    ["/chat.html", "/#/patient/chat", "Patient Chat"],
    ["/admin.html", "/#/sign-in/staff", "Staff sign-in"],
    ["/admin.html#/nonsense", "/#/sign-in/staff", "Staff sign-in"],
    ["/admin.html#/users", "/#/sign-in/staff?next=admin/users", "Staff sign-in"],
    ["/privacy.html", "/#/privacy/memory", L.memory.title],
    ["/privacy.html#/nonsense", "/#/privacy/memory", L.memory.title],
    ["/privacy.html#/memory", "/#/privacy/memory", L.memory.title],
    ["/privacy.html#/delete", "/#/privacy/delete", L.deletion.title],
    ["/privacy.html#/sms", "/#/privacy/sms", L.consent.title],
    ["/privacy.html#/notice", "/#/privacy/notice", L.notice.title],
    ["/app.html", "/", "Patient Chat"],
    ["/app.html#/privacy/notice", "/#/privacy/notice", L.notice.title],
  ];
  for (const [from, to, title] of MOVED) {
    test(`${from} opens ${to}`, async ({ page }) => {
      await page.goto(from);
      await expect(h1(page, title)).toBeVisible();
      expect(await address(page)).toBe(to);
      await expect(page).toHaveTitle(`${title} · ${A.shell.name}`);
    });
  }

  test("the notice an old link opens is readable without signing in", async ({ page }) => {
    await page.goto("/privacy.html#/notice");
    await expect(h1(page, L.notice.title)).toBeVisible();
    await expect(page.getByRole("form", { name: "Verify your phone" })).toHaveCount(0);
  });

  test("Back leaves an old address and is not sent forward again", async ({ page }) => {
    await page.goto("/#/privacy/notice");
    await expect(h1(page, L.notice.title)).toBeVisible();
    await page.goto("/chat.html");
    await expect(h1(page, "Patient Chat")).toBeVisible();
    await page.goBack();
    await expect(h1(page, L.notice.title)).toBeVisible();
  });

  const IDS = ["branches", "shifts", "services", "doctors", "policies", "retention", "users", "monitoring", "reports", "alerts", "audit"];
  test("every admin page's old link is known", async ({ page }) => {
    for (const id of IDS) {
      await page.goto(`/admin.html#/${id}`);
      await expect(h1(page, "Staff sign-in")).toBeVisible();
      expect(await address(page)).toBe(`/#/sign-in/staff?next=admin/${id}`);
    }
  });

  test("an old admin link opens its page after the sign-in", async ({ page }) => {
    await stubLogin(page, "admin");
    await page.goto("/admin.html#/services");
    await signIn(page);
    await expect(h1(page, T.nav.services)).toBeVisible();
    expect(await address(page)).toBe("/#/admin/services");
  });

  test("the bare admin address opens the admin dashboard after the sign-in", async ({ page }) => {
    await stubLogin(page, "admin");
    await page.goto("/admin.html");
    await signIn(page);
    await expect(h1(page, "Dashboard")).toBeVisible();
    expect(await address(page)).toBe("/#/admin/dashboard");
  });

  test("staff who sign in from an old admin link get their own dashboard, and no admin request is sent", async ({ page }) => {
    await stubLogin(page, "staff");
    const asked = [];
    page.on("request", (request) => asked.push(new URL(request.url()).pathname));
    await page.goto("/admin.html#/users");
    await signIn(page);
    await expect(h1(page, "Dashboard")).toBeVisible();
    expect(await address(page)).toBe("/#/staff/dashboard");
    expect(asked.filter((path) => path.startsWith("/admin/"))).toEqual([]);
  });

  test("a sign-in link leads only to a screen of the user's own menu", async ({ page }) => {
    await stubLogin(page, "admin");
    for (const next of ["https://example.com", "//example.com", "staff/inbox", "sign-in/staff", "nonsense", ""]) {
      await page.goto("/#/privacy/notice");
      await page.goto(`/#/sign-in/staff?next=${next}`);
      await page.reload(); // signs out
      await signIn(page);
      await expect(h1(page, "Dashboard")).toBeVisible();
      expect(await address(page)).toBe("/#/admin/dashboard");
    }
  });

  test.describe("without JavaScript", () => {
    test.use({ javaScriptEnabled: false });
    for (const [from, href] of [["/chat.html", "/#/patient/chat"], ["/admin.html", "/#/sign-in/staff"], ["/privacy.html", "/#/privacy/notice"], ["/app.html", "/"]]) {
      test(`${from} links to its new address`, async ({ page }) => {
        await page.goto(from);
        await expect(page.getByRole("link")).toHaveAttribute("href", href);
      });
    }
  });
});

test.describe("the single entry", () => {
  const ENTER = {
    visitor: (page) => page.goto("/"),
    patient: async (page) => {
      await page.goto("/");
      await page.getByRole("main").getByRole("link", { name: "Patient sign-in" }).click();
      await verifyPhone(page);
    },
    staff: async (page) => {
      await stubLogin(page, "staff");
      await page.goto("/");
      await page.getByRole("main").getByRole("link", { name: "Staff sign-in" }).click();
      await signIn(page);
    },
    admin: async (page) => {
      await stubLogin(page, "admin");
      await page.goto("/");
      await page.getByRole("main").getByRole("link", { name: "Staff sign-in" }).click();
      await signIn(page);
    },
  };
  const FIRST = { visitor: "Patient Chat", patient: "Dashboard", staff: "Dashboard", admin: "Dashboard" };

  for (const [role, enter] of Object.entries(ENTER)) {
    for (const [size, viewport] of Object.entries(SIZES)) {
      test(`${role} starts at / and gets that role's first screen, with no serious axe finding, at ${size} width`, async ({ page }) => {
        await page.setViewportSize(viewport);
        await enter(page);
        await expect(h1(page, FIRST[role])).toBeVisible();
        await expect(page.getByText(A.profile[role], { exact: true })).toBeVisible();
        if (size === "desktop") await expect(menu(page).locator("[aria-current]")).toHaveText([FIRST[role]]);
        expect(await page.evaluate(() => window.location.pathname)).toBe("/");
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
        const { violations } = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
        expect(violations.filter((v) => ["serious", "critical"].includes(v.impact)).map((v) => v.id)).toEqual([]);
      });
    }
  }
});
