import { expect, test } from "@playwright/test";
import { CONTRACT, CREDENTIALS, LEAK, T, TOKEN, fill, signIn, stubAdmin } from "./admin-stub.js";

// Issue #171, after PR B: Add service (Services and prices) and Add doctor (Doctors), now that
// GET /admin/specialties lists the specialties (issue #180, merged in #183). The backend is stubbed with synthetic data built
// from the contract (fixtures/admin-contract.json, checked against the real backend by
// backend/tests/test_admin_contract.py). NFR-17: real key presses; the axe scan of every new state is
// in a11y.spec.js. STF-08 and STF-16: no patient data on any screen. Not built here: a screen to change
// a doctor's shift (issue #181; its route was merged in #184), changing a doctor's specialty (issue
// #185), the audit view (issue #174) and retention (issue #175).

const heading = (page, name, level = 1) => page.getByRole("heading", { level, name });
const status = (page) => page.getByRole("status");
const alert = (page) => page.getByRole("alert");
const card = (page, name) => page.getByRole("listitem").filter({ has: page.getByRole("heading", { name, level: 2 }) });
const serviceForm = (page) => page.getByRole("form", { name: T.services.addTitle });
const doctorForm = (page) => page.getByRole("form", { name: T.doctors.newTitle });
const focused = (page) => page.evaluate(() => document.activeElement?.getAttribute("data-field") ?? document.activeElement?.tagName);
const optionTexts = (select) => select.locator("option").allTextContents();
const tooLong = (field, max) => fill(T.create.tooLong, { field: T.create.fields[field], max });

async function openAddService(page) {
  await page.getByRole("button", { name: T.services.add }).click();
  await expect(serviceForm(page)).toBeVisible();
  return serviceForm(page);
}

async function fillService(form, { name = "Child check-up", specialty = "Paediatrics", type = "consultation", duration = "20", buffer = "5", price = "650.5", prep = "" } = {}) {
  await form.getByLabel(T.services.fieldName).fill(name);
  if (specialty) await form.getByLabel(T.services.fieldSpecialty).selectOption({ label: specialty });
  await form.getByLabel(T.services.fieldType).fill(type);
  await form.getByLabel(T.services.fieldDuration).fill(duration);
  await form.getByLabel(T.services.fieldBuffer).fill(buffer);
  await form.getByLabel(T.services.fieldPrice).fill(price);
  await form.getByLabel(T.services.fieldPrep).fill(prep);
}

async function openAddDoctor(page) {
  await page.getByRole("button", { name: T.doctors.add }).click();
  await expect(doctorForm(page)).toBeVisible();
  return doctorForm(page);
}

async function fillDoctor(form, { name = "Dr. Test Menon", branch = "Clinic South", specialty = "Paediatrics", shift = "Overnight, 22:00 to 06:00", bio = "Sees children at night." } = {}) {
  await form.getByLabel(T.doctors.fieldName).fill(name);
  if (branch) await form.getByLabel(T.doctors.fieldBranch).selectOption({ label: branch });
  if (specialty) await form.getByLabel(T.doctors.fieldSpecialty).selectOption({ label: specialty });
  if (shift) await form.getByLabel(T.doctors.fieldShift).selectOption({ label: shift });
  await form.getByLabel(T.doctors.fieldBio).fill(bio);
}

// ---- Add service ----

