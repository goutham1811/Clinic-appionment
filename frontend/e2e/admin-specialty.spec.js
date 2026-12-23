import { expect, test } from "@playwright/test";
import { CREDENTIALS, LEAK, T, TOKEN, fill, signIn, strangers, stubAdmin } from "./admin-stub.js";

// Moving a doctor to another specialty (#171, over PATCH /admin/doctors/{id} from #185). Real clicks
// and real keys; the API is stubbed from the contract fixture. The axe scan is in a11y.spec.js.
const D = T.doctors;
const RAO = "Dr. Test Rao"; // General medicine, offers two of its services
const IYER = "Dr. Test Iyer"; // Night care, offers none: free to move
const PATCH_IYER = "PATCH /admin/doctors/2";

const heading = (page, name, level = 1) => page.getByRole("heading", { level, name, exact: true });
const status = (page) => page.getByRole("status");
const alert = (page) => page.getByRole("alert");
const card = (page, name) => page.getByRole("listitem").filter({ has: page.getByRole("heading", { name, level: 2, exact: true }) });
const button = (scope, name) => scope.getByRole("button", { name, exact: true });
const calls = (api, call) => api.calls.filter((c) => c === call).length;
const form = (page, name = IYER) => page.getByRole("form", { name: fill(D.specialtyTitle, { name }) });
const choice = (page, name) => form(page, name).getByLabel(D.fieldSpecialty);
const change = (page, name = IYER) => button(page, fill(D.changeSpecialty, { name }));
const confirm = (page, name, specialty) => page.getByRole("group", { name: fill(D.specialtyConfirmTitle, { name, specialty }) });
const yes = (page) => button(page, D.specialtyYes);
const keep = (page) => button(page, D.specialtyKeep);
const moved = (specialty, doctor = IYER) => fill(D.specialtyChanged, { doctor, specialty });

async function start(page, options) {
  const api = await stubAdmin(page, options);
  await signIn(page, "doctors");
  return api;
}
async function openForm(page, name = IYER) {
  await button(page, fill(D.showDetails, { name })).click();
  await change(page, name).click();
  await expect(form(page, name)).toBeVisible();
}
// Opens the form, chooses a specialty by its name and asks to save it, up to the confirm step.
async function ask(page, specialty, name = IYER) {
  await openForm(page, name);
  await choice(page, name).selectOption({ label: specialty });
  await button(form(page, name), T.common.save).click();
  await expect(confirm(page, name, specialty)).toBeVisible();
}
async function goTo(page, route) {
  await page.getByRole("link", { name: T.nav[route], exact: true }).click();
  await expect(heading(page, T[route].title)).toBeVisible();
}
const focusName = (page) =>
  page.evaluate(() => {
    const el = document.activeElement;
    return (el?.getAttribute("aria-label") ?? el?.labels?.[0]?.textContent ?? el?.textContent ?? "").trim();
  });
const tab = async (page, expected, key = "Tab") => {
  await page.keyboard.press(key);
  expect(await focusName(page)).toBe(expected);
};

