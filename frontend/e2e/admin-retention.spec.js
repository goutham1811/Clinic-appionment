import { expect, test } from "@playwright/test";
import { CONTRACT, CREDENTIALS, LEAK, T, TOKEN, fill, signIn, strangers, stubAdmin } from "./admin-stub.js";

// How long each kind of record is kept (#171, stories 52 and 134, over the routes from #197). Real
// clicks and real keys; the API is stubbed from the contract fixture. The axe scan is in a11y.spec.js.
const R = T.retention;
const GET = "GET /admin/retention";
const put = (id) => `PUT /admin/retention/${id}`;
const nameOf = (id) => R.classes[id].name;
const period = (days) => (days === 1 ? R.oneDay : fill(R.days, { count: days }));

const heading = (page, name, level = 1) => page.getByRole("heading", { level, name, exact: true });
const status = (page) => page.getByRole("status");
const alert = (page) => page.getByRole("alert");
const button = (scope, name) => scope.getByRole("button", { name, exact: true });
const calls = (api, call) => api.calls.filter((c) => c === call).length;
const card = (page, id) => page.getByRole("listitem").filter({ has: heading(page, nameOf(id), 2) });
const edit = (page, id) => button(page, fill(R.editButton, { name: nameOf(id) }));
const form = (page, id) => page.getByRole("form", { name: fill(R.editTitle, { name: nameOf(id) }) });
const field = (page, id) => form(page, id).getByLabel(R.field, { exact: true });
const save = (page, id) => button(form(page, id), T.common.save);
const question = (page, id) => page.getByRole("group", { name: fill(R.confirmTitle, { name: nameOf(id) }) });
const yes = (page) => button(page, R.confirmYes);
const keep = (page) => button(page, R.confirmKeep);
const kept = (id, days) => fill(R.keptFor, { period: period(days) });
const saved = (id, days) => fill(R.saved, { name: nameOf(id), period: period(days) });
const already = (id, days) => fill(R.alreadyKept, { name: nameOf(id), period: period(days) });
const shorter = (id, days) => fill(R.savedShorter, { name: nameOf(id), period: period(days) });

async function start(page, options) {
  const api = await stubAdmin(page, options);
  await signIn(page, "retention");
  await expect(page.getByRole("list", { name: R.listLabel })).toBeVisible(); // the first load is answered, so a test can hold or change the next one
  return api;
}
// Opens the form of a class, types a period and presses Save.
async function submit(page, id, days) {
  if ((await form(page, id).count()) === 0) await edit(page, id).click();
  await field(page, id).fill(String(days));
  await save(page, id).click();
}
async function ask(page, id, days) {
  await submit(page, id, days);
  await expect(question(page, id)).toBeVisible();
}
async function goTo(page, route) {
  await page.getByRole("link", { name: T.nav[route], exact: true }).click();
  await expect(heading(page, T[route].title)).toBeVisible();
}
// Every save of this class reaches the server, but the page gets no answer, or a 500.
const loseSaves = (page, api, id, failure) =>
  page.route(new RegExp(`/admin/retention/${id}$`), (route) => {
    elsewhere(api, id, route.request().postDataJSON().keep_days);
    return failure(route);
  });
const FAILURES = { "no answer": (route) => route.abort(), "a 500": (route) => route.fulfill({ status: 500, json: { detail: "raw" } }) };
const LIST = /\/admin\/retention$/;
const about = (id, reason) => fill(R.aboutClass, { name: nameOf(id), reason });
const unsure = (id) => fill(R.unsure, { name: nameOf(id) });
const checked = (id, days) => fill(R.checked, { name: nameOf(id), period: period(days) });
// Another admin changes a period while this page is open.
const elsewhere = (api, id, days) => (api.retention.find((r) => r.data_class === id).keep_days = days);
// Holds the next answer to `name`; `arrived` waits for the call, `release` lets the answer go.
const holdNext = (api, name) => {
  let release;
  api.hold = (call) => (call === name ? new Promise((resolve) => (release = resolve)) : undefined);
  return {
    arrived: () => expect.poll(() => typeof release).toBe("function"),
    release: () => {
      api.hold = null;
      release();
    },
  };
};
// Holds the save of a class in a route of its own, then answers it with `answer`.
const holdSave = async (page, id, answer) => {
  let release;
  await page.route(new RegExp(`/admin/retention/${id}$`), async (route) => {
    await new Promise((resolve) => (release = resolve));
    return answer(route);
  });
  return { arrived: () => expect.poll(() => typeof release).toBe("function"), release: () => release() };
};
const settled = async (page, path, release) => {
  const answered = page.waitForResponse((r) => new URL(r.url()).pathname === path);
  release();
  await (await answered).finished();
  await page.evaluate(() => new Promise((done) => setTimeout(done, 50)));
};
const focusName = (page) =>
  page.evaluate(() => {
    const el = document.activeElement;
    return (el?.getAttribute("aria-label") ?? el?.labels?.[0]?.textContent ?? el?.textContent ?? "").trim();
  });
