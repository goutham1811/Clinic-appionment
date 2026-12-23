import { expect, test } from "@playwright/test";
import { CONTRACT, CREDENTIALS, LEAK, T, TOKEN, fill, signIn, stubAdmin } from "./admin-stub.js";

// Issue #171, PR B: Services and prices, Doctors (details, per-doctor price, unassign, edit, status)
// and Policies. The backend is stubbed with synthetic data built from the contract
// (fixtures/admin-contract.json, checked against the real backend by backend/tests/test_admin_contract.py).
// Test IDs: STF-18 (a price or per-doctor price change; the page shows the price the API saved),
// STF-19 (a policy value change, with the API's typed refusals in plain words), STF-08 and STF-16 (no
// patient data on any screen), NFR-17 (keyboard walks here; the axe scan is in a11y.spec.js). STF-20
// (audit before and after) is the backend's test_stf20_* in backend/tests/test_admin_config.py.
// Adding a service or a doctor is in admin-create.spec.js. A doctor's shift change is
// in admin-reports.spec.js and their specialty change in admin-specialty.spec.js. Not built, for want of
// a route: removing a typed policy's text once set (the API refuses an empty or null text).

const heading = (page, name, level = 1) => page.getByRole("heading", { level, name });
const status = (page) => page.getByRole("status");
const alert = (page) => page.getByRole("alert");
const card = (page, name) => page.getByRole("listitem").filter({ has: page.getByRole("heading", { name, level: 2 }) });
const offered = (page) => page.getByRole("list", { name: T.doctors.servicesTitle });
const row = (page, name) => offered(page).getByRole("listitem").filter({ has: page.getByRole("heading", { name, level: 4 }) });
const RAO = "Dr. Test Rao";

async function openDetails(page, name = RAO) {
  await card(page, name).getByRole("button", { name: fill(T.doctors.showDetails, { name }) }).click();
  await expect(card(page, name).getByRole("heading", { level: 3, name: T.doctors.servicesTitle })).toBeVisible();
}

test.describe("services and prices (STF-18)", () => {
  test("a price change sends only the price and the page shows the price the API saved", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "services");
    await expect(heading(page, T.services.title)).toBeVisible();
    const visit = card(page, "Follow-up visit");
    await expect(visit).toContainText(fill(T.services.price, { price: "300.00" }));
    await visit.getByRole("button", { name: fill(T.services.editButton, { name: "Follow-up visit" }) }).click();
    const form = page.getByRole("form", { name: fill(T.services.editTitle, { name: "Follow-up visit" }) });
    await form.getByLabel(T.services.fieldPrice).fill("325.5");
    await form.getByRole("button", { name: T.common.save }).click();
    // The API formats the money; the page shows its answer, not what was typed.
    await expect(status(page)).toHaveText(fill(T.services.updated, { name: "Follow-up visit", price: "325.50" }));
    await expect(visit).toContainText(fill(T.services.price, { price: "325.50" }));
    expect(api.bodies.at(-1)).toEqual({ method: "PATCH", path: "/admin/services/2", body: { price: "325.5" } });
  });

  test("the services list shows the API's values and each specialty by name", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "services");
    const general = card(page, "General consultation");
    await expect(general).toContainText(T.services.statusActive);
    await expect(general).toContainText(fill(T.services.type, { type: "consultation" }));
    await expect(general).toContainText(fill(T.services.length, { duration: 30, buffer: 0 }));
    await expect(card(page, "Follow-up visit")).toContainText(fill(T.services.prep, { text: "Bring earlier reports." }));
    await expect(card(page, "Night check")).toContainText(T.services.statusInactive);
    await expect(general).toContainText(fill(T.services.specialty, { name: "General medicine" }));
    await expect(card(page, "Night check")).toContainText(fill(T.services.specialty, { name: "Night care" }));
  });

  test("every field PATCH takes can be changed; an emptied preparation is sent as null", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "services");
    await card(page, "Follow-up visit").getByRole("button", { name: fill(T.services.editButton, { name: "Follow-up visit" }) }).click();
    const form = page.getByRole("form", { name: fill(T.services.editTitle, { name: "Follow-up visit" }) });
    await form.getByLabel(T.services.fieldName).fill("Review visit");
    await form.getByLabel(T.services.fieldType).fill("review");
    await form.getByLabel(T.services.fieldDuration).fill("20");
    await form.getByLabel(T.services.fieldBuffer).fill("10");
    await form.getByLabel(T.services.fieldPrep).fill("");
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toHaveText(fill(T.services.updated, { name: "Review visit", price: "300.00" }));
    expect(api.bodies.at(-1).body).toEqual({ name: "Review visit", appointment_type: "review", duration_min: 20, buffer_min: 10, prep_instructions: null });
    await expect(card(page, "Review visit")).toContainText(fill(T.services.length, { duration: 20, buffer: 10 }));
  });

  test("saving unchanged sends nothing", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "services");
    await card(page, "General consultation").getByRole("button", { name: fill(T.services.editButton, { name: "General consultation" }) }).click();
    await page.getByRole("form", { name: fill(T.services.editTitle, { name: "General consultation" }) }).getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toHaveText(T.common.nothingChanged);
    expect(api.calls.filter((c) => c.startsWith("PATCH"))).toEqual([]);
  });

  test("the API's refusals are shown in plain words and the form stays open", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "services");
    await card(page, "General consultation").getByRole("button", { name: fill(T.services.editButton, { name: "General consultation" }) }).click();
    const form = page.getByRole("form", { name: fill(T.services.editTitle, { name: "General consultation" }) });
    await form.getByLabel(T.services.fieldPrice).fill("-1");
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(alert(page)).toHaveText(T.common.priceFormat);
    await form.getByLabel(T.services.fieldPrice).fill("1.234");
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(alert(page)).toHaveText(T.common.priceFormat);
    expect(api.bodies.at(-1).body).toEqual({ price: "1.234" }); // the API decides, not the page
    await form.getByLabel(T.services.fieldPrice).fill("500.00");
    await form.getByLabel(T.services.fieldDuration).fill("1000");
    await form.getByLabel(T.services.fieldBuffer).fill("500");
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(alert(page)).toHaveText(T.errors.invalid_service);
    await form.getByLabel(T.services.fieldBuffer).fill("ten");
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(alert(page)).toHaveText(T.common.minutesFormat);
    await form.getByLabel(T.services.fieldBuffer).fill("0");
    await form.getByLabel(T.services.fieldName).fill("");
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(alert(page)).toHaveText(T.common.nameEmpty);
    await expect(form).toBeVisible();
    await expect(card(page, "General consultation")).toContainText(fill(T.services.price, { price: "500.00" }));
  });

  test("taking a service off sale needs a confirm step; putting it back on sale does not", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "services");
    const general = card(page, "General consultation");
    await general.getByRole("button", { name: fill(T.services.offSale, { name: "General consultation" }) }).click();
    expect(api.calls.filter((c) => c.startsWith("PATCH"))).toEqual([]); // one click is not enough
    await general.getByRole("button", { name: T.services.confirmYes }).click();
    await expect(status(page)).toHaveText(fill(T.services.takenOff, { name: "General consultation" }));
    await expect(general).toContainText(T.services.statusInactive);
    expect(api.bodies.at(-1).body).toEqual({ active: false });
    await general.getByRole("button", { name: fill(T.services.onSale, { name: "General consultation" }) }).click();
    await expect(status(page)).toHaveText(fill(T.services.putOn, { name: "General consultation" }));
    await expect(general).toContainText(T.services.statusActive);
    expect(api.bodies.at(-1).body).toEqual({ active: true });
  });
});

