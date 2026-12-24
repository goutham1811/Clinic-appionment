import { expect, test } from "@playwright/test";
import { ENROLMENT, LEAK, T, fill, signIn, strangers, stubAdmin } from "./admin-stub.js";

// What every confirm step and save on the admin pages has in common (#171): an old error goes when a
// question is asked, a double click leaves focus on the safe choice, and a save that finishes late takes
// neither focus nor an open form from an admin who has moved on. Real clicks and real keys; the API is
// stubbed from the contract fixture. The specialty form's own cases are in admin-specialty.spec.js.
const D = T.doctors;
const U = T.users;
const R = T.retention;
const CHAT = R.classes.chat_transcript.name;
const RAO = "Dr. Test Rao";
const IYER = "Dr. Test Iyer";
const GENERAL = "General consultation";
const FOLLOW_UP = "Follow-up visit";
const DESK = "desk@example.test";
const SECOND = "second.admin@example.test";
const NEW = { email: "new.desk@example.test", password: "synthetic-pass-phrase" };
const OVERNIGHT = fill(D.shiftOption, { name: "Overnight", start: "22:00", end: "06:00" });

const status = (page) => page.getByRole("status");
const alert = (page) => page.getByRole("alert");
const card = (page, name) => page.getByRole("listitem").filter({ has: page.getByRole("heading", { name, level: 2, exact: true }) });
const button = (scope, name) => scope.getByRole("button", { name, exact: true });
const calls = (api, call) => api.calls.filter((c) => c === call).length;
const dayLine = (day, start, end) => fill(D.dayHours, { day: T.weekdays[day], start, end });
const focusName = (page) =>
  page.evaluate(() => {
    const el = document.activeElement;
    return (el?.getAttribute("aria-label") ?? el?.labels?.[0]?.textContent ?? el?.textContent ?? "").trim();
  });
const tab = async (page, expected, key = "Tab") => {
  await page.keyboard.press(key);
  expect(await focusName(page)).toBe(expected);
};

// Holds the answers to `call` until `release`. With `refuse`, they are then a server error.
async function holdBack(page, call, refuse) {
  const [method, path] = call.split(" ");
  let release;
  const gate = new Promise((resolve) => (release = resolve));
  let asked = false;
  await page.route(`**${path}`, async (route) => {
    if (route.request().method() !== method) return route.fallback();
    asked = true;
    await gate;
    return refuse ? route.fulfill({ status: 500, json: {} }) : route.fallback();
  });
  return { arrived: () => expect.poll(() => asked).toBe(true), release };
}

const openDetails = async (page, name = RAO) => {
  await button(page, fill(D.showDetails, { name })).click();
  await expect(button(page, fill(D.changeShift, { name }))).toBeVisible();
};
// Another form on the same page, opened while a save runs: the form and the field that has focus.
const editForm = (words, name) => async (page) => {
  await button(page, fill(words.editButton, { name })).click();
  const form = page.getByRole("form", { name: fill(words.editTitle, { name }) });
  return { form, field: form.getByLabel(words.fieldName) };
};
const priceForm = (service) => async (page) => {
  await button(page, fill(D.setPrice, { name: service })).click();
  const form = page.getByRole("form", { name: fill(D.priceTitle, { name: service }) });
  return { form, field: form.getByLabel(D.fieldOwnPrice) };
};
const specialtyForm = async (page) => {
  await button(page, fill(D.changeSpecialty, { name: RAO })).click();
  const form = page.getByRole("form", { name: fill(D.specialtyTitle, { name: RAO }) });
  return { form, field: form.getByLabel(D.fieldSpecialty) };
};