test.describe("add a service", () => {
  test("the specialty is chosen by name from the API's list; the new service shows what the API saved", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "services");
    const form = await openAddService(page);
    await expect(form.getByLabel(T.services.fieldName)).toBeFocused(); // the form opens on its first field
    const specialty = form.getByLabel(T.services.fieldSpecialty);
    expect(await optionTexts(specialty)).toEqual([T.services.chooseSpecialty, "General medicine", "Night care", "Paediatrics"]);
    await expect(form.getByRole("spinbutton")).toHaveCount(0); // no raw id box
    await fillService(form);
    await form.getByRole("button", { name: T.common.save }).click();
    // The API formats the money; the page shows its answer, not what was typed.
    await expect(status(page)).toHaveText(fill(T.services.created, { name: "Child check-up", price: "650.50" }));
    const created = card(page, "Child check-up");
    await expect(created).toContainText(T.services.statusActive);
    await expect(created).toContainText(fill(T.services.specialty, { name: "Paediatrics" }));
    await expect(created).toContainText(fill(T.services.price, { price: "650.50" }));
    await expect(created).toContainText(fill(T.services.type, { type: "consultation" }));
    await expect(created).toContainText(fill(T.services.length, { duration: 20, buffer: 5 }));
    await expect(heading(page, "Child check-up", 2)).toBeFocused();
    await expect(serviceForm(page)).toHaveCount(0);
    const sent = api.bodies.at(-1);
    expect(sent.method).toBe("POST");
    expect(sent.path).toBe("/admin/services");
    expect(sent.body).toEqual({ name: "Child check-up", specialty_id: 3, appointment_type: "consultation", duration_min: 20, buffer_min: 5, price: "650.5", prep_instructions: null });
    // The list is in the API's name order: the new service sits between the others.
    await expect(page.getByRole("list", { name: T.services.listLabel }).getByRole("heading", { level: 2 })).toHaveText(["Child check-up", "Follow-up visit", "General consultation", "Night check"]);
  });

  test("the existing services show their specialty by name", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "services");
    await expect(card(page, "General consultation")).toContainText(fill(T.services.specialty, { name: "General medicine" }));
    await expect(card(page, "Night check")).toContainText(fill(T.services.specialty, { name: "Night care" }));
  });

  test("the API's refusals are shown in plain words with its limits, focus goes to the field, and nothing is added", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "services");
    const form = await openAddService(page);
    const save = form.getByRole("button", { name: T.common.save });
    await fillService(form, { specialty: null });
    await save.click();
    await expect(alert(page)).toHaveText(T.services.specialtyFirst);
    expect(await focused(page)).toBe("specialty_id");
    await expect(form.getByLabel(T.services.fieldSpecialty)).toHaveAttribute("aria-invalid", "true");
    expect(api.calls.filter((c) => c === "POST /admin/services")).toHaveLength(0); // nothing was sent

    const cases = [
      [{ name: "x".repeat(CONTRACT.limits.name.max_length + 1) }, tooLong("name", 200), "name"],
      [{ name: "   " }, fill(T.create.empty, { field: T.create.fields.name }), "name"],
      [{ type: "x".repeat(CONTRACT.limits.appointment_type.max_length + 1) }, tooLong("appointment_type", 50), "appointment_type"],
      [{ duration: "0" }, fill(T.create.moreThan, { field: T.create.fields.duration_min, min: 0 }), "duration_min"],
      [{ duration: "1441" }, fill(T.create.atMost, { field: T.create.fields.duration_min, max: 1440 }), "duration_min"],
      [{ duration: "ten" }, T.common.minutesFormat, "duration_min"],
      [{ buffer: "1441" }, fill(T.create.atMost, { field: T.create.fields.buffer_min, max: 1440 }), "buffer_min"],
      [{ price: "1.234" }, T.common.priceFormat, "price"],
      [{ prep: "x".repeat(CONTRACT.limits.prep_instructions.max_length + 1) }, tooLong("prep_instructions", 2000), "prep_instructions"],
    ];
    for (const [typed, words, field] of cases) {
      await fillService(form, typed);
      await save.click();
      await expect(alert(page)).toHaveText(words);
      expect(await focused(page)).toBe(field);
    }
    // A refusal with no field (the length of a day) leaves focus on Save, where it was.
    await fillService(form, { duration: "1000", buffer: "500" });
    await save.click();
    await expect(alert(page)).toHaveText(T.errors.invalid_service);
    await expect(save).toBeFocused();
    await expect(form.getByLabel(T.services.fieldDuration)).not.toHaveAttribute("aria-invalid", "true");
    await expect(form).toBeVisible();
    expect(api.services).toHaveLength(3);
  });

  test("a specialty removed meanwhile: the API's not_found is shown in plain words", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "services");
    const form = await openAddService(page);
    await fillService(form);
    api.specialties.splice(2, 1);
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(alert(page)).toHaveText(T.create.missing);
    await expect(form.getByRole("button", { name: T.common.save })).toBeFocused();
  });

  test("Save sends one POST on a double-click and is aria-disabled while it runs", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "services");
    const form = await openAddService(page);
    await fillService(form);
    api.slow = 500;
    const save = form.getByRole("button", { name: T.common.save });
    await save.dblclick();
    await expect(save).toHaveAttribute("aria-disabled", "true");
    await expect(status(page)).toHaveText(fill(T.services.created, { name: "Child check-up", price: "650.50" }));
    expect(api.calls.filter((c) => c === "POST /admin/services")).toHaveLength(1);
    expect(api.services.filter((s) => s.name === "Child check-up")).toHaveLength(1);
  });

  test("Cancel does nothing while a save runs: the form stays, then the new row is announced and focused", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "services");
    const form = await openAddService(page);
    await fillService(form);
    const cancel = form.getByRole("button", { name: T.common.cancel });
    api.slow = 1500;
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(cancel).toHaveAttribute("aria-disabled", "true");
    await page.keyboard.press("Tab");
    await expect(cancel).toBeFocused();
    await page.keyboard.press("Enter");
    await cancel.click({ force: true }); // Playwright will not click an aria-disabled button unforced
    await expect(form).toBeVisible();
    await expect(page.getByRole("button", { name: T.services.add, exact: true })).toHaveCount(0);
    await expect(status(page)).toHaveText(fill(T.services.created, { name: "Child check-up", price: "650.50" }));
    await expect(heading(page, "Child check-up", 2)).toBeFocused();
    await expect(card(page, "Child check-up")).toHaveCount(1);
    await expect(form).toHaveCount(0);
    expect(api.calls.filter((c) => c === "POST /admin/services")).toHaveLength(1);
  });

  test("no Add button until the services and specialties have loaded; a failed load shows none", async ({ page }) => {
    await stubAdmin(page);
    await page.route("**/admin/specialties", (route) => route.fulfill({ status: 500, json: {} }));
    await signIn(page, "services");
    await expect(page.getByText(T.common.loadFailed)).toBeVisible();
    await expect(page.getByRole("button", { name: T.services.add })).toHaveCount(0);
  });
});

// ---- Add doctor ----

