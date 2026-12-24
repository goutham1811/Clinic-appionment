import { expect, test } from "@playwright/test";
import { T, fill, signIn, strangers, stubAdmin } from "./admin-stub.js";

// A save from an inline form that finishes late (#203): it closes and clears only the very form it came
// from, not another one and not the same one opened again, and takes focus only if focus is still in that
// form or nowhere. Real clicks and real keys; the API is stubbed from the contract fixture.
const D = T.doctors;
const RAO = "Dr. Test Rao";
const IYER = "Dr. Test Iyer";
const GENERAL = "General consultation";
const FOLLOW_UP = "Follow-up visit";
const READ_RAO = "GET /admin/doctors/1";
const PATCH_IYER = "PATCH /admin/doctors/2";
const PUT_FOLLOW_UP = "PUT /admin/doctors/1/services/2";

const status = (page) => page.getByRole("status");
const alert = (page) => page.getByRole("alert");
const button = (scope, name) => scope.getByRole("button", { name, exact: true });
const heading = (page, name, level) => page.getByRole("heading", { name, level, exact: true });
const calls = (api, call) => api.calls.filter((c) => c === call).length;
const lastBody = (api) => api.bodies.at(-1).body;
const tab = async (page, expected) => {
  await page.keyboard.press("Tab");
  await expect(expected).toBeFocused();
};

// Holds `call` before it reaches the API until `release`.
async function holdBack(page, call) {
  const [method, path] = call.split(" ");
  let release;
  const gate = new Promise((resolve) => (release = resolve));
  let asked = 0;
  await page.route(`**${path}`, async (route) => {
    if (route.request().method() !== method) return route.fallback();
    asked += 1;
    await gate;
    return route.fallback();
  });
  return { arrived: () => expect.poll(() => asked).toBeGreaterThan(0), asked: () => asked, release };
}
// Holds an answer the API has already worked out, so what changes meanwhile is not in it.
function holdAnswer(api, name) {
  let release;
  api.hold = (call) => (call === name ? new Promise((resolve) => (release = resolve)) : undefined);
  return {
    arrived: () => expect.poll(() => typeof release).toBe("function"),
    release: () => {
      api.hold = null;
      release();
    },
  };
}

const openDetails = async (page, name = RAO) => {
  await button(page, fill(D.showDetails, { name })).click();
  await expect(button(page, fill(D.changeShift, { name }))).toBeVisible();
};
// Each opens a form and answers it with the field that gets focus.
const opener = (opens, title, label) => async (page) => {
  await button(page, opens).click();
  const form = page.getByRole("form", { name: title, exact: true });
  const field = form.getByLabel(label, { exact: true });
  await expect(field).toBeFocused();
  return { form, field };
};
const editForm = (words, name, label = words.fieldName) => opener(fill(words.editButton, { name }), fill(words.editTitle, { name }), label);
const priceForm = (name) => opener(fill(D.setPrice, { name }), fill(D.priceTitle, { name }), D.fieldOwnPrice);
const shiftForm = (name) => opener(fill(D.changeShift, { name }), fill(D.shiftTitle, { name }), D.fieldShift);
const specialtyForm = (name) => opener(fill(D.changeSpecialty, { name }), fill(D.specialtyTitle, { name }), D.fieldSpecialty);
const save = (form) => button(form, T.common.save);

// The inline edit form of every page: `edited` is the row being saved, `other` one opened meanwhile.
// `first` is the field that gets focus, `second` the one changed.
const PAGES = [
  { route: "doctors", edited: RAO, other: IYER, call: "PATCH /admin/doctors/1", second: D.fieldBio, value: "Sees adults.", first: "display_name", message: (name) => fill(D.updated, { name }) },
  { route: "services", edited: GENERAL, other: FOLLOW_UP, call: "PATCH /admin/services/1", second: T.services.fieldPrep, value: "Bring a list of questions.", first: "name", message: (name) => fill(T.services.updated, { name, price: "500.00" }) },
  { route: "branches", edited: "Clinic North", other: "Clinic South", call: "PATCH /admin/branches/1", second: T.branches.fieldAddress, value: "9 Sample Road", first: "name", message: (name) => fill(T.branches.updated, { name }) },
  { route: "shifts", edited: "Overnight", other: "Morning", call: "PATCH /admin/shifts/2", second: T.shifts.fieldEnd, value: "07:00", first: "name", message: (name) => fill(T.shifts.updated, { name }) },
  { route: "policies", edited: "Cancellation terms", other: "Booking window (days ahead)", call: "PUT /admin/policies/cancellation_terms", second: T.policies.fieldBody, value: "Cancel up to an hour before.", first: "title", message: (title, version) => fill(T.policies.saved, { title, version }) },
];