test.describe("doctors", () => {
  test("the list shows branch, specialty and shift by name, status and bio", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "doctors");
    await expect(heading(page, T.doctors.title)).toBeVisible();
    const rao = card(page, RAO);
    await expect(rao).toContainText(T.doctors.statusActive);
    await expect(rao).toContainText(fill(T.doctors.branch, { name: "Clinic North" }));
    await expect(rao).toContainText(fill(T.doctors.shift, { name: "Morning", start: "06:00", end: "14:00" }));
    await expect(rao).toContainText(fill(T.doctors.bio, { bio: "General physician." }));
    await expect(card(page, "Dr. Test Iyer")).toContainText(T.doctors.statusInactive);
    await expect(rao).toContainText(fill(T.doctors.specialty, { name: "General medicine" }));
  });

  test("details show the working days and the services with the API's prices", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "doctors");
    await openDetails(page);
    expect(api.calls).toContain("GET /admin/doctors/1");
    const days = page.getByRole("list", { name: T.doctors.daysTitle });
    const want = ["mon", "tue", "wed", "thu", "fri"].map((d) => fill(T.doctors.dayHours, { day: T.weekdays[d], start: "06:00", end: "14:00" }));
    expect(await days.getByRole("listitem").allInnerTexts()).toEqual(want);
    const general = row(page, "General consultation");
    await expect(general).toContainText(fill(T.doctors.servicePrice, { price: "500.00" }));
    await expect(general).toContainText(T.doctors.noOwnPrice);
    await expect(row(page, "Follow-up visit")).toContainText(fill(T.doctors.ownPrice, { price: "450.00" }));
    await card(page, RAO).getByRole("button", { name: fill(T.doctors.hideDetails, { name: RAO }) }).click();
    await expect(offered(page)).toHaveCount(0);
  });

  test("the overnight doctor's working days are the weekend, numbered from the contract's first weekday", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "doctors");
    await openDetails(page, "Dr. Test Iyer");
    const days = page.getByRole("list", { name: T.doctors.daysTitle });
    expect(await days.getByRole("listitem").allInnerTexts()).toEqual(["sat", "sun"].map((d) => fill(T.doctors.dayHours, { day: T.weekdays[d], start: "22:00", end: "06:00" })));
    await expect(page.getByText(T.doctors.noServices)).toBeVisible();
  });

  test("STF-18: a per-doctor price is sent and the page shows the price the API saved; clearing it sends null", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "doctors");
    await openDetails(page);
    const general = row(page, "General consultation");
    await general.getByRole("button", { name: fill(T.doctors.setPrice, { name: "General consultation" }) }).click();
    const form = page.getByRole("form", { name: fill(T.doctors.priceTitle, { name: "General consultation" }) });
    await form.getByLabel(T.doctors.fieldOwnPrice).fill("900");
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toHaveText(fill(T.doctors.priceSaved, { doctor: RAO, price: "900.00", service: "General consultation" }));
    await expect(general).toContainText(fill(T.doctors.ownPrice, { price: "900.00" }));
    expect(api.bodies.at(-1)).toEqual({ method: "PUT", path: "/admin/doctors/1/services/1", body: { price_override: "900" } });

    await general.getByRole("button", { name: fill(T.doctors.clearPrice, { name: "General consultation" }) }).click();
    await expect(status(page)).toHaveText(fill(T.doctors.priceCleared, { doctor: RAO, service: "General consultation" }));
    await expect(general).toContainText(T.doctors.noOwnPrice);
    expect(api.bodies.at(-1).body).toEqual({ price_override: null });
    await expect(general.getByRole("button", { name: fill(T.doctors.clearPrice, { name: "General consultation" }) })).toHaveCount(0);
  });

  test("a bad per-doctor price gets plain words and the form stays open", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "doctors");
    await openDetails(page);
    await row(page, "Follow-up visit").getByRole("button", { name: fill(T.doctors.setPrice, { name: "Follow-up visit" }) }).click();
    const form = page.getByRole("form", { name: fill(T.doctors.priceTitle, { name: "Follow-up visit" }) });
    await expect(form.getByLabel(T.doctors.fieldOwnPrice)).toHaveValue("450.00");
    await form.getByLabel(T.doctors.fieldOwnPrice).fill("abc");
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(alert(page)).toHaveText(T.common.priceFormat);
    await expect(form).toBeVisible();
  });

  test("unassigning a service needs a confirm step; a refusal shows only the count; then it is gone", async ({ page }) => {
    const api = await stubAdmin(page);
    api.doctorUpcoming = 2;
    await signIn(page, "doctors");
    await openDetails(page);
    const visit = row(page, "Follow-up visit");
    await visit.getByRole("button", { name: fill(T.doctors.unassign, { name: "Follow-up visit" }) }).click();
    expect(api.calls.filter((c) => c.startsWith("DELETE"))).toEqual([]);
    await visit.getByRole("button", { name: T.doctors.unassignYes }).click();
    await expect(alert(page)).toHaveText(fill(T.doctors.unassignUpcoming, { count: 2 }));
    await expect(visit).toBeVisible();
    api.doctorUpcoming = 0;
    await visit.getByRole("button", { name: fill(T.doctors.unassign, { name: "Follow-up visit" }) }).click();
    await visit.getByRole("button", { name: T.doctors.unassignYes }).click();
    await expect(status(page)).toHaveText(fill(T.doctors.unassigned, { doctor: RAO, service: "Follow-up visit" }));
    await expect(row(page, "Follow-up visit")).toHaveCount(0);
    expect(api.calls.filter((c) => c.startsWith("DELETE"))).toEqual(["DELETE /admin/doctors/1/services/2", "DELETE /admin/doctors/1/services/2"]);
  });

  test("offering another service: only services on sale and not yet offered are listed; an optional price is sent", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "doctors");
    await openDetails(page, "Dr. Test Iyer");
    const choice = page.getByLabel(T.doctors.fieldService, { exact: true });
    expect(await choice.locator("option").allInnerTexts()).toEqual([T.doctors.chooseService, "Follow-up visit", "General consultation"]);
    await page.getByRole("button", { name: T.doctors.addButton }).click();
    await expect(alert(page)).toHaveText(T.doctors.chooseFirst);
    expect(api.calls.filter((c) => c.startsWith("PUT"))).toEqual([]);
    await choice.selectOption({ label: "General consultation" });
    await page.getByLabel(T.doctors.fieldNewPrice).fill("750");
    await page.getByRole("button", { name: T.doctors.addButton }).click();
    await expect(status(page)).toHaveText(fill(T.doctors.serviceAdded, { doctor: "Dr. Test Iyer", service: "General consultation" }));
    await expect(row(page, "General consultation")).toContainText(fill(T.doctors.ownPrice, { price: "750.00" }));
    expect(api.bodies.at(-1)).toEqual({ method: "PUT", path: "/admin/doctors/2/services/1", body: { price_override: "750" } });
    await choice.selectOption({ label: "Follow-up visit" });
    await page.getByRole("button", { name: T.doctors.addButton }).click();
    await expect(row(page, "Follow-up visit")).toContainText(T.doctors.noOwnPrice);
    expect(api.bodies.at(-1).body).toEqual({ price_override: null });
    await expect(page.getByText(T.doctors.noMoreServices)).toBeVisible();
  });

  test("a service taken off sale meanwhile: the API's service_inactive is shown in plain words", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "doctors");
    await openDetails(page, "Dr. Test Iyer");
    api.services[0].active = false; // off sale since the page loaded
    await page.getByLabel(T.doctors.fieldService, { exact: true }).selectOption({ label: "General consultation" });
    await page.getByRole("button", { name: T.doctors.addButton }).click();
    await expect(alert(page)).toHaveText(T.errors.service_inactive);
  });

  test("edit the name and bio; an emptied bio is sent as null; only changed fields are sent", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "doctors");
    await card(page, RAO).getByRole("button", { name: fill(T.doctors.editButton, { name: RAO }) }).click();
    const form = page.getByRole("form", { name: fill(T.doctors.editTitle, { name: RAO }) });
    await form.getByLabel(T.doctors.fieldBio).fill("");
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toHaveText(fill(T.doctors.updated, { name: RAO }));
    expect(api.bodies.at(-1).body).toEqual({ bio: null });
    await expect(card(page, RAO)).not.toContainText(T.doctors.bio.replace("{bio}", ""));
    await card(page, RAO).getByRole("button", { name: fill(T.doctors.editButton, { name: RAO }) }).click();
    await page.getByRole("form", { name: fill(T.doctors.editTitle, { name: RAO }) }).getByLabel(T.doctors.fieldName).fill("Dr. Test Rao Jr");
    await page.getByRole("form", { name: fill(T.doctors.editTitle, { name: RAO }) }).getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toHaveText(fill(T.doctors.updated, { name: "Dr. Test Rao Jr" }));
    expect(api.bodies.at(-1).body).toEqual({ display_name: "Dr. Test Rao Jr" });
  });

  test("a refused bio or a too-long name gets the general wording, not another field's", async ({ page }) => {
    await stubAdmin(page);
    const refusals = [
      { type: "string_too_long", loc: ["body", "bio"], msg: "String should have at most 2000 characters", input: "x" },
      { type: "string_too_long", loc: ["body", "display_name"], msg: "String should have at most 200 characters", input: "x" },
    ];
    await page.route("**/admin/doctors/1", (route) =>
      route.request().method() === "PATCH" ? route.fulfill({ status: 422, json: { detail: [refusals.shift()] } }) : route.fallback(),
    );
    await signIn(page, "doctors");
    await card(page, RAO).getByRole("button", { name: fill(T.doctors.editButton, { name: RAO }) }).click();
    const form = page.getByRole("form", { name: fill(T.doctors.editTitle, { name: RAO }) });
    await form.getByLabel(T.doctors.fieldBio).fill("Family doctor.");
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(alert(page)).toHaveText(T.common.validationFallback);
    await form.getByLabel(T.doctors.fieldName).fill("Dr. Test Rao the Second");
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(alert(page)).toHaveText(T.common.validationFallback);
    expect(refusals).toEqual([]);
    await expect(form).toBeVisible();
  });

  test("deactivating a doctor needs a confirm step; a refusal shows only the count; activating does not need one", async ({ page }) => {
    const api = await stubAdmin(page);
    api.doctorUpcoming = 4;
    await signIn(page, "doctors");
    const rao = card(page, RAO);
    await rao.getByRole("button", { name: fill(T.doctors.deactivate, { name: RAO }) }).click();
    expect(api.calls.filter((c) => c.startsWith("PATCH"))).toEqual([]);
    await rao.getByRole("button", { name: T.doctors.confirmYes }).click();
    await expect(alert(page)).toHaveText(fill(T.doctors.hasUpcoming, { count: 4 }));
    await expect(rao).toContainText(T.doctors.statusActive);
    api.doctorUpcoming = 0;
    await rao.getByRole("button", { name: fill(T.doctors.deactivate, { name: RAO }) }).click();
    await rao.getByRole("button", { name: T.doctors.confirmYes }).click();
    await expect(status(page)).toHaveText(fill(T.doctors.deactivated, { name: RAO }));
    await expect(rao).toContainText(T.doctors.statusInactive);
    expect(api.bodies.at(-1).body).toEqual({ active: false });
    await rao.getByRole("button", { name: fill(T.doctors.activate, { name: RAO }) }).click();
    await expect(status(page)).toHaveText(fill(T.doctors.activated, { name: RAO }));
    expect(api.bodies.at(-1).body).toEqual({ active: true });
  });
});