test.describe("add a doctor", () => {
  test("the page intro agrees with the form: the days are chosen when adding, the hours come from the shift", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "doctors");
    const intro = page.getByText(T.doctors.intro, { exact: true });
    await expect(intro).toBeVisible();
    await expect(intro).toContainText(/choose the working days when you add a doctor/i);
    await expect(intro).toContainText(/hours on each day come from the shift/i);
    await expect(intro).not.toContainText(/working days come from/i);
    const form = await openAddDoctor(page);
    await expect(form.getByRole("group", { name: T.doctors.daysLegend }).getByRole("checkbox")).toHaveCount(7);
  });

  test("branch, specialty and shift are chosen by name; days and services are optional choices; the new doctor shows what the API saved", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "doctors");
    const form = await openAddDoctor(page);
    await expect(form.getByLabel(T.doctors.fieldName)).toBeFocused();
    // Every branch, the inactive one too: a new branch needs a doctor before it can go live.
    expect(await optionTexts(form.getByLabel(T.doctors.fieldBranch))).toEqual([T.doctors.chooseBranch, "Clinic North", "Clinic South"]);
    expect(await optionTexts(form.getByLabel(T.doctors.fieldSpecialty))).toEqual([T.doctors.chooseSpecialty, "General medicine", "Night care", "Paediatrics"]);
    expect(await optionTexts(form.getByLabel(T.doctors.fieldShift))).toEqual([T.doctors.chooseShift, "Morning, 06:00 to 14:00", "Overnight, 22:00 to 06:00"]);
    // Working days start as every day (the API's default); only services on sale are offered.
    const days = form.getByRole("group", { name: T.doctors.daysLegend });
    for (const day of Object.values(T.weekdays)) await expect(days.getByLabel(day, { exact: true })).toBeChecked();
    const offer = form.getByRole("group", { name: T.doctors.servicesLegend });
    await expect(offer.getByRole("checkbox")).toHaveCount(2);
    await expect(offer.getByLabel("Night check")).toHaveCount(0);
    await expect(form.getByRole("spinbutton")).toHaveCount(0); // no raw id box

    await fillDoctor(form);
    for (const day of ["mon", "tue", "wed", "thu", "fri"]) await days.getByLabel(T.weekdays[day], { exact: true }).uncheck();
    await offer.getByLabel("General consultation").check();
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toHaveText(fill(T.doctors.created, { name: "Dr. Test Menon" }));
    await expect(heading(page, "Dr. Test Menon", 2)).toBeFocused();
    const sent = api.bodies.at(-1);
    expect(sent.path).toBe("/admin/doctors");
    expect(sent.body).toEqual({ display_name: "Dr. Test Menon", branch_id: 2, specialty_id: 3, shift_id: 2, bio: "Sees children at night.", weekdays: [5, 6], service_ids: [1] });
    const menon = card(page, "Dr. Test Menon");
    await expect(menon).toContainText(T.doctors.statusActive);
    await expect(menon).toContainText(fill(T.doctors.branch, { name: "Clinic South" }));
    await expect(menon).toContainText(fill(T.doctors.specialty, { name: "Paediatrics" }));
    await expect(menon).toContainText(fill(T.doctors.shift, { name: "Overnight", start: "22:00", end: "06:00" }));
    await expect(menon).toContainText(fill(T.doctors.bio, { bio: "Sees children at night." }));
    // Its details are the API's: the shift's hours on the chosen days and the chosen service.
    await menon.getByRole("button", { name: fill(T.doctors.showDetails, { name: "Dr. Test Menon" }) }).click();
    const days2 = menon.getByRole("list", { name: T.doctors.daysTitle }).getByRole("listitem");
    await expect(days2).toHaveText([fill(T.doctors.dayHours, { day: T.weekdays.sat, start: "22:00", end: "06:00" }), fill(T.doctors.dayHours, { day: T.weekdays.sun, start: "22:00", end: "06:00" })]);
    await expect(menon.getByRole("list", { name: T.doctors.servicesTitle })).toContainText("General consultation");
    await expect(menon.getByRole("list", { name: T.doctors.servicesTitle })).toContainText(fill(T.doctors.servicePrice, { price: "500.00" }));
    expect(api.calls).toContain(`GET /admin/doctors/${api.doctors.at(-1).id}`);
    // The details' offer form keeps its own name; with Add doctor open too, each form is named apart.
    await expect(menon.getByRole("form", { name: T.doctors.addTitle })).toBeVisible();
    await expect(menon.getByRole("heading", { level: 4, name: T.doctors.addTitle })).toBeVisible();
    await page.getByRole("button", { name: T.doctors.add }).click();
    await expect(page.getByRole("form", { name: T.doctors.newTitle, exact: true })).toHaveCount(1);
    await expect(page.getByRole("form", { name: T.doctors.addTitle, exact: true })).toHaveCount(1);
  });

  test("an emptied bio and no services are sent as the API's empty values", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "doctors");
    const form = await openAddDoctor(page);
    await fillDoctor(form, { bio: "  " });
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toHaveText(fill(T.doctors.created, { name: "Dr. Test Menon" }));
    expect(api.bodies.at(-1).body).toEqual({ display_name: "Dr. Test Menon", branch_id: 2, specialty_id: 3, shift_id: 2, bio: null, weekdays: [0, 1, 2, 3, 4, 5, 6], service_ids: [] });
    await expect(card(page, "Dr. Test Menon")).not.toContainText(fill(T.doctors.bio, { bio: "" }).trim());
  });

  test("choices left empty and the API's refusals are shown in plain words; focus goes to the first invalid control", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "doctors");
    const form = await openAddDoctor(page);
    const save = form.getByRole("button", { name: T.common.save });
    await fillDoctor(form, { branch: null, specialty: null, shift: null });
    await save.click();
    await expect(alert(page)).toHaveText(T.doctors.branchFirst); // the first empty choice in the form's order
    expect(await focused(page)).toBe("branch_id");
    await form.getByLabel(T.doctors.fieldBranch).selectOption({ label: "Clinic North" });
    await save.click();
    await expect(alert(page)).toHaveText(T.doctors.specialtyFirst);
    expect(await focused(page)).toBe("specialty_id");
    await form.getByLabel(T.doctors.fieldSpecialty).selectOption({ label: "General medicine" });
    await save.click();
    await expect(alert(page)).toHaveText(T.doctors.shiftFirst);
    expect(await focused(page)).toBe("shift_id");
    await form.getByLabel(T.doctors.fieldShift).selectOption({ label: "Morning, 06:00 to 14:00" });
    const days = form.getByRole("group", { name: T.doctors.daysLegend });
    for (const day of Object.values(T.weekdays)) await days.getByLabel(day, { exact: true }).uncheck();
    await save.click();
    await expect(alert(page)).toHaveText(T.doctors.daysFirst);
    expect(await focused(page)).toBe("weekdays");
    expect(api.calls.filter((c) => c === "POST /admin/doctors")).toHaveLength(0);
    await days.getByLabel(T.weekdays.mon, { exact: true }).check();

    await form.getByLabel(T.doctors.fieldName).fill("x".repeat(CONTRACT.limits.display_name.max_length + 1));
    await save.click();
    await expect(alert(page)).toHaveText(tooLong("display_name", 200));
    expect(await focused(page)).toBe("display_name");
    await expect(form.getByLabel(T.doctors.fieldName)).toHaveAttribute("aria-invalid", "true");
    await form.getByLabel(T.doctors.fieldName).fill("");
    await save.click();
    await expect(alert(page)).toHaveText(fill(T.create.empty, { field: T.create.fields.display_name }));
    await form.getByLabel(T.doctors.fieldName).fill("Dr. Test Menon");
    await form.getByLabel(T.doctors.fieldBio).fill("x".repeat(CONTRACT.limits.bio.max_length + 1));
    await save.click();
    await expect(alert(page)).toHaveText(tooLong("bio", 2000));
    expect(await focused(page)).toBe("bio");
    await expect(form.getByLabel(T.doctors.fieldName)).not.toHaveAttribute("aria-invalid", "true");
    await expect(form).toBeVisible();
    expect(api.doctors).toHaveLength(2);
  });

  test("a shift removed or a service taken off sale meanwhile: the API's refusal in plain words, focus on Save", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "doctors");
    const form = await openAddDoctor(page);
    await fillDoctor(form);
    await form.getByRole("group", { name: T.doctors.servicesLegend }).getByLabel("General consultation").check();
    api.services.find((s) => s.id === 1).active = false;
    const save = form.getByRole("button", { name: T.common.save });
    await save.click();
    await expect(alert(page)).toHaveText(T.errors.service_inactive);
    await expect(save).toBeFocused();
    api.services.find((s) => s.id === 1).active = true;
    api.shifts.splice(1, 1);
    await save.click();
    await expect(alert(page)).toHaveText(T.create.missing);
    await expect(save).toBeFocused();
    expect(api.doctors).toHaveLength(2);
  });

  test("Save sends one POST on a double-click and is aria-disabled while it runs", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "doctors");
    const form = await openAddDoctor(page);
    await fillDoctor(form);
    api.slow = 500;
    const save = form.getByRole("button", { name: T.common.save });
    await save.dblclick();
    await expect(save).toHaveAttribute("aria-disabled", "true");
    await expect(status(page)).toHaveText(fill(T.doctors.created, { name: "Dr. Test Menon" }));
    expect(api.calls.filter((c) => c === "POST /admin/doctors")).toHaveLength(1);
    expect(api.doctors.filter((d) => d.display_name === "Dr. Test Menon")).toHaveLength(1);
  });

  test("Cancel does nothing while a save runs: the form stays, then the new row is announced and focused", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "doctors");
    const form = await openAddDoctor(page);
    await fillDoctor(form);
    const cancel = form.getByRole("button", { name: T.common.cancel });
    api.slow = 1500;
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(cancel).toHaveAttribute("aria-disabled", "true");
    await page.keyboard.press("Tab");
    await expect(cancel).toBeFocused();
    await page.keyboard.press("Enter");
    await cancel.click({ force: true }); // Playwright will not click an aria-disabled button unforced
    await expect(form).toBeVisible();
    await expect(page.getByRole("button", { name: T.doctors.add, exact: true })).toHaveCount(0);
    await expect(status(page)).toHaveText(fill(T.doctors.created, { name: "Dr. Test Menon" }));
    await expect(heading(page, "Dr. Test Menon", 2)).toBeFocused();
    await expect(card(page, "Dr. Test Menon")).toHaveCount(1);
    await expect(form).toHaveCount(0);
    expect(api.calls.filter((c) => c === "POST /admin/doctors")).toHaveLength(1);
  });

  test("the doctors list shows each doctor's specialty by name, and no control to change a shift", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "doctors");
    await expect(card(page, "Dr. Test Rao")).toContainText(fill(T.doctors.specialty, { name: "General medicine" }));
    await expect(card(page, "Dr. Test Iyer")).toContainText(fill(T.doctors.specialty, { name: "Night care" }));
    await expect(page.getByRole("button", { name: /shift/i })).toHaveCount(0);
    await card(page, "Dr. Test Rao").getByRole("button", { name: fill(T.doctors.editButton, { name: "Dr. Test Rao" }) }).click();
    await expect(page.getByLabel(/shift/i)).toHaveCount(0);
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
const typeOver = async (page, text) => {
  await page.keyboard.press("ControlOrMeta+a");
  await page.keyboard.type(text);
};

