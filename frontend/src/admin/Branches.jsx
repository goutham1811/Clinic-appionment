import { useEffect, useState } from "react";
import { explain } from "./errors.js";
import { useAdmin } from "./context.js";
import text, { fill } from "./text.js";
import { Confirm, Field, danger, holdsFocus, primary, secondary, useFocusTargets, useFormHandle, useRowValues } from "./ui.jsx";

const DAYS = Object.keys(text.weekdays); // mon to sun, the backend's order

const hoursOf = (branch) => branch.staffed_hours ?? {};
const hasHours = (branch) => Object.keys(hoursOf(branch)).length > 0;

function describeHours(branch) {
  if (!hasHours(branch)) return text.branches.hoursNone;
  const { days, from, to } = hoursOf(branch);
  const label = days === "daily" ? text.branches.hoursEvery : days.map((d) => text.weekdays[d]).join(", ");
  return fill(text.branches.hoursRange, { days: label, from, to });
}

// Staffed hours are the same when every field is the same. Never by comparing JSON text: PostgreSQL
// returns object keys in its own order, and "daily" means all seven days.
const dayList = (days) => (days === "daily" ? DAYS : DAYS.filter((d) => Array.isArray(days) && days.includes(d)));
const sameHours = (a, b) => a.from === b.from && a.to === b.to && dayList(a.days).join() === dayList(b.days).join();

// Every day checked is sent as "daily", as the backend's staffed-hours format has it.
function storedHours(days, from, to) {
  return { days: DAYS.every((d) => days.includes(d)) ? "daily" : DAYS.filter((d) => days.includes(d)), from, to };
}

function BranchForm({ branch, title, onSave, onCancel }) {
  const existing = branch ? hoursOf(branch) : {};
  const [values, setValues] = useRowValues({
    name: branch?.name ?? "",
    address: branch?.address ?? "",
    phone: branch?.phone ?? "",
    emergency_contact: branch?.emergency_contact ?? "",
    timezone: branch?.timezone ?? "Asia/Kolkata",
    from: existing.from ?? "",
    to: existing.to ?? "",
    days: existing.days === undefined || existing.days === "daily" ? DAYS : existing.days,
  });
  const { pending } = useAdmin();
  const first = useFocusTargets("name");
  const form = useFormHandle();
  const set = (name) => (value) => setValues((v) => ({ ...v, [name]: value }));

  const toggle = (day) => setValues((v) => ({ ...v, days: v.days.includes(day) ? v.days.filter((d) => d !== day) : [...v.days, day] }));
  const submit = (event) => {
    event.preventDefault();
    onSave(values, form);
  };
  return (
    <form ref={form.ref} aria-label={title} onSubmit={submit} className="space-y-3 rounded border border-slate-300 bg-white p-3">
      <h2 className="font-semibold">{title}</h2>
      <Field label={text.branches.fieldName} value={values.name} onChange={set("name")} inputRef={first.register("name")} required />
      <Field label={text.branches.fieldAddress} value={values.address} onChange={set("address")} required />
      <Field label={text.branches.fieldPhone} value={values.phone} onChange={set("phone")} required />
      <Field label={text.branches.fieldEmergency} value={values.emergency_contact} onChange={set("emergency_contact")} required />
      <Field label={text.branches.fieldTimezone} value={values.timezone} onChange={set("timezone")} required />
      <fieldset className="space-y-2">
        <legend className="text-sm font-medium">{text.branches.hoursLegend}</legend>
        <p className="text-sm text-slate-700">{text.branches.hoursHelp}</p>
        <div role="group" aria-label={text.branches.hoursDays} className="flex flex-wrap gap-2">
          {DAYS.map((day) => (
            <label key={day} className="inline-flex min-h-11 items-center gap-1 text-sm">
              <input type="checkbox" className="h-5 w-5" checked={values.days.includes(day)} onChange={() => toggle(day)} />
              {text.weekdays[day]}
            </label>
          ))}
        </div>
        <Field label={text.branches.hoursFrom} value={values.from} onChange={set("from")} inputMode="numeric" />
        <Field label={text.branches.hoursTo} value={values.to} onChange={set("to")} inputMode="numeric" />
      </fieldset>
      <div className="flex gap-2">
        <button type="submit" aria-disabled={pending} className={primary}>
          {text.common.save}
        </button>
        <button type="button" onClick={onCancel} className={secondary}>
          {text.common.cancel}
        </button>
      </div>
    </form>
  );
}

