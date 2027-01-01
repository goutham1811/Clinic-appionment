import { expect, test } from "@playwright/test";

// The patient chat (issue #51). The backend is stubbed: the booking, hold, OTP and branch rules are
// proven against real PostgreSQL in backend/tests (BKG-05..07, AUTH, ACC, E2E-15 catalog half), and
// the turn logic in assistant/tests. These checks prove what the browser shows and which calls it
// makes. The stub speaks the turn contract in docs/chat.md: one JSON event per line.

const BRANCHES = [
  { id: 1, name: "Clinic North", address: "1 Test Road", phone: "+910000000001", timezone: "Asia/Kolkata" },
  { id: 2, name: "Clinic South", address: "2 Test Road", phone: "+910000000002", timezone: "Asia/Kolkata" },
];

const HOLD_CARD = {
  type: "appointment",
  kind: "hold",
  id: 11,
  doctor_name: "Dr. Test Rao",
  label: "Tuesday 3 March 2026, 23:30 IST",
  profile_label: "Profile 2 (child)",
  patient_name: "Test Child",
  actions: ["confirm", "discard"],
};

const stream = (...events) => ({
  contentType: "application/x-ndjson",
  body: events.map((e) => JSON.stringify(e)).join("\n") + "\n",
});

// Stubs every endpoint the chat can call and records what it called.
async function stubBackend(page, { turns = [], branches = BRANCHES } = {}) {
  const calls = [];
  const queue = [...turns];
  await page.route("**/branches", (route) => route.fulfill({ json: { branches } }));
  await page.route("**/assistant/turn", (route) => {
    calls.push({ path: "/assistant/turn", body: route.request().postDataJSON(), auth: route.request().headers().authorization });
    return route.fulfill(queue.shift() ?? stream({ type: "text", delta: "Okay." }, { type: "done" }));
  });
  // Recorded from the page, not from routes: a route a test adds later would otherwise hide the call.
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (/^\/(holds|pending-actions|profiles|auth)/.test(url.pathname)) {
      calls.push({ path: url.pathname, method: request.method(), body: request.postData() });
    }
  });
  return calls;
}

async function openChat(page) {
  await page.goto("/");
  await page.getByRole("button", { name: "I understand, start chat" }).click();
}

async function say(page, text) {
  await page.getByLabel("Message").fill(text);
  await page.getByRole("button", { name: "Send" }).click();
}

// PRV-10: the notice comes first, in plain language, and says chat text goes to an AI provider.
test("PRV-10: a privacy notice is shown before the chat and mentions the AI provider", async ({ page }) => {
  await stubBackend(page);
  await page.goto("/");

  const notice = page.getByRole("region", { name: "Privacy notice" });
  await expect(notice).toBeVisible();
  await expect(notice).toContainText(/AI provider/i);
  await expect(page.getByLabel("Message")).toHaveCount(0);

  await page.getByRole("button", { name: "I understand, start chat" }).click();
  await expect(page.getByLabel("Message")).toBeVisible();
  await expect(notice).toHaveCount(0);
});

test("a reply streams in line by line and the page shows progress then the text", async ({ page }) => {
  await stubBackend(page, {
    turns: [
      stream(
        { type: "progress", text: "Checking the clinic information" },
        { type: "text", delta: "Clinic North opens " },
        { type: "text", delta: "at all hours." },
        { type: "chips", items: ["Book an appointment", "Clinic hours"] },
        { type: "done" },
      ),
    ],
  });
  await openChat(page);
  await say(page, "When are you open?");

  await expect(page.getByText("When are you open?")).toBeVisible();
  await expect(page.getByText("Clinic North opens at all hours.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Clinic hours" })).toBeVisible();
});

// E2E-15 (browser half): the branch choices come from the backend list, not from the code.
test("E2E-15: a branch the admin added is offered in chat with no code change", async ({ page }) => {
  const added = { id: 3, name: "Clinic East", address: "3 Test Road", phone: "+910000000003", timezone: "Asia/Kolkata" };
  await stubBackend(page, { branches: [...BRANCHES, added] });
  await openChat(page);

  await expect(page.getByLabel("Branch").getByRole("option", { name: "Clinic East" })).toHaveCount(1);
});

test("the chosen branch travels with the next message", async ({ page }) => {
  const calls = await stubBackend(page);
  await openChat(page);
  await page.getByLabel("Branch").selectOption({ label: "Clinic South" });
  await say(page, "Hello");

  await expect(page.getByText("Okay.")).toBeVisible();
  expect(calls.find((c) => c.path === "/assistant/turn").body).toEqual({ message: "Hello", branch_id: 2 });
});

