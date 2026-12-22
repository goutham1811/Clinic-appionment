import { useEffect, useRef, useState } from "react";
import { useAdmin } from "./context.js";
import { wordsFor } from "./figures.js";
import text, { fill } from "./text.js";
import { Select, TryAgain, primary, secondary, useFocusTargets } from "./ui.jsx";
import { fullWhen } from "./when.js";

const DAYS = Object.keys(text.weekdays); // weekday 0 is the first of them
const TIMES = ["locked_until", "start_at", "end_at"];
const isEmpty = (value) => value === null || value === undefined || value === "" || (typeof value === "object" && Object.keys(value).length === 0);

const pathFor = (kind, before) => {
  const query = new URLSearchParams();
  if (kind !== "") query.set("action", kind); // the API takes the start of an action's name
  if (before !== undefined) query.set("before", before);
  return query.size === 0 ? "/admin/audit" : `/admin/audit?${query}`;
};

// What is known about a field: its words, or null when the wording file has none for it.
function fieldWords(field) {
  if (Object.hasOwn(text.audit.fields, field) && field !== "hours") return text.audit.fields[field];
  const day = DAYS[Number(field)];
  return /^\d$/.test(field) && day ? fill(text.audit.fields.hours, { day: text.weekdays[day] }) : null;
}

// A value in words. One this page does not know how to say is named as such, never printed as it came.
function valueWords(field, value) {
  if (isEmpty(value)) return text.audit.empty;
  if (typeof value === "boolean") return value ? text.audit.yes : text.audit.no;
  if (field === "result") return Object.hasOwn(text.audit.results, value) ? text.audit.results[value] : text.audit.hidden;
  if (TIMES.includes(field)) return fullWhen(value);
  if (field === "weekdays" && Array.isArray(value)) return value.map((d) => text.weekdays[DAYS[d]]).join(", ");
  if (field === "staffed_hours" && (value.days === "daily" || Array.isArray(value.days))) {
    const days = value.days === "daily" ? text.branches.hoursEvery : value.days.map((d) => text.weekdays[d]).join(", ");
    return fill(text.branches.hoursRange, { days, from: value.from, to: value.to });
  }
  if (Array.isArray(value) && value.every((v) => typeof v !== "object")) return value.join(", ");
  return typeof value === "object" || field === "weekdays" ? text.audit.hidden : String(value);
}

// The lines that say what an entry changed. A field without words is counted, not named or shown.
function changeLines({ before, after }) {
  const fields = [...new Set([...Object.keys(before ?? {}), ...Object.keys(after ?? {})])];
  const has = (values, field) => values !== null && Object.hasOwn(values, field);
  const lines = [];
  let others = false;
  for (const field of fields) {
    const words = fieldWords(field);
    if (words === null) {
      others = true;
      continue;
    }
    const [was, is] = [before, after].map((values) => (has(values, field) ? valueWords(field, values[field]) : null));
    if (was === null) lines.push(fill(text.audit.onlyAfter, { field: words, after: is }));
    else if (is === null) lines.push(fill(text.audit.onlyBefore, { field: words, before: was }));
    else if (JSON.stringify(before[field]) !== JSON.stringify(after[field])) lines.push(fill(text.audit.change, { field: words, before: was, after: is }));
  }
  return others ? [...lines, text.audit.otherFields] : lines;
}

function whoWords(actor, users) {
  const [kind, ...rest] = actor.split(":");
  const name = rest.join(":");
  if (kind === "user") {
    if (users === null) return fill(text.audit.whoNumber, { id: name });
    const user = users.get(Number(name));
    return user ? fill(text.audit.whoUser, { name: user.name ?? user.email, id: user.id }) : fill(text.audit.whoGone, { id: name });
  }
  if (kind === "operations") return fill(text.audit.whoOperations, { name });
  if (actor === "system") return text.audit.whoSystem;
  return actor === "unknown" ? text.audit.whoUnknown : text.audit.whoOther;
}

// The newest entries of a kind, with the accounts that name who made them. The log is still worth
// reading without the names, so accounts that cannot be loaded are null, not a failure.
async function firstPage(call, kind) {
  const accounts = call("/admin/users").then(
    ({ users }) => new Map(users.map((u) => [u.id, u])),
    () => null,
  );
  const [page, users] = await Promise.all([call(pathFor(kind)), accounts]);
  return { users, list: { kind, entries: page.entries, next: page.next_before } };
}