for (const { route, edited, other, call, second, value, first, message } of PAGES)
  test.describe(`${route}: a slow save of an edit form`, () => {
    const words = T[route];
    const open = (name) => editForm(words, name, words.fieldName ?? words.fieldTitle);
    const start = async (page) => {
      const api = await stubAdmin(page);
      await signIn(page, route);
      const { form } = await open(edited)(page);
      await form.getByLabel(second, { exact: true }).fill(value);
      const held = await holdBack(page, call);
      await save(form).click();
      await held.arrived();
      return { api, held, form };
    };

    test("leaves a form of another row opened meanwhile, its text and focus alone", async ({ page }) => {
      const { api, held, form } = await start(page);
      const opened = await open(other)(page);
      await opened.field.fill("Half typed");
      held.release();
      await expect(status(page)).toHaveText(message(edited, 3));
      await expect(opened.field).toHaveValue("Half typed");
      await expect(opened.field).toBeFocused();
      await expect(form).toHaveCount(0);
      await page.keyboard.type("!");
      await expect(opened.field).toHaveValue("Half typed!");
      await tab(page, opened.form.locator("input, textarea").nth(1));
      expect(calls(api, call)).toBe(1);
      expect(await strangers(page, api)).toEqual([]);
    });

    test("leaves the same form alone when it was cancelled and opened again, and old values are not sent back", async ({ page }) => {
      const { api, held, form } = await start(page);
      await button(form, T.common.cancel).click();
      const { field } = await open(edited)(page);
      await field.fill("New name");
      held.release();
      await expect(status(page)).toHaveText(message(edited, 3));
      await expect(field).toHaveValue("New name");
      await expect(field).toBeFocused();
      await expect(form.getByLabel(second, { exact: true })).toHaveValue(value); // untouched, so it shows what was saved
      await tab(page, form.locator("input, textarea").nth(1));
      await save(form).click(); // still a form that works
      await expect(status(page)).toHaveText(message("New name", 4));
      await expect(form).toHaveCount(0);
      await expect(heading(page, "New name", 2)).toBeFocused();
      expect(lastBody(api)).toEqual({ [first]: "New name" });
    });

    test("does not pull focus from the Edit button after Cancel", async ({ page }) => {
      const { held, form } = await start(page);
      await button(form, T.common.cancel).click();
      const edit = button(page, fill(words.editButton, { name: edited }));
      await expect(edit).toBeFocused();
      held.release();
      await expect(status(page)).toHaveText(message(edited, 3));
      await expect(edit).toBeFocused();
      await page.keyboard.press("Enter"); // the key still acts on that button
      await expect(form.getByLabel(second, { exact: true })).toHaveValue(value);
    });

    test("closes its own form and moves focus to the row's heading; a double click saves once", async ({ page }) => {
      const api = await stubAdmin(page);
      await signIn(page, route);
      const { form } = await open(edited)(page);
      await form.getByLabel(second, { exact: true }).fill(value);
      const held = await holdBack(page, call);
      await save(form).dblclick();
      await held.arrived();
      await expect(save(form)).toHaveAttribute("aria-disabled", "true");
      held.release();
      await expect(status(page)).toHaveText(message(edited, 3));
      await expect(form).toHaveCount(0);
      await expect(heading(page, edited, 2)).toBeFocused();
      expect(held.asked()).toBe(1);
      expect(calls(api, call)).toBe(1);
    });
  });