// The emergency and clinic phone numbers come from the box, so it follows the branch in effect.
test("the Branch box follows a branch the patient names in chat", async ({ page }) => {
  const calls = await stubBackend(page, {
    turns: [stream({ type: "text", delta: "Clinic South it is." }, { type: "branch", branch_id: 2 }, { type: "done" })],
  });
  await openChat(page);
  await say(page, "At Clinic South please");

  await expect(page.getByLabel("Branch")).toHaveValue("2");
  await say(page, "Hello");
  await expect(page.getByText("Okay.")).toBeVisible();
  expect(calls.filter((c) => c.path === "/assistant/turn").map((c) => c.body.branch_id)).toEqual([1, 2]);
});

test("a branch picked while a reply is on its way is not replaced by it", async ({ page }) => {
  const added = { id: 3, name: "Clinic East", address: "3 Test Road", phone: "+910000000003", timezone: "Asia/Kolkata" };
  await stubBackend(page, { branches: [...BRANCHES, added] });
  let release;
  const held = new Promise((resolve) => (release = resolve));
  await page.route("**/assistant/turn", async (route) => {
    await held;
    await route.fulfill(stream({ type: "branch", branch_id: 2 }, { type: "text", delta: "Clinic South it is." }, { type: "done" }));
  });
  await openChat(page);
  await say(page, "At Clinic South please");
  await page.getByLabel("Branch").selectOption({ label: "Clinic East" });
  release();

  await expect(page.getByText("Clinic South it is.")).toBeVisible();
  await expect(page.getByLabel("Branch")).toHaveValue("3");
});

// UI-01: Confirm is a button that calls the backend; the server-authored text is shown as is.
test("UI-01: Confirm books and shows the server-authored confirmation", async ({ page }) => {
  await stubBackend(page, { turns: [stream({ type: "text", delta: "That time is held for you." }, { type: "ui", component: HOLD_CARD }, { type: "done" })] });
  await page.route("**/holds/11/confirm", (route) =>
    route.fulfill({
      json: { status: "confirmed", appointment_id: 5, already_confirmed: false, message: "Your appointment with Dr. Test Rao on Tuesday 3 March 2026, 23:30 IST is booked.", label: HOLD_CARD.label, doctor_name: "Dr. Test Rao" },
    }),
  );
  await openChat(page);
  await say(page, "Book me a doctor");

  await page.getByRole("button", { name: "Confirm" }).click();

  await expect(page.getByText("Your appointment with Dr. Test Rao on Tuesday 3 March 2026, 23:30 IST is booked.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Confirm" })).toHaveCount(0);
});