const tab = async (page, expected, key = "Tab") => {
  await page.keyboard.press(key);
  expect(await focusName(page)).toBe(expected);
};

test.describe("the list", () => {
  test("shows every kind of record by name with its period, and the one kept until deleted as fixed", async ({ page }) => {
    await start(page);
    const ids = Object.keys(CONTRACT.retentionClasses);
    await expect(page.getByRole("list", { name: R.listLabel }).getByRole("listitem")).toHaveCount(ids.length);
    for (const id of ids) {
      await expect(card(page, id)).toContainText(R.classes[id].about);
      const days = CONTRACT.retentionClasses[id];
      if (days === null) continue;
      await expect(card(page, id)).toContainText(kept(id, days));
      await expect(edit(page, id)).toBeVisible();
    }
    await expect(card(page, "expired_pending_action")).toContainText(fill(R.keptFor, { period: R.oneDay }));
    await expect(card(page, "memory_fact")).toContainText(R.untilDeleted);
    await expect(card(page, "memory_fact").locator("button, input")).toHaveCount(0);
    await expect(page.getByRole("main")).not.toContainText(/[a-z]_[a-z]/); // no raw class name
  });

  test("a class the retention job does not delete is fixed from the start, with no button or input and nothing sent", async ({ page }) => {
    const api = await stubAdmin(page);
    api.retentionWithoutPurger.add("audit_log");
    await signIn(page, "retention");
    await expect(card(page, "audit_log")).toContainText(kept("audit_log", 1095));
    await expect(card(page, "audit_log")).toContainText(R.fixed);
    await expect(card(page, "audit_log").locator("button, input")).toHaveCount(0);
    await expect(edit(page, "chat_transcript")).toBeVisible();
    await expect(page.locator("main input")).toHaveCount(0);
    await edit(page, "appointment_record").focus(); // real keys: Tab goes past the fixed one, both ways
    await tab(page, fill(R.editButton, { name: nameOf("handoff_text") }));
    await tab(page, fill(R.editButton, { name: nameOf("appointment_record") }), "Shift+Tab");
    expect(api.bodies).toEqual([]);
  });

  test("a row without the flag is shown as fixed", async ({ page }) => {
    await stubAdmin(page);
    await page.route(LIST, (route) => route.fulfill({ json: { retention: [{ data_class: "audit_log", keep_days: 1095 }] } }));
    await signIn(page, "retention");
    await expect(card(page, "audit_log")).toContainText(R.fixed);
    await expect(card(page, "audit_log").locator("button, input")).toHaveCount(0);
  });

  test("a kind of record the page has no words for is shown as fixed, without its raw name", async ({ page }) => {
    const api = await stubAdmin(page);
    api.retention.push({ data_class: "future_class", keep_days: 9 }); // editable, but the page cannot name it
    await signIn(page, "retention");
    const other = page.getByRole("listitem").filter({ has: heading(page, R.classes.other.name, 2) });
    await expect(other).toContainText(fill(R.keptFor, { period: period(9) }));
    await expect(other).toContainText(R.fixed);
    await expect(other.locator("button, input")).toHaveCount(0);
    await expect(page.getByRole("main")).not.toContainText("future_class");
  });

  test("a list that cannot be loaded says so, and Try again loads it", async ({ page }) => {
    await stubAdmin(page);
    await page.route(/\/admin\/retention$/, (route) => route.abort());
    await signIn(page, "retention");
    await expect(alert(page)).toHaveText(R.failed);
    await button(page, T.common.tryAgain).click();
    await expect(alert(page)).toHaveText(R.failed);
    await expect(button(page, T.common.tryAgain)).toBeVisible();
    await page.unroute(/\/admin\/retention$/);
    await button(page, T.common.tryAgain).click();
    await expect(card(page, "audit_log")).toBeVisible();
    await expect(heading(page, R.title)).toBeFocused();
    await expect(alert(page)).toHaveText("");
  });
});

