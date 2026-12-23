import { expect, test } from "@playwright/test";
import { CONTRACT, CREDENTIALS, ENROLMENT, LEAK, T, TOKEN, fill, signIn, stubAdmin } from "./admin-stub.js";

// Users, unlock and lockout alerts (#171, PR C). Real clicks and real keys, the API stubbed from the
// contract fixture. A password, the TOTP secret and the setup link are never put in an assertion that
// prints them: those checks compare with === or includes() and assert the boolean, or compare key names.
const U = T.users;
const NEW = { name: "New Desk", email: "new.desk@example.test", password: "synthetic-pass-phrase" };
const SECRETS = [NEW.password, ENROLMENT.totp_secret, ENROLMENT.provisioning_uri];

const heading = (page, name, level = 1) => page.getByRole("heading", { level, name });
const status = (page) => page.getByRole("status");
const alert = (page) => page.getByRole("alert");
const card = (page, name) => page.getByRole("listitem").filter({ has: page.getByRole("heading", { name, level: 2, exact: true }) });
const button = (scope, name) => scope.getByRole("button", { name, exact: true });
const addForm = (page) => page.getByRole("form", { name: U.addTitle });
const enrolment = (page) => page.getByRole("region", { name: fill(U.enrolTitle, { email: NEW.email }) });
const unlockName = (email) => fill(U.unlock, { email });
const confirmGroup = (page, email) => page.getByRole("group", { name: fill(U.confirmTitle, { email }) });
const DESK = "desk@example.test";
const OPERATOR = "operator@example.test";

async function openAdd(page) {
  await button(page, U.add).click();
  return addForm(page);
}
async function fillUser(form, { name = NEW.name, email = NEW.email, password = NEW.password, role = U.roles.staff, branch = "Clinic South" } = {}) {
  await form.getByLabel(U.fieldName).fill(name);
  await form.getByLabel(U.fieldEmail).fill(email);
  await form.getByLabel(U.fieldPassword).fill(password);
  await form.getByLabel(U.fieldRole).selectOption(role ? { label: role } : "");
  if (role === U.roles.staff) await form.getByLabel(U.fieldBranch).selectOption(branch ? { label: branch } : "");
}
const save = (form) => button(form, T.common.save).click();
async function createUser(page, details) {
  const form = await openAdd(page);
  await fillUser(form, details);
  await save(form);
  await expect(enrolment(page)).toBeVisible();
}
// Whether any secret is anywhere in the page: its text, its attributes or a form value.
const secretOnPage = (page, secrets = SECRETS) =>
  page.evaluate(
    (list) => {
      const fields = [...document.querySelectorAll("input,textarea,select")].map((el) => el.value);
      return list.some((s) => document.documentElement.outerHTML.includes(s) || document.body.innerText.includes(s) || fields.some((v) => v.includes(s)));
    },
    secrets,
  );
const posts = (api, path) => api.calls.filter((c) => c === `POST ${path}`).length;
const focusedField = (page) => page.evaluate(() => document.activeElement?.getAttribute("data-field") ?? document.activeElement?.tagName);
// Holds each answer to `call`, already worked out, until `release(n)` for the n-th one asked for.
function holdAnswers(api, call) {
  const gates = [];
  api.hold = (name) => (name === call ? new Promise((resolve) => gates.push(resolve)) : undefined);
  return { release: (n) => gates[n](), held: () => gates.length };
}

async function goTo(page, route) {
  await page.getByRole("link", { name: T.nav[route], exact: true }).click();
  await expect(heading(page, T[route].title)).toBeVisible();
}
const signOutGroup = (page) => page.getByRole("group", { name: U.signOutTitle });
async function expectSecretWhenShown(page) {
  await button(page, U.enrolShow).click();
  const shown = await enrolment(page).innerText();
  expect(shown.includes(ENROLMENT.totp_secret) && shown.includes(ENROLMENT.provisioning_uri)).toBe(true);
}
// Saves a new account and holds the answer. The returned function delivers it and waits for the page to read it.
async function saveHeld(page, api) {
  const form = await openAdd(page);
  await fillUser(form);
  const late = holdAnswers(api, "POST /admin/users");
  await save(form);
  await expect.poll(late.held).toBe(1);
  return async () => {
    const answered = page.waitForResponse((r) => r.url().endsWith("/admin/users") && r.request().method() === "POST");
    late.release(0);
    await (await answered).finished();
    await page.evaluate(() => new Promise((done) => setTimeout(done, 50)));
  };
}