test.describe("policies (STF-19)", () => {
  test("a typed value change is sent as a number; the page shows the API's saved value and version", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "policies");
    await expect(heading(page, T.policies.title)).toBeVisible();
    const window = card(page, "Booking window (days ahead)");
    await expect(window).toContainText(fill(T.policies.value, { value: 60 }));
    await expect(window).toContainText(fill(T.policies.version, { version: 1 }));
    await window.getByRole("button", { name: fill(T.policies.editButton, { name: "Booking window (days ahead)" }) }).click();
    const form = page.getByRole("form", { name: fill(T.policies.editTitle, { name: "Booking window (days ahead)" }) });
    await form.getByLabel(T.policies.fieldValue).fill("90");
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toHaveText(fill(T.policies.saved, { title: "Booking window (days ahead)", version: 2 }));
    await expect(window).toContainText(fill(T.policies.value, { value: 90 }));
    await expect(window).toContainText(fill(T.policies.version, { version: 2 }));
    expect(api.bodies.at(-1)).toEqual({ method: "PUT", path: "/admin/policies/booking_window_days", body: { value: 90 } });
  });

  test("the API's typed refusals are shown in plain words with its limits, and nothing is saved", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "policies");
    const notice = card(page, "Minimum notice (hours)");
    await notice.getByRole("button", { name: fill(T.policies.editButton, { name: "Minimum notice (hours)" }) }).click();
    const form = page.getByRole("form", { name: fill(T.policies.editTitle, { name: "Minimum notice (hours)" }) });
    const sent = [];
    for (const typed of ["-1", "2.5", "two", "10001", ""]) {
      await form.getByLabel(T.policies.fieldValue).fill(typed);
      await form.getByRole("button", { name: T.common.save }).click();
      await expect(alert(page)).toHaveText(fill(T.policies.range, { min: 0, max: 10000 }));
      sent.push(api.bodies.at(-1).body.value);
    }
    expect(sent).toEqual([-1, 2.5, "two", 10001, null]); // what was typed goes to the API, which decides
    await expect(form).toBeVisible();
    await expect(notice).toContainText(fill(T.policies.version, { version: 1 }));
  });

  test("a text policy has no value field; its text and title are sent as typed", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "policies");
    const terms = card(page, "Cancellation terms");
    await expect(terms).toContainText("Cancel any time before the appointment starts.");
    await expect(terms).not.toContainText(T.policies.value.replace("{value}", ""));
    await terms.getByRole("button", { name: fill(T.policies.editButton, { name: "Cancellation terms" }) }).click();
    const form = page.getByRole("form", { name: fill(T.policies.editTitle, { name: "Cancellation terms" }) });
    await expect(form.getByLabel(T.policies.fieldValue)).toHaveCount(0);
    await form.getByLabel(T.policies.fieldBody).fill("Cancel up to the start time.");
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toHaveText(fill(T.policies.saved, { title: "Cancellation terms", version: 3 }));
    expect(api.bodies.at(-1).body).toEqual({ body: "Cancel up to the start time." });
    await expect(terms).toContainText("Cancel up to the start time.");
  });

  test("an empty title or text is refused by the API and explained", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "policies");
    await card(page, "Cancellation terms").getByRole("button", { name: fill(T.policies.editButton, { name: "Cancellation terms" }) }).click();
    const form = page.getByRole("form", { name: fill(T.policies.editTitle, { name: "Cancellation terms" }) });
    await form.getByLabel(T.policies.fieldTitle).fill("");
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(alert(page)).toHaveText(T.policies.textEmpty);
  });

  test("a value sent to a text-only policy is worded from the contract's text-only refusal", async ({ page }) => {
    await stubAdmin(page);
    await page.route("**/admin/policies/min_notice_hours", (route) =>
      route.fulfill({ status: 422, json: { detail: { code: "invalid_policy", message: fill(CONTRACT.policyMessages.textOnly, { key: "min_notice_hours" }) } } }),
    );
    await signIn(page, "policies");
    await card(page, "Minimum notice (hours)").getByRole("button", { name: fill(T.policies.editButton, { name: "Minimum notice (hours)" }) }).click();
    const form = page.getByRole("form", { name: fill(T.policies.editTitle, { name: "Minimum notice (hours)" }) });
    await form.getByLabel(T.policies.fieldValue).fill("3");
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(alert(page)).toHaveText(T.policies.textOnly);
  });

  test("saving with nothing changed sends nothing", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "policies");
    await card(page, "Booking window (days ahead)").getByRole("button", { name: fill(T.policies.editButton, { name: "Booking window (days ahead)" }) }).click();
    await page.getByRole("form", { name: fill(T.policies.editTitle, { name: "Booking window (days ahead)" }) }).getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toHaveText(T.common.nothingChanged);
    expect(api.calls.filter((c) => c.startsWith("PUT"))).toEqual([]);
  });
});