test.describe("changing a period", () => {
  test("a longer period is saved without a question, and sends only the days", async ({ page }) => {
    const api = await start(page);
    await edit(page, "chat_transcript").click();
    await expect(field(page, "chat_transcript")).toBeFocused();
    await expect(field(page, "chat_transcript")).toHaveValue("90");
    await submit(page, "chat_transcript", 120);
    await expect(status(page)).toHaveText(saved("chat_transcript", 120));
    await expect(card(page, "chat_transcript")).toContainText(kept("chat_transcript", 120));
    await expect(form(page, "chat_transcript")).toHaveCount(0);
    await expect(edit(page, "chat_transcript")).toBeFocused();
    expect(api.bodies).toEqual([{ method: "PUT", path: "/admin/retention/chat_transcript", body: { keep_days: 120 } }]);
  });

  test("a shorter period is asked about first, and is said to be shorter after saving", async ({ page }) => {
    const api = await start(page);
    await ask(page, "chat_transcript", 1);
    await expect(question(page, "chat_transcript")).toContainText(fill(R.confirmBody, { from: period(90), to: R.oneDay }));
    await expect(keep(page)).toBeFocused(); // never the confirm action
    expect(calls(api, put("chat_transcript"))).toBe(0);
    await yes(page).click();
    await expect(status(page)).toHaveText(shorter("chat_transcript", 1));
    await expect(card(page, "chat_transcript")).toContainText(kept("chat_transcript", 1));
    await expect(edit(page, "chat_transcript")).toBeFocused();
    expect(calls(api, put("chat_transcript"))).toBe(1);
    expect(api.bodies.at(-1).body).toEqual({ keep_days: 1 });
  });

  test("the same period is not saved again, and the notice names it", async ({ page }) => {
    const api = await start(page);
    await submit(page, "audit_log", 1095);
    await expect(status(page)).toHaveText(already("audit_log", 1095));
    await expect(edit(page, "audit_log")).toBeFocused();
    expect(calls(api, put("audit_log"))).toBe(0);
  });

  const { ge, le } = CONTRACT.limits.keep_days;
  test("the words name the limits the backend has", () => {
    for (const words of [R.field, R.range]) expect(words.match(/\d+/g).map(Number)).toEqual([ge, le]);
  });
  for (const typed of ["", "0", "-5", "1.5", "1e2", "ten", String(le + 1), "9".repeat(400)])
    test(`${typed.length > 20 ? "a very long number" : `"${typed}"`} is refused in words, marked, and never asked about`, async ({ page }) => {
      await start(page);
      await submit(page, "chat_transcript", typed);
      await expect(alert(page)).toHaveText(R.range);
      await expect(field(page, "chat_transcript")).toHaveAttribute("aria-invalid", "true");
      await expect(field(page, "chat_transcript")).toBeFocused();
      await expect(yes(page)).toHaveCount(0);
      await expect(card(page, "chat_transcript")).toContainText(kept("chat_transcript", 90));
      await submit(page, "chat_transcript", le);
      await expect(status(page)).toHaveText(saved("chat_transcript", le));
      await expect(alert(page)).toHaveText("");
    });

  test("handoff text cannot outlive its record, and a record not its text: both say what to do", async ({ page }) => {
    await start(page);
    await submit(page, "handoff_text", 1096);
    await expect(alert(page)).toHaveText(R.textTooLong);
    await expect(field(page, "handoff_text")).toBeFocused();
    await expect(field(page, "handoff_text")).toHaveValue("1096");
    await button(form(page, "handoff_text"), T.common.cancel).click();
    await expect(edit(page, "handoff_text")).toBeFocused();
    await ask(page, "handoff_metadata", 30);
    await expect(alert(page)).toHaveText(""); // the old error is not beside the question
    await yes(page).click();
    await expect(alert(page)).toHaveText(R.recordTooShort);
    await expect(yes(page)).toHaveCount(0);
    await expect(field(page, "handoff_metadata")).toBeFocused();
    await expect(card(page, "handoff_metadata")).toContainText(kept("handoff_metadata", 1095));
    await submit(page, "handoff_metadata", 90); // as long as the text is allowed
    await expect(alert(page)).toHaveText("");
    await yes(page).click();
    await expect(status(page)).toHaveText(shorter("handoff_metadata", 90));
  });

  for (const code of ["retention_not_enforced", "kept_until_deleted"])
    test(`a class listed as editable but refused as ${code} when saved is said in words and shown as fixed`, async ({ page }) => {
      await start(page);
      await page.route(/\/admin\/retention\/audit_log$/, (route) =>
        route.fulfill({ status: CONTRACT.refusals[code].status, json: { detail: { code, message: "raw audit_log" } } }),
      );
      await submit(page, "audit_log", 2000);
      await expect(alert(page)).toHaveText(T.errors[code]);
      await expect(card(page, "audit_log")).toContainText(R.fixed);
      await expect(card(page, "audit_log").locator("button, input")).toHaveCount(0);
      await expect(heading(page, nameOf("audit_log"), 2)).toBeFocused();
    });

  test("a class that became fixed since the page was loaded is said in words by the check, and nothing is sent", async ({ page }) => {
    const api = await start(page);
    await edit(page, "audit_log").click();
    api.retentionWithoutPurger.add("audit_log");
    await submit(page, "audit_log", 30);
    await expect(alert(page)).toHaveText(T.errors.retention_not_enforced);
    await expect(card(page, "audit_log")).toContainText(R.fixed);
    await expect(card(page, "audit_log").locator("button, input")).toHaveCount(0);
    await expect(heading(page, nameOf("audit_log"), 2)).toBeFocused();
    expect(calls(api, put("audit_log"))).toBe(0);
  });

  test("a class that became fixed after a save with no answer is said in words on Cancel, and focus is not lost", async ({ page }) => {
    const api = await start(page);
    await loseSaves(page, api, "audit_log", FAILURES["no answer"]);
    await submit(page, "audit_log", 2000);
    await expect(alert(page)).toHaveText(unsure("audit_log"));
    api.retentionWithoutPurger.add("audit_log");
    await button(form(page, "audit_log"), T.common.cancel).click();
    await expect(alert(page)).toHaveText(T.errors.retention_not_enforced);
    await expect(card(page, "audit_log")).toContainText(kept("audit_log", 2000));
    await expect(card(page, "audit_log").locator("button, input")).toHaveCount(0);
    await expect(heading(page, nameOf("audit_log"), 2)).toBeFocused();
  });

  test("a class with no limit can be given one, which is shorter than none", async ({ page }) => {
    const api = await stubAdmin(page);
    elsewhere(api, "audit_log", null);
    await signIn(page, "retention");
    await expect(card(page, "audit_log")).toContainText(fill(R.keptFor, { period: R.noLimit }));
    await edit(page, "audit_log").click();
    await expect(field(page, "audit_log")).toHaveValue("");
    await ask(page, "audit_log", 3000);
    await expect(question(page, "audit_log")).toContainText(fill(R.confirmBody, { from: R.noLimit, to: period(3000) }));
    await yes(page).click();
    await expect(status(page)).toHaveText(shorter("audit_log", 3000));
  });

  for (const [failed, failure] of Object.entries(FAILURES)) {
    test(`a save that gets ${failed} is not said to have failed`, async ({ page }) => {
      const api = await start(page);
      await ask(page, "chat_transcript", 30);
      await loseSaves(page, api, "chat_transcript", failure);
      await yes(page).click();
      await expect(alert(page)).toHaveText(unsure("chat_transcript"));
      await expect(field(page, "chat_transcript")).toBeFocused();
      await save(page, "chat_transcript").click();
      await expect(status(page)).toHaveText(already("chat_transcript", 30));
      await expect(card(page, "chat_transcript")).toContainText(kept("chat_transcript", 30));
    });

    test(`after a save with no answer, a check that gets ${failed} does not say that nothing was saved`, async ({ page }) => {
      const api = await start(page);
      await ask(page, "chat_transcript", 30);
      await loseSaves(page, api, "chat_transcript", FAILURES["no answer"]);
      await yes(page).click();
      await expect(alert(page)).toHaveText(unsure("chat_transcript"));
      await page.route(LIST, failure);
      await save(page, "chat_transcript").click();
      await expect(alert(page)).toHaveText(fill(R.stillUnsure, { name: nameOf("chat_transcript") }));
      await page.unroute(LIST);
      await save(page, "chat_transcript").click();
      await expect(status(page)).toHaveText(already("chat_transcript", 30));
    });
  }

  test("Cancel after a save with no answer reads the period again and shows the one it has", async ({ page }) => {
    const api = await start(page);
    await ask(page, "chat_transcript", 30);
    await loseSaves(page, api, "chat_transcript", FAILURES["no answer"]);
    await yes(page).click();
    await expect(alert(page)).toHaveText(unsure("chat_transcript"));
    await button(form(page, "chat_transcript"), T.common.cancel).click();
    await expect(status(page)).toHaveText(checked("chat_transcript", 30));
    await expect(card(page, "chat_transcript")).toContainText(kept("chat_transcript", 30));
    await expect(form(page, "chat_transcript")).toHaveCount(0);
    await expect(edit(page, "chat_transcript")).toBeFocused();
    expect(calls(api, GET)).toBe(3); // the load, the check before the save, and Cancel
    await edit(page, "chat_transcript").click();
    await button(form(page, "chat_transcript"), T.common.cancel).click();
    await expect(edit(page, "chat_transcript")).toBeFocused();
    expect(calls(api, GET)).toBe(3); // nothing is unknown now, so nothing is read
  });

  test("Cancel that cannot read the period says the one shown may be old, and opening the form reads it", async ({ page }) => {
    const api = await start(page);
    await ask(page, "chat_transcript", 30);
    await loseSaves(page, api, "chat_transcript", FAILURES["no answer"]);
    await yes(page).click();
    await expect(alert(page)).toHaveText(unsure("chat_transcript"));
    await page.route(LIST, (route) => route.abort());
    await button(form(page, "chat_transcript"), T.common.cancel).click();
    await expect(alert(page)).toHaveText(fill(R.stale, { name: nameOf("chat_transcript") }));
    await expect(edit(page, "chat_transcript")).toBeFocused();
    await page.unroute(LIST);
    await edit(page, "chat_transcript").click();
    await expect(status(page)).toHaveText(checked("chat_transcript", 30));
    await expect(card(page, "chat_transcript")).toContainText(kept("chat_transcript", 30));
    await expect(field(page, "chat_transcript")).toBeFocused();
  });

  test("another form opened after a save with no answer reads the period too, and keeps focus", async ({ page }) => {
    const api = await start(page);
    await ask(page, "chat_transcript", 30);
    await loseSaves(page, api, "chat_transcript", FAILURES["no answer"]);
    await yes(page).click();
    await expect(alert(page)).toHaveText(unsure("chat_transcript"));
    await edit(page, "audit_log").click();
    await expect(status(page)).toHaveText(checked("chat_transcript", 30));
    await expect(card(page, "chat_transcript")).toContainText(kept("chat_transcript", 30));
    await expect(field(page, "audit_log")).toBeFocused();
  });

  test("a check that cannot be read asks nothing and saves nothing", async ({ page }) => {
    const api = await start(page);
    await edit(page, "chat_transcript").click();
    await page.route(/\/admin\/retention$/, (route) => route.abort());
    await submit(page, "chat_transcript", 30);
    await expect(alert(page)).toHaveText(R.checkFailed);
    await expect(yes(page)).toHaveCount(0);
    expect(calls(api, put("chat_transcript"))).toBe(0);
  });
});