test.describe("users list", () => {
  for (const [what, name] of [["an empty", ""], ["a blank", "  "]]) {
    test(`an account with ${what} name is headed by the fallback label with its email, never by nothing`, async ({ page }) => {
      const api = await stubAdmin(page);
      api.users[1].name = name;
      await signIn(page, "users");
      await expect(heading(page, "No name (desk@example.test)", 2)).toBeVisible();
      await expect(page.getByRole("list", { name: U.listLabel }).getByRole("heading", { level: 2 })).toHaveText([
        "First Admin", "No name (desk@example.test)", "No name (privacy@example.test)", "Test Operator",
      ]);
    });
  }

  test("each account shows its role, branch, last sign-in with the full branch date, and whether it is locked", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "users");
    await expect(heading(page, U.title)).toBeFocused();
    await expect(page.getByRole("list", { name: U.listLabel }).getByRole("listitem")).toHaveCount(4);
    const admin = card(page, "First Admin");
    await expect(admin).toContainText("Email: first.admin@example.test");
    await expect(admin).toContainText("Role: Admin");
    await expect(admin).toContainText("Not locked");
    // 18:45 UTC on 1 March is 00:15 on 2 March in India.
    await expect(admin).toContainText(/Last signed in: Monday.*2 March 2026.*12:15.*IST/);
    const desk = card(page, "Test Desk");
    await expect(desk).toContainText("Role: Staff");
    await expect(desk).toContainText("Branch: Clinic North");
    await expect(desk).toContainText("Locked after too many wrong sign-ins");
    // An account with no name is headed by a label that says so, with its email.
    await expect(card(page, "No name (privacy@example.test)")).toContainText("Role: Privacy officer");
    await expect(card(page, "No name (privacy@example.test)")).toContainText("Has not signed in yet");
    await expect(card(page, "Test Operator")).toContainText("Role: Agent operator");
  });

  test("only a locked account offers Unlock (admin-user-change.spec.js has the other buttons)", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "users");
    await expect(heading(page, "Test Desk", 2)).toBeVisible();
    expect(await page.getByRole("list", { name: U.listLabel }).getByRole("button", { name: /^Unlock/ }).allTextContents()).toEqual([unlockName(DESK), unlockName(OPERATOR)]);
  });

  test("a failed load says so and offers no Add button", async ({ page }) => {
    await stubAdmin(page);
    await page.route("**/admin/users", (route) => route.fulfill({ status: 500, json: {} }));
    await signIn(page, "users");
    await expect(page.getByText(T.common.loadFailed)).toBeVisible();
    await expect(button(page, U.add)).toHaveCount(0);
  });
});

test.describe("create an account (story 141)", () => {
  test("staff: the branch is chosen by name; the body is what the API takes; the new account is listed", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "users");
    await createUser(page);
    await expect(status(page)).toHaveText(fill(U.created, { email: NEW.email }));
    const { path, body } = api.bodies.at(-1);
    expect(path).toBe("/admin/users");
    expect(Object.keys(body).sort()).toEqual(["branch_id", "email", "name", "password", "role"]);
    expect([body.role, body.email, body.name, body.branch_id]).toEqual(["staff", NEW.email, NEW.name, 2]);
    expect(body.password === NEW.password).toBe(true);
    await expect(card(page, NEW.name)).toContainText("Branch: Clinic South");
    await expect(card(page, NEW.name)).toContainText(U.neverLogin);
  });

  test("admin: no branch is asked for or sent, and an empty name is left out", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "users");
    const form = await openAdd(page);
    await fillUser(form, { role: U.roles.staff });
    await fillUser(form, { role: U.roles.admin, name: " " }); // a branch chosen before the role changed is not sent
    await expect(form.getByLabel(U.fieldBranch)).toHaveCount(0);
    await save(form);
    await expect(enrolment(page)).toBeVisible();
    expect(Object.keys(api.bodies.at(-1).body).sort()).toEqual(["email", "password", "role"]);
    await expect(card(page, `No name (${NEW.email})`)).toContainText("Role: Admin");
  });

  test("the form offers only the roles the API creates, masks the password and states the API's minimum", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "users");
    const form = await openAdd(page);
    expect(await form.getByLabel(U.fieldRole).locator("option").allTextContents()).toEqual([U.chooseRole, "Staff", "Admin"]);
    await expect(form.getByLabel(U.fieldPassword)).toHaveAttribute("type", "password");
    await expect(form.getByLabel(U.fieldPassword)).toHaveAttribute("autocomplete", "new-password");
    await expect(form.getByLabel(U.fieldPassword)).toHaveAccessibleDescription(U.passwordHelp);
    expect(U.passwordHelp).toContain(`At least ${CONTRACT.limits.password.min_length} characters`);
  });

  test("choices left empty and the API's refusals are in plain words, on their field, and create nothing", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "users");
    const form = await openAdd(page);
    const refused = async (details, message, field) => {
      await fillUser(form, details);
      await save(form);
      await expect(alert(page)).toHaveText(message);
      await expect(form.locator('[aria-invalid="true"]')).toHaveCount(1);
      expect(await focusedField(page)).toBe(field);
      expect(await form.locator('[aria-invalid="true"]').getAttribute("data-field")).toBe(field);
    };
    const tooLong = (field) => fill(T.create.tooLong, { field: T.create.fields[field], max: CONTRACT.limits[field].max_length });
    await refused({ role: null }, U.roleFirst, "role");
    await refused({ branch: null }, U.branchFirst, "branch_id");
    expect(posts(api, "/admin/users")).toBe(0);
    await refused({ email: "not-an-email" }, U.emailFormat, "email");
    await refused({ email: `${"x".repeat(250)}@example.test` }, tooLong("email"), "email");
    await refused({ email: "first.admin@example.test" }, U.emailInUse, "email");
    await refused({ name: "x".repeat(201) }, tooLong("name"), "name");
    await refused({ password: "x".repeat(1025) }, tooLong("password"), "password");
    await refused({ password: "short" }, "The password must be at least 12 characters.", "password");
    expect(api.users).toHaveLength(4);
    await expect(enrolment(page)).toHaveCount(0);
  });

  test("a branch removed meanwhile is told in plain words with focus on Save", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "users");
    const form = await openAdd(page);
    await fillUser(form);
    api.branches.splice(1, 1);
    await save(form);
    await expect(alert(page)).toHaveText(T.create.missing);
    await expect(button(form, T.common.save)).toBeFocused();
  });

  test("Save sends one POST on a double-click, and Cancel does nothing while it runs", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "users");
    const form = await openAdd(page);
    await fillUser(form);
    api.slow = 300;
    await button(form, T.common.save).dblclick();
    await expect(button(form, T.common.save)).toHaveAttribute("aria-disabled", "true");
    await expect(button(form, T.common.cancel)).toHaveAttribute("aria-disabled", "true");
    await button(form, T.common.cancel).click({ force: true });
    await expect(form).toBeVisible();
    await expect(enrolment(page)).toBeVisible();
    expect(posts(api, "/admin/users")).toBe(1);
  });
});

