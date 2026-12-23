import { expect, test } from "@playwright/test";
import { CONTRACT, CREDENTIALS, LEAK, T, TOKEN, fill, signIn, stubAdmin } from "./admin-stub.js";

// An account's role and turning it off and on (#171, over PATCH /admin/users/{id} from #195). Real
// clicks and real keys; the API is stubbed from the contract fixture. The axe scan is in a11y.spec.js.
const U = T.users;
const ME = "first.admin@example.test"; // the signed-in admin
const DESK = "desk@example.test"; // staff at Clinic North, locked
const SECOND = "second.admin@example.test"; // an active admin
const PATCH_DESK = "PATCH /admin/users/2";
const PATCH_SECOND = "PATCH /admin/users/5";

const heading = (page, name, level = 1) => page.getByRole("heading", { level, name, exact: true });
const status = (page) => page.getByRole("status");
const alert = (page) => page.getByRole("alert");
const card = (page, name) => page.getByRole("listitem").filter({ has: page.getByRole("heading", { name, level: 2, exact: true }) });
const button = (scope, name) => scope.getByRole("button", { name, exact: true });
const named = (template, email) => fill(template, { email });
const calls = (api, call) => api.calls.filter((c) => c === call).length;
const form = (page) => page.getByRole("form", { name: named(U.toStaffFormTitle, SECOND) });
const branch = (page) => form(page).getByLabel(U.fieldBranch);

async function start(page, options) {
  const api = await stubAdmin(page, options);
  api.users.push({ id: 5, role: "admin", branch_id: null, name: "Second Admin", email: SECOND, last_login_at: null, locked: false, active: true });
  await signIn(page, "users");
  await expect(card(page, "Second Admin")).toBeVisible();
  return api;
}
// Opens "make staff" for the second admin, chooses a branch and asks, up to the confirm step.
async function askStaff(page, name = "Clinic North") {
  await button(page, named(U.toStaff, SECOND)).click();
  await branch(page).selectOption({ label: name });
  await button(form(page), T.common.save).click();
  await expect(button(page, U.toStaffYes)).toBeVisible();
}
async function goTo(page, route) {
  await page.getByRole("link", { name: T.nav[route], exact: true }).click();
  await expect(heading(page, T[route].title)).toBeVisible();
}
// Holds the next answer to `name`, until release.
const holdNext = (api, name) => {
  let release;
  api.hold = (call) => (call === name && !release ? new Promise((resolve) => (release = resolve)) : undefined);
  return { arrived: () => expect.poll(() => typeof release).toBe("function"), release: () => release() };
};
const settle = (page) => page.evaluate(() => new Promise((done) => setTimeout(done, 80)));
const focusName = (page) =>
  page.evaluate(() => {
    const el = document.activeElement;
    return (el?.getAttribute("aria-label") ?? el?.labels?.[0]?.textContent ?? el?.textContent ?? "").trim();
  });
const tab = async (page, expected, key = "Tab") => {
  await page.keyboard.press(key);
  expect(await focusName(page)).toBe(expected);
};

// Every change with its confirm step: what it asks, says and sends.
const CHANGES = [
  { what: "staff to admin", call: PATCH_DESK, name: "Test Desk", opener: named(U.toAdmin, DESK), ask: (page) => button(page, named(U.toAdmin, DESK)).click(), title: named(U.toAdminTitle, DESK), body: U.toAdminBodyLocked, keep: U.toAdminKeep, yes: U.toAdminYes, saved: named(U.toAdminSaved, DESK), sends: { role: "admin" }, shows: "Role: Admin" },
  { what: "admin to staff", call: PATCH_SECOND, name: "Second Admin", opener: named(U.toStaff, SECOND), ask: askStaff, title: fill(U.toStaffTitle, { email: SECOND, branch: "Clinic North" }), body: U.toStaffBody, keep: U.toStaffKeep, yes: U.toStaffYes, saved: fill(U.toStaffSaved, { email: SECOND, branch: "Clinic North" }), sends: { role: "staff", branch_id: 1 }, shows: "Role: Staff" },
  { what: "turn off", call: PATCH_SECOND, name: "Second Admin", opener: named(U.turnOff, SECOND), ask: (page) => button(page, named(U.turnOff, SECOND)).click(), title: named(U.turnOffTitle, SECOND), body: U.turnOffBody, keep: U.turnOffKeep, yes: U.turnOffYes, saved: named(U.turnOffSaved, SECOND), sends: { active: false }, shows: U.statusInactive },
  { what: "turn on", call: PATCH_SECOND, off: true, name: "Second Admin", opener: named(U.turnOn, SECOND), ask: (page) => button(page, named(U.turnOn, SECOND)).click(), title: named(U.turnOnTitle, SECOND), body: U.turnOnBody, keep: U.turnOnKeep, yes: U.turnOnYes, saved: named(U.turnOnSaved, SECOND), sends: { active: true }, shows: U.statusActive },
];
async function startFor(page, change, options) {
  const api = await start(page, options);
  if (change.off) {
    api.users.at(-1).active = false;
    await goTo(page, "branches");
    await goTo(page, "users");
    await expect(card(page, change.name)).toBeVisible();
  }
  return api;
}