// Every confirm step that asks a question before one API call.
const STEPS = [
  {
    name: "deactivate a doctor",
    route: "doctors",
    call: "PATCH /admin/doctors/1",
    ask: fill(D.deactivate, { name: RAO }),
    title: fill(D.confirmTitle, { name: RAO }),
    keep: D.confirmKeep,
    yes: D.confirmYes,
    others: [editForm(D, IYER)],
    refuse: (api) => (api.doctorUpcoming = 2),
  },
  {
    name: "stop a doctor's service",
    route: "doctors",
    open: openDetails,
    call: "DELETE /admin/doctors/1/services/1",
    ask: fill(D.unassign, { name: GENERAL }),
    title: fill(D.unassignTitle, { name: GENERAL }),
    keep: D.unassignKeep,
    yes: D.unassignYes,
    others: [editForm(D, IYER), priceForm(FOLLOW_UP), specialtyForm],
    refuse: (api) => (api.doctorUpcoming = 2),
  },
  {
    name: "deactivate a branch",
    route: "branches",
    call: "POST /admin/branches/1/deactivate",
    ask: fill(T.branches.deactivate, { name: "Clinic North" }),
    title: fill(T.branches.confirmTitle, { name: "Clinic North" }),
    keep: T.branches.confirmKeep,
    yes: T.branches.confirmYes,
    others: [editForm(T.branches, "Clinic South")],
    refuse: (api) => (api.upcoming = 2),
  },
  {
    name: "take a service off sale",
    route: "services",
    call: "PATCH /admin/services/1",
    ask: fill(T.services.offSale, { name: GENERAL }),
    title: fill(T.services.confirmTitle, { name: GENERAL }),
    keep: T.services.confirmKeep,
    yes: T.services.confirmYes,
    others: [editForm(T.services, FOLLOW_UP)],
    refuse: (api) => (api.services = api.services.filter((s) => s.id !== 1)), // gone meanwhile
  },
  {
    name: "unlock an account",
    route: "users",
    call: "POST /staff/users/2/unlock",
    ask: fill(U.unlock, { email: DESK }),
    title: fill(U.confirmTitle, { email: DESK }),
    keep: U.confirmKeep,
    yes: U.confirmYes,
    others: [], // no other form opens on this page while a save runs
    refuse: (api) => (api.users = api.users.filter((u) => u.id !== 2)),
  },
  {
    name: "turn an account off",
    route: "users",
    call: "PATCH /admin/users/2",
    ask: fill(U.turnOff, { email: DESK }),
    title: fill(U.turnOffTitle, { email: DESK }),
    keep: U.turnOffKeep,
    yes: U.turnOffYes,
    others: [],
    refuse: (api) => (api.users = api.users.filter((u) => u.id !== 2)),
    failed: U.changeUnsure,
  },
  {
    name: "make an admin staff",
    route: "users",
    setup: (api) => api.users.push({ id: 5, role: "admin", branch_id: null, name: "Second Admin", email: SECOND, last_login_at: null, locked: false, active: true }),
    open: async (page) => {
      await button(page, fill(U.toStaff, { email: SECOND })).click();
      await page.getByRole("form", { name: fill(U.toStaffFormTitle, { email: SECOND }) }).getByLabel(U.fieldBranch).selectOption({ label: "Clinic North" });
    },
    call: "PATCH /admin/users/5",
    ask: T.common.save,
    title: fill(U.toStaffTitle, { email: SECOND, branch: "Clinic North" }),
    keep: U.toStaffKeep,
    yes: U.toStaffYes,
    others: [],
    refuse: (api) => (api.users = api.users.filter((u) => u.id !== 5)),
    failed: U.changeUnsure,
  },
  {
    name: "shorten how long a kind of record is kept",
    route: "retention",
    open: async (page) => {
      await button(page, fill(R.editButton, { name: CHAT })).click();
      await page.getByRole("form", { name: fill(R.editTitle, { name: CHAT }) }).getByLabel(R.field, { exact: true }).fill("30");
    },
    call: "PUT /admin/retention/chat_transcript",
    ask: T.common.save,
    title: fill(R.confirmTitle, { name: CHAT }),
    keep: R.confirmKeep,
    yes: R.confirmYes,
    others: [], // a late answer is said in this page's own words: see admin-retention.spec.js
    refuse: (api) => api.retentionWithoutPurger.add("chat_transcript"),
    failed: fill(R.unsure, { name: CHAT }),
  },
];
const question = (page, step) => page.getByRole("group", { name: step.title });
// The page moves when the question opens, so the second press of the double click that opened it can
// land on one of its answers. This is that press, with the real mouse, on the answer named.
async function secondPressOn(page, answer) {
  const box = await button(page, answer).boundingBox();
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.down({ clickCount: 2 });
  await page.mouse.up({ clickCount: 2 });
}