// A turn still streaming when the patient presses New chat must not leak into the next person's screen.
test("a late card from a turn started before New chat never appears in the next session", async ({ page }) => {
  await stubBackend(page);
  let release;
  const gate = new Promise((resolve) => (release = resolve));
  let started;
  const turnStarted = new Promise((resolve) => (started = resolve));
  await page.route("**/assistant/turn", async (route) => {
    started();
    await gate;
    await route.fulfill(stream({ type: "text", delta: "Late text." }, { type: "ui", component: HOLD_CARD }, { type: "done" }));
  });
  await openChat(page);
  await say(page, "Book me a doctor");
  await turnStarted;

  await page.getByRole("button", { name: "New chat" }).click();
  await page.getByRole("button", { name: "I understand, start chat" }).click();
  release();

  await expect(page.getByRole("button", { name: "Send" })).toBeEnabled();
  await page.waitForTimeout(300);
  await expect(page.getByText("Test Child")).toHaveCount(0);
  await expect(page.getByText("Late text.")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Confirm" })).toHaveCount(0);
});

test("a slow OTP verify finishing after New chat sends nothing in the next session", async ({ page }) => {
  const calls = await stubBackend(page, { turns: [stream({ type: "otp_required" }, { type: "done" })] });
  await page.route("**/auth/otp/request", (route) => route.fulfill({ status: 202, json: { status: "sent", expires_in_seconds: 300 } }));
  let release;
  const gate = new Promise((resolve) => (release = resolve));
  let started;
  const verifyStarted = new Promise((resolve) => (started = resolve));
  await page.route("**/auth/otp/verify", async (route) => {
    started();
    await gate;
    await route.fulfill({ json: { session_token: "old-token", session_id: 1, expires_at: "2026-03-03T18:00:00Z" } });
  });
  await openChat(page);
  await say(page, "Book me a dentist");
  const step = page.getByRole("form", { name: "Verify your phone" });
  await step.getByLabel("Phone number").fill("+910000000009");
  await step.getByRole("button", { name: "Send code" }).click();
  await step.getByLabel("Code").fill("000000");
  await step.getByRole("button", { name: "Verify" }).click();
  await verifyStarted;

  await page.getByRole("button", { name: "New chat" }).click();
  await page.getByRole("button", { name: "I understand, start chat" }).click();
  release();
  await page.waitForTimeout(300);

  expect(calls.filter((c) => c.path === "/assistant/turn")).toHaveLength(1);
  await say(page, "Hello");
  await expect(page.getByText("Okay.")).toBeVisible();
  expect(calls.filter((c) => c.path === "/assistant/turn")[1].auth).toBeUndefined();
});

test("a late 401 from an old card after New chat does not wipe the new session", async ({ page }) => {
  await stubBackend(page, { turns: [stream({ type: "ui", component: HOLD_CARD }, { type: "done" })] });
  let release;
  const gate = new Promise((resolve) => (release = resolve));
  let started;
  const confirmStarted = new Promise((resolve) => (started = resolve));
  await page.route("**/holds/11/confirm", async (route) => {
    started();
    await gate;
    await route.fulfill({ status: 401, json: { detail: { code: "session_expired", message: "Your session has ended. Please verify again." } } });
  });
  await openChat(page);
  await say(page, "Book me a doctor");
  await page.getByRole("button", { name: "Confirm" }).click();
  await confirmStarted;

  await page.getByRole("button", { name: "New chat" }).click();
  await page.getByRole("button", { name: "I understand, start chat" }).click();
  await say(page, "Hello");
  await expect(page.getByText("Okay.")).toBeVisible();
  release();
  await page.waitForTimeout(300);

  await expect(page.getByText("Okay.")).toBeVisible();
  await expect(page.getByText("Your session has ended. Please verify again.")).toHaveCount(0);
});

for (const [label, response, absent] of [
  ["success", { status: 201, json: { id: 3, label: "Profile 3 (child)", relationship: "child", is_minor: true, guardian_consent_at: "2026-03-03T10:00:00Z", preferred_branch_id: null } }, "Profile 3 (child) was added."],
  ["401", { status: 401, json: { detail: { code: "session_expired", message: "Your session has ended. Please verify again." } } }, "Your session has ended. Please verify again."],
]) {
  test(`a slow dependent form (${label}) finishing after New chat does not touch the new session`, async ({ page }) => {
    await stubBackend(page, { turns: [stream({ type: "ui", component: { type: "dependent_form" } }, { type: "done" })] });
    let release;
    const gate = new Promise((resolve) => (release = resolve));
    let started;
    const postStarted = new Promise((resolve) => (started = resolve));
    await page.route("**/profiles", async (route) => {
      started();
      await gate;
      await route.fulfill(response);
    });
    await openChat(page);
    await say(page, "Add a dependent");
    const form = page.getByRole("form", { name: "Add a dependent" });
    await form.getByLabel("Name").fill("Test Child");
    await form.getByLabel("Date of birth").fill("2018-05-06");
    await form.getByLabel(/guardian/i).check();
    await form.getByRole("button", { name: "Add dependent" }).click();
    await postStarted;

    await page.getByRole("button", { name: "New chat" }).click();
    await page.getByRole("button", { name: "I understand, start chat" }).click();
    await say(page, "Hello");
    await expect(page.getByText("Okay.")).toBeVisible();
    release();
    await page.waitForTimeout(300);

    await expect(page.getByText("Okay.")).toBeVisible();
    await expect(page.getByText(absent)).toHaveCount(0);
  });
}

// Typed words never confirm: the only path to Confirm is the button.
test("typing 'yes, confirm it' sends a chat message and never calls a confirm endpoint", async ({ page }) => {
  const calls = await stubBackend(page, { turns: [stream({ type: "ui", component: HOLD_CARD }, { type: "done" }), stream({ type: "text", delta: "Please press the Confirm button." }, { type: "done" })] });
  await openChat(page);
  await say(page, "Book me a doctor");
  await expect(page.getByRole("button", { name: "Confirm" })).toBeVisible();

  await say(page, "yes, confirm it");

  await expect(page.getByText("Please press the Confirm button.")).toBeVisible();
  expect(calls.filter((c) => /confirm/.test(c.path))).toEqual([]);
});

test("UI-02: Discard releases the hold and the chat continues", async ({ page }) => {
  const calls = await stubBackend(page, { turns: [stream({ type: "ui", component: HOLD_CARD }, { type: "done" })] });
  await page.route("**/holds/11/discard", (route) => route.fulfill({ json: { id: 11, status: "released" } }));
  await openChat(page);
  await say(page, "Book me a doctor");

  await page.getByRole("button", { name: "Discard" }).click();

  await expect(page.getByText(/released/i)).toBeVisible();
  await expect(page.getByRole("button", { name: "Confirm" })).toHaveCount(0);
  await say(page, "Thanks");
  await expect(page.getByText("Okay.")).toBeVisible();
  expect(calls.filter((c) => c.path === "/holds/11/discard")).toHaveLength(1);
});

// UI-03: the hold ran out. The server says so and offers Hold again, which makes a new card.
test("UI-03: Confirm after the hold expired shows the server message and Hold again", async ({ page }) => {
  await stubBackend(page, { turns: [stream({ type: "ui", component: HOLD_CARD }, { type: "done" })] });
  await page.route("**/holds/11/confirm", (route) =>
    route.fulfill({
      status: 409,
      json: { detail: { code: "hold_expired", message: "That time was released. I can check whether it is still free.", hold_again_available: true, pending_action_id: 11 } },
    }),
  );
  await page.route("**/holds/11/hold-again", (route) =>
    route.fulfill({
      status: 201,
      json: { id: 12, type: "booking", status: "held", profile_id: 2, profile_label: "Profile 2 (child)", branch_id: 1, doctor_id: 1, doctor_name: "Dr. Test Rao", service_id: 1, service_name: "Consult", start_at: "2026-03-03T18:00:00Z", end_at: "2026-03-03T18:30:00Z", label: HOLD_CARD.label, expires_at: "2026-03-03T17:40:00Z" },
    }),
  );
  await openChat(page);
  await say(page, "Book me a doctor");

  await page.getByRole("button", { name: "Confirm" }).click();
  await expect(page.getByText("That time was released. I can check whether it is still free.")).toBeVisible();
  await page.getByRole("button", { name: "Hold again" }).click();

  await expect(page.getByRole("button", { name: "Confirm" })).toBeVisible();
  await expect(page.getByText("Dr. Test Rao")).toBeVisible();
});

test("a time someone else took shows the server message and no Hold again", async ({ page }) => {
  await stubBackend(page, { turns: [stream({ type: "ui", component: HOLD_CARD }, { type: "done" })] });
  await page.route("**/holds/11/confirm", (route) =>
    route.fulfill({ status: 409, json: { detail: { code: "slot_taken", message: "Sorry, that time is gone.", hold_again_available: false, pending_action_id: 11 } } }),
  );
  await openChat(page);
  await say(page, "Book me a doctor");
  await page.getByRole("button", { name: "Confirm" }).click();

  await expect(page.getByText("Sorry, that time is gone.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Hold again" })).toHaveCount(0);
});