test.describe("another admin changed it meanwhile", () => {
  test("the question names the period it has now", async ({ page }) => {
    const api = await start(page);
    elsewhere(api, "chat_transcript", 200);
    await ask(page, "chat_transcript", 120); // longer than the page showed, shorter than it is
    await expect(question(page, "chat_transcript")).toContainText(fill(R.confirmBody, { from: period(200), to: period(120) }));
    await expect(card(page, "chat_transcript")).toContainText(kept("chat_transcript", 200));
  });

  test("the period already set is not saved again, and the page names it", async ({ page }) => {
    const api = await start(page);
    elsewhere(api, "chat_transcript", 30);
    await submit(page, "chat_transcript", 30);
    await expect(status(page)).toHaveText(already("chat_transcript", 30));
    await expect(card(page, "chat_transcript")).toContainText(kept("chat_transcript", 30));
  });

  // The form opened on 90 days and nothing was typed, so its number is an old one, not a choice.
  for (const now of [30, 200])
    test(`an untouched form saves nothing and shows the new period when it is now ${now} days`, async ({ page }) => {
      const api = await start(page);
      const id = "chat_transcript";
      const before = CONTRACT.retentionClasses[id];
      await edit(page, id).click();
      await expect(field(page, id)).toHaveValue(String(before));
      elsewhere(api, id, now);
      await save(page, id).click(); // focus is on Save, so the page has to bring it back to the field
      await expect(alert(page)).toHaveText(fill(R.moved, { name: nameOf(id), period: period(now) }));
      await expect(field(page, id)).toHaveValue(String(now));
      await expect(field(page, id)).toBeFocused();
      await expect(question(page, id)).toHaveCount(0);
      await expect(card(page, id)).toContainText(kept(id, now));
      expect(calls(api, put(id))).toBe(0);
      await tab(page, T.common.save);
      await submit(page, id, 210); // typed now, so it is a choice
      await expect(status(page)).toHaveText(saved(id, 210));
      expect(calls(api, put(id))).toBe(1);
    });

  test("an untouched form overtaken by another admin's change leaves focus where the admin went meanwhile", async ({ page }) => {
    const api = await start(page);
    await edit(page, "chat_transcript").click();
    elsewhere(api, "chat_transcript", 30);
    const held = holdNext(api, GET);
    await save(page, "chat_transcript").click();
    await held.arrived();
    const policies = page.getByRole("link", { name: T.nav.policies, exact: true });
    await policies.focus();
    held.release();
    await expect(alert(page)).toHaveText(fill(R.moved, { name: nameOf("chat_transcript"), period: period(30) }));
    await expect(field(page, "chat_transcript")).toHaveValue("30");
    await expect(policies).toBeFocused();
  });

  test("a double click on Save of an untouched form does not put the old period back either", async ({ page }) => {
    const api = await start(page);
    await edit(page, "chat_transcript").click();
    elsewhere(api, "chat_transcript", 30);
    await save(page, "chat_transcript").dblclick();
    await expect(field(page, "chat_transcript")).toHaveValue("30");
    await expect(card(page, "chat_transcript")).toContainText(kept("chat_transcript", 30));
    expect(calls(api, put("chat_transcript"))).toBe(0);
  });

  test("an untouched form follows the periods when the page reads them again", async ({ page }) => {
    const api = await start(page);
    await ask(page, "chat_transcript", 30);
    await loseSaves(page, api, "chat_transcript", FAILURES["no answer"]);
    await yes(page).click();
    await expect(alert(page)).toHaveText(unsure("chat_transcript"));
    elsewhere(api, "audit_log", 45);
    await edit(page, "audit_log").click(); // opening it reads the periods again
    await expect(status(page)).toHaveText(checked("chat_transcript", 30));
    await expect(card(page, "audit_log")).toContainText(kept("audit_log", 45));
    await expect(field(page, "audit_log")).toHaveValue("45");
    await expect(field(page, "audit_log")).toBeFocused();
  });

  test("a longer period that turned out shorter when it was saved is said to be shorter", async ({ page }) => {
    const api = await start(page);
    const held = holdNext(api, GET);
    await submit(page, "chat_transcript", 120);
    await held.arrived();
    elsewhere(api, "chat_transcript", 300); // after the check was read
    held.release();
    await expect(status(page)).toHaveText(shorter("chat_transcript", 120));
  });

  test("a class that is gone is said in words, and nothing is saved", async ({ page }) => {
    const api = await start(page);
    await edit(page, "audit_log").click();
    api.retention = api.retention.filter((r) => r.data_class !== "audit_log");
    await submit(page, "audit_log", 30);
    await expect(alert(page)).toHaveText(R.gone);
    await expect(card(page, "audit_log")).toHaveCount(0);
    await expect(heading(page, R.title)).toBeFocused();
    expect(calls(api, put("audit_log"))).toBe(0);
  });
});