test("every account says in words whether it is on, and only staff and admin accounts can be changed", async ({ page }) => {
  const api = await start(page);
  await expect(page.getByText(U.statusActive, { exact: true })).toHaveCount(5);
  await expect(card(page, "Test Desk").getByRole("button")).toHaveText([named(U.unlock, DESK), named(U.toAdmin, DESK), named(U.turnOff, DESK)]);
  await expect(card(page, "Second Admin").getByRole("button")).toHaveText([named(U.toStaff, SECOND), named(U.turnOff, SECOND)]);
  await expect(card(page, "No name (privacy@example.test)").getByRole("button")).toHaveCount(0);
  await expect(card(page, "Test Operator").getByRole("button")).toHaveText([named(U.unlock, "operator@example.test")]);
  api.users.at(-1).active = false;
  await goTo(page, "branches");
  await goTo(page, "users");
  await expect(card(page, "Second Admin")).toContainText(U.statusInactive);
  await expect(card(page, "Second Admin").getByRole("button")).toHaveText([named(U.toStaff, SECOND), named(U.turnOn, SECOND)]);
});

for (const change of CHANGES)
  test.describe(change.what, () => {
    test("asks first, says what will happen, sends only this change and shows it", async ({ page }) => {
      const api = await startFor(page, change);
      await change.ask(page);
      const group = page.getByRole("group", { name: change.title, exact: true });
      await expect(group).toContainText(change.body);
      await expect(button(page, change.keep)).toBeFocused(); // never the confirm action
      expect(calls(api, change.call)).toBe(0);
      await button(page, change.yes).click();
      await expect(status(page)).toHaveText(change.saved);
      await expect(group).toHaveCount(0);
      await expect(heading(page, change.name, 2)).toBeFocused();
      await expect(card(page, change.name)).toContainText(change.shows);
      expect(calls(api, change.call)).toBe(1);
      expect(api.bodies.at(-1)).toEqual({ method: "PATCH", path: change.call.slice(6), body: change.sends });
    });

    test("a double click on Yes saves once; No, Escape and the other buttons wait", async ({ page }) => {
      const api = await startFor(page, change);
      await change.ask(page);
      const late = holdNext(api, change.call);
      await button(page, change.yes).dblclick();
      await late.arrived();
      await expect(button(page, change.yes)).toHaveAttribute("aria-disabled", "true");
      await expect(button(page, change.keep)).toHaveAttribute("aria-disabled", "true");
      await button(page, change.keep).click({ force: true });
      await page.keyboard.press("Escape");
      await expect(button(page, named(U.turnOff, ME))).toHaveAttribute("aria-disabled", "true");
      await button(page, named(U.turnOff, ME)).click({ force: true });
      await expect(button(page, change.yes)).toBeVisible();
      await expect(page.getByRole("group", { name: named(U.turnOffTitle, ME) })).toHaveCount(0);
      late.release();
      await expect(status(page)).toHaveText(change.saved);
      expect(calls(api, change.call)).toBe(1);
    });

    test("an ended session leaves no stale notice or question after signing in again", async ({ page }) => {
      const api = await startFor(page, change);
      await change.ask(page);
      api.expire = true;
      await button(page, change.yes).click();
      await expect(heading(page, T.login.title)).toBeFocused();
      await expect(alert(page)).toHaveText(T.session.expired);
      api.expire = false;
      await page.getByLabel(T.login.email).fill(CREDENTIALS.email);
      await page.getByLabel(T.login.password).fill(CREDENTIALS.password);
      await page.getByLabel(T.login.code).fill(CREDENTIALS.code);
      await button(page, T.login.submit).click();
      await goTo(page, "users");
      await expect(button(page, change.opener)).toBeVisible();
      await expect(alert(page)).toHaveText("");
      await expect(status(page)).toHaveText("");
      await expect(button(page, change.yes)).toHaveCount(0);
    });

    for (const refused of [false, true])
      test(`${refused ? "refused" : "accepted"} after the admin went to another page, it announces nothing there`, async ({ page }) => {
        const api = await startFor(page, change);
        await change.ask(page);
        if (refused) api.users = api.users.filter((u) => u.id !== Number(change.call.at(-1)));
        const late = holdNext(api, change.call);
        await button(page, change.yes).click();
        await late.arrived();
        await goTo(page, "branches");
        late.release();
        await settle(page);
        await expect(status(page)).toHaveText("");
        await expect(alert(page)).toHaveText("");
        await expect(heading(page, T.branches.title)).toBeFocused();
      });

    test("a save, done or refused, leaves focus in the Add account form", async ({ page }) => {
      const api = await startFor(page, change);
      await button(page, U.add).click();
      const name = page.getByRole("form", { name: U.addTitle }).getByLabel(U.fieldName);
      await change.ask(page);
      const target = api.users.find((u) => u.id === Number(change.call.at(-1)));
      for (const refused of [true, false]) {
        api.users = refused ? api.users.filter((u) => u !== target) : [...api.users, target];
        if (!refused) {
          await settle(page); // the list read after the refusal no longer has the account
          await goTo(page, "branches");
          await goTo(page, "users");
          await button(page, U.add).click();
          await change.ask(page);
        }
        const late = holdNext(api, change.call);
        await button(page, change.yes).click();
        await late.arrived();
        await name.focus();
        late.release();
        await expect(refused ? alert(page) : status(page)).not.toHaveText("");
        await settle(page);
        await expect(name).toBeFocused();
      }
    });

    test("no answer: says the change may not have been made, and reads the list again", async ({ page }) => {
      const api = await startFor(page, change);
      await change.ask(page);
      await page.route(`**${change.call.slice(6)}`, (route) => route.abort());
      const lists = calls(api, "GET /admin/users");
      await button(page, change.yes).click();
      await expect(alert(page)).toHaveText(U.changeUnsure);
      await expect(button(page, change.yes)).toHaveCount(0);
      await expect.poll(() => calls(api, "GET /admin/users")).toBe(lists + 1);
      if (change.what === "admin to staff") await expect(branch(page)).toBeFocused();
      else await expect(button(page, change.opener)).toBeFocused();
    });

    test("keyboard only: ask, go back with Escape, ask, confirm, and Tab goes on (NFR-17)", async ({ page }) => {
      await startFor(page, change);
      await button(page, change.opener).focus();
      const ask = async () => {
        await page.keyboard.press("Enter");
        if (change.what !== "admin to staff") return;
        await expect(branch(page)).toBeFocused();
        await page.keyboard.type("Clinic North");
        await tab(page, T.common.save);
        await page.keyboard.press("Enter");
      };
      await ask();
      await expect(button(page, change.keep)).toBeFocused();
      await page.keyboard.press("Escape");
      if (change.what === "admin to staff") {
        await expect(button(form(page), T.common.save)).toBeFocused();
        await page.keyboard.press("Enter");
      } else {
        await expect(button(page, change.opener)).toBeFocused();
        await ask();
      }
      await expect(button(page, change.keep)).toBeFocused();
      await tab(page, change.yes);
      await page.keyboard.press("Enter");
      await expect(status(page)).toHaveText(change.saved);
      await expect(heading(page, change.name, 2)).toBeFocused();
      const next = { "staff to admin": named(U.unlock, DESK), "admin to staff": named(U.toAdmin, SECOND) }[change.what] ?? named(U.toStaff, SECOND);
      await tab(page, next);
    });
  });