test.describe("no patient-level data (STF-08, STF-16)", () => {
  test("Services, Doctors with details and Policies ask only admin routes and show none of the patient fields an API might add", async ({ page }) => {
    const api = await stubAdmin(page, { leak: true });
    const requested = [];
    const logged = [];
    page.on("console", (m) => logged.push(m.text()));
    page.on("pageerror", (e) => logged.push(String(e)));
    page.on("request", (r) => {
      const path = new URL(r.url()).pathname;
      if (!/\.(js|jsx|css|json|html|svg|ico|map)$/.test(path) && !path.startsWith("/@") && !path.startsWith("/src/") && !path.startsWith("/node_modules/")) requested.push(path);
    });
    await signIn(page, "services");
    const patientValues = [LEAK.patient_name, LEAK.patient_phone, LEAK.transcript, LEAK.message_body, "Monday 2 March 2026"];
    const noPatientData = async () => {
      const text = await page.locator("body").innerText();
      for (const value of patientValues) expect(text.includes(value)).toBe(false);
    };
    await expect(card(page, "General consultation")).toBeVisible();
    await noPatientData();
    await page.getByRole("link", { name: T.nav.doctors }).click();
    await openDetails(page);
    await noPatientData();
    await row(page, "General consultation").getByRole("button", { name: fill(T.doctors.setPrice, { name: "General consultation" }) }).click();
    await page.getByLabel(T.doctors.fieldOwnPrice).fill("900");
    await page.getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toContainText("900.00");
    await noPatientData();
    await page.getByRole("link", { name: T.nav.policies }).click();
    await expect(card(page, "Cancellation terms")).toBeVisible();
    await noPatientData();
    const allowed = /^\/(staff\/auth\/(login|logout)|admin\/(branches|shifts|services|doctors|policies|specialties)(\/[a-z0-9_]+(\/services\/\d+)?)?)$/;
    expect(requested.filter((p) => !allowed.test(p))).toEqual([]);
    expect(api.calls.length).toBeGreaterThan(0);
    // Nothing identifying a person and no session token in the console or a page error.
    expect(logged.some((s) => [...patientValues, TOKEN].some((v) => s.includes(v)))).toBe(false);
  });
});

// ---- one request per click, and the control says it is busy ----

test.describe("one request per click (double-click guards)", () => {
  const once = (api, call) => expect(api.calls.filter((c) => c === call)).toHaveLength(1);

  test("service Save and the off-sale confirm each send one PATCH, and are aria-disabled while it runs", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "services");
    await card(page, "Follow-up visit").getByRole("button", { name: fill(T.services.editButton, { name: "Follow-up visit" }) }).click();
    const form = page.getByRole("form", { name: fill(T.services.editTitle, { name: "Follow-up visit" }) });
    await form.getByLabel(T.services.fieldPrice).fill("310");
    api.slow = 500;
    const save = form.getByRole("button", { name: T.common.save });
    await save.dblclick();
    await expect(save).toHaveAttribute("aria-disabled", "true");
    await expect(status(page)).toHaveText(fill(T.services.updated, { name: "Follow-up visit", price: "310.00" }));
    once(api, "PATCH /admin/services/2");

    const general = card(page, "General consultation");
    await general.getByRole("button", { name: fill(T.services.offSale, { name: "General consultation" }) }).click();
    await general.getByRole("button", { name: T.services.confirmYes }).dblclick();
    await expect(status(page)).toHaveText(fill(T.services.takenOff, { name: "General consultation" }));
    once(api, "PATCH /admin/services/1");
    await general.getByRole("button", { name: fill(T.services.onSale, { name: "General consultation" }) }).dblclick();
    await expect(status(page)).toHaveText(fill(T.services.putOn, { name: "General consultation" }));
    expect(api.calls.filter((c) => c === "PATCH /admin/services/1")).toHaveLength(2);
    await expect(alert(page)).toHaveText("");
  });

  test("per-doctor price Save, clear, unassign confirm and Offer each send one request", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "doctors");
    await openDetails(page);
    api.slow = 400;
    const general = row(page, "General consultation");
    await general.getByRole("button", { name: fill(T.doctors.setPrice, { name: "General consultation" }) }).click();
    await page.getByLabel(T.doctors.fieldOwnPrice).fill("900");
    const save = page.getByRole("form", { name: fill(T.doctors.priceTitle, { name: "General consultation" }) }).getByRole("button", { name: T.common.save });
    await save.dblclick();
    await expect(save).toHaveAttribute("aria-disabled", "true");
    await expect(status(page)).toHaveText(fill(T.doctors.priceSaved, { doctor: RAO, price: "900.00", service: "General consultation" }));
    once(api, "PUT /admin/doctors/1/services/1");

    await general.getByRole("button", { name: fill(T.doctors.clearPrice, { name: "General consultation" }) }).dblclick();
    await expect(status(page)).toHaveText(fill(T.doctors.priceCleared, { doctor: RAO, service: "General consultation" }));
    expect(api.calls.filter((c) => c === "PUT /admin/doctors/1/services/1")).toHaveLength(2);

    const visit = row(page, "Follow-up visit");
    await visit.getByRole("button", { name: fill(T.doctors.unassign, { name: "Follow-up visit" }) }).click();
    await visit.getByRole("button", { name: T.doctors.unassignYes }).dblclick();
    await expect(status(page)).toHaveText(fill(T.doctors.unassigned, { doctor: RAO, service: "Follow-up visit" }));
    once(api, "DELETE /admin/doctors/1/services/2");

    await page.getByLabel(T.doctors.fieldService, { exact: true }).selectOption({ label: "Follow-up visit" });
    const add = page.getByRole("button", { name: T.doctors.addButton });
    await add.dblclick();
    await expect(status(page)).toHaveText(fill(T.doctors.serviceAdded, { doctor: RAO, service: "Follow-up visit" }));
    once(api, "PUT /admin/doctors/1/services/2");
    await expect(alert(page)).toHaveText("");
  });

  test("details hidden while a per-doctor price is saving: the page stays and the saved notice shows", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "doctors");
    await openDetails(page);
    await row(page, "General consultation").getByRole("button", { name: fill(T.doctors.setPrice, { name: "General consultation" }) }).click();
    await page.getByLabel(T.doctors.fieldOwnPrice).fill("900");
    api.slow = 800;
    await page.getByRole("form", { name: fill(T.doctors.priceTitle, { name: "General consultation" }) }).getByRole("button", { name: T.common.save }).click();
    await card(page, RAO).getByRole("button", { name: fill(T.doctors.hideDetails, { name: RAO }) }).click();
    await expect(status(page)).toHaveText(fill(T.doctors.priceSaved, { doctor: RAO, price: "900.00", service: "General consultation" }));
    await expect(heading(page, T.doctors.title)).toBeVisible();
    await expect(card(page, RAO).getByRole("button", { name: fill(T.doctors.showDetails, { name: RAO }) })).toBeVisible();
    once(api, "PUT /admin/doctors/1/services/1");
  });

  test("doctor Save, the deactivate confirm and Activate each send one PATCH", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "doctors");
    const rao = card(page, RAO);
    await rao.getByRole("button", { name: fill(T.doctors.editButton, { name: RAO }) }).click();
    await page.getByLabel(T.doctors.fieldBio).fill("Family doctor.");
    api.slow = 400;
    await page.getByRole("form", { name: fill(T.doctors.editTitle, { name: RAO }) }).getByRole("button", { name: T.common.save }).dblclick();
    await expect(status(page)).toHaveText(fill(T.doctors.updated, { name: RAO }));
    once(api, "PATCH /admin/doctors/1");
    await rao.getByRole("button", { name: fill(T.doctors.deactivate, { name: RAO }) }).click();
    await rao.getByRole("button", { name: T.doctors.confirmYes }).dblclick();
    await expect(status(page)).toHaveText(fill(T.doctors.deactivated, { name: RAO }));
    expect(api.calls.filter((c) => c === "PATCH /admin/doctors/1")).toHaveLength(2);
    await rao.getByRole("button", { name: fill(T.doctors.activate, { name: RAO }) }).dblclick();
    await expect(status(page)).toHaveText(fill(T.doctors.activated, { name: RAO }));
    expect(api.calls.filter((c) => c === "PATCH /admin/doctors/1")).toHaveLength(3);
    await expect(alert(page)).toHaveText("");
  });

  test("policy Save sends one PUT and is aria-disabled while it runs", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "policies");
    await card(page, "Booking window (days ahead)").getByRole("button", { name: fill(T.policies.editButton, { name: "Booking window (days ahead)" }) }).click();
    await page.getByLabel(T.policies.fieldValue).fill("30");
    api.slow = 500;
    const save = page.getByRole("form", { name: fill(T.policies.editTitle, { name: "Booking window (days ahead)" }) }).getByRole("button", { name: T.common.save });
    await save.dblclick();
    await expect(save).toHaveAttribute("aria-disabled", "true");
    await expect(status(page)).toHaveText(fill(T.policies.saved, { title: "Booking window (days ahead)", version: 2 }));
    once(api, "PUT /admin/policies/booking_window_days");
    await expect(alert(page)).toHaveText("");
  });
});

