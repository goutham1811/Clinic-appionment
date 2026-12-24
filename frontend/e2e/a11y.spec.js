import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { ENROLMENT, T, fill, signIn as signInAdmin, stubAdmin } from "./admin-stub.js";

// NFR-17 (slice B6 of #56): an automated accessibility scan of every route plus a keyboard-only walk
// of booking and Confirm/Discard. The backend is stubbed with synthetic data. A human screen-reader
// pass is out of scope here.
//
// The scan fails on serious or critical axe violations. Anything the scan finds that is a real UI
// problem goes in ALLOWLIST with a reason, so the scan stays green and the finding stays visible.
// Remove an entry when its UI fix lands.
const ALLOWLIST = {
  // rule id -> reason
};

const BRANCHES = [{ id: 1, name: "Clinic North", address: "1 Test Road", phone: "+910000000001", timezone: "Asia/Kolkata" }];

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

async function scan(page) {
  const { violations } = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
  const blocking = violations.filter((v) => ["serious", "critical"].includes(v.impact) && !Object.hasOwn(ALLOWLIST, v.id));
  expect(
    blocking.map((v) => `${v.id} (${v.impact}): ${v.help} — ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`),
  ).toEqual([]);
}

async function stubChat(page, turns = []) {
  const queue = [...turns];
  await page.route("**/branches", (route) => route.fulfill({ json: { branches: BRANCHES } }));
  await page.route("**/assistant/turn", (route) =>
    route.fulfill(queue.shift() ?? stream({ type: "text", delta: "Okay." }, { type: "done" })),
  );
}

async function stubStaff(page) {
  await page.route("**/staff/auth/login", (route) =>
    route.fulfill({
      json: { session_token: "t", session_id: 1, user_id: 1, role: "staff", branch_id: 1, idle_timeout_seconds: 1800 },
    }),
  );
  await page.route("**/branches/1", (route) => route.fulfill({ json: { id: 1, name: "Test branch", timezone: "Asia/Kolkata" } }));
  await page.route("**/staff/doctors", (route) =>
    route.fulfill({ json: { doctors: [{ id: 7, display_name: "Dr. A", shift_name: "Morning", working_hours: [] }] } }),
  );
  await page.route("**/staff/calendar**", (route) =>
    route.fulfill({
      json: {
        appointments: [
          { appointment_id: 41, doctor_id: 7, doctor_name: "Dr. A", service_name: "Consultation", label: "Wednesday 4 March 2026, 10:00 IST", status: "confirmed" },
        ],
      },
    }),
  );
  await page.route("**/services", (route) => route.fulfill({ json: { services: [] } }));
  await page.route("**/staff/handoffs", (route) =>
    route.fulfill({
      json: {
        handoffs: [
          { id: 3, status: "open", priority: "urgent", reason_code: "urgent", source_agent: "orchestrator", opened_at: "2026-03-04T17:00:00Z" },
        ],
      },
    }),
  );
  await page.route("**/staff/handoffs/3", (route) =>
    route.fulfill({
      json: {
        handoff: { id: 3, status: "open", priority: "urgent", reason_code: "urgent", source_agent: "orchestrator", summary: "Patient asked for a call back." },
        messages: [{ id: 1, sender: "patient", body: "Message 1", created_at: "2026-03-04T17:30:00Z" }],
      },
    }),
  );
}

async function signIn(page) {
  await page.goto("/");
  await page.getByLabel("Email").fill("desk@example.test");
  await page.getByLabel("Password").fill("not-a-real-password");
  await page.getByLabel("Authenticator code").fill("000000");
  await page.getByRole("button", { name: "Sign in" }).click();
}