test.describe("the branch of a new staff account", () => {
  test("is asked for only from admin to staff; none chosen is asked for in words", async ({ page }) => {
    const api = await start(page);
    await button(page, named(U.toAdmin, DESK)).click();
    await expect(page.getByLabel(U.fieldBranch)).toHaveCount(0);
    await button(page, named(U.toStaff, SECOND)).click();
    await expect(button(page, U.toAdminYes)).toHaveCount(0); // one question at a time
    await expect(branch(page)).toBeFocused();
    await expect(branch(page).locator("option")).toHaveText([U.chooseBranch, "Clinic North", "Clinic South"]);
    await button(form(page), T.common.save).click();
    await expect(alert(page)).toHaveText(U.branchFirst);
    await expect(branch(page)).toBeFocused();
    await expect(branch(page)).toHaveAttribute("aria-invalid", "true");
    await button(form(page), T.common.cancel).click();
    await expect(form(page)).toHaveCount(0);
    await expect(button(page, named(U.toStaff, SECOND))).toBeFocused();
    expect(calls(api, PATCH_SECOND)).toBe(0);
  });

  test("another choice takes the question back, and an old error is gone once it is asked", async ({ page }) => {
    const api = await start(page);
    await button(page, named(U.toStaff, SECOND)).click();
    await button(form(page), T.common.save).click();
    await expect(alert(page)).toHaveText(U.branchFirst);
    await branch(page).selectOption({ label: "Clinic North" });
    await button(form(page), T.common.save).click();
    await expect(button(page, U.toStaffKeep)).toBeFocused();
    await expect(alert(page)).toHaveText("");
    await expect(branch(page)).not.toHaveAttribute("aria-invalid", "true");
    await branch(page).selectOption({ label: "Clinic South" });
    await expect(button(page, U.toStaffYes)).toHaveCount(0);
    await button(form(page), T.common.save).click();
    await button(page, U.toStaffYes).click();
    await expect(card(page, "Second Admin")).toContainText("Branch: Clinic South");
    expect(api.bodies.at(-1).body).toEqual({ role: "staff", branch_id: 2 });
  });

  test("a branch that is gone is told in words, with the form still open", async ({ page }) => {
    const api = await start(page);
    await askStaff(page, "Clinic South");
    api.branches.splice(1, 1);
    await button(page, U.toStaffYes).click();
    await expect(alert(page)).toHaveText(U.accountOrBranchGone);
    await expect(branch(page)).toBeFocused();
    await expect(button(page, U.toStaffYes)).toHaveCount(0);
  });
});