test.describe("the one-time enrolment", () => {
  test("is hidden until asked for, then shows the secret and the link the API gave", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "users");
    await createUser(page);
    await expect(heading(page, fill(U.enrolTitle, { email: NEW.email }), 2)).toBeFocused();
    await expect(button(page, U.add)).toHaveCount(0); // a second account waits until this one is set up
    expect(await secretOnPage(page)).toBe(false);
    await button(page, U.enrolShow).click();
    const shown = await enrolment(page).innerText();
    expect(shown.includes(ENROLMENT.totp_secret)).toBe(true);
    expect(shown.includes(ENROLMENT.provisioning_uri)).toBe(true);
    expect(await secretOnPage(page, [NEW.password])).toBe(false);
    await expect(button(page, U.enrolHide)).toBeFocused();
    await button(page, U.enrolHide).click();
    expect(await secretOnPage(page)).toBe(false);
  });

  test("closing asks first with focus on the safe choice; Escape keeps it; after closing it is gone for good", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "users");
    await createUser(page);
    await button(page, U.enrolShow).click();
    await button(page, U.enrolClose).click();
    await expect(button(page, U.enrolCloseKeep)).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(button(page, U.enrolClose)).toBeFocused();
    await button(page, U.enrolClose).click();
    await button(page, U.enrolCloseYes).click();
    await expect(enrolment(page)).toHaveCount(0);
    await expect(heading(page, NEW.name, 2)).toBeFocused();
    expect(await secretOnPage(page)).toBe(false);
  });

  test("is never in storage, the address or a cookie", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "users");
    await createUser(page);
    await button(page, U.enrolShow).click();
    const kept = await page.evaluate(
      (secrets) => {
        const all = [JSON.stringify({ ...localStorage }), JSON.stringify({ ...sessionStorage }), location.href, document.cookie, JSON.stringify(history.state), document.title].join("\n");
        return secrets.some((s) => all.includes(s));
      },
      SECRETS,
    );
    expect(kept).toBe(false);
  });

  test("another page and back keeps it, hidden again, and only the Users page shows it", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "users");
    await createUser(page);
    await button(page, U.enrolShow).click();
    await goTo(page, "shifts");
    await expect(enrolment(page)).toHaveCount(0);
    expect(await secretOnPage(page)).toBe(false);
    await goTo(page, "users");
    await expect(heading(page, U.title)).toBeFocused();
    await expect(enrolment(page)).toBeVisible();
    expect(await secretOnPage(page)).toBe(false);
    await expectSecretWhenShown(page);
    await button(page, U.enrolClose).click();
    await button(page, U.enrolCloseYes).click();
    await expect(heading(page, NEW.name, 2)).toBeFocused();
    await goTo(page, "shifts");
    await goTo(page, "users");
    await expect(button(page, U.add)).toBeVisible();
    await expect(enrolment(page)).toHaveCount(0);
  });

  test("a create answered on another page keeps it for the return, and announces nothing there", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "users");
    const answer = await saveHeld(page, api);
    await goTo(page, "shifts");
    await answer();
    await expect(status(page)).toHaveText("");
    await expect(heading(page, T.shifts.title)).toBeFocused();
    expect(await secretOnPage(page)).toBe(false);
    await goTo(page, "users");
    await expectSecretWhenShown(page);
    await expect(card(page, NEW.name)).toBeVisible();
  });

  test("a create answered after leaving and coming back shows it with focus, and lists the account", async ({ page }) => {
    const api = await stubAdmin(page);
    const older = structuredClone(api.users);
    await signIn(page, "users");
    const answer = await saveHeld(page, api);
    await goTo(page, "shifts");
    await page.route("**/admin/users", (route) => route.fulfill({ json: { users: older } }), { times: 1 }); // read before the account was written
    await goTo(page, "users");
    await expect(card(page, "Test Desk")).toBeVisible();
    await expect(card(page, NEW.name)).toHaveCount(0);
    await expect(button(page, U.add)).toHaveAttribute("aria-disabled", "true");
    await button(page, U.add).click({ force: true });
    await expect(addForm(page)).toHaveCount(0);
    await answer();
    await expect(heading(page, fill(U.enrolTitle, { email: NEW.email }), 2)).toBeFocused();
    await expect(card(page, NEW.name)).toBeVisible();
    await expectSecretWhenShown(page);
  });

  test("shows, and closes to the page heading, when the lists cannot be loaded on the return", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "users");
    await createUser(page);
    await goTo(page, "shifts");
    await page.route("**/admin/users", (route) => route.fulfill({ status: 500, json: {} }));
    await goTo(page, "users");
    await expect(page.getByText(T.common.loadFailed)).toBeVisible();
    await expectSecretWhenShown(page);
    await button(page, U.enrolClose).click();
    await button(page, U.enrolCloseYes).click();
    await expect(enrolment(page)).toHaveCount(0);
    await expect(heading(page, U.title)).toBeFocused();
  });

  test("signing out with it open asks first, from any page; keeping it loses nothing; yes removes it", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "users");
    await createUser(page);
    await goTo(page, "shifts");
    await button(page, T.site.signOut).click();
    await expect(signOutGroup(page)).toContainText(U.enrolCloseBody);
    await expect(button(page, U.signOutKeep)).toBeFocused();
    await button(page, U.signOutKeep).click();
    await expect(button(page, T.site.signOut)).toBeFocused();
    expect(api.logouts).toHaveLength(0);
    await goTo(page, "users");
    await expectSecretWhenShown(page);
    await button(page, T.site.signOut).click();
    await button(page, U.signOutYes).click();
    await expect(heading(page, T.login.title)).toBeFocused();
    expect(api.logouts).toHaveLength(1);
    expect(await secretOnPage(page)).toBe(false);
    await signInAgain(page);
    await expect(card(page, NEW.name)).toBeVisible();
    await expect(enrolment(page)).toHaveCount(0);
    await expect(signOutGroup(page)).toHaveCount(0);
    expect(await secretOnPage(page)).toBe(false);
  });

  test("signing out while the create runs asks too, and a late answer never reaches the next session", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "users");
    const answer = await saveHeld(page, api);
    await button(page, T.site.signOut).click();
    await expect(button(page, U.signOutKeep)).toBeFocused();
    await button(page, U.signOutYes).click();
    await expect(heading(page, T.login.title)).toBeFocused();
    await signInAgain(page);
    await expect(card(page, "Test Desk")).toBeVisible();
    await answer();
    await expect(enrolment(page)).toHaveCount(0);
    expect(await secretOnPage(page)).toBe(false);
    await button(page, T.site.signOut).click(); // nothing to lose: no question
    await expect(heading(page, T.login.title)).toBeFocused();
  });

  test("closing it, or a refused create, ends the sign-out question", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "users");
    await createUser(page);
    await button(page, T.site.signOut).click();
    await button(page, U.enrolClose).click();
    await button(page, U.enrolCloseYes).click();
    await expect(signOutGroup(page)).toHaveCount(0);
    await expect(heading(page, NEW.name, 2)).toBeFocused();
    const form = await openAdd(page);
    await fillUser(form); // the same email again
    await save(form);
    await expect(alert(page)).toHaveText(U.emailInUse);
    await button(page, T.site.signOut).click();
    await expect(heading(page, T.login.title)).toBeFocused();
  });

  for (const [how, end] of [
    ["a refused session (401)", async (page, api) => {
      api.expire = true;
      await page.getByRole("link", { name: T.nav.shifts, exact: true }).click();
    }],
    ["the idle sign-out", (page) => page.clock.fastForward(1801 * 1000)],
  ]) {
    test(`${how} clears it with no question, and the next sign-in never sees it`, async ({ page }) => {
      await page.clock.install();
      const api = await stubAdmin(page);
      await signIn(page, "users");
      await createUser(page);
      await button(page, U.enrolShow).click();
      await button(page, T.site.signOut).click();
      await expect(signOutGroup(page)).toBeVisible();
      await end(page, api);
      await expect(heading(page, T.login.title)).toBeFocused();
      expect(await secretOnPage(page)).toBe(false);
      api.expire = false;
      await signInAgain(page);
      await goTo(page, "users");
      await expect(card(page, NEW.name)).toBeVisible();
      await expect(enrolment(page)).toHaveCount(0);
      await expect(signOutGroup(page)).toHaveCount(0);
      expect(await secretOnPage(page)).toBe(false);
    });
  }

  test("stays on screen when the list cannot be refreshed after the create", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "users");
    const form = await openAdd(page);
    await fillUser(form);
    await page.route("**/admin/users", (route) => (route.request().method() === "GET" ? route.fulfill({ status: 500, json: {} }) : route.fallback()));
    await save(form);
    await expect(enrolment(page)).toBeVisible();
    await expect(page.getByText(U.listStale)).toBeVisible();
    await button(page, U.enrolClose).click();
    await button(page, U.enrolCloseYes).click();
    await expect(button(page, U.add)).toBeFocused(); // the new account is not in the old list
  });
});