test.describe("axe scan: serious and critical violations fail", () => {
  test("chat: privacy notice", async ({ page }) => {
    await stubChat(page);
    await page.goto("/chat.html");
    await expect(page.getByRole("region", { name: "Privacy notice" })).toBeVisible();
    await scan(page);
  });

  test("chat: conversation with a hold card", async ({ page }) => {
    await stubChat(page, [stream({ type: "text", delta: "That time is held for you." }, { type: "ui", component: HOLD_CARD }, { type: "done" })]);
    await page.goto("/chat.html");
    await page.getByRole("button", { name: "I understand, start chat" }).click();
    await page.getByLabel("Message").fill("Book me a doctor");
    await page.getByRole("button", { name: "Send" }).click();
    await expect(page.getByRole("button", { name: "Confirm" })).toBeVisible();
    await scan(page);
  });

  test("staff: sign in", async ({ page }) => {
    await stubStaff(page);
    await page.goto("/");
    await expect(page.getByRole("heading", { name: "Staff sign in" })).toBeVisible();
    await scan(page);
  });

  test("staff: schedule", async ({ page }) => {
    await stubStaff(page);
    await signIn(page);
    await expect(page.getByRole("button", { name: "Inbox" })).toBeVisible();
    await expect(page.getByRole("form", { name: "Time off for Dr. A" })).toBeVisible();
    await scan(page);
  });

  test("staff: inbox and an open ticket", async ({ page }) => {
    await stubStaff(page);
    await signIn(page);
    await page.getByRole("button", { name: "Inbox" }).click();
    await page.getByRole("button", { name: /Ticket 3/ }).click();
    await expect(page.getByText("Patient asked for a call back.")).toBeVisible();
    await scan(page);
  });

  // The admin portal (#171): sign-in, Branches and Shifts (PR A), Services, Doctors and Policies (PR B),
  // Add service and Add doctor (issue #180, merged in #183), each also with its forms, confirm steps and a refusal on
  // screen, and at phone width. Pages added later add their routes here.
  test("admin: sign in", async ({ page }) => {
    await stubAdmin(page);
    await page.goto("/admin.html");
    await expect(page.getByRole("heading", { name: T.login.title })).toBeVisible();
    await scan(page);
  });

  test("admin: sign in refused (error shown)", async ({ page }) => {
    await stubAdmin(page, { role: "staff" });
    await signInAdmin(page);
    await expect(page.getByRole("alert")).toHaveText(T.login.notAdmin);
    await scan(page);
  });

  for (const viewport of [null, { width: 360, height: 640 }]) {
    const where = viewport ? " (phone width)" : "";
    test(`admin: branches, add form, edit form, confirm step${where}`, async ({ page }) => {
      if (viewport) await page.setViewportSize(viewport);
      await stubAdmin(page);
      await signInAdmin(page, "branches");
      await expect(page.getByRole("heading", { level: 1, name: T.branches.title })).toBeVisible();
      await expect(page.getByRole("heading", { level: 2, name: "Clinic North" })).toBeVisible();
      await scan(page);
      await page.getByRole("button", { name: T.branches.add }).click();
      await expect(page.getByRole("form", { name: T.branches.addTitle })).toBeVisible();
      await scan(page);
      await page.getByRole("button", { name: T.common.cancel }).click();
      await page.getByRole("button", { name: fill(T.branches.editButton, { name: "Clinic South" }) }).click();
      await scan(page);
      await page.getByRole("button", { name: T.common.cancel }).click();
      await page.getByRole("button", { name: fill(T.branches.deactivate, { name: "Clinic North" }) }).click();
      await expect(page.getByRole("group", { name: fill(T.branches.confirmTitle, { name: "Clinic North" }) })).toBeVisible();
      await scan(page);
      await page.getByRole("button", { name: T.branches.confirmKeep }).click();
      await page.getByRole("button", { name: fill(T.branches.activate, { name: "Clinic South" }) }).click();
      await expect(page.getByRole("alert")).toContainText(T.missing.staffed_hours); // a refusal on screen
      await scan(page);
    });

    test(`admin: shifts, add form, error shown${where}`, async ({ page }) => {
      if (viewport) await page.setViewportSize(viewport);
      await stubAdmin(page);
      await signInAdmin(page, "shifts");
      await expect(page.getByRole("heading", { level: 1, name: T.shifts.title })).toBeVisible();
      await expect(page.getByRole("heading", { level: 2, name: "Overnight" })).toBeVisible();
      await scan(page);
      await page.getByRole("button", { name: T.shifts.add }).click();
      const form = page.getByRole("form", { name: T.shifts.addTitle });
      await form.getByLabel(T.shifts.fieldName).fill("Same");
      await form.getByLabel(T.shifts.fieldStart).fill("10:00");
      await form.getByLabel(T.shifts.fieldEnd).fill("10:00");
      await form.getByRole("button", { name: T.common.save }).click();
      await expect(page.getByRole("alert")).toHaveText(T.errors.invalid_shift);
      await scan(page);
      await form.getByRole("button", { name: T.common.cancel }).click();
      await page.getByRole("button", { name: fill(T.shifts.editButton, { name: "Morning" }) }).click();
      await expect(page.getByRole("form", { name: fill(T.shifts.editTitle, { name: "Morning" }) })).toBeVisible();
      await scan(page); // the edit form
    });

    // PR B: Services and prices, Doctors (details, price form, confirm steps) and Policies.
    test(`admin: services, edit form with an error, off-sale confirm${where}`, async ({ page }) => {
      if (viewport) await page.setViewportSize(viewport);
      await stubAdmin(page);
      await signInAdmin(page, "services");
      await expect(page.getByRole("heading", { level: 2, name: "Night check" })).toBeVisible();
      await scan(page);
      await page.getByRole("button", { name: fill(T.services.editButton, { name: "Follow-up visit" }) }).click();
      await page.getByLabel(T.services.fieldPrice).fill("-1");
      await page.getByRole("button", { name: T.common.save }).click();
      await expect(page.getByRole("alert")).toHaveText(T.common.priceFormat);
      await scan(page);
      await page.getByRole("button", { name: T.common.cancel }).click();
      await page.getByRole("button", { name: fill(T.services.offSale, { name: "General consultation" }) }).click();
      await expect(page.getByRole("group", { name: fill(T.services.confirmTitle, { name: "General consultation" }) })).toBeVisible();
      await scan(page);
    });

    test(`admin: doctors, details, price form, unassign confirm, edit form, deactivate confirm${where}`, async ({ page }) => {
      if (viewport) await page.setViewportSize(viewport);
      const api = await stubAdmin(page);
      api.doctorUpcoming = 1;
      await signInAdmin(page, "doctors");
      await expect(page.getByRole("heading", { level: 2, name: "Dr. Test Rao" })).toBeVisible();
      await scan(page);
      await page.getByRole("button", { name: fill(T.doctors.showDetails, { name: "Dr. Test Rao" }) }).click();
      await expect(page.getByRole("heading", { level: 3, name: T.doctors.servicesTitle })).toBeVisible();
      await scan(page);
      await page.getByRole("button", { name: fill(T.doctors.setPrice, { name: "General consultation" }) }).click();
      await expect(page.getByRole("form", { name: fill(T.doctors.priceTitle, { name: "General consultation" }) })).toBeVisible();
      await scan(page);
      await page.getByRole("button", { name: T.common.cancel }).click();
      await page.getByRole("button", { name: fill(T.doctors.unassign, { name: "Follow-up visit" }) }).click();
      await expect(page.getByRole("group", { name: fill(T.doctors.unassignTitle, { name: "Follow-up visit" }) })).toBeVisible();
      await scan(page); // the unassign confirm step itself
      await page.getByRole("button", { name: T.doctors.unassignYes }).click();
      await expect(page.getByRole("alert")).toContainText("1"); // a refusal on screen
      await scan(page);
      await page.getByRole("button", { name: fill(T.doctors.editButton, { name: "Dr. Test Rao" }) }).click();
      await expect(page.getByRole("form", { name: fill(T.doctors.editTitle, { name: "Dr. Test Rao" }) })).toBeVisible();
      await scan(page);
      await page.getByRole("button", { name: T.common.cancel }).click();
      await page.getByRole("button", { name: fill(T.doctors.deactivate, { name: "Dr. Test Rao" }) }).click();
      await expect(page.getByRole("group", { name: fill(T.doctors.confirmTitle, { name: "Dr. Test Rao" }) })).toBeVisible();
      await scan(page);
    });

    // After PR B: Add service and Add doctor, each empty, with a refusal on screen and after adding.
    test(`admin: add a service: empty form, a refusal, after adding${where}`, async ({ page }) => {
      if (viewport) await page.setViewportSize(viewport);
      await stubAdmin(page);
      await signInAdmin(page, "services");
      await page.getByRole("button", { name: T.services.add }).click();
      const form = page.getByRole("form", { name: T.services.addTitle });
      await expect(form).toBeVisible();
      await scan(page);
      await form.getByLabel(T.services.fieldName).fill("x".repeat(201));
      await form.getByLabel(T.services.fieldSpecialty).selectOption({ label: "Paediatrics" });
      await form.getByLabel(T.services.fieldType).fill("consultation");
      await form.getByLabel(T.services.fieldDuration).fill("20");
      await form.getByLabel(T.services.fieldPrice).fill("650");
      await form.getByRole("button", { name: T.common.save }).click();
      await expect(form.getByLabel(T.services.fieldName)).toHaveAttribute("aria-invalid", "true");
      await expect(page.getByRole("alert")).not.toHaveText("");
      await scan(page);
      await form.getByLabel(T.services.fieldName).fill("Child check-up");
      await form.getByRole("button", { name: T.common.save }).click();
      await expect(page.getByRole("heading", { level: 2, name: "Child check-up" })).toBeFocused();
      await scan(page);
    });

    test(`admin: add a doctor: empty form, a refusal, after adding, the new doctor's details${where}`, async ({ page }) => {
      if (viewport) await page.setViewportSize(viewport);
      await stubAdmin(page);
      await signInAdmin(page, "doctors");
      await page.getByRole("button", { name: T.doctors.add }).click();
      const form = page.getByRole("form", { name: T.doctors.newTitle });
      await expect(form).toBeVisible();
      await scan(page);
      await form.getByLabel(T.doctors.fieldName).fill("Dr. Test Menon");
      await form.getByRole("button", { name: T.common.save }).click();
      await expect(page.getByRole("alert")).toHaveText(T.doctors.branchFirst);
      await expect(form.getByLabel(T.doctors.fieldBranch)).toHaveAttribute("aria-invalid", "true");
      await scan(page);
      await form.getByLabel(T.doctors.fieldBranch).selectOption({ label: "Clinic South" });
      await form.getByLabel(T.doctors.fieldSpecialty).selectOption({ label: "Paediatrics" });
      await form.getByLabel(T.doctors.fieldShift).selectOption({ label: "Overnight, 22:00 to 06:00" });
      await form.getByLabel("General consultation").check();
      await form.getByRole("button", { name: T.common.save }).click();
      await expect(page.getByRole("heading", { level: 2, name: "Dr. Test Menon" })).toBeFocused();
      await scan(page);
      await page.getByRole("button", { name: fill(T.doctors.showDetails, { name: "Dr. Test Menon" }) }).click();
      await expect(page.getByRole("region", { name: fill(T.doctors.detailsLabel, { name: "Dr. Test Menon" }) })).toContainText("General consultation");
      await scan(page);
    });

    test(`admin: policies, value form with a refusal, text form${where}`, async ({ page }) => {
      if (viewport) await page.setViewportSize(viewport);
      await stubAdmin(page);
      await signInAdmin(page, "policies");
      await expect(page.getByRole("heading", { level: 2, name: "Cancellation terms" })).toBeVisible();
      await scan(page);
      await page.getByRole("button", { name: fill(T.policies.editButton, { name: "Minimum notice (hours)" }) }).click();
      await page.getByLabel(T.policies.fieldValue).fill("-1");
      await page.getByRole("button", { name: T.common.save }).click();
      await expect(page.getByRole("alert")).toHaveText(fill(T.policies.range, { min: 0, max: 10000 }));
      await scan(page);
      await page.getByRole("button", { name: T.common.cancel, exact: true }).click();
      await page.getByRole("button", { name: fill(T.policies.editButton, { name: "Cancellation terms" }) }).click();
      await expect(page.getByRole("form", { name: fill(T.policies.editTitle, { name: "Cancellation terms" }) })).toBeVisible();
      await scan(page);
    });

    test(`admin: users: add form with a refusal, the enrolment hidden, shown, closing and at sign-out, unlock with a refusal${where}`, async ({ page }) => {
      if (viewport) await page.setViewportSize(viewport);
      const api = await stubAdmin(page);
      api.users[0].locked = true; // the signed-in admin's own account
      await signInAdmin(page, "users");
      await expect(page.getByRole("heading", { level: 2, name: "Test Desk" })).toBeVisible();
      await scan(page);
      await page.getByRole("button", { name: T.users.add, exact: true }).click();
      const form = page.getByRole("form", { name: T.users.addTitle });
      await form.getByLabel(T.users.fieldRole).selectOption({ label: T.users.roles.staff });
      await scan(page);
      await form.getByRole("button", { name: T.common.save }).click();
      await expect(form.getByLabel(T.users.fieldBranch)).toHaveAttribute("aria-invalid", "true");
      await scan(page);
      await form.getByLabel(T.users.fieldEmail).fill("new.desk@example.test");
      await form.getByLabel(T.users.fieldPassword).fill("synthetic-pass-phrase");
      await form.getByLabel(T.users.fieldBranch).selectOption({ label: "Clinic South" });
      await form.getByRole("button", { name: T.common.save }).click();
      const enrolment = page.getByRole("region", { name: fill(T.users.enrolTitle, { email: "new.desk@example.test" }) });
      await expect(enrolment).toBeVisible();
      await scan(page);
      await page.getByRole("button", { name: T.users.enrolShow }).click();
      expect((await enrolment.innerText()).includes(ENROLMENT.totp_secret)).toBe(true); // a boolean, never the secret
      await scan(page);
      await page.getByRole("button", { name: T.users.enrolClose, exact: true }).click();
      await expect(page.getByRole("button", { name: T.users.enrolCloseKeep })).toBeFocused();
      await scan(page);
      await page.getByRole("button", { name: T.site.signOut, exact: true }).click();
      await expect(page.getByRole("button", { name: T.users.signOutKeep })).toBeFocused();
      await scan(page);
      await page.getByRole("button", { name: T.users.enrolCloseYes }).click();
      await page.getByRole("button", { name: fill(T.users.unlock, { email: "first.admin@example.test" }) }).click();
      await expect(page.getByRole("button", { name: T.users.confirmKeep })).toBeFocused();
      await scan(page);
      await page.getByRole("button", { name: T.users.confirmYes }).click();
      await expect(page.getByRole("alert")).toHaveText(T.errors.cannot_unlock_self);
      await scan(page);
    });

    test(`admin: alerts, and none${where}`, async ({ page }) => {
      if (viewport) await page.setViewportSize(viewport);
      const api = await stubAdmin(page);
      await signInAdmin(page, "alerts");
      await expect(page.getByText(T.alerts.stillLocked)).toBeVisible();
      await scan(page);
      api.alerts = [];
      await page.getByRole("link", { name: T.nav.users, exact: true }).click();
      await page.getByRole("link", { name: T.nav.alerts, exact: true }).click();
      await expect(page.getByText(T.alerts.none)).toBeVisible();
      await scan(page);
    });

    test(`admin: reports, a refused period, no branch, and a failure${where}`, async ({ page }) => {
      if (viewport) await page.setViewportSize(viewport);
      const api = await stubAdmin(page);
      await signInAdmin(page, "reports");
      await expect(page.getByRole("heading", { name: T.reports.overall })).toBeVisible();
      await expect(page.getByRole("heading", { name: T.reports.urgentTitle })).toHaveCount(3); // two branches and all together
      await scan(page);
      await page.getByLabel(T.reports.fieldBranch, { exact: true }).selectOption({ label: "Clinic South" }); // one branch, nothing counted
      await page.getByRole("button", { name: T.reports.show }).click();
      await expect(page.getByRole("heading", { name: T.reports.urgentTitle })).toHaveCount(1);
      await scan(page);
      await page.getByLabel(T.reports.fieldBranch, { exact: true }).selectOption({ label: T.reports.allBranches });
      await page.getByLabel(T.reports.fieldFrom).fill("");
      await page.getByRole("button", { name: T.reports.show }).click();
      await expect(page.getByRole("alert")).toHaveText(T.reports.datesFirst);
      await scan(page);
      api.reports.branches = [];
      await page.getByLabel(T.reports.fieldFrom).fill("2026-01-01");
      await page.getByLabel(T.reports.fieldTo).fill("2026-01-31");
      await page.getByRole("button", { name: T.reports.show }).click();
      await expect(page.getByText(T.reports.noBranches)).toBeVisible();
      await scan(page);
      await page.route(/\/admin\/reports/, (route) => route.abort());
      await page.getByRole("button", { name: T.reports.show }).click();
      await expect(page.getByRole("alert")).toHaveText(T.reports.failed);
      await scan(page);
      await page.getByRole("link", { name: T.nav.users, exact: true }).click();
      await page.getByRole("link", { name: T.nav.reports, exact: true }).click();
      await expect(page.getByRole("alert")).toHaveText(T.reports.failed);
      await expect(page.getByRole("button", { name: T.common.tryAgain, exact: true })).toBeVisible();
      await scan(page);
    });

    test(`admin: monitoring, nothing counted yet, and a failure${where}`, async ({ page }) => {
      if (viewport) await page.setViewportSize(viewport);
      const api = await stubAdmin(page);
      await signInAdmin(page, "monitoring");
      await expect(page.getByText(T.monitoring.alerts.handoff_spike)).toBeVisible();
      await scan(page);
      Object.assign(api.monitoring, { counts: {}, recent_alerts: [] });
      await page.getByRole("link", { name: T.nav.users, exact: true }).click();
      await page.getByRole("link", { name: T.nav.monitoring, exact: true }).click();
      await expect(page.getByText(T.monitoring.noAlerts)).toBeVisible();
      await scan(page);
      await page.route(/\/admin\/monitoring/, (route) => route.abort());
      await page.getByRole("link", { name: T.nav.users, exact: true }).click();
      await page.getByRole("link", { name: T.nav.monitoring, exact: true }).click();
      await expect(page.getByText(T.monitoring.failed)).toBeVisible();
      await scan(page);
    });

    test(`admin: audit log, none, and a failure${where}`, async ({ page }) => {
      if (viewport) await page.setViewportSize(viewport);
      await stubAdmin(page);
      await signInAdmin(page, "audit");
      await expect(page.getByRole("heading", { name: T.audit.actions["admin.doctor.update"] })).toBeVisible();
      await scan(page);
      await page.getByLabel(T.audit.fieldKind).selectOption({ label: T.audit.kinds.time_off });
      await page.getByRole("button", { name: T.audit.show }).click();
      await expect(page.getByText(T.audit.none, { exact: true })).toBeVisible();
      await scan(page);
      const log = /\/admin\/audit/;
      await page.route(log, (route) => route.abort());
      await page.getByRole("button", { name: T.audit.show }).click();
      await expect(page.getByRole("alert")).toHaveText(T.audit.failedAgain);
      await scan(page);
      await page.getByRole("link", { name: T.nav.users, exact: true }).click();
      await page.getByRole("link", { name: T.nav.audit, exact: true }).click();
      await expect(page.getByRole("alert")).toHaveText(T.audit.failed);
      await expect(page.getByRole("button", { name: T.common.tryAgain, exact: true })).toBeVisible();
      await scan(page);
      await page.unroute(log);
      await page.route(/\/admin\/users/, (route) => route.abort());
      await page.getByRole("button", { name: T.common.tryAgain, exact: true }).click();
      await expect(page.getByText(T.audit.noNames, { exact: true })).toBeVisible();
      await scan(page);
    });

    test(`admin: retention with a kind of record that is fixed from the start${where}`, async ({ page }) => {
      if (viewport) await page.setViewportSize(viewport);
      const api = await stubAdmin(page);
      api.retentionWithoutPurger.add("audit_log");
      await signInAdmin(page, "retention");
      await expect(page.getByText(T.retention.fixed, { exact: true })).toBeVisible();
      await scan(page);
    });

    test(`admin: retention, its form, a period out of range, the confirm step, one refused, one saved, and a failed load${where}`, async ({ page }) => {
      if (viewport) await page.setViewportSize(viewport);
      const R = T.retention;
      const { name } = R.classes.handoff_metadata;
      await stubAdmin(page);
      await signInAdmin(page, "retention");
      await expect(page.getByRole("heading", { level: 2, name, exact: true })).toBeVisible();
      await scan(page);
      await page.getByRole("button", { name: fill(R.editButton, { name }), exact: true }).click();
      const form = page.getByRole("form", { name: fill(R.editTitle, { name }) });
      const save = async (days) => {
        await form.getByLabel(R.field, { exact: true }).fill(days);
        await form.getByRole("button", { name: T.common.save, exact: true }).click();
      };
      await expect(form).toBeVisible();
      await scan(page);
      await save("0");
      await expect(page.getByRole("alert")).toHaveText(R.range);
      await scan(page);
      await save("30");
      await expect(page.getByRole("button", { name: R.confirmKeep, exact: true })).toBeFocused();
      await scan(page);
      await page.getByRole("button", { name: R.confirmYes, exact: true }).click();
      await expect(page.getByRole("alert")).toHaveText(R.recordTooShort);
      await scan(page);
      await save("365");
      await page.getByRole("button", { name: R.confirmYes, exact: true }).click();
      await expect(page.getByRole("status")).toHaveText(fill(R.savedShorter, { name, period: fill(R.days, { count: 365 }) }));
      await scan(page);
      await page.route(/\/admin\/retention$/, (route) => route.abort());
      await page.getByRole("link", { name: T.nav.policies, exact: true }).click();
      await page.getByRole("link", { name: T.nav.retention, exact: true }).click();
      await expect(page.getByRole("alert")).toHaveText(R.failed);
      await expect(page.getByRole("button", { name: T.common.tryAgain, exact: true })).toBeVisible();
      await scan(page);
    });

    test(`admin: a doctor's shift change, none chosen, and one refused${where}`, async ({ page }) => {
      if (viewport) await page.setViewportSize(viewport);
      const api = await stubAdmin(page);
      await signInAdmin(page, "doctors");
      await page.getByRole("button", { name: fill(T.doctors.showDetails, { name: "Dr. Test Rao" }) }).click();
      await page.getByRole("button", { name: fill(T.doctors.changeShift, { name: "Dr. Test Rao" }) }).click();
      const form = page.getByRole("form", { name: fill(T.doctors.shiftTitle, { name: "Dr. Test Rao" }) });
      await expect(form).toBeVisible();
      await scan(page);
      await form.getByLabel(T.doctors.fieldShift).selectOption("");
      await form.getByRole("button", { name: T.common.save }).click();
      await expect(page.getByRole("alert")).toHaveText(T.doctors.shiftFirst);
      await expect(form.getByLabel(T.doctors.fieldShift)).toHaveAttribute("aria-invalid", "true");
      await scan(page);
      api.shiftConflicts = [{}];
      await form.getByLabel(T.doctors.fieldShift).selectOption("2");
      await form.getByRole("button", { name: T.common.save }).click();
      await expect(page.getByRole("alert")).toHaveText(fill(T.errors.appointment_conflicts, { count: 1 }));
      await scan(page);
    });

    test(`admin: untouched price, shift, specialty and retention forms that another admin's change overtook${where}`, async ({ page }) => {
      if (viewport) await page.setViewportSize(viewport);
      const [D, R] = [T.doctors, T.retention];
      const [doctor, service] = ["Dr. Test Rao", "Follow-up visit"];
      const { name } = R.classes.chat_transcript;
      const api = await stubAdmin(page);
      await signInAdmin(page, "doctors");
      const press = (label) => page.getByRole("button", { name: label, exact: true }).click();
      // Saves the open form as it is after the change, and scans what the page then says.
      const overtake = async (title, change, message) => {
        change();
        const form = page.getByRole("form", { name: title, exact: true });
        await form.getByRole("button", { name: T.common.save, exact: true }).click();
        await expect(page.getByRole("alert")).toHaveText(message);
        await expect(form).toBeVisible();
        await scan(page);
      };
      await press(fill(D.showDetails, { name: doctor }));
      await press(fill(D.setPrice, { name: service }));
      await overtake(fill(D.priceTitle, { name: service }), () => (api.links[1].find((l) => l.service_id === 2).price_override = "600.00"), fill(D.priceMoved, { doctor, service, price: "600.00" }));
      await press(fill(D.changeShift, { name: doctor }));
      await overtake(fill(D.shiftTitle, { name: doctor }), () => (api.doctors[0].shift_id = 2), fill(D.shiftMoved, { doctor, shift: "Overnight" }));
      await press(fill(D.changeSpecialty, { name: doctor }));
      await overtake(fill(D.specialtyTitle, { name: doctor }), () => (api.doctors[0].specialty_id = 3), fill(D.specialtyMoved, { doctor, specialty: "Paediatrics" }));
      await page.getByRole("link", { name: T.nav.retention, exact: true }).click();
      await press(fill(R.editButton, { name }));
      await overtake(fill(R.editTitle, { name }), () => (api.retention.find((r) => r.data_class === "chat_transcript").keep_days = 30), fill(R.moved, { name, period: fill(R.days, { count: 30 }) }));
    });

    test(`admin: an account's role and turning it off and on: no branch chosen, each confirm step, a refusal, turned off${where}`, async ({ page }) => {
      if (viewport) await page.setViewportSize(viewport);
      await stubAdmin(page);
      await signInAdmin(page, "users");
      const [me, desk] = [{ email: "first.admin@example.test" }, { email: "desk@example.test" }];
      const press = (name) => page.getByRole("button", { name, exact: true }).click();
      await press(fill(T.users.toStaff, me));
      const form = page.getByRole("form", { name: fill(T.users.toStaffFormTitle, me) });
      await expect(form).toBeVisible();
      await scan(page);
      await press(T.common.save);
      await expect(form.getByLabel(T.users.fieldBranch)).toHaveAttribute("aria-invalid", "true");
      await scan(page);
      await form.getByLabel(T.users.fieldBranch).selectOption({ label: "Clinic North" });
      await press(T.common.save);
      await expect(page.getByRole("button", { name: T.users.toStaffKeep })).toBeFocused();
      await scan(page);
      await press(T.users.toStaffYes);
      await expect(page.getByRole("alert")).toHaveText(T.errors.cannot_change_self);
      await scan(page);
      await press(fill(T.users.toAdmin, desk));
      await expect(page.getByRole("button", { name: T.users.toAdminKeep })).toBeFocused();
      await scan(page);
      await press(fill(T.users.turnOff, desk));
      await expect(page.getByRole("button", { name: T.users.turnOffKeep })).toBeFocused();
      await scan(page);
      await press(T.users.turnOffYes);
      await expect(page.getByText(T.users.statusInactive)).toBeVisible();
      await scan(page);
      await press(fill(T.users.turnOn, desk));
      await expect(page.getByRole("button", { name: T.users.turnOnKeep })).toBeFocused();
      await scan(page);
    });

    test(`admin: a doctor's specialty change, none chosen, the confirm step, and one refused${where}`, async ({ page }) => {
      if (viewport) await page.setViewportSize(viewport);
      await stubAdmin(page);
      await signInAdmin(page, "doctors");
      await page.getByRole("button", { name: fill(T.doctors.showDetails, { name: "Dr. Test Rao" }) }).click();
      await page.getByRole("button", { name: fill(T.doctors.changeSpecialty, { name: "Dr. Test Rao" }) }).click();
      const form = page.getByRole("form", { name: fill(T.doctors.specialtyTitle, { name: "Dr. Test Rao" }) });
      await expect(form).toBeVisible();
      await scan(page);
      await form.getByLabel(T.doctors.fieldSpecialty).selectOption("");
      await form.getByRole("button", { name: T.common.save }).click();
      await expect(page.getByRole("alert")).toHaveText(T.doctors.specialtyFirst);
      await expect(form.getByLabel(T.doctors.fieldSpecialty)).toHaveAttribute("aria-invalid", "true");
      await scan(page);
      await form.getByLabel(T.doctors.fieldSpecialty).selectOption({ label: "Paediatrics" });
      await form.getByRole("button", { name: T.common.save }).click();
      await expect(page.getByRole("button", { name: T.doctors.specialtyKeep })).toBeFocused();
      await scan(page);
      await page.getByRole("button", { name: T.doctors.specialtyYes }).click();
      await expect(page.getByRole("alert")).toHaveText(fill(T.doctors.specialtyServices, { services: "Follow-up visit, General consultation" }));
      await scan(page);
    });
  }

  // The patient privacy pages (#172). privacy.spec.js scans them again at mobile width.
  test("privacy: notice and complaint contact (no sign-in)", async ({ page }) => {
    await page.goto("/privacy.html#/notice");
    await expect(page.getByRole("heading", { level: 1, name: "Privacy notice" })).toBeVisible();
    await scan(page);
  });

  for (const [route, heading] of [
    ["memory", "What the assistant remembers"],
    ["delete", "Delete my data"],
    ["sms", "SMS reminders"],
  ]) {
    test(`privacy: ${route}`, async ({ page }) => {
      await page.route("**/auth/otp/request", (r) => r.fulfill({ json: { status: "sent" } }));
      await page.route("**/auth/otp/verify", (r) => r.fulfill({ json: { session_token: "t" } }));
      await page.route("**/account/memory", (r) =>
        r.fulfill({ json: { facts: [{ id: 1, key: "language", value: "Hindi", category: "preference", created_at: "2026-03-01T10:00:00Z" }] } }),
      );
      await page.route("**/account/consent", (r) => r.fulfill({ json: { sms: true } }));
      await page.goto(`/privacy.html#/${route}`);
      await scan(page); // the sign-in step
      const step = page.getByRole("form", { name: "Verify your phone" });
      await step.getByLabel("Phone number").fill("+910000007790");
      await step.getByRole("button", { name: "Send code" }).click();
      await step.getByLabel("Code").fill("123456");
      await step.getByRole("button", { name: "Verify" }).click();
      await expect(page.getByRole("heading", { level: 1, name: heading })).toBeVisible();
      await scan(page);
    });
  }
});