for (const [route, values, other] of [
  ["branches", { fieldName: "Clinic East", fieldAddress: "1 Sample Street", fieldPhone: "+910000000003", fieldEmergency: "+910000000004" }, "Clinic South"],
  ["shifts", { fieldName: "Evening", fieldStart: "14:00", fieldEnd: "22:00" }, "Overnight"],
])
  for (const again of [false, true])
    test(`${route}: a slow save of a new one leaves ${again ? "the add form opened again" : "an edit form opened meanwhile"} alone`, async ({ page }) => {
      const words = T[route];
      const addForm = opener(words.add, words.addTitle, words.fieldName);
      await stubAdmin(page);
      await signIn(page, route);
      const { form } = await addForm(page);
      for (const [label, typed] of Object.entries(values)) await form.getByLabel(words[label], { exact: true }).fill(typed);
      const held = await holdBack(page, `POST /admin/${route}`);
      await save(form).click();
      await held.arrived();
      if (again) {
        await button(form, T.common.cancel).click(); // focus goes to the add button
        await page.keyboard.press("Enter");
      }
      const opened = again ? { form, field: form.getByLabel(words.fieldName, { exact: true }) } : await editForm(words, other)(page);
      await expect(opened.field).toBeFocused();
      await opened.field.fill("Half typed");
      held.release();
      await expect(status(page)).toHaveText(fill(words.created, { name: values.fieldName }));
      await expect(opened.field).toHaveValue("Half typed");
      await expect(opened.field).toBeFocused();
      await expect(form).toHaveCount(again ? 1 : 0);
    });

// On these two pages the add form stays open beside an edit form, and its Cancel waits for the save.
for (const { route, title, name, fields, choices, other, created } of [
  { route: "doctors", title: D.newTitle, name: "Dr. Test Menon", fields: {}, choices: { fieldBranch: "1", fieldSpecialty: "1", fieldShift: "1" }, other: RAO, created: fill(D.created, { name: "Dr. Test Menon" }) },
  { route: "services", title: T.services.addTitle, name: "Child check-up", fields: { fieldType: "consultation", fieldDuration: "20", fieldPrice: "650.00" }, choices: { fieldSpecialty: "3" }, other: GENERAL, created: fill(T.services.created, { name: "Child check-up", price: "650.00" }) },
])
  for (const refused of [false, true])
    test(`${route}: a slow save of a new one that is ${refused ? "refused" : "added"} leaves an edit form opened meanwhile alone`, async ({ page }) => {
      const words = T[route];
      await stubAdmin(page);
      await signIn(page, route);
      const { form, field } = await opener(words.add, title, words.fieldName)(page);
      await field.fill(refused ? "   " : name);
      for (const [label, typed] of Object.entries(fields)) await form.getByLabel(words[label], { exact: true }).fill(typed);
      for (const [label, id] of Object.entries(choices)) await form.getByLabel(words[label], { exact: true }).selectOption(id);
      const held = await holdBack(page, `POST /admin/${route}`);
      await save(form).click();
      await held.arrived();
      const opened = await editForm(words, other)(page);
      await opened.field.fill("Half typed");
      held.release();
      if (refused) {
        await expect(alert(page)).toHaveText(fill(T.create.empty, { field: T.create.fields[route === "doctors" ? "display_name" : "name"] }));
        await expect(field).toHaveAttribute("aria-invalid", "true");
      } else await expect(status(page)).toHaveText(created);
      await expect(form).toHaveCount(refused ? 1 : 0);
      await expect(opened.field).toBeFocused();
      await page.keyboard.type("!");
      await expect(opened.field).toHaveValue("Half typed!");
    });