async function start(page, step, options) {
  const api = await stubAdmin(page, options);
  step.setup?.(api);
  await signIn(page, step.route);
  await step.open?.(page);
  await expect(button(page, step.ask)).toBeVisible();
  return api;
}

for (const step of STEPS) {
  test.describe(step.name, () => {
    test("an old error goes when the question is asked, and stays gone after 'no'", async ({ page }) => {
      await start(page, step);
      const held = await holdBack(page, step.call, true);
      held.release();
      await button(page, step.ask).click();
      await button(page, step.yes).click();
      await expect(alert(page)).toHaveText(step.failed ?? T.common.genericError);
      await button(page, step.ask).click();
      await expect(question(page, step)).toBeVisible();
      await expect(alert(page)).toHaveText("");
      await button(page, step.keep).click();
      await expect(question(page, step)).toHaveCount(0);
      await expect(alert(page)).toHaveText("");
    });

    test("a double click only asks, and leaves focus on the safe choice", async ({ page }) => {
      const api = await start(page, step);
      await button(page, step.ask).dblclick();
      await expect(question(page, step)).toBeVisible();
      await expect(button(page, step.keep)).toBeFocused();
      await tab(page, step.yes);
      await tab(page, step.keep, "Shift+Tab");
      expect(calls(api, step.call)).toBe(0);
      await question(page, step).getByText(step.title).click(); // a later single click is a normal one
      await expect(button(page, step.keep)).not.toBeFocused();
    });

    for (const answer of ["keep", "yes"])
      test(`the second press of a double click that lands on '${answer}' answers nothing`, async ({ page }) => {
        const api = await start(page, step);
        await button(page, step.ask).click();
        await expect(button(page, step.keep)).toBeFocused();
        await secondPressOn(page, step[answer]);
        await expect(question(page, step)).toBeVisible();
        await expect(button(page, step.keep)).toBeFocused();
        await tab(page, step.yes);
        expect(calls(api, step.call)).toBe(0);
        await button(page, step.yes).click(); // a later single click is a normal one
        await expect.poll(() => calls(api, step.call)).toBe(1);
      });

    for (const refuse of [false, true]) {
      const ending = refuse ? "refused" : "finished";
      step.others.forEach((other, i) =>
        test(`once ${ending}, it leaves another open form and its focus alone (${i + 1})`, async ({ page }) => {
          await start(page, step);
          const late = await holdBack(page, step.call, refuse);
          await button(page, step.ask).click();
          await button(page, step.yes).click();
          await late.arrived();
          const { form, field } = await other(page);
          await expect(field).toBeFocused();
          late.release();
          await expect(refuse ? alert(page) : status(page)).not.toHaveText("");
          await expect(form).toBeVisible();
          await expect(field).toBeFocused();
          await page.keyboard.press("Tab");
          expect(await form.evaluate((el) => el.contains(document.activeElement))).toBe(true);
        }),
      );

      test(`once ${ending}, it leaves focus on a link the admin has tabbed to`, async ({ page }) => {
        await start(page, step);
        const late = await holdBack(page, step.call, refuse);
        await button(page, step.ask).click();
        await button(page, step.yes).click();
        await late.arrived();
        const link = page.getByRole("link", { name: T.nav.shifts, exact: true });
        for (let i = 0; i < 40 && !(await link.evaluate((el) => el === document.activeElement)); i += 1) await page.keyboard.press("Shift+Tab");
        await expect(link).toBeFocused();
        late.release();
        await expect(refuse ? alert(page) : status(page)).not.toHaveText("");
        await expect(question(page, step)).toHaveCount(0);
        await expect(link).toBeFocused();
        await tab(page, T.nav.services);
      });
    }

    test("a refusal shows none of the extra fields the API might send", async ({ page }) => {
      const api = await start(page, step, { leak: true });
      await button(page, step.ask).click();
      await expect(question(page, step)).toBeVisible();
      step.refuse(api); // after the question: a page that checks before asking would see it then
      await button(page, step.yes).click();
      await expect(alert(page)).not.toHaveText("");
      await expectNoLeak(page);
    });
  });
}