// The audit log (GET /admin/audit, stories 60 and 142), read only. Every later list goes through
// `run`, so two are never on their way at once; older entries keep the filter of the list on screen,
// not one chosen in the form since.
export default function Audit() {
  const { call, notify, run, pending, headingRef } = useAdmin();
  const [users, setUsers] = useState(null); // by id; null when they could not be loaded
  const [list, setList] = useState(null); // { kind, entries, next }
  const [kind, setKind] = useState("");
  const [loadFailed, setLoadFailed] = useState(false);
  const gone = useRef(false); // the page was left before an answer came: nothing is set or announced
  const focus = useFocusTargets();

  useEffect(() => {
    gone.current = false;
    let left = false;
    firstPage(call, "")
      .then((first) => {
        if (left) return;
        setUsers(first.users);
        setList(first.list);
      })
      .catch(() => {
        if (left) return;
        setLoadFailed(true);
        notify("error", text.audit.failed);
      });
    return () => {
      left = true;
      gone.current = true;
    };
  }, [call, notify]);

  const load = (ask, use) =>
    run(async () => {
      try {
        const answer = await ask();
        if (!gone.current) use(answer);
      } catch {
        if (!gone.current) notify("error", text.audit.failedAgain); // the list shown stays
      }
    });
  const use = (first) => {
    setUsers(first.users);
    setList(first.list);
    notify("saved", fill(first.users === null ? text.audit.shownNoNames : text.audit.shown, { count: first.list.entries.length }));
  };
  const show = (event) => {
    event.preventDefault();
    load(() => firstPage(call, kind), use);
  };
  const retry = async () => {
    try {
      const first = await firstPage(call, "");
      if (gone.current) return false;
      use(first);
      return true;
    } catch {
      if (!gone.current) notify("error", text.audit.failed);
      return false;
    }
  };
  const older = () =>
    load(() => call(pathFor(list.kind, list.next)), (page) => {
      setList({ ...list, entries: [...list.entries, ...page.entries], next: page.next_before });
      notify("saved", fill(text.audit.olderShown, { count: page.entries.length }));
      if (page.entries.length > 0) focus.focusAfterRender(page.entries[0].id); // reading goes on where the list ended
    });

  return (
    <section className="space-y-4" aria-labelledby="audit-h">
      <h1 id="audit-h" ref={headingRef} tabIndex={-1} className="text-lg font-semibold focus:outline-none">
        {text.audit.title}
      </h1>
      <p className="text-sm text-slate-700">{text.audit.intro}</p>
      {list === null && loadFailed && <TryAgain load={retry} />}
      {list === null && (!loadFailed || pending) && <p className="text-sm">{text.common.loading}</p>}
      {list !== null && (
        <>
          <form aria-label={text.audit.formLabel} onSubmit={show} className="space-y-3 rounded border border-slate-300 bg-white p-3 text-sm">
            <Select id="audit-kind" label={text.audit.fieldKind} empty={text.audit.allKinds} options={Object.entries(text.audit.kinds).map(([id, label]) => ({ id, label }))} value={kind} onChange={setKind} />
            <button aria-disabled={pending} className={primary}>
              {text.audit.show}
            </button>
          </form>
          {users === null && <p className="text-sm">{text.audit.noNames}</p>}
          {list.entries.length === 0 ? (
            <p className="text-sm">{text.audit.none}</p>
          ) : (
            <ul aria-label={text.audit.listLabel} className="space-y-3">
              {list.entries.map((entry) => (
                <li key={entry.id} className="space-y-1 rounded border border-slate-300 bg-white p-3 text-sm">
                  <h2 ref={focus.register(entry.id)} tabIndex={-1} className="text-base font-semibold focus:outline-none">
                    {wordsFor(text.audit.actions, entry.action)}
                  </h2>
                  <p>{fill(text.audit.when, { when: fullWhen(entry.at) })}</p>
                  <p className="break-words">{fill(text.audit.who, { who: whoWords(entry.actor, users) })}</p>
                  {entry.entity_id !== null && Object.hasOwn(text.audit.entities, entry.entity) && <p className="break-words">{fill(text.audit.item, { entity: text.audit.entities[entry.entity], id: entry.entity_id })}</p>}
                  {changeLines(entry).map((line) => (
                    <p key={line} className="break-words">
                      {line}
                    </p>
                  ))}
                </li>
              ))}
            </ul>
          )}
          {list.next !== null && (
            <button onClick={older} aria-disabled={pending} className={secondary}>
              {text.audit.older}
            </button>
          )}
        </>
      )}
    </section>
  );
}