test.describe("a doctor's specialty", () => {
  test("moves by name after a confirm step, and sends only the specialty", async ({ page }) => {
    const api = await start(page);
    await openForm(page);
    await expect(choice(page)).toBeFocused();
    await expect(choice(page)).toHaveValue("2"); // the one they have now
    await expect(choice(page).locator("option")).toHaveText([D.chooseSpecialty, "General medicine", "Night care", "Paediatrics"]);
    await expect(form(page)).toContainText(D.specialtyHelp);
    await choice(page).selectOption({ label: "Paediatrics" });
    await button(form(page), T.common.save).click();
    await expect(confirm(page, IYER, "Paediatrics")).toContainText(fill(D.specialtyConfirmBody, { from: "Night care" }));
    await expect(keep(page)).toBeFocused(); // never the confirm action
    expect(calls(api, PATCH_IYER)).toBe(0);
    await yes(page).click();
    await expect(status(page)).toHaveText(moved("Paediatrics"));
    await expect(form(page)).toHaveCount(0);
    await expect(change(page)).toBeFocused();
    await expect(card(page, IYER)).toContainText(fill(D.specialty, { name: "Paediatrics" }));
    expect(calls(api, PATCH_IYER)).toBe(1);
    expect(api.bodies.at(-1)).toEqual({ method: "PATCH", path: "/admin/doctors/2", body: { specialty_id: 3 } });
  });

  test("the same specialty changes nothing, and none chosen is asked for in words", async ({ page }) => {
    const api = await start(page);
    await openForm(page);
    await choice(page).selectOption("");
    await button(form(page), T.common.save).click();
    await expect(alert(page)).toHaveText(D.specialtyFirst);
    await expect(choice(page)).toBeFocused();
    await expect(choice(page)).toHaveAttribute("aria-invalid", "true");
    await choice(page).selectOption({ label: "Night care" });
    await button(form(page), T.common.save).click();
    await expect(status(page)).toHaveText(T.common.nothingChanged);
    await expect(yes(page)).toHaveCount(0);
    await expect(form(page)).toHaveCount(0);
    await expect(change(page)).toBeFocused();
    expect(calls(api, PATCH_IYER)).toBe(0);
  });

  test("services of the old specialty refuse it and are named; once they are stopped, the move goes through", async ({ page }) => {
    await start(page);
    await ask(page, "Paediatrics", RAO);
    await yes(page).click();
    await expect(alert(page)).toHaveText(fill(D.specialtyServices, { services: "Follow-up visit, General consultation" }));
    await expect(alert(page)).not.toContainText(/specialty_|service_id|450|\d/); // no code, id or price
    await expect(yes(page)).toHaveCount(0);
    await expect(choice(page, RAO)).toBeFocused();
    await expect(choice(page, RAO)).toHaveValue("3"); // still open, as chosen
    await expect(card(page, RAO)).toContainText(fill(D.specialty, { name: "General medicine" }));
    for (const name of ["Follow-up visit", "General consultation"]) {
      await button(page, fill(D.unassign, { name })).click();
      await button(page, D.unassignYes).click();
      await expect(status(page)).toHaveText(fill(D.unassigned, { doctor: RAO, service: name }));
    }
    await change(page, RAO).click();
    await choice(page, RAO).selectOption({ label: "Paediatrics" });
    await button(form(page, RAO), T.common.save).click();
    await yes(page).click();
    await expect(status(page)).toHaveText(moved("Paediatrics", RAO));
    await expect(alert(page)).toHaveText("");
  });

  test("appointments in the way refuse it first: how many, and what to wait for", async ({ page }) => {
    const api = await start(page);
    api.specialtyUpcoming = 2;
    await ask(page, "Paediatrics", RAO);
    await yes(page).click();
    await expect(alert(page)).toHaveText(fill(D.specialtyUpcoming, { count: 2 }));
    await expect(alert(page)).not.toContainText("branch");
    await expect(choice(page, RAO)).toBeFocused();
    await expect(card(page, RAO)).toContainText(fill(D.specialty, { name: "General medicine" }));
  });

  test("a specialty that is gone, and a server that is away, are said in words", async ({ page }) => {
    const api = await start(page);
    await ask(page, "Paediatrics");
    api.specialties = api.specialties.filter((s) => s.id !== 3);
    await yes(page).click();
    await expect(alert(page)).toHaveText(D.specialtyGone);
    await button(form(page), T.common.save).click();
    await expect(yes(page)).toBeVisible();
    await page.route(/\/admin\/doctors\/2$/, (route) => route.abort());
    await yes(page).click();
    await expect(alert(page)).toHaveText(T.common.networkError);
    await expect(choice(page)).toHaveValue("3");
    await button(form(page), T.common.save).click(); // the doctor cannot be read either: nothing is asked
    await expect(alert(page)).toHaveText(T.common.networkError);
    await expect(yes(page)).toHaveCount(0);
    await expect(choice(page)).toHaveValue("3");
  });

  test("an error from before is gone once the question is asked, and stays gone after going back", async ({ page }) => {
    const api = await start(page);
    await openForm(page);
    await choice(page).selectOption("");
    await button(form(page), T.common.save).click();
    await expect(alert(page)).toHaveText(D.specialtyFirst);
    await choice(page).selectOption({ label: "Paediatrics" });
    await button(form(page), T.common.save).click();
    await expect(confirm(page, IYER, "Paediatrics")).toBeVisible();
    await expect(alert(page)).toHaveText("");
    await keep(page).click();
    await expect(alert(page)).toHaveText("");
    api.specialtyUpcoming = 1;
    await button(form(page), T.common.save).click();
    await yes(page).click();
    await expect(alert(page)).toHaveText(fill(D.specialtyUpcoming, { count: 1 }));
    await button(form(page), T.common.save).click();
    await expect(confirm(page, IYER, "Paediatrics")).toBeVisible();
    await expect(alert(page)).toHaveText("");
  });

  test.describe("another admin moved the doctor after this page loaded", () => {
    const movedTo = (api, id) => (api.doctors.find((d) => d.id === 2).specialty_id = id);

    test("an untouched form asks and saves nothing, and shows the new specialty; one chosen afterwards is asked", async ({ page }) => {
      const api = await start(page);
      await openForm(page);
      movedTo(api, 3);
      await button(form(page), T.common.save).click(); // Night care, as the page loaded it
      await expect(alert(page)).toHaveText(fill(D.specialtyMoved, { doctor: IYER, specialty: "Paediatrics" }));
      await expect(yes(page)).toHaveCount(0);
      await expect(choice(page)).toHaveValue("3");
      await expect(choice(page)).toBeFocused();
      await expect(card(page, IYER)).toContainText(fill(D.specialty, { name: "Paediatrics" }));
      expect(calls(api, PATCH_IYER)).toBe(0);
      expect(await strangers(page, api)).toEqual([]);
      await tab(page, T.common.save);
      await choice(page).selectOption({ label: "Night care" }); // chosen now
      await button(form(page), T.common.save).click();
      await expect(confirm(page, IYER, "Night care")).toContainText(fill(D.specialtyConfirmBody, { from: "Paediatrics" }));
      await expect(keep(page)).toBeFocused();
      await yes(page).click();
      await expect(status(page)).toHaveText(moved("Night care"));
      expect(calls(api, PATCH_IYER)).toBe(1);
    });

    test("the second press of a slow double click, after the new specialty came, does not take the message away", async ({ page }) => {
      const api = await start(page);
      await openForm(page);
      movedTo(api, 3);
      const save = button(form(page), T.common.save);
      await save.click();
      await expect(alert(page)).toHaveText(fill(D.specialtyMoved, { doctor: IYER, specialty: "Paediatrics" }));
      await expect(save).toHaveAttribute("aria-disabled", "false");
      const reads = calls(api, "GET /admin/doctors/2");
      const box = await save.boundingBox();
      await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
      await page.mouse.down({ clickCount: 2 });
      await page.mouse.up({ clickCount: 2 });
      await page.evaluate(() => new Promise((done) => setTimeout(done, 200))); // time for a wrong answer to show
      await expect(alert(page)).toHaveText(fill(D.specialtyMoved, { doctor: IYER, specialty: "Paediatrics" }));
      await expect(status(page)).toHaveText("");
      await expect(choice(page)).toHaveValue("3");
      expect(await form(page).evaluate((el) => el.contains(document.activeElement))).toBe(true);
      expect(calls(api, "GET /admin/doctors/2")).toBe(reads);
      expect(calls(api, PATCH_IYER)).toBe(0);
      await save.focus();
      await page.keyboard.press("Enter"); // a key press is never a second press
      await expect(status(page)).toHaveText(T.common.nothingChanged);
      await expect(form(page)).toHaveCount(0);
      expect(calls(api, PATCH_IYER)).toBe(0);
    });

    test("the question names the specialty the doctor has now", async ({ page }) => {
      const api = await start(page);
      await openForm(page);
      movedTo(api, 1);
      await choice(page).selectOption({ label: "Paediatrics" });
      await button(form(page), T.common.save).click();
      await expect(confirm(page, IYER, "Paediatrics")).toContainText(fill(D.specialtyConfirmBody, { from: "General medicine" }));
    });

    test("the same move already made changes nothing, and the page shows it", async ({ page }) => {
      const api = await start(page);
      await openForm(page);
      movedTo(api, 3);
      await choice(page).selectOption({ label: "Paediatrics" });
      await button(form(page), T.common.save).click();
      await expect(status(page)).toHaveText(T.common.nothingChanged);
      await expect(card(page, IYER)).toContainText(fill(D.specialty, { name: "Paediatrics" }));
      await expect(change(page)).toBeFocused();
      expect(calls(api, PATCH_IYER)).toBe(0);
    });
  });

  test("the second press of a slow double click, after the question came, leaves focus on the safe choice", async ({ page }) => {
    await start(page);
    await openForm(page);
    await choice(page).selectOption({ label: "Paediatrics" });
    const save = button(form(page), T.common.save);
    await save.scrollIntoViewIfNeeded();
    const box = await save.boundingBox();
    await page.mouse.move(box.x + 3, box.y + 3);
    await page.mouse.down();
    await page.mouse.up();
    await expect(keep(page)).toBeFocused();
    await page.mouse.down({ clickCount: 2 });
    await page.mouse.up({ clickCount: 2 });
    await expect(keep(page)).toBeFocused();
    await tab(page, D.specialtyYes);
  });

  test("a double click on Save only asks, and one on the confirm action saves once while the rest waits", async ({ page }) => {
    const api = await start(page);
    await openForm(page);
    await choice(page).selectOption({ label: "Paediatrics" });
    await button(form(page), T.common.save).dblclick();
    await expect(keep(page)).toBeFocused(); // not the page body
    await tab(page, D.specialtyYes);
    await expect(confirm(page, IYER, "Paediatrics")).toBeVisible();
    expect(calls(api, PATCH_IYER)).toBe(0);
    api.slow = 500;
    await yes(page).dblclick();
    for (const control of [yes(page), keep(page), choice(page)]) await expect(control).toHaveAttribute("aria-disabled", "true");
    await keep(page).click({ force: true });
    // A browser still changes an aria-disabled select; Playwright's selectOption would wait for it.
    await choice(page).evaluate((el) => {
      el.value = "1";
      el.dispatchEvent(new Event("change", { bubbles: true }));
    });
    await expect(choice(page)).toHaveValue("3");
    await expect(confirm(page, IYER, "Paediatrics")).toBeVisible();
    await expect(status(page)).toHaveText(moved("Paediatrics"));
    expect(calls(api, PATCH_IYER)).toBe(1);
  });

  test("another choice takes the question back, so what is confirmed is what is shown", async ({ page }) => {
    const api = await start(page);
    await ask(page, "Paediatrics");
    await choice(page).selectOption({ label: "General medicine" });
    await expect(yes(page)).toHaveCount(0);
    await button(form(page), T.common.save).click();
    await expect(confirm(page, IYER, "General medicine")).toBeVisible();
    await yes(page).click();
    await expect(status(page)).toHaveText(moved("General medicine"));
    expect(api.bodies.at(-1).body).toEqual({ specialty_id: 1 });
  });
});