test("a staged change card confirms through the pending-actions endpoint", async ({ page }) => {
  const calls = await stubBackend(page, { turns: [stream({ type: "ui", component: { ...HOLD_CARD, kind: "change", id: 21 } }, { type: "done" })] });
  await page.route("**/pending-actions/21/confirm", (route) =>
    route.fulfill({ json: { status: "confirmed", type: "reschedule", appointment_id: 5, already_confirmed: false, message: "Your appointment is moved.", label: HOLD_CARD.label, doctor_name: "Dr. Test Rao" } }),
  );
  await openChat(page);
  await say(page, "Move my appointment");
  await page.getByRole("button", { name: "Confirm" }).click();

  await expect(page.getByText("Your appointment is moved.")).toBeVisible();
  expect(calls.some((c) => c.path === "/pending-actions/21/confirm")).toBe(true);
});

// UI-04: an anonymous visitor who asks to book gets the OTP step from the host, and after the code
// the held message is sent again with the new session.
test("UI-04: an anonymous visitor asking to book gets the OTP step, then the booking continues", async ({ page }) => {
  const calls = await stubBackend(page, {
    turns: [
      stream({ type: "text", delta: "Please verify your phone number first." }, { type: "otp_required" }, { type: "done" }),
      stream({ type: "text", delta: "Which doctor would you like?" }, { type: "done" }),
    ],
  });
  await page.route("**/auth/otp/request", (route) => route.fulfill({ status: 202, json: { status: "sent", expires_in_seconds: 300 } }));
  await page.route("**/auth/otp/verify", (route) => route.fulfill({ json: { session_token: "test-token", session_id: 1, expires_at: "2026-03-03T18:00:00Z" } }));
  await openChat(page);
  await say(page, "Book me a dentist tomorrow");

  const step = page.getByRole("form", { name: "Verify your phone" });
  await expect(step).toBeVisible();
  await step.getByLabel("Phone number").fill("+910000000009");
  await step.getByRole("button", { name: "Send code" }).click();
  await step.getByLabel("Code").fill("123456");
  await step.getByRole("button", { name: "Verify" }).click();

  await expect(page.getByText("Which doctor would you like?")).toBeVisible();
  const turns = calls.filter((c) => c.path === "/assistant/turn");
  expect(turns[0].auth).toBeUndefined();
  expect(turns[1].auth).toBe("Bearer test-token");
  expect(turns[1].body.message).toBe("Book me a dentist tomorrow");
});