async function expectNoLeak(page) {
  const html = await page.content();
  const values = [LEAK.patient_name, LEAK.patient_phone, LEAK.transcript, LEAK.message_body, LEAK.appointments[0].label];
  expect(values.filter((value) => html.includes(value))).toEqual([]);
}

// The same question about the next row, asked while the first row's answer is still on its way.
const SECOND_QUESTIONS = [
  { name: "doctor", step: STEPS[0], words: D, ask: D.deactivate, second: IYER, rows: "doctors" },
  { name: "branch", step: STEPS[2], words: T.branches, ask: T.branches.deactivate, second: "Clinic South", rows: "branches" },
  { name: "service", step: STEPS[3], words: T.services, ask: T.services.offSale, second: FOLLOW_UP, rows: "services" },
];
for (const { name, step, words, ask, second, rows } of SECOND_QUESTIONS) {
  for (const refuse of [false, true]) {
    test(`a question about another ${name} stays open, with its focus, once the first is ${refuse ? "refused" : "saved"}`, async ({ page }) => {
      const api = await stubAdmin(page);
      api[rows][1].active = true;
      await signIn(page, step.route);
      const late = await holdBack(page, step.call, refuse);
      await button(page, step.ask).click();
      await button(page, step.yes).click();
      await late.arrived();
      await button(page, fill(ask, { name: second })).click();
      const other = page.getByRole("group", { name: fill(words.confirmTitle, { name: second }) });
      await expect(button(other, step.keep)).toBeFocused();
      late.release();
      await expect(refuse ? alert(page) : status(page)).not.toHaveText("");
      await expect(other).toBeVisible();
      await expect(button(other, step.keep)).toBeFocused();
      await tab(page, step.yes);
    });
  }
}

// ---- saves without a question: the shift and a doctor's own price ----

const shiftForm = (page, name = RAO) => page.getByRole("form", { name: fill(D.shiftTitle, { name }) });
const openShift = async (page) => {
  await openDetails(page);
  await button(page, fill(D.changeShift, { name: RAO })).click();
  await expect(shiftForm(page)).toBeVisible();
};
const PATCH_RAO = "PATCH /admin/doctors/1";
const SAVES = [
  {
    name: "the shift form",
    call: PATCH_RAO,
    others: [editForm(D, IYER), priceForm(GENERAL), specialtyForm],
    save: async (page) => {
      await openShift(page);
      await shiftForm(page).getByLabel(D.fieldShift).selectOption({ label: OVERNIGHT });
      await button(shiftForm(page), T.common.save).click();
    },
  },
  {
    name: "a doctor's own price",
    call: "PUT /admin/doctors/1/services/1",
    others: [editForm(D, IYER), priceForm(FOLLOW_UP), specialtyForm],
    save: async (page) => {
      await openDetails(page);
      const { form, field } = await priceForm(GENERAL)(page);
      await field.fill("520");
      await button(form, T.common.save).click();
    },
  },
  {
    name: "clearing a doctor's own price",
    call: "PUT /admin/doctors/1/services/2",
    others: [editForm(D, IYER), priceForm(GENERAL), specialtyForm],
    save: async (page) => {
      await openDetails(page);
      await button(page, fill(D.clearPrice, { name: FOLLOW_UP })).click();
    },
  },
];
for (const saved of SAVES)
  for (const refuse of [false, true])
    saved.others.forEach((other, i) =>
      test(`${saved.name}, once ${refuse ? "refused" : "saved"}, leaves another open form and its focus alone (${i + 1})`, async ({ page }) => {
        await stubAdmin(page);
        await signIn(page, "doctors");
        const late = await holdBack(page, saved.call, refuse);
        await saved.save(page);
        await late.arrived();
        const { form, field } = await other(page);
        await expect(field).toBeFocused();
        late.release();
        await expect(refuse ? alert(page) : status(page)).not.toHaveText("");
        await expect(form).toBeVisible();
        await expect(field).toBeFocused();
        await page.keyboard.press("Tab");
        expect(await form.evaluate((el) => el.contains(document.activeElement))).toBe(true);
      }),
    );