test("keyboard only: choose, ask, go back, save, and Tab goes on (NFR-17)", async ({ page }) => {
  const api = await start(page);
  await button(page, fill(D.showDetails, { name: IYER })).click();
  await button(page, fill(D.changeShift, { name: IYER })).focus();
  await tab(page, fill(D.changeSpecialty, { name: IYER }));
  await page.keyboard.press("Enter");
  await expect(choice(page)).toBeFocused();
  await page.keyboard.type("Paed");
  await tab(page, T.common.save);
  await page.keyboard.press("Enter");
  await expect(keep(page)).toBeFocused();
  await tab(page, D.specialtyYes);
  await page.keyboard.press("Escape"); // the same as keeping it
  await expect(button(form(page), T.common.save)).toBeFocused();
  await expect(yes(page)).toHaveCount(0);
  await page.keyboard.press("Enter");
  await expect(keep(page)).toBeFocused();
  await page.keyboard.press("Enter"); // the safe choice
  await expect(button(form(page), T.common.save)).toBeFocused();
  await tab(page, T.common.cancel);
  await page.keyboard.press("Enter");
  await expect(change(page)).toBeFocused();
  expect(calls(api, PATCH_IYER)).toBe(0);
  await page.keyboard.press("Enter");
  await page.keyboard.type("Paed");
  await tab(page, T.common.save);
  await page.keyboard.press("Enter");
  await expect(keep(page)).toBeFocused();
  await tab(page, D.specialtyYes);
  await page.keyboard.press("Enter");
  await expect(status(page)).toHaveText(moved("Paediatrics"));
  await expect(change(page)).toBeFocused();
  await tab(page, D.fieldService); // no services: on to offering one
  await tab(page, fill(D.changeSpecialty, { name: IYER }), "Shift+Tab");
});

