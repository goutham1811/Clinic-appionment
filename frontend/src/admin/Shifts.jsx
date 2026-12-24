import { useEffect, useState } from "react";
import { explain } from "./errors.js";
import { useAdmin } from "./context.js";
import text, { fill } from "./text.js";
import { Field, primary, secondary, useFocusTargets, useFormHandle, useRowValues } from "./ui.jsx";

function ShiftForm({ shift, title, onSave, onCancel }) {
  const [values, setValues] = useRowValues({ name: shift?.name ?? "", start_time: shift?.start_time ?? "", end_time: shift?.end_time ?? "" });
  const { pending } = useAdmin();
  const own = useFocusTargets("name");
  const form = useFormHandle();
  const set = (name) => (value) => setValues((v) => ({ ...v, [name]: value }));
  return (
    <form
      ref={form.ref}
      aria-label={title}
      onSubmit={(event) => {
        event.preventDefault();
        onSave(values, form);
      }}
      className="space-y-3 rounded border border-slate-300 bg-white p-3"
    >
      <h2 className="font-semibold">{title}</h2>
      <Field label={text.shifts.fieldName} value={values.name} onChange={set("name")} inputRef={own.register("name")} required />
      <Field label={text.shifts.fieldStart} value={values.start_time} onChange={set("start_time")} inputMode="numeric" required />
      <Field label={text.shifts.fieldEnd} value={values.end_time} onChange={set("end_time")} inputMode="numeric" required />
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

export default function Shifts() {
  const { call, notify, run, pending, headingRef } = useAdmin();
  const [shifts, setShifts] = useState(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [mode, setMode] = useState(null); // { type: "add" } or { type: "edit", id }
  const focus = useFocusTargets();

  useEffect(() => {
    call("/admin/shifts")
      .then((data) => setShifts(data.shifts))
      .catch(() => setLoadFailed(true));
  }, [call]);

  const put = (shift) => setShifts((list) => [...list.filter((s) => s.id !== shift.id), shift].sort((a, b) => a.start_time.localeCompare(b.start_time) || a.id - b.id));

  // The API decides whether a shift is valid or in use; a refusal is shown and the form stays open.
  const save = (existing, values, form) =>
    run(async () => {
      const done = (id) => focus.closeTo(form, `h:${id}`, () => setMode(null));
      try {
        if (!existing) {
          const created = await call("/admin/shifts", { method: "POST", body: values });
          put(created);
          done(created.id);
          return notify("saved", fill(text.shifts.created, { name: created.name }));
        }
        const body = Object.fromEntries(Object.entries(values).filter(([key, value]) => value !== existing[key]));
        if (Object.keys(body).length === 0) {
          done(existing.id);
          return notify("saved", text.common.nothingChanged);
        }
        const updated = await call(`/admin/shifts/${existing.id}`, { method: "PATCH", body });
        put(updated);
        done(existing.id);
        notify("saved", fill(text.shifts.updated, { name: updated.name }));
      } catch (error) {
        notify("error", explain(error));
      }
    });

  const close = (key) => {
    setMode(null);
    focus.focusAfterRender(key);
  };

  return (
    <section className="space-y-4" aria-labelledby="shifts-h">
      <h1 id="shifts-h" ref={headingRef} tabIndex={-1} className="text-lg font-semibold focus:outline-none">
        {text.shifts.title}
      </h1>
      <p className="text-sm text-slate-700">{text.shifts.intro}</p>
      {mode?.type === "add" ? (
        <ShiftForm title={text.shifts.addTitle} onSave={(values, form) => save(null, values, form)} onCancel={() => close("add")} />
      ) : (
        <button ref={focus.register("add")} onClick={() => setMode({ type: "add" })} aria-disabled={pending} className={primary}>
          {text.shifts.add}
        </button>
      )}
      {loadFailed && <p className="text-sm text-red-800">{text.common.loadFailed}</p>}
      {shifts === null && !loadFailed && <p className="text-sm">{text.common.loading}</p>}
      {shifts?.length === 0 && <p className="text-sm">{text.common.empty}</p>}
      <ul aria-label={text.shifts.listLabel} className="space-y-3">
        {(shifts ?? []).map((shift) => {
          const editing = mode?.type === "edit" && mode.id === shift.id;
          return (
            <li key={shift.id} className="space-y-2 rounded border border-slate-300 bg-white p-3 text-sm">
              <h2 ref={focus.register(`h:${shift.id}`)} tabIndex={-1} className="text-base font-semibold focus:outline-none">
                {shift.name}
              </h2>
              <p>
                {fill(text.shifts.range, { start: shift.start_time, end: shift.end_time })}
                {shift.crosses_midnight ? ` ${text.shifts.overnight}` : ""}
              </p>
              {editing ? (
                <ShiftForm shift={shift} title={fill(text.shifts.editTitle, { name: shift.name })} onSave={(values, form) => save(shift, values, form)} onCancel={() => close(`edit:${shift.id}`)} />
              ) : (
                <button ref={focus.register(`edit:${shift.id}`)} onClick={() => setMode({ type: "edit", id: shift.id })} className={secondary}>
                  {fill(text.shifts.editButton, { name: shift.name })}
                </button>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