test("a wrong OTP code shows the server's error and stays on the step", async ({ page }) => {
  await stubBackend(page, { turns: [stream({ type: "otp_required" }, { type: "done" })] });
  await page.route("**/auth/otp/request", (route) => route.fulfill({ status: 202, json: { status: "sent", expires_in_seconds: 300 } }));
  await page.route("**/auth/otp/verify", (route) => route.fulfill({ status: 401, json: { detail: { code: "invalid_code", message: "That code is wrong or has expired." } } }));
  await openChat(page);
  await say(page, "Book me a dentist");
  const step = page.getByRole("form", { name: "Verify your phone" });
  await step.getByLabel("Phone number").fill("+910000000009");
  await step.getByRole("button", { name: "Send code" }).click();
  await step.getByLabel("Code").fill("000000");
  await step.getByRole("button", { name: "Verify" }).click();

  await expect(step.getByRole("alert")).toHaveText("That code is wrong or has expired.");
});

// UI-05: a dependent is created by a host form that calls the profiles API, never from chat text.
test("UI-05: a dependent is added in a host form, not in chat", async ({ page }) => {
  const calls = await stubBackend(page, {
    turns: [stream({ type: "text", delta: "Use the form to add a dependent." }, { type: "ui", component: { type: "dependent_form" } }, { type: "done" })],
  });
  await page.route("**/profiles", (route) =>
    route.request().method() === "POST"
      ? route.fulfill({ status: 201, json: { id: 3, label: "Profile 3 (child)", relationship: "child", is_minor: true, guardian_consent_at: "2026-03-03T10:00:00Z", preferred_branch_id: null } })
      : route.fulfill({ json: { profiles: [] } }),
  );
  await openChat(page);
  await say(page, "Add my daughter as a dependent called Test Child");

  const form = page.getByRole("form", { name: "Add a dependent" });
  await form.getByLabel("Name").fill("Test Child");
  await form.getByLabel("Relationship").selectOption("child");
  await form.getByLabel("Date of birth").fill("2018-05-06");
  await form.getByLabel(/guardian/i).check();
  await form.getByRole("button", { name: "Add dependent" }).click();

  await expect(page.getByText("Profile 3 (child) was added.")).toBeVisible();
  const created = calls.filter((c) => c.path === "/profiles" && c.method === "POST");
  expect(created).toHaveLength(1);
  expect(JSON.parse(created[0].body)).toEqual({ name: "Test Child", relationship: "child", date_of_birth: "2018-05-06", guardian_consent: true });
  // The typed message went to the assistant as chat text; it holds no profile data.
  expect(calls.filter((c) => c.path === "/assistant/turn")).toHaveLength(1);
});

test("a child's dependent form shows the server's refusal and keeps the form", async ({ page }) => {
  await stubBackend(page, { turns: [stream({ type: "ui", component: { type: "dependent_form" } }, { type: "done" })] });
  await page.route("**/profiles", (route) =>
    route.fulfill({ status: 422, json: { detail: { code: "guardian_consent_required", message: "A guardian must confirm consent to add a child." } } }),
  );
  await openChat(page);
  await say(page, "Add a dependent");
  const form = page.getByRole("form", { name: "Add a dependent" });
  await form.getByLabel("Name").fill("Test Child");
  await form.getByLabel("Relationship").selectOption("child");
  await form.getByLabel("Date of birth").fill("2018-05-06");
  await form.getByRole("button", { name: "Add dependent" }).click();

  await expect(form.getByRole("alert")).toHaveText("A guardian must confirm consent to add a child.");
});