test.describe("unlock (stories 6 to 9, AUTH-23, AUTH-26)", () => {
  test("asks first with focus on the safe choice, then unlocks and focuses the account", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "users");
    await button(page, unlockName(DESK)).click();
    await expect(confirmGroup(page, DESK)).toContainText(U.confirmBody);
    await expect(button(page, U.confirmKeep)).toBeFocused();
    await button(page, U.confirmKeep).click();
    await expect(button(page, unlockName(DESK))).toBeFocused();
    expect(posts(api, "/staff/users/2/unlock")).toBe(0);
    await button(page, unlockName(DESK)).click();
    await button(page, U.confirmYes).click();
    await expect(status(page)).toHaveText(fill(U.unlocked, { email: DESK }));
    await expect(card(page, "Test Desk")).toContainText(U.statusOpen);
    await expect(heading(page, "Test Desk", 2)).toBeFocused();
    await expect(button(page, unlockName(DESK))).toHaveCount(0);
    expect(posts(api, "/staff/users/2/unlock")).toBe(1);
  });

  test("your own account: the API's refusal is shown and the account stays locked", async ({ page }) => {
    const api = await stubAdmin(page);
    api.users[0].locked = true;
    await signIn(page, "users");
    await button(page, unlockName("first.admin@example.test")).click();
    await button(page, U.confirmYes).click();
    await expect(alert(page)).toHaveText("Another admin must unlock your account.");
    await expect(card(page, "First Admin")).toContainText(U.statusLocked);
    await expect(button(page, unlockName("first.admin@example.test"))).toBeFocused();
  });

  test("an account that no longer exists is told in plain words", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "users");
    await button(page, unlockName(DESK)).click();
    api.users.splice(1, 1);
    await button(page, U.confirmYes).click();
    await expect(alert(page)).toHaveText(T.errors.not_found);
  });

  test("a double-click on Yes sends one POST and Yes is aria-disabled while it runs", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "users");
    await button(page, unlockName(DESK)).click();
    api.slow = 300;
    await button(page, U.confirmYes).dblclick();
    await expect(button(page, U.confirmYes)).toHaveAttribute("aria-disabled", "true");
    await expect(status(page)).toHaveText(fill(U.unlocked, { email: DESK }));
    expect(posts(api, "/staff/users/2/unlock")).toBe(1);
  });

  test("No, Escape and the other Unlock buttons do nothing while an unlock runs, so a slow answer keeps its place", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "users");
    await button(page, unlockName(DESK)).click();
    const late = holdAnswers(api, "POST /staff/users/2/unlock");
    await button(page, U.confirmYes).click();
    await expect.poll(late.held).toBe(1);
    await expect(button(page, U.confirmKeep)).toHaveAttribute("aria-disabled", "true");
    await expect(button(page, unlockName(OPERATOR))).toHaveAttribute("aria-disabled", "true");
    await button(page, U.confirmKeep).click({ force: true });
    await expect(confirmGroup(page, DESK)).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(confirmGroup(page, DESK)).toBeVisible();
    await button(page, unlockName(OPERATOR)).click({ force: true });
    await expect(confirmGroup(page, OPERATOR)).toHaveCount(0);
    await expect(confirmGroup(page, DESK)).toBeVisible();
    late.release(0);
    await expect(status(page)).toHaveText(fill(U.unlocked, { email: DESK }));
    await expect(heading(page, "Test Desk", 2)).toBeFocused();
    await expect(button(page, unlockName(OPERATOR))).not.toHaveAttribute("aria-disabled", "true");
  });

  test("a list asked for before the unlock and answered after it does not show the account as locked again", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "users");
    const form = await openAdd(page);
    await fillUser(form);
    const late = holdAnswers(api, "GET /admin/users"); // the refresh after the create
    await save(form);
    await expect(enrolment(page)).toBeVisible();
    await expect.poll(late.held).toBe(1);
    await button(page, unlockName(DESK)).click();
    await button(page, U.confirmYes).click();
    await expect(card(page, "Test Desk")).toContainText(U.statusOpen);
    await expect.poll(late.held).toBe(2); // the unlock asked again
    late.release(1); // the newer answer first
    await expect(card(page, NEW.name)).toBeVisible();
    const older = page.waitForResponse((r) => r.url().endsWith("/admin/users") && r.request().method() === "GET");
    late.release(0);
    await (await older).finished();
    await page.evaluate(() => new Promise((done) => setTimeout(done, 50))); // the page has read it
    await expect(card(page, "Test Desk")).toContainText(U.statusOpen);
  });
});

