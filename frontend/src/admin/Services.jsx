import { useEffect, useState } from "react";
import { explain, explainCreate } from "./errors.js";
import { useAdmin } from "./context.js";
import text, { fill } from "./text.js";
import { Confirm, Field, Select, TextArea, danger, holdsFocus, marks, primary, secondary, useFocusTargets, useFormHandle, useRowValues } from "./ui.jsx";

// Minutes typed as digits are sent as a number; anything else is sent as typed, so the API refuses it
// with its own validation and the page explains that.
const minutes = (typed) => (/^\d+$/.test(typed.trim()) ? Number(typed.trim()) : typed);

function ServiceForm({ service, title, onSave, onCancel }) {
  const [values, setValues] = useRowValues({
    name: service.name,
    appointment_type: service.appointment_type,
    duration_min: String(service.duration_min),
    buffer_min: String(service.buffer_min),
    price: service.price,
    prep_instructions: service.prep_instructions ?? "",
  });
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
      <h3 className="font-semibold">{title}</h3>
      <Field label={text.services.fieldName} value={values.name} onChange={set("name")} inputRef={own.register("name")} />
      <Field label={text.services.fieldType} value={values.appointment_type} onChange={set("appointment_type")} />
      <Field label={text.services.fieldDuration} value={values.duration_min} onChange={set("duration_min")} inputMode="numeric" />
      <Field label={text.services.fieldBuffer} value={values.buffer_min} onChange={set("buffer_min")} inputMode="numeric" />
      <Field label={text.services.fieldPrice} value={values.price} onChange={set("price")} inputMode="decimal" />
      <TextArea id={`prep-${service.id}`} label={text.services.fieldPrep} value={values.prep_instructions} onChange={set("prep_instructions")} />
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

const byName = (a, b) => a.name.localeCompare(b.name) || a.id - b.id;
const ADD_FIELDS = ["name", "specialty_id", "appointment_type", "duration_min", "buffer_min", "price", "prep_instructions", "save"];

// A new service (POST /admin/services). The specialty is chosen by name from GET /admin/specialties.
// `onSave` answers the field a refusal is about ("save" when it names none), so focus goes there.
function AddServiceForm({ specialties, onSave, onCancel }) {
  const [values, setValues] = useState({ name: "", specialty_id: "", appointment_type: "", duration_min: "", buffer_min: "0", price: "", prep_instructions: "" });
  const [invalid, setInvalid] = useState(null); // { field } of the last refusal; a new object each time, so focus moves again
  const { pending } = useAdmin();
  const own = useFocusTargets("name");
  const form = useFormHandle();
  const set = (name) => (value) => setValues((v) => ({ ...v, [name]: value }));
  const mark = (field) => ({ ...marks(invalid?.field, field), inputRef: own.register(field) });
  const submit = async (event) => {
    event.preventDefault();
    const bad = await onSave(values, form);
    if (typeof bad !== "string") return; // added (the form is gone), or another action was running
    const field = ADD_FIELDS.includes(bad) ? bad : "save";
    setInvalid({ field });
    if (form.hasFocus()) own.focusAfterRender(field);
  };
  return (
    <form ref={form.ref} aria-label={text.services.addTitle} onSubmit={submit} className="space-y-3 rounded border border-slate-300 bg-white p-3 text-sm">
      <h2 className="font-semibold">{text.services.addTitle}</h2>
      <Field label={text.services.fieldName} value={values.name} onChange={set("name")} {...mark("name")} />
      <Select id="add-service-specialty" label={text.services.fieldSpecialty} empty={text.services.chooseSpecialty} options={specialties.map((s) => ({ id: s.id, label: s.name }))} value={values.specialty_id} onChange={set("specialty_id")} {...mark("specialty_id")} />
      <Field label={text.services.fieldType} value={values.appointment_type} onChange={set("appointment_type")} {...mark("appointment_type")} />
      <Field label={text.services.fieldDuration} value={values.duration_min} onChange={set("duration_min")} inputMode="numeric" {...mark("duration_min")} />
      <Field label={text.services.fieldBuffer} value={values.buffer_min} onChange={set("buffer_min")} inputMode="numeric" {...mark("buffer_min")} />
      <Field label={text.services.fieldPrice} value={values.price} onChange={set("price")} inputMode="decimal" {...mark("price")} />
      <TextArea id="add-service-prep" label={text.services.fieldPrep} value={values.prep_instructions} onChange={set("prep_instructions")} {...mark("prep_instructions")} />
      <div className="flex gap-2">
        <button ref={own.register("save")} type="submit" aria-disabled={pending} className={primary}>
          {text.common.save}
        </button>
        <button type="button" onClick={() => pending || onCancel()} aria-disabled={pending} className={secondary}>
          {text.common.cancel}
        </button>
      </div>
    </form>
  );
}

// Only what differs from the service as the API sent it. An emptied preparation is null (the API
// lets it be cleared); every other field is sent as typed and the API decides whether it is valid.
function changesFrom(service, values) {
  const typed = {
    name: values.name,
    appointment_type: values.appointment_type,
    duration_min: minutes(values.duration_min),
    buffer_min: minutes(values.buffer_min),
    price: values.price.trim(),
    prep_instructions: values.prep_instructions.trim() === "" ? null : values.prep_instructions,
  };
  return Object.fromEntries(Object.entries(typed).filter(([key, value]) => value !== service[key]));
}

export default function Services() {
  const { call, notify, run, pending, headingRef } = useAdmin();
  const [services, setServices] = useState(null);
  const [specialties, setSpecialties] = useState(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [adding, setAdding] = useState(false);
  const [editing, setEditing] = useState(null); // the id of the service whose form is open
  const [confirming, setConfirming] = useState(null); // the id of the service being taken off sale
  const focus = useFocusTargets();

  useEffect(() => {
    let gone = false; // the page was left before the lists came back: nothing is set
    Promise.all([call("/admin/services"), call("/admin/specialties")])
      .then(([data, s]) => {
        if (gone) return;
        setSpecialties(s.specialties);
        setServices(data.services);
      })
      .catch(() => gone || setLoadFailed(true));
    return () => {
      gone = true;
    };
  }, [call]);
  const specialtyNames = new Map((specialties ?? []).map((s) => [s.id, s.name]));

  // Answers the field a refusal is about, "save" for one about no field, null once added.
  const create = (values, form) =>
    run(async () => {
      if (values.specialty_id === "") {
        notify("error", text.services.specialtyFirst);
        return "specialty_id";
      }
      const body = {
        name: values.name,
        specialty_id: Number(values.specialty_id),
        appointment_type: values.appointment_type,
        duration_min: minutes(values.duration_min),
        buffer_min: minutes(values.buffer_min),
        price: values.price.trim(),
        prep_instructions: values.prep_instructions.trim() === "" ? null : values.prep_instructions,
      };
      try {
        const created = await call("/admin/services", { method: "POST", body });
        setServices((list) => [...list, created].sort(byName));
        focus.closeTo(form, `h:${created.id}`, () => setAdding(false));
        // The price as the API saved and formatted it, not as it was typed.
        notify("saved", fill(text.services.created, { name: created.name, price: created.price }));
        return null;
      } catch (error) {
        const { field, message } = explainCreate(error, { not_found: text.create.missing });
        notify("error", message); // the form stays open with what was typed
        return field ?? "save";
      }
    });
  const closeAdd = () => {
    setAdding(false);
    focus.focusAfterRender("add");
  };

  const put = (service) => setServices((list) => list.map((s) => (s.id === service.id ? service : s)));

  const save = (service, values, form) =>
    run(async () => {
      const body = changesFrom(service, values);
      const done = () => focus.closeTo(form, `h:${service.id}`, () => setEditing(null));
      if (Object.keys(body).length === 0) {
        done();
        return notify("saved", text.common.nothingChanged);
      }
      try {
        const updated = await call(`/admin/services/${service.id}`, { method: "PATCH", body });
        put(updated);
        done();
        // The price as the API saved and formatted it, not as it was typed (STF-18).
        notify("saved", fill(text.services.updated, { name: updated.name, price: updated.price }));
      } catch (error) {
        notify("error", explain(error)); // the form stays open with what was typed
      }
    });

  // `hasFocus` tells whether focus is still on the control or in the question that was used.
  const setOnSale = (service, active, hasFocus) =>
    run(async () => {
      const done = () => setConfirming((id) => (id === service.id ? null : id)); // not a question about another service
      try {
        const updated = await call(`/admin/services/${service.id}`, { method: "PATCH", body: { active } });
        if (hasFocus()) focus.focusAfterRender(`h:${service.id}`); // the button that was used is replaced
        put(updated);
        done();
        notify("saved", fill(active ? text.services.putOn : text.services.takenOff, { name: updated.name }));
      } catch (error) {
        done();
        notify("error", explain(error));
        if (hasFocus()) focus.focusAfterRender(active ? `h:${service.id}` : `off:${service.id}`);
      }
    });

  const open = (id) => {
    setConfirming(null);
    setEditing(id);
  };
  const close = (key) => {
    setEditing(null);
    focus.focusAfterRender(key);
  };
  const askOffSale = (id) => {
    setConfirming(id);
    focus.focusAfterRender(`keep:${id}`); // never the destructive button
  };
  const keep = (id) => {
    setConfirming(null);
    focus.focusAfterRender(`off:${id}`);
  };

  return (
    <section className="space-y-4" aria-labelledby="services-h">
      <h1 id="services-h" ref={headingRef} tabIndex={-1} className="text-lg font-semibold focus:outline-none">
        {text.services.title}
      </h1>
      <p className="text-sm text-slate-700">{text.services.intro}</p>
      {services !== null &&
        specialties !== null &&
        (adding ? (
          <AddServiceForm specialties={specialties} onSave={create} onCancel={closeAdd} />
        ) : (
          <button ref={focus.register("add")} onClick={() => setAdding(true)} className={primary}>
            {text.services.add}
          </button>
        ))}
      {loadFailed && <p className="text-sm text-red-800">{text.common.loadFailed}</p>}
      {services === null && !loadFailed && <p className="text-sm">{text.common.loading}</p>}
      {services?.length === 0 && <p className="text-sm">{text.common.empty}</p>}
      <ul aria-label={text.services.listLabel} className="space-y-3">
        {(services ?? []).map((service) => (
          <li key={service.id} className="space-y-2 rounded border border-slate-300 bg-white p-3 text-sm">
            <h2 ref={focus.register(`h:${service.id}`)} tabIndex={-1} className="text-base font-semibold focus:outline-none">
              {service.name}
            </h2>
            <p className={service.active ? "font-medium text-green-900" : "font-medium text-amber-900"}>{service.active ? text.services.statusActive : text.services.statusInactive}</p>
            {specialtyNames.has(service.specialty_id) && <p>{fill(text.services.specialty, { name: specialtyNames.get(service.specialty_id) })}</p>}
            <p>{fill(text.services.price, { price: service.price })}</p>
            <p>{fill(text.services.type, { type: service.appointment_type })}</p>
            <p>{fill(text.services.length, { duration: service.duration_min, buffer: service.buffer_min })}</p>
            {service.prep_instructions && <p className="break-words">{fill(text.services.prep, { text: service.prep_instructions })}</p>}
            {editing === service.id ? (
              <ServiceForm service={service} title={fill(text.services.editTitle, { name: service.name })} onSave={(values, form) => save(service, values, form)} onCancel={() => close(`edit:${service.id}`)} />
            ) : (
              <div className="flex flex-wrap gap-2">
                <button ref={focus.register(`edit:${service.id}`)} onClick={() => open(service.id)} className={secondary}>
                  {fill(text.services.editButton, { name: service.name })}
                </button>
                {!service.active && (
                  <button onClick={({ currentTarget }) => setOnSale(service, true, () => holdsFocus(currentTarget))} aria-disabled={pending} className={primary}>
                    {fill(text.services.onSale, { name: service.name })}
                  </button>
                )}
                {service.active && confirming !== service.id && (
                  <button ref={focus.register(`off:${service.id}`)} onClick={() => askOffSale(service.id)} className={danger}>
                    {fill(text.services.offSale, { name: service.name })}
                  </button>
                )}
              </div>
            )}
            {service.active && confirming === service.id && editing !== service.id && (
              <Confirm
                title={fill(text.services.confirmTitle, { name: service.name })}
                body={text.services.confirmBody}
                keep={text.services.confirmKeep}
                yes={text.services.confirmYes}
                onKeep={() => keep(service.id)}
                onYes={(hasFocus) => setOnSale(service, false, hasFocus)}
                keepRef={focus.register(`keep:${service.id}`)}
                pending={pending}
              />
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}
