import AxeBuilder from "@axe-core/playwright";
import { readFileSync } from "node:fs";
import { expect, test } from "@playwright/test";

// Issue #172: the patient privacy pages, in the unified app (#/privacy/...). The backend is stubbed with synthetic data.
// Test IDs: PRV-05, PRV-06, PRV-13 (the deletion page and its next steps; the data rules are the
// backend's, tested in backend/tests/test_privacy.py), PRV-08 (memory), PRV-10 (notice), PRV-11
// (SMS withdrawal), ACC-02 (the page only ever asks for the signed-in account's own data).
// A screen-reader pass is a human step before launch and is not covered here.

const PHONE = "+910000007790";
const CODE = "123456";
const FACTS = [
  { id: 1, key: "language", value: "Hindi", category: "preference", created_at: "2026-03-01T10:00:00Z" },
  { id: 2, key: "branch", value: "North", category: "preference", created_at: "2026-03-02T10:00:00Z" },
];

// One stub for the whole privacy API. `calls` records "METHOD path" so a test can count requests.
async function stubApi(page, { facts = FACTS, sms = true, kept = 0, deleteStatus = 200, slow = 0 } = {}) {
  const state = { facts: [...facts], sms, calls: [], auth: [] };
  await page.route("**/auth/otp/request", (route) => route.fulfill({ json: { status: "sent" } }));
  await page.route("**/auth/otp/verify", (route) => route.fulfill({ json: { session_token: "tok-1" } }));
  await page.route("**/handoffs/current", (route) => route.fulfill({ json: { handoff: null } })); // the top bar asks
  await page.route("**/account/**", async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    state.calls.push(`${req.method()} ${path}`);
    state.auth.push(req.headers().authorization);
    if (slow) await new Promise((resolve) => setTimeout(resolve, slow));
    if (state.expire) return route.fulfill({ status: 401, json: { detail: { code: "session_expired", message: "Your session has ended. Please sign in again." } } });
    if (path === "/account/memory" && req.method() === "GET") return route.fulfill({ json: { facts: state.facts } });
    if (path === "/account/memory" && req.method() === "DELETE") {
      const deleted = state.facts.length;
      state.facts = [];
      return route.fulfill({ json: { deleted } });
    }
    const one = /^\/account\/memory\/(\d+)$/.exec(path);
    if (one && req.method() === "DELETE") {
      if (deleteStatus === 404) return route.fulfill({ status: 404, json: { detail: { code: "not_found", message: "No such memory." } } });
      state.facts = state.facts.filter((f) => f.id !== Number(one[1]));
      return route.fulfill({ json: { deleted: 1 } });
    }
    if (path === "/account/consent") return route.fulfill({ json: { sms: state.sms } });
    if (path === "/account/consent/sms") {
      state.sms = req.method() === "PUT";
      return route.fulfill({ json: { sms: state.sms } });
    }
    if (path === "/account/deletion-request") {
      return route.fulfill({
        json: {
          status: "deleted",
          upcoming_appointments_kept: kept,
          message: kept
            ? "Your request is done: your chats and saved memory are deleted and your details are removed. Your upcoming appointments remain, and reminders for them are stopped. The clinic front desk has been told and will handle them with you directly."
            : "Your request is done: your chats and saved memory are deleted.",
        },
      });
    }
    return route.fulfill({ status: 404, json: {} });
  });
  return state;
}

async function signIn(page, hash) {
  await page.goto(`/#/privacy/${hash}`);
  const step = page.getByRole("form", { name: "Verify your phone" });
  await step.getByLabel("Phone number").fill(PHONE);
  await step.getByRole("button", { name: "Send code" }).click();
  await step.getByLabel("Code").fill(CODE);
  await step.getByRole("button", { name: "Verify" }).click();
}

const ROUTES = ["memory", "delete", "sms", "notice"];