test.describe("keyboard-only walk", () => {
  // Tab from the current element until the named button has focus; fails if it is unreachable.
  async function tabTo(page, name) {
    for (let i = 0; i < 40; i++) {
      const focused = await page.evaluate(() => {
        const el = document.activeElement;
        return el ? (el.getAttribute("aria-label") ?? el.textContent ?? "").trim() : "";
      });
      if (focused === name) return;
      await page.keyboard.press("Tab");
    }
    throw new Error(`"${name}" was not reachable with Tab`);
  }

  async function bookViaKeyboard(page) {
    await stubChat(page, [stream({ type: "text", delta: "That time is held for you." }, { type: "ui", component: HOLD_CARD }, { type: "done" })]);
    await page.goto("/chat.html");
    await expect(page.getByRole("button", { name: "I understand, start chat" })).toBeVisible();
    await tabTo(page, "I understand, start chat");
    await page.keyboard.press("Enter");
    await expect(page.getByLabel("Message")).toBeVisible();
    await tabTo(page, "Message");
    await page.keyboard.type("Book me a doctor");
    await page.keyboard.press("Enter");
    await expect(page.getByRole("button", { name: "Confirm" })).toBeVisible();
  }

  test("book, then Confirm with the keyboard", async ({ page }) => {
    await bookViaKeyboard(page);
    await page.route("**/holds/11/confirm", (route) =>
      route.fulfill({ json: { status: "confirmed", appointment_id: 5, already_confirmed: false, message: "Your appointment is booked.", label: HOLD_CARD.label, doctor_name: "Dr. Test Rao" } }),
    );
    await tabTo(page, "Confirm");
    await expect(page.getByRole("button", { name: "Confirm" })).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(page.getByText("Your appointment is booked.")).toBeVisible();
  });

  test("book, then Discard with the keyboard", async ({ page }) => {
    await bookViaKeyboard(page);
    await page.route("**/holds/11/discard", (route) => route.fulfill({ json: { id: 11, status: "released" } }));
    await tabTo(page, "Discard");
    await expect(page.getByRole("button", { name: "Discard" })).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(page.getByText(/released/i)).toBeVisible();
    await expect(page.getByRole("button", { name: "Confirm" })).toHaveCount(0);
  });
});