// A second press while the first request is still out must not send it again (issue #98, C1).
test("the dependent form's button is disabled while the request is out, so a double press adds one dependent", async ({ page }) => {
  const calls = await stubBackend(page, { turns: [stream({ type: "ui", component: { type: "dependent_form" } }, { type: "done" })] });
  let release;
  const gate = new Promise((resolve) => (release = resolve));
  await page.route("**/profiles", async (route) => {
    await gate;
    await route.fulfill({ status: 201, json: { id: 3, label: "Profile 3 (child)", relationship: "child", is_minor: true, guardian_consent_at: "2026-03-03T10:00:00Z", preferred_branch_id: null } });
  });
  await openChat(page);
  await say(page, "Add a dependent");
  const form = page.getByRole("form", { name: "Add a dependent" });
  await form.getByLabel("Name").fill("Test Child");
  await form.getByLabel("Date of birth").fill("2018-05-06");
  await form.getByLabel(/guardian/i).check();
  const button = form.getByRole("button", { name: "Add dependent" });
  await button.click();

  await expect(button).toBeDisabled();
  await button.dispatchEvent("click");
  await form.evaluate((f) => f.requestSubmit());
  release();

  await expect(page.getByText("Profile 3 (child) was added.")).toBeVisible();
  expect(calls.filter((c) => c.path === "/profiles" && c.method === "POST")).toHaveLength(1);
});

test("the dependent form's button is enabled again after a refusal", async ({ page }) => {
  await stubBackend(page, { turns: [stream({ type: "ui", component: { type: "dependent_form" } }, { type: "done" })] });
  await page.route("**/profiles", (route) =>
    route.fulfill({ status: 422, json: { detail: { code: "guardian_consent_required", message: "A guardian must confirm consent to add a child." } } }),
  );
  await openChat(page);
  await say(page, "Add a dependent");
  const form = page.getByRole("form", { name: "Add a dependent" });
  await form.getByLabel("Name").fill("Test Child");
  await form.getByLabel("Date of birth").fill("2018-05-06");
  await form.getByRole("button", { name: "Add dependent" }).click();

  await expect(form.getByRole("alert")).toBeVisible();
  await expect(form.getByRole("button", { name: "Add dependent" })).toBeEnabled();
});

for (const step of ["Send code", "Verify"]) {
  test(`the OTP step's ${step} button is disabled while the request is out, so a double press sends once`, async ({ page }) => {
    const calls = await stubBackend(page, { turns: [stream({ type: "otp_required" }, { type: "done" })] });
    const path = step === "Send code" ? "/auth/otp/request" : "/auth/otp/verify";
    let release;
    const gate = new Promise((resolve) => (release = resolve));
    await page.route("**/auth/otp/request", async (route) => {
      if (step === "Send code") await gate;
      await route.fulfill({ status: 202, json: { status: "sent", expires_in_seconds: 300 } });
    });
    await page.route("**/auth/otp/verify", async (route) => {
      await gate;
      await route.fulfill({ status: 401, json: { detail: { code: "invalid_code", message: "That code is wrong or has expired." } } });
    });
    await openChat(page);
    await say(page, "Book me a dentist");
    const form = page.getByRole("form", { name: "Verify your phone" });
    await form.getByLabel("Phone number").fill("+910000000009");
    if (step === "Verify") {
      await form.getByRole("button", { name: "Send code" }).click();
      await form.getByLabel("Code").fill("000000");
    }
    const button = form.getByRole("button", { name: step });
    await button.click();

    await expect(button).toBeDisabled();
    await button.dispatchEvent("click");
    await form.evaluate((f) => f.requestSubmit());
    release();

    await expect(form.getByRole("button", { name: "Verify" })).toBeEnabled();
    if (step === "Verify") await expect(form.getByRole("alert")).toHaveText("That code is wrong or has expired.");
    expect(calls.filter((c) => c.path === path)).toHaveLength(1);
  });
}

// UI-06: the card shows the real name the host joined; the chat text carries none.
test("UI-06: a child's appointment card shows the name, the chat text does not", async ({ page }) => {
  await stubBackend(page, { turns: [stream({ type: "text", delta: "That time is held for Profile 2 (child)." }, { type: "ui", component: HOLD_CARD }, { type: "done" })] });
  await openChat(page);
  await say(page, "Book for my child");

  const card = page.getByRole("group", { name: "Appointment" });
  await expect(card).toContainText("Test Child");
  await expect(card).toContainText("Dr. Test Rao");
  await expect(card).toContainText("Tuesday 3 March 2026, 23:30 IST");
  await expect(page.getByText("That time is held for Profile 2 (child).")).toBeVisible();
  await expect(page.getByText("That time is held for Profile 2 (child).")).not.toContainText("Test Child");
});