test.describe("offering a service, slowly", () => {
  const offerForm = (page) => page.getByRole("form", { name: D.addTitle, exact: true });
  const service = (page) => offerForm(page).getByLabel(D.fieldService, { exact: true });
  const price = (page) => offerForm(page).getByLabel(D.fieldNewPrice, { exact: true });
  const added = fill(D.serviceAdded, { doctor: IYER, service: GENERAL });
  const start = async (page, submit = () => button(offerForm(page), D.addButton).click(), offered = []) => {
    const api = await stubAdmin(page);
    api.links[2] = offered;
    await signIn(page, "doctors");
    await openDetails(page, IYER); // Dr. Rao already offers every service on sale
    await service(page).selectOption({ label: GENERAL });
    await price(page).fill("550.00");
    const held = await holdBack(page, "PUT /admin/doctors/2/services/1");
    await submit();
    await held.arrived();
    return { api, held };
  };

  test("leaves focus and text in another form opened meanwhile", async ({ page }) => {
    const { held } = await start(page);
    const opened = await editForm(D, RAO)(page);
    await opened.field.fill("Half typed");
    held.release();
    await expect(status(page)).toHaveText(added);
    await expect(opened.field).toHaveValue("Half typed");
    await expect(opened.field).toBeFocused();
    await expect(service(page)).toHaveValue("");
    await expect(price(page)).toHaveValue("");
  });

  test("moves focus to the new row when focus is still in the form", async ({ page }) => {
    const { held } = await start(page);
    held.release();
    await expect(status(page)).toHaveText(added);
    await expect(heading(page, GENERAL, 4)).toBeFocused();
    await expect(price(page)).toHaveValue("");
  });

  test("keeps the next service and price chosen meanwhile", async ({ page }) => {
    const { held } = await start(page);
    await service(page).selectOption({ label: FOLLOW_UP });
    await price(page).fill("275.00");
    held.release();
    await expect(status(page)).toHaveText(added);
    await expect(service(page).locator("option:checked")).toHaveText(FOLLOW_UP);
    await expect(price(page)).toHaveValue("275.00");
    await expect(price(page)).toBeFocused();
    await page.keyboard.type("5");
    await expect(price(page)).toHaveValue("275.005");
  });

  // A price typed again with the same value cannot be told apart from the one that was sent, so it is
  // emptied too.
  test("does not carry the price over to the next service chosen meanwhile", async ({ page }) => {
    const { api, held } = await start(page);
    await service(page).focus();
    await service(page).selectOption({ label: FOLLOW_UP });
    held.release();
    await expect(status(page)).toHaveText(added);
    await expect(service(page).locator("option:checked")).toHaveText(FOLLOW_UP);
    await expect(price(page)).toHaveValue("");
    await expect(service(page)).toBeFocused();
    await button(offerForm(page), D.addButton).click();
    await expect(status(page)).toHaveText(fill(D.serviceAdded, { doctor: IYER, service: FOLLOW_UP }));
    expect(lastBody(api)).toEqual({ price_override: null });
  });

  test("sent with Enter: moves focus to the new row when nothing was typed since", async ({ page }) => {
    const { held } = await start(page, () => price(page).press("Enter"));
    held.release();
    await expect(status(page)).toHaveText(added);
    await expect(heading(page, GENERAL, 4)).toBeFocused();
  });

  test("sent with Enter: keeps focus and the next price typed in the same field, and empties the service", async ({ page }) => {
    const { held } = await start(page, () => price(page).press("Enter"));
    await price(page).fill("275.00");
    held.release();
    await expect(status(page)).toHaveText(added);
    await expect(service(page)).toHaveValue("");
    await expect(price(page)).toHaveValue("275.00");
    await expect(price(page)).toBeFocused();
  });

  test("leaves the form alone when the details were hidden and shown again", async ({ page }) => {
    const { held } = await start(page);
    await button(page, fill(D.hideDetails, { name: IYER })).click();
    await openDetails(page, IYER);
    await price(page).fill("275.00");
    held.release();
    await expect(status(page)).toHaveText(added);
    await expect(price(page)).toHaveValue("275.00");
    await expect(price(page)).toBeFocused();
  });

  // The last service the doctor did not have: the form goes away with the answer.
  const startLast = (page) => start(page, undefined, [{ service_id: 2, price_override: null }]);
  const nowhere = (page) => page.evaluate(() => document.activeElement.blur());
  for (const [where, move] of [
    ["the price", (page) => price(page).fill("275.00")],
    ["the service", (page) => service(page).focus()],
    ["nothing", nowhere],
    [
      "the form shown again",
      async (page) => {
        await button(page, fill(D.hideDetails, { name: IYER })).click();
        await openDetails(page, IYER);
        await price(page).fill("275.00");
      },
    ],
  ])
    test(`the last one: moves focus to the new row from ${where}`, async ({ page }) => {
      const { held } = await startLast(page);
      await move(page);
      held.release();
      await expect(status(page)).toHaveText(added);
      await expect(offerForm(page)).toHaveCount(0);
      await expect(heading(page, GENERAL, 4)).toBeFocused();
    });

  test("the last one: leaves focus on a control outside the form", async ({ page }) => {
    const { held } = await startLast(page);
    const outside = button(page, fill(D.setPrice, { name: FOLLOW_UP }));
    await outside.focus();
    held.release();
    await expect(status(page)).toHaveText(added);
    await expect(offerForm(page)).toHaveCount(0);
    await expect(outside).toBeFocused();
  });
});