test.describe("alerts (AUTH-25)", () => {
  test("a lockout shows the staff account, the full branch date and whether it is still locked; newest first", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "alerts");
    await expect(heading(page, T.alerts.title)).toBeFocused();
    const rows = page.getByRole("list", { name: T.alerts.listLabel }).getByRole("listitem");
    await expect(rows).toHaveCount(2);
    await expect(rows.first()).toContainText("Account locked");
    await expect(rows.first()).toContainText("Account: Test Desk, desk@example.test");
    // 19:00 UTC on 1 March is 00:30 on 2 March in India.
    await expect(rows.first()).toContainText(/When: Monday.*2 March 2026.*12:30.*IST/);
    await expect(rows.first()).toContainText(T.alerts.stillLocked);
    await expect(rows.last()).toContainText(T.alerts.accountUnknown);
    await expect(rows.last()).not.toContainText(T.alerts.stillLocked);
    await expect(page.getByRole("main").getByRole("button")).toHaveCount(0);
  });

  test("an unlocked account is not called locked, a kind the page does not know is named in words, and none is said", async ({ page }) => {
    const api = await stubAdmin(page);
    api.users[1].locked = false;
    api.alerts[1].kind = "something_new";
    await signIn(page, "alerts");
    const rows = page.getByRole("list", { name: T.alerts.listLabel }).getByRole("listitem");
    await expect(rows.last()).toContainText(T.alerts.kinds.other);
    await expect(page.getByText(T.alerts.stillLocked)).toHaveCount(0);
    await expect(page.getByText("something_new")).toHaveCount(0);
    api.alerts = [];
    await page.getByRole("link", { name: T.nav.users, exact: true }).click();
    await page.getByRole("link", { name: T.nav.alerts, exact: true }).click();
    await expect(page.getByText(T.alerts.none)).toBeVisible();
  });

  test("a failed load says so", async ({ page }) => {
    await stubAdmin(page);
    await page.route("**/staff/alerts", (route) => route.fulfill({ status: 500, json: {} }));
    await signIn(page, "alerts");
    await expect(page.getByText(T.common.loadFailed)).toBeVisible();
  });
});

// ---- keyboard only (NFR-17): real key presses; each step starts where focus is ----

const focusName = (page) =>
  page.evaluate(() => {
    const el = document.activeElement;
    if (!el) return "";
    return (el.getAttribute("aria-label") ?? el.labels?.[0]?.textContent ?? el.textContent ?? "").trim();
  });
const tab = async (page, expected, key = "Tab") => {
  await page.keyboard.press(key);
  expect(await focusName(page)).toBe(expected);
};