test.describe("session end and late answers", () => {
  test("a session that ends during the save leaves no stale notice or form after signing in again", async ({ page }) => {
    const api = await start(page);
    await ask(page, "Paediatrics");
    api.expire = true;
    await yes(page).click();
    await expect(heading(page, T.login.title)).toBeFocused();
    await expect(alert(page)).toHaveText(T.session.expired);
    api.expire = false;
    await page.getByLabel(T.login.email).fill(CREDENTIALS.email);
    await page.getByLabel(T.login.password).fill(CREDENTIALS.password);
    await page.getByLabel(T.login.code).fill(CREDENTIALS.code);
    await button(page, T.login.submit).click();
    await goTo(page, "doctors");
    await expect(card(page, IYER)).toContainText(fill(D.specialty, { name: "Night care" }));
    await expect(alert(page)).toHaveText("");
    await expect(status(page)).toHaveText("");
    await expect(form(page)).toHaveCount(0);
  });

  for (const refused of [false, true])
    test(`a save ${refused ? "refused" : "accepted"} after the admin went to another page announces nothing there`, async ({ page }) => {
      const api = await start(page);
      if (refused) api.specialtyUpcoming = 1;
      await ask(page, "Paediatrics");
      let release;
      api.hold = (name) => (name === PATCH_IYER ? new Promise((resolve) => (release = resolve)) : undefined);
      await yes(page).click();
      await expect.poll(() => typeof release).toBe("function");
      await goTo(page, "branches");
      await expect(heading(page, T.branches.title)).toBeFocused();
      const answered = page.waitForResponse((r) => new URL(r.url()).pathname === "/admin/doctors/2");
      release();
      await (await answered).finished();
      await page.evaluate(() => new Promise((done) => setTimeout(done, 50)));
      await expect(status(page)).toHaveText("");
      await expect(alert(page)).toHaveText("");
      await expect(heading(page, T.branches.title)).toBeFocused();
    });

  // Holds the next answer to `name`; the function it gives back waits for the call and lets it go.
  const holdNext = (api, name) => {
    let release;
    api.hold = (call) => (call === name ? new Promise((resolve) => (release = resolve)) : undefined);
    return { arrived: () => expect.poll(() => typeof release).toBe("function"), release: () => release() };
  };

  test("a save that finishes leaves focus in the shift form opened meanwhile", async ({ page }) => {
    const api = await start(page);
    await ask(page, "Paediatrics");
    const held = holdNext(api, PATCH_IYER);
    await yes(page).click();
    await held.arrived();
    await button(page, fill(D.changeShift, { name: IYER })).click();
    await expect(page.getByLabel(D.fieldShift, { exact: true })).toBeFocused();
    held.release();
    await expect(status(page)).toHaveText(moved("Paediatrics"));
    await expect(page.getByLabel(D.fieldShift, { exact: true })).toBeFocused();
  });

  for (const refused of [false, true])
    test(`a save that is ${refused ? "refused" : "accepted"} leaves focus in another doctor's edit form`, async ({ page }) => {
      const api = await start(page);
      if (refused) api.specialtyUpcoming = 1;
      await ask(page, "Paediatrics");
      const held = holdNext(api, PATCH_IYER);
      await yes(page).click();
      await held.arrived();
      await button(page, fill(D.editButton, { name: RAO })).click();
      const name = page.getByLabel(D.fieldName, { exact: true });
      await name.focus();
      held.release();
      if (refused) await expect(alert(page)).toHaveText(fill(D.specialtyUpcoming, { count: 1 }));
      else await expect(status(page)).toHaveText(moved("Paediatrics"));
      await expect(form(page)).toHaveCount(refused ? 1 : 0);
      await expect(name).toBeFocused();
    });

  test("the question does not open, or take focus, once the admin went to the shift form", async ({ page }) => {
    const api = await start(page);
    await openForm(page);
    await choice(page).selectOption({ label: "Paediatrics" });
    const held = holdNext(api, "GET /admin/doctors/2");
    await button(form(page), T.common.save).click();
    await held.arrived();
    await button(page, fill(D.changeShift, { name: IYER })).click();
    const answered = page.waitForResponse((r) => new URL(r.url()).pathname === "/admin/doctors/2");
    held.release();
    await (await answered).finished();
    await page.evaluate(() => new Promise((done) => setTimeout(done, 50)));
    await expect(yes(page)).toHaveCount(0);
    await expect(page.getByLabel(D.fieldShift, { exact: true })).toBeFocused();
    expect(calls(api, PATCH_IYER)).toBe(0);
  });

  test("details hidden while a save is refused: focus stays where the admin is, and the form does not come back", async ({ page }) => {
    const api = await start(page);
    api.specialtyUpcoming = 1;
    await ask(page, "Paediatrics");
    let release;
    api.hold = (name) => (name === PATCH_IYER ? new Promise((resolve) => (release = resolve)) : undefined);
    await yes(page).click();
    await expect.poll(() => typeof release).toBe("function");
    await button(page, fill(D.hideDetails, { name: IYER })).click();
    release();
    await expect(alert(page)).toHaveText(fill(D.specialtyUpcoming, { count: 1 }));
    await expect(button(page, fill(D.showDetails, { name: IYER }))).toBeFocused();
    await expect(form(page)).toHaveCount(0);
  });
});