for (const [name, route, first, second, words] of [
  ["activating a doctor", "doctors", "PATCH /admin/doctors/2", fill(D.activate, { name: IYER }), editForm(D, RAO)],
  ["activating a branch", "branches", "POST /admin/branches/2/activate", fill(T.branches.activate, { name: "Clinic South" }), editForm(T.branches, "Clinic North")],
  ["putting a service on sale", "services", "PATCH /admin/services/3", fill(T.services.onSale, { name: "Night check" }), editForm(T.services, GENERAL)],
])
  test(`${name} leaves another open form and its focus alone`, async ({ page }) => {
    const api = await stubAdmin(page);
    Object.assign(api.branches[1], { staffed_hours: { days: "daily", from: "08:00", to: "20:00" } });
    api.doctorBranches.add(2);
    await signIn(page, route);
    const late = await holdBack(page, first);
    await button(page, second).click();
    await late.arrived();
    const { form, field } = await words(page);
    await expect(field).toBeFocused();
    late.release();
    await expect(status(page)).not.toHaveText("");
    await expect(form).toBeVisible();
    await expect(field).toBeFocused();
  });

test.describe("a shift another admin changed meanwhile", () => {
  const moveRao = (api) => {
    api.doctors[0].shift_id = 2;
    api.hours[1] = api.hours[1].map((h) => ({ ...h, start_time: "22:00", end_time: "06:00" }));
  };

  test("an untouched form saves nothing and shows the new shift; one chosen afterwards is saved", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "doctors");
    await openShift(page);
    const field = shiftForm(page).getByLabel(D.fieldShift);
    await expect(field).toHaveValue("1");
    moveRao(api);
    await button(shiftForm(page), T.common.save).click(); // Morning, as the page shows
    await expect(alert(page)).toHaveText(fill(D.shiftMoved, { doctor: RAO, shift: "Overnight" }));
    await expect(status(page)).toHaveText("");
    await expect(field).toHaveValue("2");
    await expect(field).toBeFocused();
    await expect(card(page, RAO)).toContainText(fill(D.shift, { name: "Overnight", start: "22:00", end: "06:00" }));
    await expect(card(page, RAO)).toContainText(dayLine("mon", "22:00", "06:00"));
    expect(calls(api, PATCH_RAO)).toBe(0);
    expect(api.doctors[0].shift_id).toBe(2);
    expect(await strangers(page, api)).toEqual([]);
    await tab(page, T.common.save);
    await field.selectOption("1"); // chosen now
    await button(shiftForm(page), T.common.save).click();
    await expect(status(page)).toHaveText(fill(D.shiftChanged, { doctor: RAO, shift: "Morning" }));
    expect(calls(api, PATCH_RAO)).toBe(1);
  });

  test("a double click on Save of an untouched form does not put the old shift back either", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "doctors");
    await openShift(page);
    moveRao(api);
    await button(shiftForm(page), T.common.save).dblclick();
    await expect(alert(page)).toHaveText(fill(D.shiftMoved, { doctor: RAO, shift: "Overnight" }));
    await expect(card(page, RAO)).toContainText(fill(D.shift, { name: "Overnight", start: "22:00", end: "06:00" }));
    expect(calls(api, PATCH_RAO)).toBe(0);
    expect(api.doctors[0].shift_id).toBe(2);
  });

  test("the second press of a slow double click, after the new shift came, does not take the message away", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "doctors");
    await openShift(page);
    moveRao(api);
    const save = button(shiftForm(page), T.common.save);
    const field = shiftForm(page).getByLabel(D.fieldShift);
    await save.click();
    await expect(alert(page)).toHaveText(fill(D.shiftMoved, { doctor: RAO, shift: "Overnight" }));
    await expect(save).toHaveAttribute("aria-disabled", "false");
    const reads = calls(api, "GET /admin/doctors/1");
    await secondPressOn(page, T.common.save);
    await page.evaluate(() => new Promise((done) => setTimeout(done, 200))); // time for a wrong answer to show
    await expect(alert(page)).toHaveText(fill(D.shiftMoved, { doctor: RAO, shift: "Overnight" }));
    await expect(status(page)).toHaveText("");
    await expect(field).toHaveValue("2");
    expect(await shiftForm(page).evaluate((el) => el.contains(document.activeElement))).toBe(true);
    expect(calls(api, "GET /admin/doctors/1")).toBe(reads);
    expect(calls(api, PATCH_RAO)).toBe(0);
    await save.focus();
    await page.keyboard.press("Enter"); // a key press is never a second press
    await expect(status(page)).toHaveText(T.common.nothingChanged);
    await expect(shiftForm(page)).toHaveCount(0);
    expect(calls(api, PATCH_RAO)).toBe(0);
  });

  const AFTERNOON = { name: "Afternoon", start: "14:00", end: "22:00" };
  const moveRaoToNewShift = (api) => {
    api.shifts.push({ id: 7, name: AFTERNOON.name, start_time: AFTERNOON.start, end_time: AFTERNOON.end, crosses_midnight: false });
    api.doctors[0].shift_id = 7;
    api.hours[1] = api.hours[1].map((h) => ({ ...h, start_time: AFTERNOON.start, end_time: AFTERNOON.end }));
  };

  test("a shift added after this page loaded is named in the message, on the card and in the form", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "doctors");
    await openShift(page);
    const field = shiftForm(page).getByLabel(D.fieldShift);
    moveRaoToNewShift(api);
    await button(shiftForm(page), T.common.save).click();
    await expect(alert(page)).toHaveText(fill(D.shiftMoved, { doctor: RAO, shift: AFTERNOON.name }));
    await expect(card(page, RAO)).toContainText(fill(D.shift, AFTERNOON));
    await expect(card(page, RAO)).toContainText(dayLine("mon", AFTERNOON.start, AFTERNOON.end));
    await expect(field).toHaveValue("7");
    await expect(field.locator("option:checked")).toHaveText(fill(D.shiftOption, AFTERNOON));
    await expect(field).toBeFocused();
    expect(calls(api, PATCH_RAO)).toBe(0);
    expect(await strangers(page, api)).toEqual([]);
  });

  test("a new shift that cannot be loaded is said in words, with no blank name, and Save tries again", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "doctors");
    await openShift(page);
    const field = shiftForm(page).getByLabel(D.fieldShift);
    moveRaoToNewShift(api);
    const held = await holdBack(page, "GET /admin/shifts", true);
    held.release();
    await button(shiftForm(page), T.common.save).click();
    await expect(alert(page)).toHaveText(fill(D.shiftMovedUnread, { doctor: RAO }));
    await expect(status(page)).toHaveText("");
    await expect(field.locator("option:checked")).toHaveText(fill(D.shiftOption, { name: "Morning", start: "06:00", end: "14:00" }));
    await expect(field).toBeFocused();
    await expect(card(page, RAO)).toContainText(fill(D.shift, { name: "Morning", start: "06:00", end: "14:00" }));
    expect(calls(api, PATCH_RAO)).toBe(0);
    expect(await strangers(page, api)).toEqual([]);
    await page.unroute("**/admin/shifts");
    await button(shiftForm(page), T.common.save).click();
    await expect(alert(page)).toHaveText(fill(D.shiftMoved, { doctor: RAO, shift: AFTERNOON.name }));
    await expect(field).toHaveValue("7");
    expect(calls(api, PATCH_RAO)).toBe(0);
  });

  test("a shift chosen after the doctor went to a new one is still saved, and a refusal leaves the new one on the card", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "doctors");
    await openShift(page);
    moveRaoToNewShift(api);
    await shiftForm(page).getByLabel(D.fieldShift).selectOption({ label: OVERNIGHT });
    const refused = await holdBack(page, PATCH_RAO, true);
    refused.release();
    await button(shiftForm(page), T.common.save).click();
    await expect(alert(page)).toHaveText(T.common.genericError);
    await expect(card(page, RAO)).toContainText(fill(D.shift, AFTERNOON));
    await page.unroute("**/admin/doctors/1");
    await button(shiftForm(page), T.common.save).click();
    await expect(status(page)).toHaveText(fill(D.shiftChanged, { doctor: RAO, shift: "Overnight" }));
    expect(api.doctors[0].shift_id).toBe(2);
  });

  test("choosing the shift they already have changes nothing, and the page shows it with its hours", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "doctors");
    await openShift(page);
    moveRao(api);
    await shiftForm(page).getByLabel(D.fieldShift).selectOption({ label: OVERNIGHT });
    await button(shiftForm(page), T.common.save).click();
    await expect(status(page)).toHaveText(T.common.nothingChanged);
    expect(calls(api, PATCH_RAO)).toBe(0);
    await expect(shiftForm(page)).toHaveCount(0);
    await expect(card(page, RAO)).toContainText(fill(D.shift, { name: "Overnight", start: "22:00", end: "06:00" }));
    await expect(card(page, RAO)).toContainText(dayLine("mon", "22:00", "06:00"));
    await expect(card(page, RAO)).not.toContainText(dayLine("mon", "06:00", "14:00"));
    await expect(button(page, fill(D.changeShift, { name: RAO }))).toBeFocused();
    await tab(page, fill(D.changeSpecialty, { name: RAO }));
  });
});