test.describe("keyboard only (NFR-17)", () => {
  test("create an account, a refusal on the way, close the enrolment, and Tab goes on from the new account", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "users");
    await expect(heading(page, U.title)).toBeFocused();
    await expect(button(page, U.add)).toBeVisible(); // the list has loaded
    await tab(page, U.add);
    await page.keyboard.press("Enter");
    await expect(addForm(page).getByLabel(U.fieldName)).toBeFocused();
    await page.keyboard.type(NEW.name);
    await tab(page, U.fieldEmail);
    await page.keyboard.type("not-an-email");
    await tab(page, U.fieldPassword);
    await page.keyboard.type(NEW.password);
    await tab(page, U.fieldRole);
    await page.keyboard.type("Staff");
    await tab(page, U.fieldBranch);
    await page.keyboard.type("Clinic South");
    await tab(page, T.common.save);
    await page.keyboard.press("Enter");
    await expect(alert(page)).toHaveText(U.emailFormat);
    await expect(addForm(page).getByLabel(U.fieldEmail)).toBeFocused();
    await page.keyboard.press("ControlOrMeta+a");
    await page.keyboard.type(NEW.email);
    await page.keyboard.press("Enter");
    await expect(heading(page, fill(U.enrolTitle, { email: NEW.email }), 2)).toBeFocused();
    await tab(page, U.enrolShow);
    await page.keyboard.press("Enter");
    expect(await focusName(page)).toBe(U.enrolHide);
    await tab(page, U.enrolClose);
    await page.keyboard.press("Enter");
    await expect(button(page, U.enrolCloseKeep)).toBeFocused();
    await tab(page, U.enrolCloseYes);
    await page.keyboard.press("Enter");
    await expect(heading(page, NEW.name, 2)).toBeFocused();
    await tab(page, unlockName(OPERATOR), "Shift+Tab");
  });

  test("sign out with the enrolment open: Escape returns to Sign out, Tab reaches yes", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "users");
    await createUser(page);
    await page.getByRole("link", { name: T.nav.audit, exact: true }).focus(); // the last page in the navigation
    await tab(page, T.site.signOut);
    await page.keyboard.press("Enter");
    await expect(button(page, U.signOutKeep)).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(button(page, T.site.signOut)).toBeFocused();
    await tab(page, U.enrolShow);
    await tab(page, T.site.signOut, "Shift+Tab");
    await page.keyboard.press("Enter");
    await expect(button(page, U.signOutKeep)).toBeFocused();
    await tab(page, U.signOutYes);
    await page.keyboard.press("Enter");
    await expect(heading(page, T.login.title)).toBeFocused();
  });

  test("Cancel returns focus to Add account", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "users");
    await button(page, U.add).click();
    await button(page, T.common.cancel).focus();
    await page.keyboard.press("Enter");
    await expect(button(page, U.add)).toBeFocused();
    await tab(page, fill(U.toStaff, { email: "first.admin@example.test" })); // the first account's first button
  });

  test("unlock: keep, then yes, and Tab goes on to the next button of the account", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "users");
    await button(page, fill(U.turnOff, { email: "first.admin@example.test" })).focus();
    await tab(page, unlockName(DESK));
    await page.keyboard.press("Enter");
    await expect(button(page, U.confirmKeep)).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(button(page, unlockName(DESK))).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(button(page, U.confirmKeep)).toBeFocused();
    await tab(page, U.confirmYes);
    await page.keyboard.press("Enter");
    await expect(heading(page, "Test Desk", 2)).toBeFocused();
    await tab(page, fill(U.toAdmin, { email: DESK }));
  });
});

test.describe("no break-glass for an admin (STF-12)", () => {
  test("no page offers or requests a break-glass route, and an admin session that calls one is refused", async ({ page }) => {
    const api = await stubAdmin(page);
    const requested = [];
    page.on("request", (r) => requested.push(new URL(r.url()).pathname));
    const offered = () => page.evaluate(() => /break[\s_-]?glass/i.test(document.documentElement.outerHTML));
    await signIn(page, "users");
    await button(page, unlockName(DESK)).click();
    await expect(confirmGroup(page, DESK)).toBeVisible();
    expect(await offered()).toBe(false);
    await button(page, U.confirmYes).click();
    await expect(status(page)).toHaveText(fill(U.unlocked, { email: DESK }));
    for (const route of Object.keys(T.nav)) {
      await goTo(page, route);
      await page.waitForLoadState("networkidle");
      expect(await offered()).toBe(false);
    }
    expect(requested).toContain("/staff/alerts");
    expect(requested.filter((path) => /break-?glass/i.test(path))).toEqual([]);

    const paths = CONTRACT.breakGlass.routes.map((path) => path.replace("{id}", "2"));
    const answers = await page.evaluate(async (list) => {
      const { api: send } = await import("/src/api.js"); // the portal's own client, with its session
      const body = { reason: "Checking that an admin is refused here." };
      return Promise.all(list.map((path) => send(path, { method: "POST", body }).then(() => "allowed", (e) => `${e.status} ${e.detail?.code}`)));
    }, paths);
    expect(answers).toEqual(["403 forbidden", "403 forbidden"]);
    expect(api.auth.slice(-2).every((sent) => sent === `Bearer ${TOKEN}`)).toBe(true);
  });
});

// ---- no patient data, no secrets, one wording file, the contract's shapes ----

async function signInAgain(page) {
  await page.getByLabel(T.login.email).fill(CREDENTIALS.email);
  await page.getByLabel(T.login.password).fill(CREDENTIALS.password);
  await page.getByLabel(T.login.code).fill(CREDENTIALS.code);
  await button(page, T.login.submit).click();
}