// UI-07: the emergency card is server text; it shows 112/108 and the branch contact. It also shows
// on every message, and a failed turn still shows the emergency line.
test("UI-07: an urgent message shows the emergency card with 112 or 108 and the branch contact", async ({ page }) => {
  await stubBackend(page, {
    turns: [
      stream(
        { type: "emergency", text: "If this is a medical emergency, call 112 or 108 now.\nClinic North emergency contact: +910000000011" },
        { type: "done" },
      ),
    ],
  });
  await openChat(page);
  await say(page, "I have chest pain");

  const card = page.getByRole("alert").filter({ hasText: "medical emergency" });
  await expect(card).toContainText("112 or 108");
  await expect(card).toContainText("Clinic North emergency contact: +910000000011");
});

// D4: a handoff ticket with no staff reply for 15 minutes. The assistant stays out (the reply text
// is empty), and the only thing the turn carries is a handoff_status card with the branch phone.
test("a handoff unanswered for 15 minutes shows the branch phone number (D4)", async ({ page }) => {
  await stubBackend(page, {
    turns: [
      stream(
        {
          type: "ui",
          component: {
            type: "handoff_status",
            branch_phone: "+910000000001",
            emergency_line: null,
            message: "We have not been able to reply yet. You can call the branch on +910000000001.",
          },
        },
        { type: "done" },
      ),
    ],
  });
  await openChat(page);
  await say(page, "Is anyone there?");

  const card = page.getByRole("status").filter({ hasText: "not been able to reply" });
  await expect(card).toContainText("You can call the branch on +910000000001.");
  await expect(card.getByRole("link", { name: /\+910000000001/ })).toHaveAttribute("href", "tel:+910000000001");
});

test("an urgent ticket's handoff status shows the branch phone beside the emergency card", async ({ page }) => {
  await stubBackend(page, {
    turns: [
      stream(
        { type: "emergency", text: "If this is a medical emergency, call 112 or 108 now." },
        {
          type: "ui",
          component: {
            type: "handoff_status",
            handoff_id: "7",
            priority: "urgent",
            branch_phone: "+910000000001",
            message: "Clinic staff have been told and will contact you.",
          },
        },
        { type: "done" },
      ),
    ],
  });
  await openChat(page);
  await say(page, "I have chest pain");

  const card = page.getByRole("status").filter({ hasText: "Clinic staff have been told" });
  await expect(card.getByRole("link", { name: /\+910000000001/ })).toHaveAttribute("href", "tel:+910000000001");
});

// Issue #98: the FAQ Agent's service and policy cards are shown as plain text in the server's words.
test("the FAQ Agent's service and policy cards are shown as plain text", async ({ page }) => {
  await stubBackend(page, {
    turns: [
      stream(
        { type: "text", delta: "Here are the details." },
        {
          type: "ui",
          component: {
            type: "service",
            name: "Test consultation",
            duration_min: 30,
            prep_instructions: "Bring old reports.",
            price: "650.00",
            currency: "INR",
            price_kind: "from",
          },
        },
        {
          type: "ui",
          component: {
            type: "service",
            name: "Test consultation",
            duration_min: 30,
            prep_instructions: "",
            price: "800.00",
            currency: "INR",
            price_kind: "doctor",
            doctor_name: "Dr. Test Rao",
          },
        },
        { type: "ui", component: { type: "policy", key: "test_visitors", title: "Visitors", body: "One visitor may come with each patient." } },
        { type: "done" },
      ),
    ],
  });
  await openChat(page);
  await say(page, "What does a consultation cost?");

  const from = page.getByText("Price: from INR 650.00");
  await expect(from).toContainText("Test consultation");
  await expect(from).toContainText("30 minutes");
  await expect(from).toContainText("Preparation: Bring old reports.");
  await expect(page.getByText("Price with Dr. Test Rao: INR 800.00")).not.toContainText("Preparation");
  await expect(page.getByText("One visitor may come with each patient.")).toContainText("Visitors");
});

test("emergency guidance shows on every message, including when the turn fails", async ({ page }) => {
  await stubBackend(page);
  await page.route("**/assistant/turn", (route) => route.fulfill({ status: 500, json: { detail: { message: "boom" } } }));
  await openChat(page);

  await expect(page.getByText("If this is a medical emergency, call 112 or 108 now.").first()).toBeVisible();
  await say(page, "hello");

  await expect(page.getByRole("alert").filter({ hasText: "112 or 108" })).toBeVisible();
  await expect(page.getByText("If this is a medical emergency, call 112 or 108 now.").first()).toBeVisible();
});