test.describe("keyboard only (NFR-17)", () => {
  test("add a service: open, Cancel, open again, a refusal, then save; focus is sensible at every stop", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "services");
    await expect(heading(page, T.services.title)).toBeFocused();
    await expect(card(page, "Night check")).toBeVisible();
    await tab(page, T.services.add);
    await page.keyboard.press("Enter");
    await focusIs(page, T.services.fieldName);
    for (const label of [T.services.fieldSpecialty, T.services.fieldType, T.services.fieldDuration, T.services.fieldBuffer, T.services.fieldPrice, T.services.fieldPrep, T.common.save, T.common.cancel]) await tab(page, label);
    await page.keyboard.press("Enter"); // Cancel: back to the button that opened the form
    await focusIs(page, T.services.add);
    await expect(serviceForm(page)).toHaveCount(0);
    await page.keyboard.press("Enter");
    await focusIs(page, T.services.fieldName);
    await page.keyboard.type("Child check-up");
    await tab(page, T.services.fieldSpecialty);
    await tab(page, T.services.fieldType);
    await page.keyboard.type("consultation");
    await tab(page, T.services.fieldDuration);
    await page.keyboard.type("20");
    await tab(page, T.services.fieldBuffer);
    await tab(page, T.services.fieldPrice);
    await page.keyboard.type("650");
    await tab(page, T.services.fieldPrep);
    await tab(page, T.common.save);
    await page.keyboard.press("Enter"); // no specialty chosen: focus goes to it
    await expect(alert(page)).toHaveText(T.services.specialtyFirst);
    await focusIs(page, T.services.fieldSpecialty);
    await page.keyboard.press("ArrowDown"); // the first specialty, by keyboard
    await expect(serviceForm(page).getByLabel(T.services.fieldSpecialty)).toHaveValue("1");
    await tab(page, T.services.fieldType);
    await tab(page, T.services.fieldDuration);
    await typeOver(page, "1441");
    for (const label of [T.services.fieldBuffer, T.services.fieldPrice, T.services.fieldPrep, T.common.save]) await tab(page, label);
    await page.keyboard.press("Enter");
    await expect(alert(page)).toHaveText(fill(T.create.atMost, { field: T.create.fields.duration_min, max: 1440 }));
    await focusIs(page, T.services.fieldDuration);
    await typeOver(page, "20");
    for (const label of [T.services.fieldBuffer, T.services.fieldPrice, T.services.fieldPrep, T.common.save]) await tab(page, label);
    await page.keyboard.press("Enter");
    await expect(status(page)).toHaveText(fill(T.services.created, { name: "Child check-up", price: "650.00" }));
    await expect(heading(page, "Child check-up", 2)).toBeFocused();
    expect(api.bodies.at(-1).body.specialty_id).toBe(1);
    // Tab goes on from the new service, not from the top of the page.
    await tab(page, fill(T.services.editButton, { name: "Child check-up" }));
    await tab(page, fill(T.services.offSale, { name: "Child check-up" }));
  });

  test("add a doctor: open, Cancel, open again, choose by keyboard, save; Tab goes on from the new doctor", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "doctors");
    await expect(heading(page, T.doctors.title)).toBeFocused();
    await expect(card(page, "Dr. Test Rao")).toBeVisible();
    await tab(page, T.doctors.add);
    await page.keyboard.press("Enter");
    await focusIs(page, T.doctors.fieldName);
    const order = [T.doctors.fieldBranch, T.doctors.fieldSpecialty, T.doctors.fieldShift, ...Object.values(T.weekdays), "Follow-up visit", "General consultation", T.doctors.fieldBio, T.common.save, T.common.cancel];
    for (const label of order) await tab(page, label);
    await page.keyboard.press("Enter"); // Cancel
    await focusIs(page, T.doctors.add);
    await expect(doctorForm(page)).toHaveCount(0);
    await page.keyboard.press("Enter");
    await focusIs(page, T.doctors.fieldName);
    await page.keyboard.type("Dr. Test Menon");
    await tab(page, T.doctors.fieldBranch);
    await page.keyboard.press("ArrowDown"); // Clinic North
    await tab(page, T.doctors.fieldSpecialty);
    await page.keyboard.press("ArrowDown"); // General medicine
    await tab(page, T.doctors.fieldShift);
    await page.keyboard.press("ArrowDown"); // Morning
    await tab(page, T.weekdays.mon);
    await tab(page, T.weekdays.tue);
    await page.keyboard.press("Space"); // not on Tuesdays
    for (const day of ["wed", "thu", "fri", "sat", "sun"]) await tab(page, T.weekdays[day]);
    await tab(page, "Follow-up visit"); // services on sale, in the API's name order
    await tab(page, "General consultation");
    await page.keyboard.press("Space");
    for (const label of [T.doctors.fieldBio, T.common.save]) await tab(page, label);
    await page.keyboard.press("Enter");
    await expect(status(page)).toHaveText(fill(T.doctors.created, { name: "Dr. Test Menon" }));
    await expect(heading(page, "Dr. Test Menon", 2)).toBeFocused();
    expect(api.bodies.at(-1).body).toEqual({ display_name: "Dr. Test Menon", branch_id: 1, specialty_id: 1, shift_id: 1, bio: null, weekdays: [0, 2, 3, 4, 5, 6], service_ids: [1] });
    await tab(page, fill(T.doctors.editButton, { name: "Dr. Test Menon" }));
    await tab(page, fill(T.doctors.showDetails, { name: "Dr. Test Menon" }));
    await page.keyboard.press("Enter");
    await expect(card(page, "Dr. Test Menon").getByRole("list", { name: T.doctors.servicesTitle })).toContainText("General consultation");
  });

  test("a refused doctor by keyboard: focus goes to the first empty choice, then to the field the API names", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "doctors");
    await expect(card(page, "Dr. Test Rao")).toBeVisible();
    await tab(page, T.doctors.add);
    await page.keyboard.press("Enter");
    await page.keyboard.type("x".repeat(201));
    await tab(page, T.doctors.fieldBranch);
    await page.keyboard.press("ArrowDown");
    await tab(page, T.doctors.fieldSpecialty);
    for (const label of [T.doctors.fieldShift, ...Object.values(T.weekdays), "Follow-up visit", "General consultation", T.doctors.fieldBio, T.common.save]) await tab(page, label);
    await page.keyboard.press("Enter");
    await expect(alert(page)).toHaveText(T.doctors.specialtyFirst);
    await focusIs(page, T.doctors.fieldSpecialty);
    await page.keyboard.press("ArrowDown");
    await tab(page, T.doctors.fieldShift);
    await page.keyboard.press("ArrowDown");
    for (const label of [...Object.values(T.weekdays), "Follow-up visit", "General consultation", T.doctors.fieldBio, T.common.save]) await tab(page, label);
    await page.keyboard.press("Enter");
    await expect(alert(page)).toHaveText(tooLong("display_name", 200));
    await focusIs(page, T.doctors.fieldName);
    await tab(page, T.doctors.fieldBranch); // Tab goes on from the field, not from the top
  });
});