test("no patient field an API might add is shown, only staff routes are asked, and nothing secret is logged", async ({ page }) => {
  await stubAdmin(page, { leak: true });
  const requested = [];
  const logged = [];
  page.on("console", (m) => logged.push(m.text()));
  page.on("pageerror", (e) => logged.push(String(e)));
  page.on("request", (r) => {
    const path = new URL(r.url()).pathname;
    if (["fetch", "xhr"].includes(r.resourceType())) requested.push(path);
  });
  const patientValues = [LEAK.patient_name, LEAK.patient_phone, LEAK.transcript, LEAK.message_body, "Zed Testpatient"];
  const noPatientData = async () => expect(await secretOnPage(page, patientValues)).toBe(false);
  await signIn(page, "users");
  await expect(card(page, "Test Desk")).toBeVisible();
  await noPatientData();
  await createUser(page);
  await button(page, U.enrolShow).click();
  await noPatientData();
  await button(page, unlockName(DESK)).click();
  await noPatientData();
  await button(page, U.confirmYes).click();
  await expect(status(page)).toHaveText(fill(U.unlocked, { email: DESK }));
  await noPatientData();
  await page.getByRole("link", { name: T.nav.alerts, exact: true }).click();
  await expect(page.getByRole("list", { name: T.alerts.listLabel }).getByRole("listitem")).toHaveCount(2);
  await noPatientData();
  const allowed = /^\/(staff\/auth\/login|staff\/alerts|staff\/users\/\d+\/unlock|admin\/(users|branches))$/;
  expect(requested.length).toBeGreaterThan(5);
  expect(requested.filter((p) => !allowed.test(p))).toEqual([]);
  expect(logged.some((line) => [...patientValues, ...SECRETS, TOKEN].some((v) => line.includes(v)))).toBe(false);
});

const textLeaves = (node) => (typeof node === "string" ? [node] : Object.entries(node).filter(([k]) => !k.startsWith("_")).flatMap(([, v]) => textLeaves(v)));
const WORDING = textLeaves(T).map((t) => new RegExp(`^${t.trim().replace(/[.*+?^$()|[\]\\]/g, "\\$&").replace(/\{\w+\}/g, ".+?")}$`, "s"));
// The text on screen that is neither in the wording file nor the API's data. The enrolment values are
// taken out in the page, so a failure can never print them.
async function strangers(page, api) {
  const data = [...api.users.flatMap((u) => [u.name, u.email]), ...api.branches.map((b) => b.name)].filter(Boolean);
  const found = await page.evaluate((secrets) => {
    const out = [];
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let n = walker.nextNode(); n; n = walker.nextNode()) if (!["SCRIPT", "STYLE"].includes(n.parentElement?.tagName) && n.textContent.trim()) out.push(n.textContent.trim());
    for (const el of document.body.querySelectorAll("[aria-label],[title],[placeholder]")) for (const a of ["aria-label", "title", "placeholder"]) if (el.getAttribute(a)) out.push(el.getAttribute(a).trim());
    return out.filter((t) => !secrets.some((s) => t.includes(s)));
  }, SECRETS);
  return found.filter((t) => !WORDING.some((re) => re.test(t)) && !data.includes(t));
}

test("every word on the two pages is in the wording file or the API's data, and the check can fail", async ({ page }) => {
  const api = await stubAdmin(page);
  await signIn(page, "users");
  await expect(card(page, "Test Desk")).toBeVisible();
  expect(await strangers(page, api)).toEqual([]);
  const form = await openAdd(page);
  await fillUser(form, { email: "not-an-email" });
  await save(form);
  await expect(alert(page)).toHaveText(U.emailFormat);
  expect(await strangers(page, api)).toEqual([]);
  await fillUser(form);
  await save(form);
  await button(page, U.enrolShow).click();
  await button(page, U.enrolClose).click();
  await button(page, T.site.signOut).click();
  await button(page, unlockName(DESK)).click();
  expect(await strangers(page, api)).toEqual([]);
  await page.getByRole("link", { name: T.nav.alerts, exact: true }).click();
  await expect(page.getByText(T.alerts.stillLocked)).toBeVisible();
  expect(await strangers(page, api)).toEqual([]);
  await heading(page, T.alerts.title).evaluate((el) => (el.textContent = "Hard-coded"));
  expect(await strangers(page, api)).toEqual(["Hard-coded"]);
});

test("the stub's answers are the contract's shapes", async ({ page }) => {
  const shapes = {};
  await stubAdmin(page);
  page.on("response", async (r) => {
    const path = new URL(r.url()).pathname;
    if (!/^\/(admin\/users|staff\/(alerts|users\/\d+\/unlock))$/.test(path)) return;
    const body = await r.json();
    shapes[`${r.request().method()} ${path}`] = Object.keys((body.users ?? body.alerts)?.[0] ?? body); // key names only
  });
  await signIn(page, "users");
  await createUser(page);
  await button(page, unlockName(DESK)).click();
  await button(page, U.confirmYes).click();
  await expect(status(page)).toHaveText(fill(U.unlocked, { email: DESK }));
  await page.getByRole("link", { name: T.nav.alerts, exact: true }).click();
  await expect(page.getByText(T.alerts.stillLocked)).toHaveCount(0);
  await expect.poll(() => shapes["GET /staff/alerts"]?.length).toBeGreaterThan(0);
  expect(shapes["GET /admin/users"]).toEqual(CONTRACT.userFields);
  expect(shapes["POST /admin/users"]).toEqual(CONTRACT.createdUserFields);
  expect(shapes["GET /staff/alerts"]).toEqual(CONTRACT.alertFields);
  expect(shapes["POST /staff/users/2/unlock"]).toEqual(Object.keys(CONTRACT.unlockAnswer));
});