test("no patient field an API might add is shown, and nothing secret is logged (STF-08, STF-16)", async ({ page }) => {
  const logged = [];
  page.on("console", (m) => logged.push(m.text()));
  page.on("pageerror", (e) => logged.push(String(e)));
  const api = await start(page, { leak: true });
  const values = [LEAK.patient_name, LEAK.patient_phone, LEAK.transcript, LEAK.message_body];
  const clean = async () => {
    const html = await page.content();
    expect(values.some((v) => html.includes(v))).toBe(false);
  };
  await ask(page, "Paediatrics", RAO);
  await clean();
  await yes(page).click();
  await expect(alert(page)).toHaveText(fill(D.specialtyServices, { services: "Follow-up visit, General consultation" }));
  await clean();
  api.specialtyUpcoming = 1;
  await button(form(page, RAO), T.common.save).click();
  await yes(page).click();
  await expect(alert(page)).toHaveText(fill(D.specialtyUpcoming, { count: 1 }));
  await clean();
  expect(logged.some((line) => [...values, TOKEN, CREDENTIALS.password].some((v) => line.includes(v)))).toBe(false);
});

test("every word on the form, the confirm step and the refusal is in the wording file or the API's data", async ({ page }) => {
  const api = await start(page);
  await ask(page, "Paediatrics", RAO);
  expect(await strangers(page, api)).toEqual([]);
  await yes(page).click();
  await expect(alert(page)).not.toHaveText("");
  expect(await strangers(page, api)).toEqual([]);
  await heading(page, D.daysTitle, 3).evaluate((el) => (el.textContent = "Hard-coded"));
  expect(await strangers(page, api)).toEqual(["Hard-coded"]); // the check can fail
});

test.describe("mobile width", () => {
  test.use({ viewport: { width: 360, height: 640 } });
  test("nothing scrolls sideways, even with a long specialty name", async ({ page }) => {
    const api = await start(page);
    api.specialties[2].name = "Longspecialty".repeat(6);
    await goTo(page, "branches");
    await goTo(page, "doctors");
    await ask(page, api.specialties[2].name);
    const overflow = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(await overflow()).toBeLessThanOrEqual(0);
    await yes(page).click();
    await expect(status(page)).toHaveText(moved(api.specialties[2].name));
    expect(await overflow()).toBeLessThanOrEqual(0);
  });
});