// ---- no patient-level data (STF-08, STF-16) ----

test.describe("no patient-level data (STF-08, STF-16)", () => {
  test("the add forms, their lists and the new rows ask only admin routes and show none of the patient fields an API might add", async ({ page }) => {
    const api = await stubAdmin(page, { leak: true });
    const requested = [];
    const logged = [];
    page.on("console", (m) => logged.push(m.text()));
    page.on("pageerror", (e) => logged.push(String(e)));
    page.on("request", (r) => {
      const path = new URL(r.url()).pathname;
      if (!/\.(js|jsx|css|json|html|svg|ico|map)$/.test(path) && !path.startsWith("/@") && !path.startsWith("/src/") && !path.startsWith("/node_modules/")) requested.push(path);
    });
    const patientValues = [LEAK.patient_name, LEAK.patient_phone, LEAK.transcript, LEAK.message_body, "Monday 2 March 2026"];
    const noPatientData = async () => {
      const text = await page.locator("body").innerText();
      for (const value of patientValues) expect(text.includes(value)).toBe(false);
      const options = await page.locator("option").allTextContents();
      for (const value of patientValues) expect(options.some((o) => o.includes(value))).toBe(false);
    };
    await signIn(page, "services");
    const form = await openAddService(page);
    await noPatientData();
    await fillService(form);
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toContainText("650.50");
    await noPatientData();
    await page.getByRole("link", { name: T.nav.doctors }).click();
    const doctor = await openAddDoctor(page);
    await noPatientData();
    await fillDoctor(doctor);
    await doctor.getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toHaveText(fill(T.doctors.created, { name: "Dr. Test Menon" }));
    await noPatientData();
    await card(page, "Dr. Test Menon").getByRole("button", { name: fill(T.doctors.showDetails, { name: "Dr. Test Menon" }) }).click();
    await expect(card(page, "Dr. Test Menon").getByText(T.doctors.noServices)).toBeVisible();
    await noPatientData();
    const allowed = /^\/(staff\/auth\/(login|logout)|admin\/(branches|shifts|services|doctors|policies|specialties)(\/[a-z0-9_]+(\/services\/\d+)?)?)$/;
    expect(requested.filter((p) => !allowed.test(p))).toEqual([]);
    expect(api.calls).toContain("GET /admin/specialties");
    expect(logged.some((s) => [...patientValues, TOKEN].some((v) => s.includes(v)))).toBe(false);
  });
});