// ---- keyboard only (NFR-17): real key presses; each step starts where focus is ----

const focusName = (page) =>
  page.evaluate(() => {
    const el = document.activeElement;
    if (!el) return "";
    const labelled = el.getAttribute("aria-label") ?? (el.labels?.[0]?.textContent ?? "");
    return (labelled || el.textContent || "").trim();
  });
const focusIs = async (page, expected) => expect(await focusName(page)).toBe(expected);
const tab = async (page, expected, key = "Tab") => {
  await page.keyboard.press(key);
  await focusIs(page, expected);
};

// The doctors list is in name order: Dr. Test Iyer (inactive) comes first.
const pastIyer = async (page) => {
  const name = "Dr. Test Iyer";
  await tab(page, T.doctors.add); // Add doctor comes before the list
  for (const label of [T.doctors.editButton, T.doctors.showDetails, T.doctors.activate]) await tab(page, fill(label, { name }));
};

test.describe("keyboard only (NFR-17)", () => {
  test("services: edit, save, take off sale with a confirm step: focus is sensible at every stop", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "services");
    await expect(heading(page, T.services.title)).toBeFocused();
    await expect(card(page, "Night check")).toBeVisible(); // the list has loaded
    const general = { edit: fill(T.services.editButton, { name: "General consultation" }), off: fill(T.services.offSale, { name: "General consultation" }) };
    await tab(page, T.services.add); // Add service comes before the list
    await tab(page, fill(T.services.editButton, { name: "Follow-up visit" })); // the list is in name order
    await tab(page, fill(T.services.offSale, { name: "Follow-up visit" }));
    await tab(page, general.edit);
    await tab(page, general.off);
    await tab(page, general.edit, "Shift+Tab");
    await page.keyboard.press("Enter");
    await focusIs(page, T.services.fieldName); // the form opens on its first field
    for (const label of [T.services.fieldType, T.services.fieldDuration, T.services.fieldBuffer, T.services.fieldPrice]) await tab(page, label);
    await page.keyboard.press("ControlOrMeta+a");
    await page.keyboard.type("520");
    await tab(page, T.services.fieldPrep);
    await tab(page, T.common.save);
    await tab(page, T.common.cancel);
    await page.keyboard.press("Enter"); // cancel: back to the Edit button that opened the form
    await focusIs(page, general.edit);
    await page.keyboard.press("Enter");
    for (const label of [T.services.fieldType, T.services.fieldDuration, T.services.fieldBuffer, T.services.fieldPrice]) await tab(page, label);
    await page.keyboard.press("ControlOrMeta+a");
    await page.keyboard.type("520");
    await tab(page, T.services.fieldPrep);
    await tab(page, T.common.save);
    await page.keyboard.press("Enter");
    await expect(status(page)).toHaveText(fill(T.services.updated, { name: "General consultation", price: "520.00" }));
    await expect(heading(page, "General consultation", 2)).toBeFocused(); // Save is gone: the service's heading
    await tab(page, general.edit);
    await tab(page, general.off);
    await page.keyboard.press("Enter"); // the confirm step opens on the safe choice
    await focusIs(page, T.services.confirmKeep);
    await tab(page, T.services.confirmYes);
    await page.keyboard.press("Escape");
    await focusIs(page, general.off);
    await page.keyboard.press("Enter");
    await focusIs(page, T.services.confirmKeep);
    await page.keyboard.press("Enter"); // keep: back to the button that opened the step
    await focusIs(page, general.off);
    await page.keyboard.press("Enter");
    await tab(page, T.services.confirmYes);
    await page.keyboard.press("Enter");
    await expect(status(page)).toHaveText(fill(T.services.takenOff, { name: "General consultation" }));
    await expect(heading(page, "General consultation", 2)).toBeFocused();
    await tab(page, general.edit);
    await tab(page, fill(T.services.onSale, { name: "General consultation" }));
    await page.keyboard.press("Enter");
    await expect(status(page)).toHaveText(fill(T.services.putOn, { name: "General consultation" }));
    await expect(heading(page, "General consultation", 2)).toBeFocused(); // the button was replaced
    await tab(page, general.edit);
  });

  test("doctors: details, set and clear a price, unassign with a confirm step, offer a service: focus is sensible at every stop", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "doctors");
    await expect(heading(page, T.doctors.title)).toBeFocused();
    await expect(card(page, RAO)).toBeVisible(); // the list has loaded
    const rao = { edit: fill(T.doctors.editButton, { name: RAO }), show: fill(T.doctors.showDetails, { name: RAO }), hide: fill(T.doctors.hideDetails, { name: RAO }), off: fill(T.doctors.deactivate, { name: RAO }) };
    await pastIyer(page);
    await tab(page, rao.edit);
    await tab(page, rao.show);
    await page.keyboard.press("Enter");
    await expect(heading(page, T.doctors.servicesTitle, 3)).toBeVisible();
    await focusIs(page, rao.hide); // the same button, now to hide them
    await tab(page, rao.off);
    await tab(page, fill(T.doctors.changeShift, { name: RAO }));
    await tab(page, fill(T.doctors.changeSpecialty, { name: RAO }));
    const general = { set: fill(T.doctors.setPrice, { name: "General consultation" }), unassign: fill(T.doctors.unassign, { name: "General consultation" }) };
    // The services are in name order: Follow-up visit (with its own price) comes first.
    for (const label of [T.doctors.setPrice, T.doctors.clearPrice, T.doctors.unassign]) await tab(page, fill(label, { name: "Follow-up visit" }));
    await tab(page, general.set);
    await tab(page, general.unassign);
    await tab(page, general.set, "Shift+Tab");
    await page.keyboard.press("Enter");
    await focusIs(page, T.doctors.fieldOwnPrice);
    await page.keyboard.type("900");
    await tab(page, T.common.save);
    await page.keyboard.press("Enter");
    await expect(status(page)).toHaveText(fill(T.doctors.priceSaved, { doctor: RAO, price: "900.00", service: "General consultation" }));
    await expect(heading(page, "General consultation", 4)).toBeFocused(); // the form is gone: the service's heading
    await tab(page, general.set);
    const clear = fill(T.doctors.clearPrice, { name: "General consultation" });
    await tab(page, clear);
    await page.keyboard.press("Enter");
    await expect(status(page)).toHaveText(fill(T.doctors.priceCleared, { doctor: RAO, service: "General consultation" }));
    await expect(heading(page, "General consultation", 4)).toBeFocused(); // Clear is gone
    await tab(page, general.set);
    await tab(page, general.unassign);
    await page.keyboard.press("Enter");
    await focusIs(page, T.doctors.unassignKeep); // never the destructive button first
    await tab(page, T.doctors.unassignYes);
    await page.keyboard.press("Escape");
    await focusIs(page, general.unassign);
    await page.keyboard.press("Enter");
    await tab(page, T.doctors.unassignYes);
    await page.keyboard.press("Enter");
    await expect(status(page)).toHaveText(fill(T.doctors.unassigned, { doctor: RAO, service: "General consultation" }));
    await expect(heading(page, T.doctors.servicesTitle, 3)).toBeFocused(); // the row is gone: its list's heading
    await tab(page, fill(T.doctors.setPrice, { name: "Follow-up visit" }));
    await tab(page, fill(T.doctors.clearPrice, { name: "Follow-up visit" }));
    await tab(page, fill(T.doctors.unassign, { name: "Follow-up visit" }));
    await tab(page, T.doctors.fieldService);
    await page.keyboard.press("ArrowDown"); // the first service on offer
    await tab(page, T.doctors.fieldNewPrice);
    await tab(page, T.doctors.addButton);
    await page.keyboard.press("Enter");
    await expect(status(page)).toHaveText(fill(T.doctors.serviceAdded, { doctor: RAO, service: "General consultation" }));
    await expect(heading(page, "General consultation", 4)).toBeFocused(); // the new row
    await tab(page, general.set);
  });

  test("doctors: edit and the deactivate confirm step", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "doctors");
    const rao = { edit: fill(T.doctors.editButton, { name: RAO }), show: fill(T.doctors.showDetails, { name: RAO }), off: fill(T.doctors.deactivate, { name: RAO }), on: fill(T.doctors.activate, { name: RAO }) };
    await expect(heading(page, T.doctors.title)).toBeFocused();
    await expect(card(page, RAO)).toBeVisible(); // the list has loaded
    await pastIyer(page);
    await tab(page, rao.edit);
    await page.keyboard.press("Enter");
    await focusIs(page, T.doctors.fieldName);
    await tab(page, T.doctors.fieldBio);
    await page.keyboard.type(" Sees adults.");
    await tab(page, T.common.save);
    await page.keyboard.press("Enter");
    await expect(status(page)).toHaveText(fill(T.doctors.updated, { name: RAO }));
    await expect(heading(page, RAO, 2)).toBeFocused();
    await tab(page, rao.edit);
    await tab(page, rao.show);
    await tab(page, rao.off);
    await page.keyboard.press("Enter");
    await focusIs(page, T.doctors.confirmKeep);
    await page.keyboard.press("Enter");
    await focusIs(page, rao.off);
    await page.keyboard.press("Enter");
    await tab(page, T.doctors.confirmYes);
    await page.keyboard.press("Enter");
    await expect(status(page)).toHaveText(fill(T.doctors.deactivated, { name: RAO }));
    await expect(heading(page, RAO, 2)).toBeFocused();
    await tab(page, rao.edit);
    await tab(page, rao.show);
    await tab(page, rao.on);
  });

  test("policies: edit a value by keyboard; cancel returns to Edit; save lands on the policy", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "policies");
    await expect(heading(page, T.policies.title)).toBeFocused();
    await expect(card(page, "Cancellation terms")).toBeVisible(); // the list has loaded
    const edit = fill(T.policies.editButton, { name: "Booking window (days ahead)" });
    await tab(page, edit);
    await page.keyboard.press("Enter");
    await focusIs(page, T.policies.fieldTitle);
    await tab(page, T.policies.fieldValue);
    await tab(page, T.policies.fieldBodyOptional);
    await tab(page, T.common.save);
    await tab(page, T.common.cancel);
    await page.keyboard.press("Enter");
    await focusIs(page, edit);
    await page.keyboard.press("Enter");
    await tab(page, T.policies.fieldValue);
    await page.keyboard.press("ControlOrMeta+a");
    await page.keyboard.type("0");
    await tab(page, T.policies.fieldBodyOptional);
    await tab(page, T.common.save);
    await page.keyboard.press("Enter");
    await expect(alert(page)).toHaveText(fill(T.policies.range, { min: 1, max: 10000 }));
    await focusIs(page, T.common.save); // a refusal leaves focus where it was
    await tab(page, T.policies.fieldBodyOptional, "Shift+Tab");
    await tab(page, T.policies.fieldValue, "Shift+Tab");
    await page.keyboard.press("ControlOrMeta+a");
    await page.keyboard.type("45");
    await tab(page, T.policies.fieldBodyOptional);
    await tab(page, T.common.save);
    await page.keyboard.press("Enter");
    await expect(status(page)).toHaveText(fill(T.policies.saved, { title: "Booking window (days ahead)", version: 2 }));
    await expect(heading(page, "Booking window (days ahead)", 2)).toBeFocused();
    await tab(page, edit);
  });

  test("the new pages are in the navigation, reachable by Tab, and open with Enter on their heading", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page);
    await page.getByRole("link", { name: T.nav.shifts }).focus();
    for (const id of ["services", "doctors", "policies", "retention", "users", "alerts", "reports", "monitoring", "audit"]) {
      await tab(page, T.nav[id]);
      await page.keyboard.press("Enter");
      await expect(heading(page, T[id].title)).toBeFocused();
      await page.getByRole("link", { name: T.nav[id] }).focus();
    }
    await tab(page, T.site.signOut);
  });
});