test.describe("a form in a doctor's details opened again during its slow save", () => {
  test("the price form stays open with the price typed since", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "doctors");
    await openDetails(page);
    const { form, field } = await priceForm(FOLLOW_UP)(page);
    await field.fill("480.00");
    const held = await holdBack(page, PUT_FOLLOW_UP);
    await save(form).click();
    await held.arrived();
    await button(form, T.common.cancel).click();
    await priceForm(FOLLOW_UP)(page);
    await field.fill("490.00");
    held.release();
    await expect(status(page)).toHaveText(fill(D.priceSaved, { doctor: RAO, price: "480.00", service: FOLLOW_UP }));
    await expect(field).toHaveValue("490.00");
    await expect(field).toBeFocused();
    await save(form).click();
    await expect(status(page)).toHaveText(fill(D.priceSaved, { doctor: RAO, price: "490.00", service: FOLLOW_UP }));
    expect(api.links[1].find((l) => l.service_id === 2).price_override).toBe("490.00");
  });

  // Cancel waits for the save in these two, so the way back to the form is through another one.
  test("the shift form stays open", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "doctors");
    await openDetails(page, IYER);
    const { form, field } = await shiftForm(IYER)(page);
    await field.selectOption("1");
    const held = await holdBack(page, PATCH_IYER);
    await save(form).click();
    await held.arrived();
    await specialtyForm(IYER)(page);
    await shiftForm(IYER)(page);
    held.release();
    await expect(status(page)).toHaveText(fill(D.shiftChanged, { doctor: IYER, shift: "Morning" }));
    await expect(field).toBeFocused();
    await expect(field).toHaveValue("1");
  });

  test("the specialty form stays open", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "doctors");
    await openDetails(page, IYER);
    const { form, field } = await specialtyForm(IYER)(page);
    await field.selectOption("3");
    await save(form).click();
    const held = await holdBack(page, PATCH_IYER);
    await button(page, D.specialtyYes).click();
    await held.arrived();
    await shiftForm(IYER)(page);
    await specialtyForm(IYER)(page);
    held.release();
    await expect(status(page)).toHaveText(fill(D.specialtyChanged, { doctor: IYER, specialty: "Paediatrics" }));
    await expect(field).toBeFocused();
    await expect(field).toHaveValue("3");
  });

  test("the price form of a service no longer offered goes with its row, and does not come back with it", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "doctors");
    await openDetails(page);
    const { form } = await priceForm(FOLLOW_UP)(page);
    const held = await holdBack(page, READ_RAO);
    await save(form).click();
    await held.arrived();
    await button(form, T.common.cancel).click();
    await priceForm(FOLLOW_UP)(page);
    api.links[1] = api.links[1].filter((l) => l.service_id !== 2);
    held.release();
    await expect(alert(page)).toHaveText(fill(D.priceGone, { doctor: RAO, service: FOLLOW_UP }));
    await expect(form).toHaveCount(0);
    await expect(heading(page, D.servicesTitle, 3)).toBeFocused();
    const offer = page.getByRole("form", { name: D.addTitle, exact: true });
    await offer.getByLabel(D.fieldService, { exact: true }).selectOption({ label: FOLLOW_UP });
    await button(offer, D.addButton).click();
    await expect(heading(page, FOLLOW_UP, 4)).toBeFocused();
    await expect(form).toHaveCount(0);
  });
});