// ---- every word on screen comes from admin-text.json or from the API ----

const textLeaves = (node) => (typeof node === "string" ? [node] : Object.entries(node).filter(([k]) => !k.startsWith("_")).flatMap(([, v]) => textLeaves(v)));
const WORDING = textLeaves(T).map((t) => new RegExp(`^${t.trim().replace(/[.*+?^$()|[\]\\]/g, "\\$&").replace(/\{\w+\}/g, ".+?")}$`, "s"));
const values = (row) => Object.values(row).flatMap((v) => (v && typeof v === "object" ? (Array.isArray(v) ? v.flatMap(values) : values(v)) : [v]));
const dataStrings = (api) => new Set([...api.branches, ...api.shifts, ...api.services, ...api.doctors, ...api.policies, ...api.specialties].flatMap(values).filter((v) => v !== null).map(String));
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
  test("the add forms, their errors and the new rows show only the wording file's text or the API's data", async ({ page }) => {
    const api = await stubAdmin(page);
    const seen = [];
    const check = async (where) => seen.push(...(await strangers(page, api)).map((t) => `${where}: ${t}`));
    await signIn(page, "services");
    const form = await openAddService(page);
    await check("empty service form");
    await fillService(form, { specialty: null });
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(alert(page)).toHaveText(T.services.specialtyFirst);
    await check("service form, no specialty");
    await fillService(form, { name: "x".repeat(201) });
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(alert(page)).toHaveText(tooLong("name", 200));
    await check("service form, too long");
    await fillService(form);
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toContainText("650.50");
    await check("service added");

    await page.getByRole("link", { name: T.nav.doctors }).click();
    const doctor = await openAddDoctor(page);
    await check("empty doctor form");
    await fillDoctor(doctor, { branch: null });
    await doctor.getByRole("button", { name: T.common.save }).click();
    await expect(alert(page)).toHaveText(T.doctors.branchFirst);
    await check("doctor form, no branch");
    await fillDoctor(doctor);
    for (const day of Object.values(T.weekdays)) await doctor.getByRole("group", { name: T.doctors.daysLegend }).getByLabel(day, { exact: true }).uncheck();
    await doctor.getByRole("button", { name: T.common.save }).click();
    await expect(alert(page)).toHaveText(T.doctors.daysFirst);
    await check("doctor form, no days");
    await doctor.getByRole("group", { name: T.doctors.daysLegend }).getByLabel(T.weekdays.sun, { exact: true }).check();
    await doctor.getByLabel(T.doctors.fieldBio).fill("x".repeat(2001));
    await doctor.getByRole("button", { name: T.common.save }).click();
    await expect(alert(page)).toHaveText(tooLong("bio", 2000));
    await check("doctor form, too long");
    await doctor.getByLabel(T.doctors.fieldBio).fill("");
    await doctor.getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toHaveText(fill(T.doctors.created, { name: "Dr. Test Menon" }));
    await check("doctor added");
    await card(page, "Dr. Test Menon").getByRole("button", { name: fill(T.doctors.showDetails, { name: "Dr. Test Menon" }) }).click();
    await expect(card(page, "Dr. Test Menon").getByText(T.doctors.noServices)).toBeVisible();
    await check("new doctor's details");
    expect(seen).toEqual([]);
  });

  test("a doctor form with no service on sale says so in the file's words", async ({ page }) => {
    const api = await stubAdmin(page);
    for (const s of api.services) s.active = false;
    await signIn(page, "doctors");
    const form = await openAddDoctor(page);
    await expect(form.getByText(T.doctors.noServicesOnSale)).toBeVisible();
    expect(await strangers(page, api)).toEqual([]);
  });

  test("the check can fail: a word in an add form that is in neither the file nor the data is reported", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "doctors");
    await openAddDoctor(page);
    await page.evaluate(() => {
      const option = document.createElement("option");
      option.textContent = "Specialty id 3";
      document.querySelector("form select").append(option);
    });
    expect(await strangers(page, api)).toEqual(["Specialty id 3"]);
  });
});