test.describe("mobile width", () => {
  test.use({ viewport: { width: 360, height: 640 } });
  test("nothing scrolls sideways on Services, Doctors with details and a price form, or Policies with a form", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "services");
    const overflow = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    await card(page, "Follow-up visit").getByRole("button", { name: fill(T.services.editButton, { name: "Follow-up visit" }) }).click();
    expect(await overflow()).toBeLessThanOrEqual(0);
    await page.getByRole("link", { name: T.nav.doctors }).click();
    await openDetails(page);
    await row(page, "General consultation").getByRole("button", { name: fill(T.doctors.setPrice, { name: "General consultation" }) }).click();
    expect(await overflow()).toBeLessThanOrEqual(0);
    await page.getByRole("link", { name: T.nav.policies }).click();
    await card(page, "Cancellation terms").getByRole("button", { name: fill(T.policies.editButton, { name: "Cancellation terms" }) }).click();
    expect(await overflow()).toBeLessThanOrEqual(0);
  });
});

// ---- every word on screen comes from admin-text.json or from the API ----

const textLeaves = (node) => (typeof node === "string" ? [node] : Object.entries(node).filter(([k]) => !k.startsWith("_")).flatMap(([, v]) => textLeaves(v)));
const WORDING = textLeaves(T).map((t) => new RegExp(`^${t.trim().replace(/[.*+?^$()|[\]\\]/g, "\\$&").replace(/\{\w+\}/g, ".+?")}$`, "s"));
const values = (row) => Object.values(row).flatMap((v) => (v && typeof v === "object" ? (Array.isArray(v) ? v.flatMap(values) : values(v)) : [v]));
const dataStrings = (api) => new Set([...api.branches, ...api.shifts, ...api.services, ...api.doctors, ...api.policies].flatMap(values).filter((v) => v !== null).map(String));