test.describe("a price another admin changed meanwhile", () => {
  const link = (api, id) => api.links[1].find((l) => l.service_id === id);
  const now = (price, service) => (price === null ? fill(D.priceMovedCleared, { doctor: RAO, service }) : fill(D.priceMoved, { doctor: RAO, service, price }));
  const own = (price) => (price === null ? D.noOwnPrice : fill(D.ownPrice, { price }));

  for (const [service, id, before, after] of [
    [FOLLOW_UP, 2, "450.00", "600.00"],
    [FOLLOW_UP, 2, "450.00", null],
    [GENERAL, 1, null, "700.00"],
  ])
    test(`an untouched form showing ${before} saves nothing and shows ${after}; a price typed afterwards is saved`, async ({ page }) => {
      const api = await stubAdmin(page);
      const put = `PUT /admin/doctors/1/services/${id}`;
      await signIn(page, "doctors");
      await openDetails(page);
      const { form, field } = await priceForm(service)(page);
      await expect(field).toHaveValue(before ?? "");
      link(api, id).price_override = after;
      await button(form, T.common.save).click();
      await expect(alert(page)).toHaveText(now(after, service));
      await expect(field).toHaveValue(after ?? "");
      await expect(field).toBeFocused();
      const row = page.getByRole("listitem").filter({ has: page.getByRole("heading", { name: service, level: 4, exact: true }) }).last();
      await expect(row).toContainText(own(after));
      expect(calls(api, put)).toBe(0);
      expect(link(api, id).price_override).toBe(after);
      expect(await strangers(page, api)).toEqual([]);
      await tab(page, T.common.save);
      await field.fill("810.00"); // typed now
      await button(form, T.common.save).click();
      await expect(status(page)).toHaveText(fill(D.priceSaved, { doctor: RAO, price: "810.00", service }));
      expect(calls(api, put)).toBe(1);
    });

  test("an untouched form of a service that is no longer offered does not offer it again", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "doctors");
    await openDetails(page);
    const { form } = await priceForm(FOLLOW_UP)(page);
    api.links[1] = api.links[1].filter((l) => l.service_id !== 2);
    await button(form, T.common.save).click();
    await expect(alert(page)).toHaveText(fill(D.priceGone, { doctor: RAO, service: FOLLOW_UP }));
    await expect(form).toHaveCount(0);
    await expect(page.getByRole("heading", { name: FOLLOW_UP, level: 4, exact: true })).toHaveCount(0);
    await expect(page.getByRole("heading", { name: D.servicesTitle, level: 3, exact: true })).toBeFocused();
    expect(calls(api, "PUT /admin/doctors/1/services/2")).toBe(0);
  });
});