test.describe("busy guards", () => {
  test("a double click on Save only asks, and one on the confirm action saves once while the rest waits", async ({ page }) => {
    const api = await start(page);
    await edit(page, "chat_transcript").click();
    await field(page, "chat_transcript").fill("30");
    await save(page, "chat_transcript").dblclick();
    await expect(question(page, "chat_transcript")).toBeVisible();
    expect(calls(api, put("chat_transcript"))).toBe(0);
    expect(calls(api, GET)).toBe(2); // the load and one check
    api.slow = 500;
    await yes(page).dblclick();
    for (const control of [yes(page), keep(page), field(page, "chat_transcript")]) await expect(control).toHaveAttribute("aria-disabled", "true");
    await keep(page).click({ force: true });
    await field(page, "chat_transcript").focus();
    await page.keyboard.type("9");
    await expect(field(page, "chat_transcript")).toHaveValue("30");
    await expect(question(page, "chat_transcript")).toBeVisible();
    await expect(status(page)).toHaveText(shorter("chat_transcript", 30));
    expect(calls(api, put("chat_transcript"))).toBe(1);
  });

  test("a double click on Save of a longer period saves once, and Cancel waits", async ({ page }) => {
    const api = await start(page);
    await edit(page, "chat_transcript").click();
    await field(page, "chat_transcript").fill("120");
    api.slow = 300;
    await save(page, "chat_transcript").dblclick();
    await expect(save(page, "chat_transcript")).toHaveAttribute("aria-disabled", "true");
    await button(form(page, "chat_transcript"), T.common.cancel).click({ force: true });
    await expect(form(page, "chat_transcript")).toBeVisible();
    await expect(status(page)).toHaveText(saved("chat_transcript", 120));
    expect(calls(api, put("chat_transcript"))).toBe(1);
  });

  test("a double click on Try again loads once", async ({ page }) => {
    const api = await stubAdmin(page);
    await page.route(/\/admin\/retention$/, (route) => route.abort());
    await signIn(page, "retention");
    await expect(alert(page)).toHaveText(R.failed);
    await page.unroute(/\/admin\/retention$/);
    api.slow = 300;
    await button(page, T.common.tryAgain).dblclick();
    await expect(card(page, "audit_log")).toBeVisible();
    expect(calls(api, GET)).toBe(1);
  });

  test("another period takes the question back, so what is confirmed is what is shown", async ({ page }) => {
    const api = await start(page);
    await ask(page, "chat_transcript", 30);
    await field(page, "chat_transcript").fill("60");
    await expect(yes(page)).toHaveCount(0);
    await save(page, "chat_transcript").click();
    await expect(question(page, "chat_transcript")).toContainText(period(60));
    await yes(page).click();
    await expect(status(page)).toHaveText(shorter("chat_transcript", 60));
    expect(api.bodies.at(-1).body).toEqual({ keep_days: 60 });
  });
});