const onScreen = (page) =>
  page.evaluate(() => {
    const found = [];
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      const el = n.parentElement;
      if (el && !["SCRIPT", "STYLE", "TEXTAREA"].includes(el.tagName) && n.textContent.trim()) found.push(n.textContent.trim());
    }
    for (const el of document.body.querySelectorAll("[aria-label],[title],[placeholder],[alt],[aria-description]"))
      for (const attr of ["aria-label", "title", "placeholder", "alt", "aria-description"]) if (el.getAttribute(attr)) found.push(el.getAttribute(attr).trim());
    return found;
  });

const strangers = async (page, api) => {
  const data = dataStrings(api);
  return (await onScreen(page)).filter((t) => !WORDING.some((re) => re.test(t)) && !data.has(t));
};

test.describe("wording in one file", () => {
  test("every new screen and state shows only the wording file's text or the API's data", async ({ page }) => {
    const api = await stubAdmin(page);
    api.doctorUpcoming = 2;
    const seen = [];
    const check = async (where) => seen.push(...(await strangers(page, api)).map((t) => `${where}: ${t}`));
    await signIn(page, "services");
    await expect(card(page, "General consultation")).toBeVisible();
    await check("services list");
    await card(page, "General consultation").getByRole("button", { name: fill(T.services.offSale, { name: "General consultation" }) }).click();
    await check("off-sale confirm");
    await page.getByRole("button", { name: T.services.confirmKeep }).click();
    await card(page, "Follow-up visit").getByRole("button", { name: fill(T.services.editButton, { name: "Follow-up visit" }) }).click();
    await page.getByLabel(T.services.fieldPrice).fill("-1");
    await page.getByRole("button", { name: T.common.save }).click();
    await expect(alert(page)).toHaveText(T.common.priceFormat);
    await check("service form with an error");
    await page.getByLabel(T.services.fieldPrice).fill("310");
    await page.getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toContainText("310.00");
    await check("service saved");

    await page.getByRole("link", { name: T.nav.doctors }).click();
    await expect(card(page, RAO)).toBeVisible();
    await check("doctors list");
    await openDetails(page);
    await check("doctor details");
    await row(page, "General consultation").getByRole("button", { name: fill(T.doctors.setPrice, { name: "General consultation" }) }).click();
    await check("price form");
    await page.getByLabel(T.doctors.fieldOwnPrice).fill("900");
    await page.getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toContainText("900.00");
    await check("price saved");
    await row(page, "Follow-up visit").getByRole("button", { name: fill(T.doctors.unassign, { name: "Follow-up visit" }) }).click();
    await check("unassign confirm");
    await page.getByRole("button", { name: T.doctors.unassignYes }).click();
    await expect(alert(page)).toContainText("2");
    await check("unassign refused");
    await card(page, RAO).getByRole("button", { name: fill(T.doctors.editButton, { name: RAO }) }).click();
    await check("doctor form");
    await page.getByRole("button", { name: T.common.cancel }).click();
    await card(page, RAO).getByRole("button", { name: fill(T.doctors.deactivate, { name: RAO }) }).click();
    await check("deactivate confirm");
    await openDetails(page, "Dr. Test Iyer");
    await check("details with no services");

    await page.getByRole("link", { name: T.nav.policies }).click();
    await expect(card(page, "Cancellation terms")).toBeVisible();
    await check("policies list");
    await card(page, "Booking window (days ahead)").getByRole("button", { name: fill(T.policies.editButton, { name: "Booking window (days ahead)" }) }).click();
    await page.getByLabel(T.policies.fieldValue).fill("0");
    await page.getByRole("button", { name: T.common.save }).click();
    await expect(alert(page)).toHaveText(fill(T.policies.range, { min: 1, max: 10000 }));
    await check("policy form with an error");
    await page.getByLabel(T.policies.fieldValue).fill("61");
    await page.getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toContainText("2");
    await check("policy saved");
    expect(seen).toEqual([]);
  });

  test("the empty lists and a details load failure use the file's wording", async ({ page }) => {
    const api = await stubAdmin(page);
    api.services.length = 0;
    await signIn(page, "services");
    await expect(page.getByText(T.common.empty)).toBeVisible();
    expect(await strangers(page, api)).toEqual([]);
    await page.route("**/admin/doctors/1", (route) => route.fulfill({ status: 500, json: {} }));
    await page.getByRole("link", { name: T.nav.doctors }).click();
    await card(page, RAO).getByRole("button", { name: fill(T.doctors.showDetails, { name: RAO }) }).click();
    await expect(card(page, RAO).getByText(T.common.loadFailed)).toBeVisible();
    expect(await strangers(page, api)).toEqual([]);
    api.policies.length = 0;
    await page.getByRole("link", { name: T.nav.policies }).click();
    await expect(page.getByText(T.common.empty)).toBeVisible();
    expect(await strangers(page, api)).toEqual([]);
  });

  test("the check can fail: a word that is in neither the file nor the data is reported", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "doctors");
    await expect(card(page, RAO)).toBeVisible();
    await page.evaluate(() => {
      const p = document.createElement("p");
      p.textContent = "Specialty id 1";
      document.querySelector("main").append(p);
    });
    expect(await strangers(page, api)).toEqual(["Specialty id 1"]);
  });
});

// ---- the stub and the page agree with the contract ----

test.describe("the stub's answers are the contract's shapes", () => {
  const sorted = (list) => [...list].sort();
  test("every service, doctor, details, override, unassign and policy answer has exactly the contract's fields", async ({ page }) => {
    await stubAdmin(page);
    const reads = []; // every body is read before the checks below, however late it arrives
    page.on("response", (r) => {
      const path = new URL(r.url()).pathname;
      if (/^\/admin\/(services|doctors|policies)/.test(path) && r.ok()) reads.push(r.json().then((json) => ({ method: r.request().method(), path, json })));
    });
    await signIn(page, "services");
    await card(page, "Follow-up visit").getByRole("button", { name: fill(T.services.editButton, { name: "Follow-up visit" }) }).click();
    await page.getByLabel(T.services.fieldPrice).fill("310");
    await page.getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toContainText("310.00");
    await page.getByRole("link", { name: T.nav.doctors }).click();
    await openDetails(page);
    await row(page, "General consultation").getByRole("button", { name: fill(T.doctors.setPrice, { name: "General consultation" }) }).click();
    await page.getByLabel(T.doctors.fieldOwnPrice).fill("900");
    await page.getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toContainText("900.00");
    await row(page, "Follow-up visit").getByRole("button", { name: fill(T.doctors.unassign, { name: "Follow-up visit" }) }).click();
    await page.getByRole("button", { name: T.doctors.unassignYes }).click();
    await expect(row(page, "Follow-up visit")).toHaveCount(0);
    await page.getByRole("link", { name: T.nav.policies }).click();
    await card(page, "Booking window (days ahead)").getByRole("button", { name: fill(T.policies.editButton, { name: "Booking window (days ahead)" }) }).click();
    await page.getByLabel(T.policies.fieldValue).fill("61");
    await page.getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toContainText("2");

    const answers = await Promise.all(reads);
    const find = (method, re) => answers.filter((a) => a.method === method && re.test(a.path)).map((a) => a.json);
    const shape = (rows, name) => {
      expect(rows.length).toBeGreaterThan(0);
      for (const r of rows) expect(sorted(Object.keys(r))).toEqual(sorted(CONTRACT[name]));
    };
    shape(find("GET", /^\/admin\/services$/).flatMap((j) => j.services), "serviceFields");
    shape(find("PATCH", /^\/admin\/services\/\d+$/), "serviceFields");
    shape(find("GET", /^\/admin\/doctors$/).flatMap((j) => j.doctors), "doctorFields");
    const details = find("GET", /^\/admin\/doctors\/\d+$/);
    shape(details, "doctorDetailFields");
    shape(details.flatMap((d) => d.working_hours), "workingHourFields");
    shape(details.flatMap((d) => d.services), "doctorServiceFields");
    shape(find("PUT", /^\/admin\/doctors\/\d+\/services\/\d+$/), "overrideFields");
    shape(find("DELETE", /^\/admin\/doctors\/\d+\/services\/\d+$/), "unassignFields");
    shape(find("GET", /^\/admin\/policies$/).flatMap((j) => j.policies), "policyFields");
    shape(find("PUT", /^\/admin\/policies\/\w+$/), "policyFields");
    const money = new RegExp(CONTRACT.money);
    for (const price of [...find("GET", /^\/admin\/services$/).flatMap((j) => j.services.map((s) => s.price)), ...details.flatMap((d) => d.services.flatMap((s) => [s.price, s.price_override]))].filter((p) => p !== null))
      expect(price).toMatch(money);
  });
});