test.describe("session end and late answers", () => {
  for (const [what, act] of [
    ["a create", async (page, api) => {
      const form = await openAdd(page);
      await fillUser(form);
      api.expire = true;
      await save(form);
    }],
    ["an unlock", async (page, api) => {
      await button(page, unlockName(DESK)).click();
      api.expire = true;
      await button(page, U.confirmYes).click();
    }],
  ]) {
    test(`a session that ends during ${what} leaves no stale alert, form or enrolment after signing in again`, async ({ page }) => {
      const api = await stubAdmin(page);
      await signIn(page, "users");
      await act(page, api);
      await expect(heading(page, T.login.title)).toBeFocused();
      await expect(alert(page)).toHaveText(T.session.expired);
      api.expire = false;
      await signInAgain(page);
      await expect(card(page, "Test Desk")).toBeVisible();
      await expect(alert(page)).toHaveText("");
      await expect(status(page)).toHaveText("");
      await expect(addForm(page)).toHaveCount(0);
      expect(await secretOnPage(page)).toBe(false);
    });
  }

  test("an unlock answered after the admin moved to another page announces nothing there", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "users");
    await button(page, unlockName(DESK)).click();
    const late = holdAnswers(api, "POST /staff/users/2/unlock");
    await button(page, U.confirmYes).click();
    await expect.poll(late.held).toBe(1);
    await page.getByRole("link", { name: T.nav.alerts, exact: true }).click();
    await expect(heading(page, T.alerts.title)).toBeFocused();
    const answered = page.waitForResponse((r) => r.url().endsWith("/staff/users/2/unlock"));
    late.release(0);
    await answered;
    await page.waitForLoadState("networkidle");
    await expect(status(page)).toHaveText("");
    await expect(heading(page, T.alerts.title)).toBeFocused();
  });

  // Holds the answers to both unlocks. `deliver` lets one go and waits for the page to have read it.
  async function holdUnlocks(page, api) {
    const gates = {};
    api.hold = (name) => (/^POST .*unlock$/.test(name) ? new Promise((resolve) => (gates[name] = resolve)) : undefined);
    const call = (id) => `POST /staff/users/${id}/unlock`;
    return {
      held: (id) => expect.poll(() => call(id) in gates).toBe(true),
      deliver: async (id) => {
        const answered = page.waitForResponse((r) => r.url().endsWith(`/staff/users/${id}/unlock`));
        gates[call(id)]();
        await (await answered).finished();
        await page.evaluate(() => new Promise((done) => setTimeout(done, 50)));
      },
    };
  }

  for (const [how, end] of [
    ["signing out", (page) => button(page, T.site.signOut).click()],
    ["a refused session (401)", async (page, api) => {
      api.expire = true;
      await page.getByRole("link", { name: T.nav.shifts, exact: true }).click();
    }],
  ]) {
    test(`${how} while an unlock runs leaves no button locked in the next session, and its late answer changes nothing there`, async ({ page }) => {
      const api = await stubAdmin(page);
      await signIn(page, "users");
      const unlocks = await holdUnlocks(page, api);
      await button(page, unlockName(DESK)).click();
      await button(page, U.confirmYes).click();
      await unlocks.held(2);
      await end(page, api);
      await expect(heading(page, T.login.title)).toBeFocused();
      api.expire = false;
      await signInAgain(page);
      await goTo(page, "users");
      await expect(button(page, U.add)).not.toHaveAttribute("aria-disabled", "true");
      // The next session's own unlock runs, and the old answer neither announces itself nor lets a second action start.
      await button(page, unlockName(OPERATOR)).click();
      await button(page, U.confirmYes).click();
      await unlocks.held(4);
      await unlocks.deliver(2);
      await expect(status(page)).toHaveText("");
      await expect(alert(page)).toHaveText("");
      await expect(button(page, U.confirmYes)).toHaveAttribute("aria-disabled", "true");
      await button(page, U.confirmYes).click({ force: true });
      expect(posts(api, "/staff/users/4/unlock")).toBe(1);
      await unlocks.deliver(4);
      await expect(status(page)).toHaveText(fill(U.unlocked, { email: OPERATOR }));
      await expect(button(page, U.add)).not.toHaveAttribute("aria-disabled", "true");
    });
  }

  test("signing out while a create runs leaves Add account usable next time, and the late answer announces nothing", async ({ page }) => {
    const api = await stubAdmin(page);
    await signIn(page, "users");
    const answer = await saveHeld(page, api);
    await button(page, T.site.signOut).click();
    await button(page, U.signOutYes).click();
    await expect(heading(page, T.login.title)).toBeFocused();
    await signInAgain(page);
    const form = await openAdd(page);
    await expect(button(form, T.common.save)).not.toHaveAttribute("aria-disabled", "true");
    await answer();
    await expect(status(page)).toHaveText("");
    await expect(form).toBeVisible();
    expect(await secretOnPage(page)).toBe(false);
  });
});

test.describe("mobile width", () => {
  test.use({ viewport: { width: 360, height: 640 } });
  test("nothing scrolls sideways with the form, the enrolment, a confirm step or the alerts", async ({ page }) => {
    await stubAdmin(page);
    await signIn(page, "users");
    const overflow = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    const form = await openAdd(page);
    expect(await overflow()).toBeLessThanOrEqual(0);
    await fillUser(form);
    await save(form);
    await button(page, U.enrolShow).click(); // the setup link is one long word
    await button(page, T.site.signOut).click();
    await button(page, unlockName(DESK)).click();
    expect(await overflow()).toBeLessThanOrEqual(0);
    await page.getByRole("link", { name: T.nav.alerts, exact: true }).click();
    await expect(page.getByText(T.alerts.stillLocked)).toBeVisible();
    expect(await overflow()).toBeLessThanOrEqual(0);
  });
});