export default function Branches() {
  const { call, notify, run, pending, headingRef } = useAdmin();
  const [branches, setBranches] = useState(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [mode, setMode] = useState(null); // { type: "add" } or { type: "edit", id }
  const [confirming, setConfirming] = useState(null); // the id of the branch whose deactivation is being confirmed
  const focus = useFocusTargets();

  useEffect(() => {
    call("/admin/branches")
      .then((data) => setBranches(data.branches))
      .catch(() => setLoadFailed(true));
  }, [call]);

  const put = (branch) => setBranches((list) => [...list.filter((b) => b.id !== branch.id), branch].sort((a, b) => a.name.localeCompare(b.name) || a.id - b.id));

  const fail = (error, focusKey) => {
    notify("error", explain(error));
    if (focusKey) focus.focusAfterRender(focusKey);
  };

  const save = (existing, values, form) =>
    run(async () => {
      const done = (id) => focus.closeTo(form, `h:${id}`, () => setMode(null));
      const hoursGiven = values.from.trim() !== "" || values.to.trim() !== "";
      if (hoursGiven && (values.from.trim() === "" || values.to.trim() === "")) return notify("error", text.branches.hoursBoth);
      if (hoursGiven && values.days.length === 0) return notify("error", text.branches.hoursNoDays);
      const hours = hoursGiven ? storedHours(values.days, values.from.trim(), values.to.trim()) : null;
      const fields = { name: values.name, address: values.address, phone: values.phone, emergency_contact: values.emergency_contact, timezone: values.timezone };
      try {
        if (!existing) {
          const created = await call("/admin/branches", { method: "POST", body: { ...fields, ...(hours ? { staffed_hours: hours } : {}) } });
          put(created);
          done(created.id);
          return notify("saved", fill(text.branches.created, { name: created.name }));
        }
        const body = Object.fromEntries(Object.entries(fields).filter(([key, value]) => value !== existing[key]));
        if (hours && !sameHours(hours, hoursOf(existing))) body.staffed_hours = hours;
        if (Object.keys(body).length === 0) {
          done(existing.id);
          return notify("saved", text.common.nothingChanged);
        }
        const updated = await call(`/admin/branches/${existing.id}`, { method: "PATCH", body });
        put(updated);
        done(existing.id);
        notify("saved", fill(text.branches.updated, { name: updated.name }));
      } catch (error) {
        fail(error); // the form stays open with what was typed; focus stays on Save
      }
    });

  // For both: `hasFocus` tells whether focus is still on the control or in the question that was used.
  const activate = (branch, hasFocus) =>
    run(async () => {
      try {
        const updated = await call(`/admin/branches/${branch.id}/activate`, { method: "POST" });
        if (hasFocus()) focus.focusAfterRender(`h:${branch.id}`); // the Activate button is replaced by Deactivate
        put(updated);
        notify("saved", fill(text.branches.activated, { name: updated.name }));
      } catch (error) {
        fail(error);
      }
    });

  const deactivate = (branch, hasFocus) =>
    run(async () => {
      const done = () => setConfirming((id) => (id === branch.id ? null : id)); // not a question about another branch
      try {
        const updated = await call(`/admin/branches/${branch.id}/deactivate`, { method: "POST" });
        if (hasFocus()) focus.focusAfterRender(`h:${branch.id}`);
        put(updated);
        done();
        notify("saved", fill(text.branches.deactivated, { name: updated.name }));
      } catch (error) {
        done();
        fail(error, hasFocus() ? `deact:${branch.id}` : undefined);
      }
    });

  const closeForm = (key) => {
    setMode(null);
    focus.focusAfterRender(key);
  };
  const askToDeactivate = (id) => {
    setConfirming(id);
    focus.focusAfterRender(`keep:${id}`); // never the destructive button
  };
  const cancelConfirm = (id) => {
    setConfirming(null);
    focus.focusAfterRender(`deact:${id}`);
  };

  return (
    <section className="space-y-4" aria-labelledby="branches-h">
      <h1 id="branches-h" ref={headingRef} tabIndex={-1} className="text-lg font-semibold focus:outline-none">
        {text.branches.title}
      </h1>
      <p className="text-sm text-slate-700">{text.branches.intro}</p>
      {mode?.type === "add" ? (
        <BranchForm title={text.branches.addTitle} onSave={(values, form) => save(null, values, form)} onCancel={() => closeForm("add")} />
      ) : (
        <button ref={focus.register("add")} onClick={() => setMode({ type: "add" })} aria-disabled={pending} className={primary}>
          {text.branches.add}
        </button>
      )}
      {loadFailed && <p className="text-sm text-red-800">{text.common.loadFailed}</p>}
      {branches === null && !loadFailed && <p className="text-sm">{text.common.loading}</p>}
      {branches?.length === 0 && <p className="text-sm">{text.common.empty}</p>}
      <ul aria-label={text.branches.listLabel} className="space-y-3">
        {(branches ?? []).map((branch) => {
          const editing = mode?.type === "edit" && mode.id === branch.id;
          return (
            <li key={branch.id} className="space-y-2 rounded border border-slate-300 bg-white p-3 text-sm">
              <h2 ref={focus.register(`h:${branch.id}`)} tabIndex={-1} className="text-base font-semibold focus:outline-none">
                {branch.name}
              </h2>
              <p className={branch.active ? "font-medium text-green-900" : "font-medium text-amber-900"}>{branch.active ? text.branches.statusActive : text.branches.statusInactive}</p>
              <p>{text.branches.address} {branch.address}</p>
              <p>{text.branches.phone} {branch.phone}</p>
              <p>{text.branches.emergency} {branch.emergency_contact}</p>
              <p>{text.branches.timezone} {branch.timezone}</p>
              <p>{text.branches.hours} {describeHours(branch)}</p>
              {editing ? (
                <BranchForm branch={branch} title={fill(text.branches.editTitle, { name: branch.name })} onSave={(values, form) => save(branch, values, form)} onCancel={() => closeForm(`edit:${branch.id}`)} />
              ) : (
                <div className="flex flex-wrap gap-2">
                  <button ref={focus.register(`edit:${branch.id}`)} onClick={() => { setConfirming(null); setMode({ type: "edit", id: branch.id }); }} className={secondary}>
                    {fill(text.branches.editButton, { name: branch.name })}
                  </button>
                  {!branch.active && (
                    <button onClick={({ currentTarget }) => activate(branch, () => holdsFocus(currentTarget))} aria-disabled={pending} className={primary}>
                      {fill(text.branches.activate, { name: branch.name })}
                    </button>
                  )}
                  {branch.active && confirming !== branch.id && (
                    <button ref={focus.register(`deact:${branch.id}`)} onClick={() => askToDeactivate(branch.id)} className={danger}>
                      {fill(text.branches.deactivate, { name: branch.name })}
                    </button>
                  )}
                </div>
              )}
              {branch.active && confirming === branch.id && !editing && (
                <Confirm
                  title={fill(text.branches.confirmTitle, { name: branch.name })}
                  body={text.branches.confirmBody}
                  keep={text.branches.confirmKeep}
                  yes={text.branches.confirmYes}
                  onKeep={() => cancelConfirm(branch.id)}
                  onYes={(hasFocus) => deactivate(branch, hasFocus)}
                  keepRef={focus.register(`keep:${branch.id}`)}
                  pending={pending}
                />
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