test.describe("refusals in plain words", () => {
  const refuse = async (page, words) => {
    await expect(alert(page)).toHaveText(words);
    await expect(alert(page)).not.toContainText(/_|\d|undefined/); // no code or id
    await expect(status(page)).toHaveText("");
  };

  test("your own account: turning it off or making it staff needs another admin", async ({ page }) => {
    await start(page);
    await button(page, named(U.turnOff, ME)).click();
    await button(page, U.turnOffYes).click();
    await refuse(page, T.errors.cannot_change_self);
    await expect(button(page, named(U.turnOff, ME))).toBeFocused();
    await expect(card(page, "First Admin")).toContainText(U.statusActive);
    await button(page, named(U.toStaff, ME)).click();
    await expect(alert(page)).toHaveText(""); // the old error never stays beside a new question
    const mine = page.getByRole("form", { name: named(U.toStaffFormTitle, ME) });
    await mine.getByLabel(U.fieldBranch).selectOption({ label: "Clinic North" });
    await button(mine, T.common.save).click();
    await button(page, U.toStaffYes).click();
    await refuse(page, T.errors.cannot_change_self);
    await expect(card(page, "First Admin")).toContainText("Role: Admin");
    // The unlock question clears it too.
    await button(page, named(U.unlock, DESK)).click();
    await expect(alert(page)).toHaveText("");
  });

  test("the last active admin cannot be turned off or made staff", async ({ page }) => {
    const api = await start(page);
    api.users[0].active = false; // another admin turned the caller off as this was sent
    await button(page, named(U.turnOff, SECOND)).click();
    await button(page, U.turnOffYes).click();
    await refuse(page, T.errors.last_active_admin);
    await askStaff(page);
    await button(page, U.toStaffYes).click();
    await refuse(page, T.errors.last_active_admin);
    expect(api.users.at(-1)).toMatchObject({ active: true, role: "admin" });
  });

  test("a caller who is no longer an admin is told so", async ({ page }) => {
    const api = await start(page);
    api.users[0].role = "staff";
    await button(page, named(U.turnOff, DESK)).click();
    await button(page, U.turnOffYes).click();
    await refuse(page, U.noLongerAdmin);
  });

  test("an account that is gone is told in words", async ({ page }) => {
    const api = await start(page);
    await button(page, named(U.turnOff, DESK)).click();
    api.users.splice(1, 1);
    await button(page, U.turnOffYes).click();
    await refuse(page, T.errors.not_found);
  });

  test("made staff at another branch meanwhile: says the branch did not change, and shows the account as it is", async ({ page }) => {
    const api = await start(page);
    await askStaff(page, "Clinic South");
    Object.assign(api.users.at(-1), { role: "staff", branch_id: 1 });
    await button(page, U.toStaffYes).click();
    await refuse(page, U.alreadyStaff);
    await expect(card(page, "Second Admin")).toContainText("Branch: Clinic North");
    await expect(form(page)).toHaveCount(0); // the question no longer applies
    await expect(heading(page, "Second Admin", 2)).toBeFocused();
  });
});