// ---- independent review of PR B: notices, session end, focus targets and late answers ----

// Signs in again on the sign-in screen the page is showing, without reloading it.
async function signInAgain(page) {
  await page.getByLabel(T.login.email).fill(CREDENTIALS.email);
  await page.getByLabel(T.login.password).fill(CREDENTIALS.password);
  await page.getByLabel(T.login.code).fill(CREDENTIALS.code);
  await page.getByRole("button", { name: T.login.submit }).click();
}

test.describe("notices and session end", () => {
  test("an Offer with no service chosen after a saved change shows only the new error, not the old saved notice", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "doctors");
    await openDetails(page, "Dr. Test Iyer");
    await page.getByLabel(T.doctors.fieldService, { exact: true }).selectOption({ label: "General consultation" });
    await page.getByRole("button", { name: T.doctors.addButton }).click();
    await expect(status(page)).toHaveText(fill(T.doctors.serviceAdded, { doctor: "Dr. Test Iyer", service: "General consultation" }));
    await page.getByRole("button", { name: T.doctors.addButton }).click();
    await expect(alert(page)).toHaveText(T.doctors.chooseFirst);
    await expect(status(page)).toHaveText("");
  });

  for (const [route, open, form, save] of [
    ["services", (page) => card(page, "Follow-up visit").getByRole("button", { name: fill(T.services.editButton, { name: "Follow-up visit" }) }).click(), fill(T.services.editTitle, { name: "Follow-up visit" }), async (form) => form.getByLabel(T.services.fieldPrice).fill("310")],
    ["branches", (page) => card(page, "Clinic South").getByRole("button", { name: fill(T.branches.editButton, { name: "Clinic South" }) }).click(), fill(T.branches.editTitle, { name: "Clinic South" }), async (form) => form.getByLabel(T.branches.fieldName).fill("Clinic South 2")],
  ]) {
    test(`a session that ends during a save on ${route} leaves no stale alert after signing in again`, async ({ page }) => {
      const api = await stubAdmin(page);
      await signIn(page, route);
      await open(page);
      const edit = page.getByRole("form", { name: form });
      await save(edit);
      api.expire = true;
      await edit.getByRole("button", { name: T.common.save }).click();
      await expect(heading(page, T.login.title)).toBeFocused();
      await expect(alert(page)).toHaveText(T.session.expired);
      api.expire = false;
      await signInAgain(page);
      await expect(heading(page, T[route].title)).toBeVisible();
      await expect(alert(page)).toHaveText("");
      await expect(status(page)).toHaveText("");
    });
  }
});

test.describe("focus targets and late answers in doctor details", () => {
  test("details hidden during an in-flight price save and opened again: focus stays on the toggle", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "doctors");
    await openDetails(page);
    await row(page, "General consultation").getByRole("button", { name: fill(T.doctors.setPrice, { name: "General consultation" }) }).click();
    await page.getByLabel(T.doctors.fieldOwnPrice).fill("900");
    api.slow = 800;
    await page.getByRole("form", { name: fill(T.doctors.priceTitle, { name: "General consultation" }) }).getByRole("button", { name: T.common.save }).click();
    await card(page, RAO).getByRole("button", { name: fill(T.doctors.hideDetails, { name: RAO }) }).focus();
    await page.keyboard.press("Enter"); // hide while the save is in flight
    await expect(status(page)).toHaveText(fill(T.doctors.priceSaved, { doctor: RAO, price: "900.00", service: "General consultation" }));
    api.slow = 0;
    await focusIs(page, fill(T.doctors.showDetails, { name: RAO }));
    await page.keyboard.press("Enter"); // open them again
    await expect(row(page, "General consultation")).toBeVisible();
    await focusIs(page, fill(T.doctors.hideDetails, { name: RAO })); // not pulled to the service's heading
  });

  test("details hidden and opened again before the first answer: a late, older answer does not replace the newer one", async ({ page }) => {
    const api = await stubAdmin(page);
    let asked = 0;
    let olderAnswered = false;
    await page.route("**/admin/doctors/1", async (route) => {
      if (route.request().method() !== "GET") return route.fallback();
      asked += 1;
      if (asked > 1) return route.fallback();
      await new Promise((resolve) => setTimeout(resolve, 1200));
      const doctor = api.doctors.find((d) => d.id === 1);
      await route.fulfill({ json: { ...doctor, working_hours: [], services: [] } }); // an older state
      olderAnswered = true;
    });
    await signIn(page, "doctors");
    const toggle = (name) => card(page, RAO).getByRole("button", { name: fill(name, { name: RAO }) });
    await toggle(T.doctors.showDetails).click();
    await toggle(T.doctors.hideDetails).click();
    await toggle(T.doctors.showDetails).click();
    await expect(row(page, "General consultation")).toBeVisible();
    await expect.poll(() => olderAnswered, { timeout: 5000 }).toBe(true);
    await page.waitForTimeout(200); // let the older answer reach the page
    await expect(row(page, "General consultation")).toBeVisible();
    await expect(page.getByText(T.doctors.noDays)).toHaveCount(0);
  });

  test("keyboard Cancel on the per-doctor price form and the doctor form returns to the button that opened it", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "doctors");
    await openDetails(page);
    const set = fill(T.doctors.setPrice, { name: "General consultation" });
    await row(page, "General consultation").getByRole("button", { name: set }).focus();
    await page.keyboard.press("Enter");
    await focusIs(page, T.doctors.fieldOwnPrice);
    await tab(page, T.common.save);
    await tab(page, T.common.cancel);
    await page.keyboard.press("Enter");
    await focusIs(page, set);
    await tab(page, fill(T.doctors.unassign, { name: "General consultation" }));

    const edit = fill(T.doctors.editButton, { name: RAO });
    await card(page, RAO).getByRole("button", { name: edit }).focus();
    await page.keyboard.press("Enter");
    await focusIs(page, T.doctors.fieldName);
    await tab(page, T.doctors.fieldBio);
    await tab(page, T.common.save);
    await tab(page, T.common.cancel);
    await page.keyboard.press("Enter");
    await focusIs(page, edit);
    await tab(page, fill(T.doctors.hideDetails, { name: RAO }));
  });
});
