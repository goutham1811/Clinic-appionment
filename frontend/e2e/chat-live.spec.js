import { expect, test } from "@playwright/test";

// The patient chat against the real backend and PostgreSQL, with a fake model and a fake clock
// (backend/e2e_server.py): nothing here is stubbed. The model and the urgency classifier are
// scripted, so no model key is needed. Issue #109.

const PHONE = "+910000007790";

async function openChat(page) {
  await page.goto("/chat.html");
  await page.getByRole("button", { name: "I understand, start chat" }).click();
}

async function say(page, text) {
  await page.getByLabel("Message").fill(text);
  await page.getByRole("button", { name: "Send" }).click();
}

async function verify(page, request) {
  const step = page.getByRole("form", { name: "Verify your phone" });
  await expect(step).toBeVisible();
  await step.getByLabel("Phone number").fill(PHONE);
  await step.getByRole("button", { name: "Send code" }).click();
  await expect(step.getByLabel("Code")).toBeVisible();
  // The test-only route reads what the fake SMS provider "sent".
  let code;
  await expect(async () => {
    const sent = await (await request.get(`http://localhost:8123/__e2e/last-sms?to=${encodeURIComponent(PHONE)}`)).json();
    code = /\b(\d{6})\b/.exec(sent.body ?? "")?.[1];
    expect(code).toBeTruthy();
  }).toPass();
  await step.getByLabel("Code").fill(code);
  await step.getByRole("button", { name: "Verify" }).click();
}

test("an anonymous booking asks for OTP, then the card appears; typing confirm books nothing, the button does", async ({ page, request }) => {
  const confirms = [];
  page.on("request", (r) => {
    if (/\/holds\/\d+\/confirm/.test(r.url())) confirms.push(r.url());
  });
  await openChat(page);
  await say(page, "Please book me a doctor");
  await verify(page, request);

  await expect(page.getByText("not booked yet")).toBeVisible();
  await expect(page.getByRole("button", { name: "Confirm" })).toBeVisible();
  expect(confirms).toEqual([]);

  await say(page, "yes, confirm it");
  await expect(page.getByText("Please press the Confirm button.")).toBeVisible();
  expect(confirms).toEqual([]);

  await page.getByRole("button", { name: "Confirm" }).click();
  await expect(page.getByText(/is confirmed for/)).toBeVisible();
  expect(confirms).toHaveLength(1);
});

test("an urgent message shows the emergency card with 112 or 108 and the branch contact", async ({ page }) => {
  await openChat(page);
  await say(page, "I have chest pain");
  const card = page.getByRole("alert").filter({ hasText: "medical emergency" });
  await expect(card).toContainText("112");
  await expect(card).toContainText("108");
  await expect(card).toContainText("+91 00000 00109");
});

test("E2E-14: an anonymous visitor asks a question, then asks to book: OTP appears and booking continues", async ({ page, request }) => {
  await openChat(page);
  await say(page, "Are you open at night?");
  await expect(page.getByText("Okay.")).toBeVisible();
  await expect(page.getByRole("form", { name: "Verify your phone" })).toHaveCount(0);

  await say(page, "Please book me a doctor");
  await verify(page, request);
  await expect(page.getByText("not booked yet")).toBeVisible();
  await expect(page.getByRole("button", { name: "Confirm" })).toBeVisible();
});