test.describe("late lists and the lock", () => {
  test("a list asked for before a change and answered after it does not undo it", async ({ page }) => {
    const api = await start(page);
    const waiting = [];
    api.hold = (name) => (name === "GET /admin/users" ? new Promise((resolve) => waiting.push(resolve)) : undefined);
    await button(page, named(U.unlock, DESK)).click();
    await button(page, U.confirmYes).click();
    await expect.poll(() => waiting.length).toBe(1);
    await button(page, named(U.turnOff, SECOND)).click();
    await button(page, U.turnOffYes).click();
    await expect(card(page, "Second Admin")).toContainText(U.statusInactive);
    await expect.poll(() => waiting.length).toBe(2);
    waiting[0]();
    await settle(page);
    await expect(card(page, "Second Admin")).toContainText(U.statusInactive);
    waiting[1]();
    await settle(page);
    await expect(card(page, "Second Admin")).toContainText(U.statusInactive);
  });

  test("a question never turns into the opposite one when a late list shows the change was already made", async ({ page }) => {
    const api = await start(page);
    const late = holdNext(api, "GET /admin/users");
    api.users.at(-1).active = false; // by another admin
    await button(page, named(U.unlock, DESK)).click();
    await button(page, U.confirmYes).click();
    await late.arrived();
    await button(page, named(U.turnOff, SECOND)).click();
    await expect(button(page, U.turnOffKeep)).toBeFocused();
    late.release();
    await expect(card(page, "Second Admin")).toContainText(U.statusInactive);
    await expect(button(page, U.turnOffYes)).toHaveCount(0);
    await expect(button(page, U.turnOnYes)).toHaveCount(0);
    await expect(heading(page, "Second Admin", 2)).toBeFocused();
  });

  test("a failed refresh after a change says the list may be out of date", async ({ page }) => {
    await start(page);
    await page.route("**/admin/users", (route) => route.abort());
    await button(page, named(U.turnOff, SECOND)).click();
    await button(page, U.turnOffYes).click();
    await expect(status(page)).toHaveText(named(U.turnOffSaved, SECOND));
    await expect(page.getByText(U.listStale)).toBeVisible();
    await expect(card(page, "Second Admin")).toContainText(U.statusInactive);
  });

  const ON = "at once, even where they are already signed in";
  const OFF = "stays turned off, so they cannot sign in";
  const LOCKED = "still locked, so they cannot sign in";
  const AGAIN = "can sign in again";
  const PROMISES = [ON, AGAIN];
  for (const [what, state, opener, says] of [
    ["make admin, on and unlocked", { active: true, locked: false }, U.toAdmin, ON],
    ["make admin, locked", { active: true, locked: true }, U.toAdmin, LOCKED],
    ["make admin, off", { active: false, locked: false }, U.toAdmin, OFF],
    ["make admin, off and locked", { active: false, locked: true }, U.toAdmin, OFF],
    ["turn on, unlocked", { active: false, locked: false }, U.turnOn, AGAIN],
    ["turn on, locked", { active: false, locked: true }, U.turnOn, LOCKED],
  ])
    test(`the question promises only the access the account will have: ${what}`, async ({ page }) => {
      const api = await stubAdmin(page);
      Object.assign(api.users[1], state);
      await signIn(page, "users");
      await button(page, named(opener, DESK)).click();
      const group = card(page, "Test Desk").getByRole("group");
      await expect(group).toContainText(says);
      for (const promise of PROMISES.filter((p) => p !== says)) await expect(group).not.toContainText(promise);
    });

  test("no notice says a locked or turned-off account can sign in", async ({ page }) => {
    await start(page);
    await button(page, named(U.turnOff, DESK)).click();
    await button(page, U.turnOffYes).click();
    await expect(status(page)).toHaveText(named(U.turnOffSaved, DESK));
    await button(page, named(U.turnOn, DESK)).click();
    await button(page, U.turnOnYes).click();
    await expect(status(page)).toHaveText(named(U.turnOnLocked, DESK));
    await button(page, named(U.turnOff, DESK)).click();
    await button(page, U.turnOffYes).click();
    await expect(status(page)).toHaveText(named(U.turnOffSaved, DESK));
    await button(page, named(U.unlock, DESK)).click();
    await button(page, U.confirmYes).click();
    await expect(status(page)).toHaveText(named(U.unlockedOff, DESK));
  });
});