test.describe("an own price that was not changed in the form", () => {
  const nothingSent = (api) => expect(calls(api, PUT_FOLLOW_UP)).toBe(0);

  test("sends nothing, says so and closes the form", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "doctors");
    await openDetails(page);
    const { form } = await priceForm(FOLLOW_UP)(page);
    await save(form).dblclick();
    await expect(status(page)).toHaveText(T.common.nothingChanged);
    await expect(form).toHaveCount(0);
    await expect(heading(page, FOLLOW_UP, 4)).toBeFocused();
    nothingSent(api);
  });

  test("does not overwrite a price another admin saved just after it was read", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "doctors");
    await openDetails(page);
    const { form } = await priceForm(FOLLOW_UP)(page);
    const held = holdAnswer(api, READ_RAO);
    await save(form).click();
    await held.arrived();
    const link = api.links[1].find((l) => l.service_id === 2);
    link.price_override = "600.00";
    held.release();
    await expect(form).toHaveCount(0);
    nothingSent(api);
    expect(link.price_override).toBe("600.00");
  });

  test("does not offer again a service another admin stopped just after it was read", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "doctors");
    await openDetails(page);
    const { form } = await priceForm(FOLLOW_UP)(page);
    const held = holdAnswer(api, READ_RAO);
    await save(form).click();
    await held.arrived();
    api.links[1] = api.links[1].filter((l) => l.service_id !== 2);
    held.release();
    await expect(form).toHaveCount(0);
    nothingSent(api);
    expect(api.links[1].map((l) => l.service_id)).toEqual([1]);
  });
});

test.describe("an untouched form that another admin's change overtook, answered late", () => {
  const link = (api) => api.links[1].find((l) => l.service_id === 2);
  for (const [what, open, change, message] of [
    ["price", priceForm(FOLLOW_UP), (api) => (link(api).price_override = "600.00"), fill(D.priceMoved, { doctor: RAO, service: FOLLOW_UP, price: "600.00" })],
    ["shift", shiftForm(RAO), (api) => (api.doctors[0].shift_id = 2), fill(D.shiftMoved, { doctor: RAO, shift: "Overnight" })],
    ["specialty", specialtyForm(RAO), (api) => (api.doctors[0].specialty_id = 3), fill(D.specialtyMoved, { doctor: RAO, specialty: "Paediatrics" })],
    ["service", priceForm(FOLLOW_UP), (api) => (api.links[1] = api.links[1].filter((l) => l.service_id !== 2)), fill(D.priceGone, { doctor: RAO, service: FOLLOW_UP })],
  ])
    test(`the ${what}: focus stays in the form opened meanwhile`, async ({ page }) => {
      const api = await stubAdmin(page);
      await signIn(page, "doctors");
      await openDetails(page);
      const { form } = await open(page);
      const held = await holdBack(page, READ_RAO);
      await save(form).click();
      await held.arrived();
      const opened = await editForm(D, IYER)(page);
      await opened.field.fill("Half typed");
      change(api);
      held.release();
      await expect(alert(page)).toHaveText(message);
      await expect(form).toHaveCount(what === "service" ? 0 : 1);
      await expect(opened.field).toBeFocused();
      await tab(page, opened.form.getByLabel(D.fieldBio, { exact: true }));
      await expect(opened.field).toHaveValue("Half typed");
    });
});

for (const typed of ["810.00", null])
  test(`${typed ? "a typed price stays" : "an untouched price field follows the row"} when the row's price is cleared late`, async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "doctors");
    await openDetails(page);
    const held = await holdBack(page, PUT_FOLLOW_UP);
    await button(page, fill(D.clearPrice, { name: FOLLOW_UP })).click();
    await held.arrived();
    const { form, field } = await priceForm(FOLLOW_UP)(page);
    await expect(field).toHaveValue("450.00");
    if (typed) await field.fill(typed);
    held.release();
    await expect(status(page)).toHaveText(fill(D.priceCleared, { doctor: RAO, service: FOLLOW_UP }));
    await expect(field).toHaveValue(typed ?? "");
    await expect(field).toBeFocused();
    if (!typed) return;
    await save(form).click();
    await expect(status(page)).toHaveText(fill(D.priceSaved, { doctor: RAO, price: typed, service: FOLLOW_UP }));
    expect(lastBody(api)).toEqual({ price_override: typed });
  });