// ---- the stub and the page agree with the contract ----

test.describe("the stub's answers are the contract's shapes", () => {
  const sorted = (list) => [...list].sort();
  test("the specialties list and the created service and doctor have exactly the contract's fields", async ({ page }) => {
    await stubAdmin(page);
    // Each answer's body is read as it arrives; the reads are awaited before the check, so an answer
    // whose body is still being read when the page shows its notice is not missed.
    const reads = [];
    page.on("response", (r) => {
      const path = new URL(r.url()).pathname;
      if (/^\/admin\/(services|doctors|specialties)$/.test(path) && r.ok()) reads.push(r.json().then((json) => ({ method: r.request().method(), path, json })));
    });
    await signIn(page, "services");
    const form = await openAddService(page);
    await fillService(form);
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toContainText("650.50");
    await page.getByRole("link", { name: T.nav.doctors }).click();
    const doctor = await openAddDoctor(page);
    await fillDoctor(doctor);
    await doctor.getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toHaveText(fill(T.doctors.created, { name: "Dr. Test Menon" }));
    const answers = await Promise.all(reads);
    const find = (method, path) => answers.filter((a) => a.method === method && a.path === path).map((a) => a.json);
    const shape = (rows, name) => {
      expect(rows.length).toBeGreaterThan(0);
      for (const r of rows) expect(sorted(Object.keys(r))).toEqual(sorted(CONTRACT[name]));
    };
    shape(find("GET", "/admin/specialties").flatMap((j) => j.specialties), "specialtyFields");
    shape(find("POST", "/admin/services"), "serviceFields");
    shape(find("POST", "/admin/doctors"), "doctorFields");
    for (const row of [...find("POST", "/admin/services"), ...find("POST", "/admin/doctors")]) expect(row.active).toBe(CONTRACT.createdActive);
    expect(find("POST", "/admin/services")[0].price).toMatch(new RegExp(CONTRACT.money));
  });
});