test("the stub answers a change with the account's row as the contract has it", async ({ page }) => {
  await start(page);
  await button(page, named(U.turnOff, DESK)).click();
  const answered = page.waitForResponse((r) => r.request().method() === "PATCH");
  await button(page, U.turnOffYes).click();
  expect(Object.keys(await (await answered).json())).toEqual(CONTRACT.userFields);
});

test("no patient field an API might add is shown, and nothing secret is logged (STF-08, STF-16)", async ({ page }) => {
  const logged = [];
  page.on("console", (m) => logged.push(m.text()));
  page.on("pageerror", (e) => logged.push(String(e)));
  await start(page, { leak: true });
  const values = [LEAK.patient_name, LEAK.patient_phone, LEAK.transcript, LEAK.message_body];
  const clean = async () => {
    const html = await page.content();
    expect(values.some((v) => html.includes(v))).toBe(false);
  };
  await askStaff(page);
  await clean();
  await button(page, U.toStaffYes).click();
  await expect(status(page)).toHaveText(fill(U.toStaffSaved, { email: SECOND, branch: "Clinic North" }));
  await clean();
  await button(page, named(U.turnOff, ME)).click();
  await button(page, U.turnOffYes).click();
  await expect(alert(page)).toHaveText(T.errors.cannot_change_self);
  await clean();
  expect(logged.some((line) => [...values, TOKEN, CREDENTIALS.password].some((v) => line.includes(v)))).toBe(false);
});

const textLeaves = (node) => (typeof node === "string" ? [node] : Object.values(node).flatMap(textLeaves));
const WORDING = textLeaves(T).map((t) => new RegExp(`^${t.trim().replace(/[.*+?^$()|[\]\\]/g, "\\$&").replace(/\{\w+\}/g, ".+?")}$`, "s"));

test("every word on the cards, the form and the confirm steps is in the wording file or the API's data", async ({ page }) => {
  const api = await start(page);
  const strangers = async () => {
    const data = [...api.users.flatMap((u) => [u.name, u.email]), ...api.branches.map((b) => b.name)];
    const found = await page.getByRole("list", { name: U.listLabel }).evaluate((root) => {
      const out = [];
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      for (let n = walker.nextNode(); n; n = walker.nextNode()) if (n.textContent.trim()) out.push(n.textContent.trim());
      for (const el of root.querySelectorAll("[aria-label]")) out.push(el.getAttribute("aria-label").trim());
      return out;
    });
    return [...found, (await alert(page).textContent()).trim()].filter((t) => t && !WORDING.some((re) => re.test(t)) && !data.includes(t));
  };
  await askStaff(page);
  expect(await strangers()).toEqual([]);
  for (const [opener, yes] of [[named(U.toAdmin, DESK), U.toAdminYes], [named(U.turnOff, ME), U.turnOffYes]]) {
    await button(page, opener).click();
    await expect(button(page, yes)).toBeVisible();
    expect(await strangers()).toEqual([]);
  }
  await button(page, U.turnOffYes).click();
  await expect(alert(page)).not.toHaveText("");
  expect(await strangers()).toEqual([]);
  await heading(page, "Test Desk", 2).evaluate((el) => (el.textContent = "Hard-coded"));
  expect(await strangers()).toEqual(["Hard-coded"]); // the check can fail
});

test.describe("mobile width", () => {
  test.use({ viewport: { width: 360, height: 640 } });
  test("nothing scrolls sideways, even with a long email and branch name", async ({ page }) => {
    const api = await stubAdmin(page);
    const email = `${"longaddress".repeat(8)}@example.test`;
    api.users[0].email = email;
    api.branches[0].name = "Longbranch".repeat(8);
    await signIn(page, "users");
    const overflow = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    await button(page, named(U.toStaff, email)).click();
    expect(await overflow()).toBeLessThanOrEqual(0);
    await page.getByRole("form").getByLabel(U.fieldBranch).selectOption({ label: api.branches[0].name });
    await button(page, T.common.save).click();
    await expect(button(page, U.toStaffKeep)).toBeFocused();
    expect(await overflow()).toBeLessThanOrEqual(0);
    await button(page, named(U.turnOff, email)).click();
    await expect(button(page, U.turnOffKeep)).toBeFocused();
    expect(await overflow()).toBeLessThanOrEqual(0);
  });
});