test("PRV-10: the privacy notice and complaint contact need no sign-in, and claim no approval", async ({ page }) => {
  await page.goto("/#/privacy/notice");
  await expect(page.getByRole("heading", { level: 1, name: "Privacy notice" })).toBeVisible();
  await expect(page.getByText(/AI provider/).first()).toBeVisible();
  await expect(page.getByRole("heading", { name: "How to complain" })).toBeVisible();
  // The contact is not decided: the page shows a marked placeholder, never an invented number.
  await expect(page.getByText(/to be filled in by the clinic/i)).toBeVisible();
  await expect(page.getByText(/draft/i).first()).toBeVisible();
  await expect(page.getByText(/approved|reviewed by/i)).toHaveCount(0);
  await expect(page.getByRole("form", { name: "Verify your phone" })).toHaveCount(0);
});

test("the pages that hold personal data ask for the phone code first", async ({ page }) => {
  const api = await stubApi(page);
  for (const r of ["memory", "delete", "sms"]) {
    await page.goto(`/#/privacy/${r}`);
    await expect(page.getByRole("form", { name: "Verify your phone" })).toBeVisible();
  }
  expect(api.calls).toEqual([]);
});

test("PRV-08 and ACC-02: view the memory, delete one, delete all; the empty state is honest", async ({ page }) => {
  const api = await stubApi(page);
  await signIn(page, "memory");
  await expect(page.getByRole("heading", { level: 1, name: "What the assistant remembers" })).toBeVisible();
  await expect(page.getByRole("listitem").filter({ hasText: "Hindi" })).toBeVisible();
  await expect(page.getByRole("listitem").filter({ hasText: "North" })).toBeVisible();

  await page.getByRole("button", { name: "Delete memory: language" }).click();
  await expect(page.getByText("Hindi")).toHaveCount(0);
  await expect(page.getByText("North")).toBeVisible();

  await page.getByRole("button", { name: "Delete all memory" }).click();
  // Deleting everything asks again; the first click changes nothing.
  expect(api.calls).not.toContain("DELETE /account/memory");
  await page.getByRole("button", { name: "Yes, delete all memory" }).click();
  await expect(page.getByText(/does not remember anything about you/i)).toBeVisible();
  expect(api.calls).toContain("DELETE /account/memory/1");
  expect(api.calls).toContain("DELETE /account/memory");
  // Every request carries the signed-in session, and none names an account or profile.
  expect(new Set(api.auth)).toEqual(new Set(["Bearer tok-1"]));
  expect(api.calls.every((c) => !/account\/\d|profile/.test(c))).toBe(true);
});

test("ACC-02: a refused delete (not this account's fact) is shown and changes nothing on screen", async ({ page }) => {
  await stubApi(page, { deleteStatus: 404 });
  await signIn(page, "memory");
  await page.getByRole("button", { name: "Delete memory: branch" }).click();
  await expect(page.getByRole("main").getByRole("alert")).toHaveText("No such memory.");
  await expect(page.getByText("North")).toBeVisible();
});

test("an expired session sends the patient back to sign-in and clears the screen", async ({ page }) => {
  const api = await stubApi(page);
  await signIn(page, "memory");
  await expect(page.getByText("Hindi")).toBeVisible();
  api.expire = true;
  await page.getByRole("button", { name: "Delete memory: language" }).click();
  await expect(page.getByRole("form", { name: "Verify your phone" })).toBeVisible();
  await expect(page.getByText("Hindi")).toHaveCount(0);
});