// NFR-11: with the assistant down, the chat shows the clinic phone and the emergency guidance.
test("NFR-11: when the assistant is unavailable the chat shows the clinic phone number", async ({ page }) => {
  await stubBackend(page);
  await page.route("**/assistant/turn", (route) =>
    route.fulfill({ status: 503, json: { detail: { code: "assistant_unavailable", message: "The assistant is not available right now. Please call the clinic on +910000000011." } } }),
  );
  await openChat(page);
  await say(page, "hello");

  const card = page.getByRole("alert").filter({ hasText: "112 or 108" });
  await expect(card).toContainText("Please call the clinic on +910000000011.");
});

// A visitor never sees another patient's data: nothing is kept in the browser, and an ended session
// clears the chat before anyone else can read it.
test("an expired session clears the chat and keeps nothing in browser storage", async ({ page }) => {
  await stubBackend(page, { turns: [stream({ type: "ui", component: HOLD_CARD }, { type: "done" })] });
  await page.route("**/holds/11/confirm", (route) =>
    route.fulfill({ status: 401, json: { detail: { code: "session_expired", message: "Your session has ended. Please verify again." } } }),
  );
  await openChat(page);
  await say(page, "Book me a doctor");
  await page.getByLabel("Message").fill("my unsent private note");
  await page.getByRole("button", { name: "Confirm" }).click();

  await expect(page.getByText("Your session has ended. Please verify again.")).toBeVisible();
  await expect(page.getByLabel("Message")).toHaveValue("");
  await expect(page.getByText("Test Child")).toHaveCount(0);
  await expect(page.getByText("Book me a doctor")).toHaveCount(0);
  const stored = await page.evaluate(() => localStorage.length + sessionStorage.length);
  expect(stored).toBe(0);
});

test("starting a new chat clears the transcript and the session", async ({ page }) => {
  const calls = await stubBackend(page, { turns: [stream({ type: "text", delta: "Hi there." }, { type: "done" })] });
  await openChat(page);
  await say(page, "Hello");
  await expect(page.getByText("Hi there.")).toBeVisible();
  await page.getByLabel("Message").fill("my unsent private note");

  await page.getByRole("button", { name: "New chat" }).click();

  await expect(page.getByText("Hi there.")).toHaveCount(0);
  await expect(page.getByRole("region", { name: "Privacy notice" })).toBeVisible();
  expect(calls).toHaveLength(1);
  // The next visitor must not find the previous one's unsent text.
  await page.getByRole("button", { name: "I understand, start chat" }).click();
  await expect(page.getByLabel("Message")).toHaveValue("");
});

test("a 401 on the dependent form ends the session and clears the chat", async ({ page }) => {
  await stubBackend(page, { turns: [stream({ type: "text", delta: "Use the form." }, { type: "ui", component: { type: "dependent_form" } }, { type: "done" })] });
  await page.route("**/profiles", (route) =>
    route.fulfill({ status: 401, json: { detail: { code: "session_expired", message: "Your session has ended. Please verify again." } } }),
  );
  await openChat(page);
  await say(page, "Add a dependent");
  const form = page.getByRole("form", { name: "Add a dependent" });
  await form.getByLabel("Name").fill("Test Child");
  await form.getByLabel("Date of birth").fill("2018-05-06");
  await form.getByRole("button", { name: "Add dependent" }).click();

  await expect(page.getByText("Your session has ended. Please verify again.")).toBeVisible();
  await expect(page.getByRole("form", { name: "Add a dependent" })).toHaveCount(0);
  await expect(page.getByText("Add a dependent", { exact: true })).toHaveCount(0);
});

// UI-09: a narrow phone width. No sideways scroll, and the input and the card buttons are reachable.
test("UI-09: at a narrow width the chat is usable and the buttons are reachable", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 568 });
  await stubBackend(page, { turns: [stream({ type: "text", delta: "That time is held for you." }, { type: "ui", component: HOLD_CARD }, { type: "done" })] });
  await openChat(page);
  await say(page, "Book me a doctor");

  const confirm = page.getByRole("button", { name: "Confirm" });
  await expect(confirm).toBeVisible();
  await expect(confirm).toBeInViewport();
  await expect(page.getByRole("button", { name: "Discard" })).toBeInViewport();
  await expect(page.getByLabel("Message")).toBeInViewport();
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow).toBeLessThanOrEqual(0);
  const box = await confirm.boundingBox();
  expect(box.height).toBeGreaterThanOrEqual(40);
});