test("keyboard only: type, ask, go back, save, and Tab goes on (NFR-17)", async ({ page }) => {
  const api = await start(page);
  await edit(page, "chat_transcript").focus();
  await page.keyboard.press("Enter");
  await expect(field(page, "chat_transcript")).toBeFocused();
  await page.keyboard.press("Control+A");
  await page.keyboard.type("30");
  await page.keyboard.press("Enter"); // submits from the field
  await expect(keep(page)).toBeFocused();
  await tab(page, R.confirmYes);
  await page.keyboard.press("Escape"); // the same as going back
  await expect(save(page, "chat_transcript")).toBeFocused();
  await expect(yes(page)).toHaveCount(0);
  await page.keyboard.press("Enter");
  await expect(keep(page)).toBeFocused();
  await page.keyboard.press("Enter"); // the safe choice
  await expect(save(page, "chat_transcript")).toBeFocused();
  await tab(page, T.common.cancel);
  await page.keyboard.press("Enter");
  await expect(edit(page, "chat_transcript")).toBeFocused();
  expect(calls(api, put("chat_transcript"))).toBe(0);
  await page.keyboard.press("Enter");
  await page.keyboard.press("Control+A");
  await page.keyboard.type("30");
  await tab(page, T.common.save);
  await page.keyboard.press("Enter");
  await expect(keep(page)).toBeFocused();
  await tab(page, R.confirmYes);
  await page.keyboard.press("Enter");
  await expect(status(page)).toHaveText(shorter("chat_transcript", 30));
  await expect(edit(page, "chat_transcript")).toBeFocused();
  await tab(page, fill(R.editButton, { name: nameOf("appointment_record") })); // past the fixed one
  await tab(page, fill(R.editButton, { name: nameOf("chat_transcript") }), "Shift+Tab");
});