test("the shift and price refusals show none of the extra fields the API might send", async ({ page }) => {
  const api = await stubAdmin(page, { leak: true });
  api.shiftConflicts = [{ id: 9, label: LEAK.appointments[0].label }];
  await signIn(page, "doctors");
  await SAVES[0].save(page);
  await expect(alert(page)).not.toHaveText("");
  await expectNoLeak(page);
  const { form, field } = await priceForm(GENERAL)(page);
  await field.fill("-1");
  await button(form, T.common.save).click();
  await expect(alert(page)).toHaveText(T.common.priceFormat);
  await expectNoLeak(page);
});

// ---- the two questions about an open authenticator secret ----

test.describe("with a new account's secret open", () => {
  const LEAVING = [
    { name: "closing it", ask: U.enrolClose, title: U.enrolCloseTitle, keep: U.enrolCloseKeep, yes: U.enrolCloseYes },
    { name: "signing out", ask: T.site.signOut, title: U.signOutTitle, keep: U.signOutKeep, yes: U.signOutYes },
  ];
  async function create(page) {
    const api = await stubAdmin(page);
    await signIn(page, "users");
    await button(page, U.add).click();
    const form = page.getByRole("form", { name: U.addTitle });
    await form.getByLabel(U.fieldEmail).fill(NEW.email);
    await form.getByLabel(U.fieldPassword).fill(NEW.password);
    await form.getByLabel(U.fieldRole).selectOption({ label: U.roles.admin });
    await button(form, T.common.save).click();
    await expect(button(page, U.enrolClose)).toBeVisible();
    return api;
  }

  for (const step of LEAVING) {
    test(`${step.name}: an old error goes when the question is asked, and stays gone after 'no'`, async ({ page }) => {
      await create(page);
      (await holdBack(page, "POST /staff/users/2/unlock", true)).release();
      await button(page, fill(U.unlock, { email: DESK })).click();
      await button(page, U.confirmYes).click();
      await expect(alert(page)).toHaveText(T.common.genericError);
      await button(page, step.ask).click();
      await expect(question(page, step)).toBeVisible();
      await expect(alert(page)).toHaveText("");
      await button(page, step.keep).click();
      await expect(alert(page)).toHaveText("");
    });

    test(`${step.name}: a double click only asks, and leaves focus on the safe choice`, async ({ page }) => {
      const api = await create(page);
      await button(page, step.ask).dblclick();
      await expect(question(page, step)).toBeVisible();
      await expect(button(page, step.keep)).toBeFocused();
      await tab(page, step.yes);
      expect(api.logouts.length).toBe(0);
      const html = await page.content();
      expect(html.includes(ENROLMENT.totp_secret)).toBe(false); // still hidden, and never printed here
    });

    for (const answer of ["keep", "yes"])
      test(`${step.name}: the second press of a double click that lands on '${answer}' answers nothing`, async ({ page }) => {
        const api = await create(page);
        await button(page, step.ask).click();
        await expect(button(page, step.keep)).toBeFocused();
        await secondPressOn(page, step[answer]);
        await expect(question(page, step)).toBeVisible();
        await expect(button(page, step.keep)).toBeFocused();
        await tab(page, step.yes);
        expect(api.logouts.length).toBe(0);
      });
  }
});