test("PRV-05, PRV-06, PRV-13: the deletion page says what happens, and one click deletes nothing", async ({ page }) => {
  const api = await stubApi(page, { kept: 2 });
  await signIn(page, "delete");
  await expect(page.getByRole("heading", { level: 1, name: "Delete my data" })).toBeVisible();
  const body = page.getByRole("main");
  for (const [heading, items] of [
    [LEGAL.deletion.deletedNowHeading, LEGAL.deletion.deletedNow],
    [LEGAL.deletion.keptHeading, LEGAL.deletion.kept],
    [LEGAL.deletion.nextHeading, LEGAL.deletion.next],
  ]) {
    const list = body.getByRole("heading", { name: heading }).locator("xpath=following-sibling::ul[1]");
    await expect(list.getByRole("listitem")).toHaveText(items);
  }
  await expect(body).toContainText(/chats and (the assistant's )?memory are deleted now/i);
  await expect(body).toContainText(/name and phone number are replaced/i);
  await expect(body).toContainText(/appointment records are kept until their retention period ends/i);
  // An admin can change the period, so the page states no number for it (#194).
  const records = body.getByRole("listitem").filter({ hasText: /^Appointment records/ });
  await expect(records).toContainText("Retention is set by the clinic and the legal advisor.");
  await expect(records).not.toContainText(/\d|\b(days?|weeks?|months?|years?)\b/i);
  await expect(body).toContainText(/confirmed future appointments stay/i);
  await expect(body).toContainText(/reminders stop/i);
  await expect(body).toContainText(/front desk/i);
  // The plan sets no deadline, so the page states none.
  await expect(body).not.toContainText(/within \d|\d+ (hours?|days?|working days?) (of|after)|24 hours|48 hours|immediately|by tomorrow/i);

  await page.getByRole("button", { name: "Delete my data…" }).click();
  expect(api.calls).not.toContain("POST /account/deletion-request");
  const confirm = page.getByRole("group", { name: "Confirm deletion" });
  const go = confirm.getByRole("button", { name: "Yes, delete my data now" });
  await expect(go).toBeDisabled();
  await confirm.getByLabel(/I understand/).check();
  await expect(go).toBeEnabled();
  await go.click();
  await expect(page.getByRole("main").getByRole("status")).toContainText("Your upcoming appointments remain, and reminders for them are stopped.");
  await expect(page.getByRole("main").getByRole("status")).toContainText("front desk");
  expect(api.calls.filter((c) => c === "POST /account/deletion-request")).toHaveLength(1);
  // The account is gone: the session is dropped, so the page asks for a fresh sign-in next time.
  await page.getByRole("link", { name: "What the assistant remembers" }).click();
  await expect(page.getByRole("form", { name: "Verify your phone" })).toBeVisible();
  expect(api.calls.filter((c) => c === "GET /account/memory")).toHaveLength(0);
});

test("a deletion with nothing upcoming does not claim appointments remain", async ({ page }) => {
  await stubApi(page, { kept: 0 });
  await signIn(page, "delete");
  await page.getByRole("button", { name: "Delete my data…" }).click();
  await page.getByLabel(/I understand/).check();
  await page.getByRole("button", { name: "Yes, delete my data now" }).click();
  const done = page.getByRole("main").getByRole("status");
  await expect(done).toContainText("your chats and saved memory are deleted");
  await expect(done).not.toContainText("remain");
});

test("returning to the delete page after deleting asks for sign-in again", async ({ page }) => {
  await stubApi(page);
  await signIn(page, "delete");
  await page.getByRole("button", { name: "Delete my data…" }).click();
  await page.getByLabel(/I understand/).check();
  await page.getByRole("button", { name: "Yes, delete my data now" }).click();
  await expect(page.getByRole("main").getByRole("status")).toBeVisible();
  await page.getByRole("link", { name: "Privacy notice" }).click();
  await page.getByRole("link", { name: "Delete my data" }).click();
  await expect(page.getByRole("form", { name: "Verify your phone" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Delete my data…" })).toHaveCount(0);
});

test("Escape or Cancel backs out of the deletion confirmation", async ({ page }) => {
  const api = await stubApi(page);
  await signIn(page, "delete");
  await page.getByRole("button", { name: "Delete my data…" }).click();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("group", { name: "Confirm deletion" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Delete my data…" })).toBeFocused();
  expect(api.calls).not.toContain("POST /account/deletion-request");
});

test("PRV-11: SMS reminders turn off and on with one action each way", async ({ page }) => {
  const api = await stubApi(page, { sms: true });
  await signIn(page, "sms");
  const toggle = page.getByRole("switch", { name: "SMS reminders" });
  await expect(toggle).toBeChecked();
  await toggle.click();
  await expect(toggle).not.toBeChecked();
  expect(api.calls).toContain("DELETE /account/consent/sms");
  await toggle.click();
  await expect(toggle).toBeChecked();
  expect(api.calls).toContain("PUT /account/consent/sms");
  // Giving and withdrawing each took exactly one request and one click.
  expect(api.calls.filter((c) => /consent\/sms/.test(c))).toEqual(["DELETE /account/consent/sms", "PUT /account/consent/sms"]);
});

test("no name, phone, code or memory text reaches the console", async ({ page }) => {
  const logs = [];
  page.on("console", (m) => logs.push(m.text()));
  page.on("pageerror", (e) => logs.push(String(e)));
  await stubApi(page, { deleteStatus: 404 });
  await signIn(page, "memory");
  await page.getByRole("button", { name: "Delete memory: branch" }).click();
  await expect(page.getByRole("main").getByRole("alert")).toBeVisible();
  for (const secret of [PHONE, CODE, "Hindi", "North"]) expect(logs.join("\n")).not.toContain(secret);
});

test.describe("keyboard only", () => {
  async function tabTo(page, name) {
    for (let i = 0; i < 40; i++) {
      const focused = await page.evaluate(() => {
        const el = document.activeElement;
        return el ? (el.getAttribute("aria-label") ?? el.labels?.[0]?.textContent ?? el.textContent ?? "").trim() : "";
      });
      if (focused === name) return;
      await page.keyboard.press("Tab");
    }
    throw new Error(`"${name}" was not reachable with Tab`);
  }

  test("sign in, delete one memory, switch SMS off, all without a mouse", async ({ page }) => {
    const api = await stubApi(page);
    await page.goto("/#/privacy/memory");
    await tabTo(page, "Phone number");
    await page.keyboard.type(PHONE);
    await page.keyboard.press("Enter");
    await tabTo(page, "Code");
    await page.keyboard.type(CODE);
    await page.keyboard.press("Enter");
    await expect(page.getByText("Hindi")).toBeVisible();
    await tabTo(page, "Delete memory: language");
    await expect(page.getByRole("button", { name: "Delete memory: language" })).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(page.getByText("Hindi")).toHaveCount(0);
    expect(api.calls).toContain("DELETE /account/memory/1");

    await tabTo(page, "SMS reminders"); // the nav link
    await page.keyboard.press("Enter");
    await expect(page.getByRole("heading", { level: 1, name: "SMS reminders" })).toBeFocused();
    await expect(page.getByRole("switch", { name: "SMS reminders" })).toBeVisible();
    await page.keyboard.press("Tab"); // heading -> the switch
    await expect(page.getByRole("switch", { name: "SMS reminders" })).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("switch", { name: "SMS reminders" })).not.toBeChecked();
    expect(api.calls).toContain("DELETE /account/consent/sms");
    await tabTo(page, "SMS reminders");
    await page.keyboard.press("Space");
    await expect(page.getByRole("switch", { name: "SMS reminders" })).toBeChecked();
    expect(api.calls).toContain("PUT /account/consent/sms");
  });

  test("deletion: reach the button, open the confirmation, tick, confirm, all with keys", async ({ page }) => {
    const api = await stubApi(page);
    await signIn(page, "delete");
    await tabTo(page, "Delete my data…");
    await page.keyboard.press("Enter");
    await expect(page.getByRole("group", { name: "Confirm deletion" })).toBeVisible();
    await tabTo(page, "I understand that this cannot be undone.");
    await page.keyboard.press("Space");
    await tabTo(page, "Yes, delete my data now");
    await expect(page.getByRole("button", { name: "Yes, delete my data now" })).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("main").getByRole("status")).toBeVisible();
    expect(api.calls).toContain("POST /account/deletion-request");
  });

  test("focus moves to the page heading when the route changes, and the nav has a visible focus", async ({ page }) => {
    await stubApi(page);
    await page.goto("/#/privacy/notice");
    await page.getByRole("link", { name: "SMS reminders" }).focus();
    const outline = await page.getByRole("link", { name: "SMS reminders" }).evaluate((el) => getComputedStyle(el).outlineStyle + getComputedStyle(el).boxShadow);
    expect(outline).not.toMatch(/^none(none|rgba\(0, 0, 0, 0\) 0px 0px 0px 0px)?$/);
    await page.keyboard.press("Enter");
    await expect(page.getByRole("heading", { level: 1, name: "SMS reminders" })).toBeFocused();
  });
});

async function scan(page) {
  const { violations } = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
  const blocking = violations.filter((v) => ["serious", "critical"].includes(v.impact));
  expect(blocking.map((v) => `${v.id} (${v.impact}): ${v.help} — ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`)).toEqual([]);
}

test.describe("axe scan and mobile width (UI-09)", () => {
  for (const width of [1024, 375]) {
    test.describe(`${width}px wide`, () => {
      test.use({ viewport: { width, height: 800 } });
      for (const r of ROUTES) {
        test(`privacy: ${r}`, async ({ page }) => {
          await stubApi(page);
          if (r === "notice") await page.goto("/#/privacy/notice");
          else await signIn(page, r);
          await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
          if (r === "memory") await expect(page.getByText("Hindi")).toBeVisible();
          if (r === "delete") {
            await page.getByRole("button", { name: "Delete my data…" }).click();
            await expect(page.getByRole("group", { name: "Confirm deletion" })).toBeVisible();
          }
          await scan(page);
          // Nothing scrolls sideways at this width.
          expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
        });
      }
      test("privacy: sign-in step", async ({ page }) => {
        await stubApi(page);
        await page.goto("/#/privacy/memory");
        await expect(page.getByRole("form", { name: "Verify your phone" })).toBeVisible();
        await scan(page);
      });
    });
  }
});

const LEGAL = JSON.parse(readFileSync(new URL("../src/legal-text.json", import.meta.url), "utf8"));
const LEGAL_STRINGS = (function flat(v, key = "") {
  if (typeof v === "string") return key.startsWith("_") ? [] : [v];
  return Object.entries(v).flatMap(([k, x]) => flat(x, k));
})(LEGAL);

test.describe("focus after a delete (keyboard users must not lose their place)", () => {
  // The real keys only, and never restarting from the page top: each step starts where focus is.
  const focused = (page, name) => expect(page.getByRole("button", { name })).toBeFocused();
  const emptyNote = (page) => page.getByText(/does not remember anything/i);

  test("delete one: Enter on Delete, then Tab and Shift+Tab onward from where focus landed", async ({ page }) => {
    await stubApi(page);
    await signIn(page, "memory");
    await page.getByRole("button", { name: "Delete memory: language" }).focus();
    await page.keyboard.press("Enter");
    await focused(page, "Delete memory: branch"); // the next fact's Delete button
    await expect(page.getByRole("main").getByRole("status")).toHaveText("Deleted memory: language");
    await page.keyboard.press("Tab");
    await focused(page, "Delete all memory");
    await page.keyboard.press("Shift+Tab");
    await focused(page, "Delete memory: branch");
    await page.keyboard.press("Space"); // the last fact: focus goes to the empty-state message
    await expect(emptyNote(page)).toBeFocused();
    await expect(page.getByRole("main").getByRole("status")).toHaveText("Deleted memory: branch");
    await page.keyboard.press("Shift+Tab"); // back into the page navigation, not lost on the body
    await expect(page.getByRole("link", { name: "Privacy notice" })).toBeFocused();
  });

  test("deleting the last of several facts focuses the one before it", async ({ page }) => {
    await stubApi(page);
    await signIn(page, "memory");
    await page.getByRole("button", { name: "Delete memory: branch" }).focus();
    await page.keyboard.press("Enter");
    await focused(page, "Delete memory: language");
    await page.keyboard.press("Tab");
    await focused(page, "Delete all memory");
  });

  test("delete all: Enter opens on Cancel; Tab, Shift+Tab, Escape and confirm each land on a sensible control", async ({ page }) => {
    await stubApi(page);
    await signIn(page, "memory");
    await page.getByRole("button", { name: "Delete all memory" }).focus();
    await page.keyboard.press("Enter");
    await focused(page, "Cancel"); // never the destructive button
    await page.keyboard.press("Tab");
    await focused(page, "Yes, delete all memory");
    await page.keyboard.press("Shift+Tab");
    await focused(page, "Cancel");
    await page.keyboard.press("Escape");
    await focused(page, "Delete all memory");
    await page.keyboard.press("Enter");
    await focused(page, "Cancel");
    await page.keyboard.press("Enter"); // Cancel: back to the button that opened it
    await focused(page, "Delete all memory");
    await page.keyboard.press("Space");
    await page.keyboard.press("Tab");
    await focused(page, "Yes, delete all memory");
    await page.keyboard.press("Enter");
    await expect(emptyNote(page)).toBeFocused();
    await expect(page.getByRole("main").getByRole("status")).toHaveText("All memory deleted.");
    await page.keyboard.press("Shift+Tab");
    await expect(page.getByRole("link", { name: "Privacy notice" })).toBeFocused();
  });
});

test("a double click on Delete sends one request and shows no false error", async ({ page }) => {
  const api = await stubApi(page, { slow: 300 });
  await signIn(page, "memory");
  await page.getByRole("button", { name: "Delete memory: language" }).dblclick();
  await expect(page.getByText("Hindi")).toHaveCount(0);
  expect(api.calls.filter((c) => c === "DELETE /account/memory/1")).toHaveLength(1);
  await expect(page.getByRole("main").getByRole("alert")).toHaveCount(0);
});

test("the future-appointments sentence is tagged DRAFT on the delete page itself", async ({ page }) => {
  await stubApi(page);
  await signIn(page, "delete");
  await expect(page.getByRole("listitem").filter({ hasText: /confirmed future appointments stay/i })).toContainText(/\[DRAFT/);
});

const SHELL_LABEL = JSON.parse(readFileSync(new URL("../src/app/app-text.json", import.meta.url), "utf8")).shell.sectionsLabel.replace("{name}", "Privacy");

// Every user-visible string on the four pages comes from legal-text.json (the single editable place).
// Rendered text and accessible names are compared with the file; patient data (memory facts) and the
// shared sign-in form are not page wording, and the shell around the page is not read.
test("all visible text and labels on the privacy pages come from legal-text.json", async ({ page }) => {
  await stubApi(page);
  const strangers = [];
  const collect = async () => {
    const found = await page.evaluate(() => {
      // The chat stays mounted, hidden, beside the open screen.
      const skip = (el) => el.closest('form[aria-label="Verify your phone"], li[data-patient-data], [hidden]');
      const out = [];
      const walker = document.createTreeWalker(document.querySelector("main"), NodeFilter.SHOW_TEXT);
      for (let n = walker.nextNode(); n; n = walker.nextNode()) {
        const t = n.textContent.replace(/\s+/g, " ").trim();
        if (t && !skip(n.parentElement)) out.push(t);
      }
      for (const el of document.querySelectorAll("main [aria-label]")) if (!skip(el)) out.push(el.getAttribute("aria-label"));
      return out;
    });
    for (const text of found) {
      if (text === SHELL_LABEL) continue; // the shell's own name for the section links
      const ok = LEGAL_STRINGS.some((s) => text === s || text.includes(s) || (s.endsWith(": ") && text.startsWith(s)));
      if (!ok) strangers.push(text);
    }
  };
  await page.goto("/#/privacy/notice");
  await collect();
  await signIn(page, "memory");
  await expect(page.getByText("Hindi")).toBeVisible();
  await page.getByRole("button", { name: "Delete all memory" }).click();
  await collect();
  await page.getByRole("link", { name: LEGAL.consent.title }).click();
  await expect(page.getByRole("switch")).toBeVisible();
  await collect();
  await page.getByRole("link", { name: LEGAL.deletion.title }).click();
  await page.getByRole("button", { name: LEGAL.deletion.openButton }).click();
  await collect();
  await page.getByRole("link", { name: LEGAL.memory.title }).click();
  await expect(page.getByRole("heading", { level: 1, name: LEGAL.memory.title })).toBeFocused();
  expect(strangers).toEqual([]);
});

test("a failed load shows the wording file's own error text", async ({ page }) => {
  await page.route("**/auth/otp/request", (r) => r.fulfill({ json: { status: "sent" } }));
  await page.route("**/auth/otp/verify", (r) => r.fulfill({ json: { session_token: "tok-1" } }));
  await page.route("**/account/memory", (r) => r.fulfill({ status: 500, json: {} }));
  await signIn(page, "memory");
  await expect(page.getByRole("main").getByRole("alert")).toHaveText(LEGAL.memory.loadError);
});