test.describe("session end and late answers", () => {
  test("a session that ends during the save leaves no stale notice or form after signing in again", async ({ page }) => {
    const api = await start(page);
    await ask(page, "chat_transcript", 30);
    api.expire = true;
    await yes(page).click();
    await expect(heading(page, T.login.title)).toBeFocused();
    await expect(alert(page)).toHaveText(T.session.expired);
    api.expire = false;
    await page.getByLabel(T.login.email).fill(CREDENTIALS.email);
    await page.getByLabel(T.login.password).fill(CREDENTIALS.password);
    await page.getByLabel(T.login.code).fill(CREDENTIALS.code);
    await button(page, T.login.submit).click();
    await goTo(page, "retention");
    await expect(card(page, "chat_transcript")).toContainText(kept("chat_transcript", 90));
    await expect(alert(page)).toHaveText("");
    await expect(status(page)).toHaveText("");
    await expect(form(page, "chat_transcript")).toHaveCount(0);
  });

  for (const refused of [false, true])
    test(`a save ${refused ? "refused" : "accepted"} after the admin went to another page announces nothing there`, async ({ page }) => {
      const api = await start(page);
      await ask(page, "chat_transcript", 30);
      if (refused) api.retentionWithoutPurger.add("chat_transcript");
      const held = holdNext(api, put("chat_transcript"));
      await yes(page).click();
      await held.arrived();
      await goTo(page, "branches");
      await expect(heading(page, T.branches.title)).toBeFocused();
      await settled(page, "/admin/retention/chat_transcript", held.release);
      await expect(status(page)).toHaveText("");
      await expect(alert(page)).toHaveText("");
      await expect(heading(page, T.branches.title)).toBeFocused();
    });

  test("a check that answers after the admin left the page saves nothing", async ({ page }) => {
    const api = await start(page);
    const held = holdNext(api, GET);
    await submit(page, "chat_transcript", 120);
    await held.arrived();
    await goTo(page, "branches");
    await settled(page, "/admin/retention", held.release);
    expect(calls(api, put("chat_transcript"))).toBe(0);
  });

  for (const refused of [false, true])
    test(`a save that is ${refused ? "refused" : "accepted"} leaves focus in the form opened meanwhile`, async ({ page }) => {
      const api = await start(page);
      await ask(page, "chat_transcript", 30);
      if (refused) api.retentionWithoutPurger.add("chat_transcript");
      const held = holdNext(api, put("chat_transcript"));
      await yes(page).click();
      await held.arrived();
      await edit(page, "audit_log").click();
      await expect(field(page, "audit_log")).toBeFocused();
      held.release();
      if (refused) await expect(alert(page)).toHaveText(about("chat_transcript", T.errors.retention_not_enforced));
      else await expect(status(page)).toHaveText(shorter("chat_transcript", 30));
      await expect(field(page, "audit_log")).toBeFocused();
      await expect(form(page, "audit_log")).toBeVisible();
    });

  test("a save with no answer reads the period itself once another form was opened during it", async ({ page }) => {
    const api = await start(page);
    await ask(page, "chat_transcript", 30);
    const held = await holdSave(page, "chat_transcript", (route) => {
      elsewhere(api, "chat_transcript", 30);
      return route.abort();
    });
    await yes(page).click();
    await held.arrived();
    await edit(page, "audit_log").click();
    held.release();
    await expect(status(page)).toHaveText(checked("chat_transcript", 30)); // its Save button is not on screen
    await expect(card(page, "chat_transcript")).toContainText(kept("chat_transcript", 30));
    await expect(field(page, "audit_log")).toBeFocused();
  });

  for (const [id, days, reason] of [
    ["handoff_metadata", 30, R.recordTooShort],
    ["chat_transcript", 30, R.range],
  ])
    test(`a late refusal names its class when another form is open: ${id}`, async ({ page }) => {
      const api = await start(page);
      await ask(page, id, days);
      const invalid = { status: 422, json: { detail: [{ type: "int_type", loc: ["body", "keep_days"], msg: "raw" }] } };
      const held = reason === R.range ? await holdSave(page, id, (route) => route.fulfill(invalid)) : holdNext(api, put(id));
      await yes(page).click();
      await held.arrived();
      await edit(page, "audit_log").click();
      held.release();
      await expect(alert(page)).toHaveText(about(id, reason));
      await expect(field(page, "audit_log")).toBeFocused();
      await expect(field(page, "audit_log")).not.toHaveAttribute("aria-invalid", "true");
    });

  for (const refused of [false, true])
    test(`a save that is ${refused ? "refused" : "accepted"} leaves the same class's form alone when it was opened again meanwhile`, async ({ page }) => {
      const api = await start(page);
      await ask(page, "handoff_metadata", refused ? 30 : 200);
      const held = holdNext(api, put("handoff_metadata"));
      await yes(page).click();
      await held.arrived();
      await edit(page, "audit_log").click();
      await edit(page, "handoff_metadata").click();
      held.release();
      if (refused) await expect(alert(page)).toHaveText(about("handoff_metadata", R.recordTooShort));
      else await expect(status(page)).toHaveText(shorter("handoff_metadata", 200));
      await expect(field(page, "handoff_metadata")).toBeFocused();
      await field(page, "handoff_metadata").fill("400"); // still a form that works
      await save(page, "handoff_metadata").click();
      if (refused) await expect(question(page, "handoff_metadata")).toBeVisible();
      else await expect(status(page)).toHaveText(saved("handoff_metadata", 400));
    });

  for (const [what, prepare, focused] of [
    ["cannot be changed", (api) => api.retentionWithoutPurger.add("audit_log"), (page) => heading(page, nameOf("audit_log"), 2)],
    ["is gone", (api) => (api.retention = api.retention.filter((r) => r.data_class !== "audit_log")), (page) => heading(page, R.title)],
  ])
    test(`a class that ${what} takes its form opened again meanwhile with it, and focus is not lost`, async ({ page }) => {
      const api = await start(page);
      await ask(page, "audit_log", 30);
      prepare(api);
      const held = holdNext(api, put("audit_log"));
      await yes(page).click();
      await held.arrived();
      await edit(page, "chat_transcript").click();
      await edit(page, "audit_log").click();
      held.release();
      await expect(alert(page)).toHaveText(about("audit_log", what === "is gone" ? R.gone : T.errors.retention_not_enforced));
      await expect(form(page, "audit_log")).toHaveCount(0);
      await expect(focused(page)).toBeFocused();
    });

  for (const days of [30, 120])
    test(`a period of ${days} days is neither asked about nor saved once another form was opened during the check`, async ({ page }) => {
      const api = await start(page);
      const held = holdNext(api, GET);
      await submit(page, "chat_transcript", days);
      await held.arrived();
      await edit(page, "audit_log").click();
      await settled(page, "/admin/retention", held.release);
      await expect(yes(page)).toHaveCount(0);
      await expect(field(page, "audit_log")).toBeFocused();
      expect(calls(api, put("chat_transcript"))).toBe(0);
    });
});