// ---- session end and late answers ----

async function signInAgain(page) {
  await page.getByLabel(T.login.email).fill(CREDENTIALS.email);
  await page.getByLabel(T.login.password).fill(CREDENTIALS.password);
  await page.getByLabel(T.login.code).fill(CREDENTIALS.code);
  await page.getByRole("button", { name: T.login.submit }).click();
}

test.describe("notices and session end", () => {
  for (const [route, open, fillIn] of [
    ["services", openAddService, fillService],
    ["doctors", openAddDoctor, fillDoctor],
  ]) {
    test(`a session that ends during an add on ${route} leaves no stale alert after signing in again`, async ({ page }) => {
      const api = await stubAdmin(page);
      await signIn(page, route);
      const form = await open(page);
      await fillIn(form);
      api.expire = true;
      await form.getByRole("button", { name: T.common.save }).click();
      await expect(heading(page, T.login.title)).toBeFocused();
      await expect(alert(page)).toHaveText(T.session.expired);
      api.expire = false;
      await signInAgain(page);
      await expect(heading(page, T[route].title)).toBeVisible();
      await expect(alert(page)).toHaveText("");
      await expect(status(page)).toHaveText("");
    });
  }

  test("a saved notice is cleared by the next refusal, and the refusal by the next save", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "services");
    let form = await openAddService(page);
    await fillService(form);
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toContainText("650.50");
    form = await openAddService(page);
    await fillService(form, { name: "Second", specialty: null });
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(alert(page)).toHaveText(T.services.specialtyFirst);
    await expect(status(page)).toHaveText("");
    await fillService(form, { name: "Second" });
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toHaveText(fill(T.services.created, { name: "Second", price: "650.50" }));
    await expect(alert(page)).toHaveText("");
  });

  test("leaving the page while an add is answered late: the next visit shows the API's list, not a stale one", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "services");
    const form = await openAddService(page);
    await fillService(form);
    api.slow = 600;
    await form.getByRole("button", { name: T.common.save }).click();
    await page.getByRole("link", { name: T.nav.doctors }).click();
    await expect(heading(page, T.doctors.title)).toBeVisible();
    api.slow = 0;
    await expect.poll(() => api.services.length).toBe(4);
    await page.getByRole("link", { name: T.nav.services }).click();
    await expect(card(page, "Child check-up")).toHaveCount(1);
    await expect(heading(page, T.services.title)).toBeFocused(); // a late answer does not pull focus
  });

  for (const [route, open, fillIn, path, next] of [
    ["services", openAddService, fillService, "/admin/services", "doctors"],
    ["doctors", openAddDoctor, fillDoctor, "/admin/doctors", "services"],
  ]) {
    test(`an add on ${route} answered after the admin went to ${next} announces nothing on ${next}`, async ({ page }) => {
      const api = await stubAdmin(page);
      await signIn(page, route);
      const form = await open(page);
      await fillIn(form);
      api.slow = 600;
      const answered = page.waitForResponse((r) => r.request().method() === "POST" && new URL(r.url()).pathname === path);
      await form.getByRole("button", { name: T.common.save }).click();
      await page.getByRole("link", { name: T.nav[next] }).click();
      await expect(heading(page, T[next].title)).toBeFocused();
      api.slow = 0;
      await answered;
      // Let the page take the answer in: the next frame and a turn of its event loop.
      await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => setTimeout(resolve, 0))));
      await expect(status(page)).toHaveText("");
      await expect(alert(page)).toHaveText("");
      await expect(heading(page, T[next].title)).toBeFocused();
    });
  }
});

test.describe("mobile width", () => {
  test.use({ viewport: { width: 360, height: 640 } });
  test("nothing scrolls sideways with either add form open, with an error, or after adding", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "services");
    const overflow = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    const form = await openAddService(page);
    expect(await overflow()).toBeLessThanOrEqual(0);
    await fillService(form, { specialty: null });
    await form.getByRole("button", { name: T.common.save }).click();
    await expect(alert(page)).toHaveText(T.services.specialtyFirst);
    expect(await overflow()).toBeLessThanOrEqual(0);
    await page.getByRole("link", { name: T.nav.doctors }).click();
    const doctor = await openAddDoctor(page);
    expect(await overflow()).toBeLessThanOrEqual(0);
    await fillDoctor(doctor);
    await doctor.getByRole("button", { name: T.common.save }).click();
    await expect(status(page)).toHaveText(fill(T.doctors.created, { name: "Dr. Test Menon" }));
    expect(await overflow()).toBeLessThanOrEqual(0);
  });
});