test("no patient field an API might add is shown, and nothing secret is logged (STF-08, STF-16)", async ({ page }) => {
  const logged = [];
  page.on("console", (m) => logged.push(m.text()));
  page.on("pageerror", (e) => logged.push(String(e)));
  let sent = "";
  page.on("response", async (r) => {
    if (r.url().includes("/admin/retention")) sent += await r.text().catch(() => "");
  });
  await start(page, { leak: true });
  const values = [LEAK.patient_name, LEAK.patient_phone, LEAK.transcript, LEAK.message_body];
  const clean = async () => {
    const html = await page.content();
    expect(values.some((v) => html.includes(v))).toBe(false);
  };
  await expect(card(page, "audit_log")).toBeVisible();
  await expect.poll(() => values.every((v) => sent.includes(v))).toBe(true); // the API did send them
  await clean();
  await ask(page, "chat_transcript", 30);
  await clean();
  await yes(page).click();
  await expect(status(page)).toHaveText(shorter("chat_transcript", 30));
  await clean();
  await submit(page, "handoff_text", 3000);
  await expect(alert(page)).toHaveText(R.textTooLong);
  await clean();
  expect(logged.some((line) => [...values, TOKEN, CREDENTIALS.password, CREDENTIALS.code].some((v) => line.includes(v)))).toBe(false);
});

test("every word on the page is in the wording file", async ({ page }) => {
  const api = await start(page);
  await expect(card(page, "audit_log")).toBeVisible();
  expect(await strangers(page, api)).toEqual([]);
  await ask(page, "chat_transcript", 30);
  expect(await strangers(page, api)).toEqual([]);
  await heading(page, R.title).evaluate((el) => (el.textContent = "Hard-coded"));
  expect(await strangers(page, api)).toEqual(["Hard-coded"]); // the check can fail
});

test.describe("mobile width", () => {
  test.use({ viewport: { width: 360, height: 640 } });
  test("nothing scrolls sideways in the list, the form or the confirm step", async ({ page }) => {
    await start(page);
    const overflow = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    await expect(card(page, "audit_log")).toBeVisible();
    expect(await overflow()).toBeLessThanOrEqual(0);
    await ask(page, "expired_waitlist_entry", 1);
    expect(await overflow()).toBeLessThanOrEqual(0);
    await yes(page).click();
    await expect(status(page)).toHaveText(shorter("expired_waitlist_entry", 1));
    expect(await overflow()).toBeLessThanOrEqual(0);
  });
});
