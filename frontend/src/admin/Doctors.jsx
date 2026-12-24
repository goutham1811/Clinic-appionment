import { useEffect, useRef, useState } from "react";
import { explain, explainCreate } from "./errors.js";
import { useAdmin } from "./context.js";
import text, { fill } from "./text.js";
import { Confirm, Field, Select, TextArea, danger, holdsFocus, ignoreSecondPress, marks, primary, secondary, useFocusTargets, useFormHandle, useRowValues } from "./ui.jsx";

// A working_hours weekday is a number, 0 for the first of the backend's weekdays (mon).
const DAYS = Object.keys(text.weekdays);
const byName = (a, b) => a.name.localeCompare(b.name) || a.service_id - b.service_id;
const byDisplayName = (a, b) => a.display_name.localeCompare(b.display_name) || a.id - b.id;
const ADD_FIELDS = ["display_name", "branch_id", "specialty_id", "shift_id", "weekdays", "service_ids", "bio", "save"];
const ALL_DAYS = DAYS.map((_, weekday) => weekday);
// Whether what a price field holds is this price of the doctor's own; none is an empty field.
const isPrice = (typed, price) => (typed.trim() === "" || price === null ? typed.trim() === "" && price === null : Number(typed) === Number(price));

// A new doctor (POST /admin/doctors). Branch, specialty and shift are chosen by name from the API's
// lists; the working days start as every day (the API's default) and the services offered are those
// on sale. `onSave` answers the field a refusal is about ("save" when it names none).
function AddDoctorForm({ branches, specialties, shifts, services, onSave, onCancel }) {
  const [values, setValues] = useState({ display_name: "", branch_id: "", specialty_id: "", shift_id: "", bio: "" });
  const [weekdays, setWeekdays] = useState(ALL_DAYS);
  const [serviceIds, setServiceIds] = useState([]);
  const [invalid, setInvalid] = useState(null); // { field } of the last refusal; a new object each time, so focus moves again
  const { pending } = useAdmin();
  const own = useFocusTargets("display_name");
  const form = useFormHandle();
  const set = (name) => (value) => setValues((v) => ({ ...v, [name]: value }));
  const mark = (field) => ({ ...marks(invalid?.field, field), inputRef: own.register(field) });
  const markBox = (field) => ({ ...marks(invalid?.field, field), ref: own.register(field) }); // a plain checkbox takes `ref`
  const toggle = (setList, item) => setList((list) => (list.includes(item) ? list.filter((x) => x !== item) : [...list, item]));
  const onSale = services.filter((s) => s.active);
  const submit = async (event) => {
    event.preventDefault();
    const bad = await onSave({ ...values, weekdays, service_ids: onSale.map((s) => s.id).filter((id) => serviceIds.includes(id)) }, form);
    if (typeof bad !== "string") return; // added (the form is gone), or another action was running
    const field = ADD_FIELDS.includes(bad) ? bad : "save";
    setInvalid({ field });
    if (form.hasFocus()) own.focusAfterRender(field);
  };
  return (
    <form ref={form.ref} aria-label={text.doctors.newTitle} onSubmit={submit} className="space-y-3 rounded border border-slate-300 bg-white p-3 text-sm">
      <h2 className="font-semibold">{text.doctors.newTitle}</h2>
      <Field label={text.doctors.fieldName} value={values.display_name} onChange={set("display_name")} {...mark("display_name")} />
      <Select id="add-doctor-branch" label={text.doctors.fieldBranch} empty={text.doctors.chooseBranch} options={branches.map((b) => ({ id: b.id, label: b.name }))} value={values.branch_id} onChange={set("branch_id")} {...mark("branch_id")} />
      <Select id="add-doctor-specialty" label={text.doctors.fieldSpecialty} empty={text.doctors.chooseSpecialty} options={specialties.map((s) => ({ id: s.id, label: s.name }))} value={values.specialty_id} onChange={set("specialty_id")} {...mark("specialty_id")} />
      <Select
        id="add-doctor-shift"
        label={text.doctors.fieldShift}
        empty={text.doctors.chooseShift}
        options={shifts.map((s) => ({ id: s.id, label: fill(text.doctors.shiftOption, { name: s.name, start: s.start_time, end: s.end_time }) }))}
        value={values.shift_id}
        onChange={set("shift_id")}
        {...mark("shift_id")}
      />
      <fieldset className="space-y-2">
        <legend className="font-medium">{text.doctors.daysLegend}</legend>
        <div className="flex flex-wrap gap-2">
          {DAYS.map((day, weekday) => (
            <label key={day} className="inline-flex min-h-11 items-center gap-1">
              <input
                type="checkbox"
                className="h-5 w-5"
                checked={weekdays.includes(weekday)}
                onChange={() => toggle(setWeekdays, weekday)}
                {...(weekday === 0 ? markBox("weekdays") : { "aria-invalid": invalid?.field === "weekdays" ? true : undefined })}
              />
              {text.weekdays[day]}
            </label>
          ))}
        </div>
      </fieldset>
      <fieldset className="space-y-2">
        <legend className="font-medium">{text.doctors.servicesLegend}</legend>
        {onSale.length === 0 ? (
          <p>{text.doctors.noServicesOnSale}</p>
        ) : (
          <div className="flex flex-col gap-1">
            {onSale.map((service, i) => (
              <label key={service.id} className="inline-flex min-h-11 items-center gap-2 break-words">
                <input type="checkbox" className="h-5 w-5 shrink-0" checked={serviceIds.includes(service.id)} onChange={() => toggle(setServiceIds, service.id)} {...(i === 0 ? markBox("service_ids") : {})} />
                {service.name}
              </label>
            ))}
          </div>
        )}
      </fieldset>
      <TextArea id="add-doctor-bio" label={text.doctors.fieldBio} value={values.bio} onChange={set("bio")} {...mark("bio")} />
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

function DoctorForm({ doctor, title, onSave, onCancel }) {
  const [values, setValues] = useRowValues({ display_name: doctor.display_name, bio: doctor.bio ?? "" });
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
      <Field label={text.doctors.fieldName} value={values.display_name} onChange={set("display_name")} inputRef={own.register("name")} />
      <TextArea id={`bio-${doctor.id}`} label={text.doctors.fieldBio} value={values.bio} onChange={set("bio")} />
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

function PriceForm({ link, onSave, onCancel }) {
  const [price, setPrice] = useState(link.price_override ?? "");
  const [was, setWas] = useState(link.price_override); // the price the field was last in step with
  const { pending } = useAdmin();
  if (link.price_override !== was) {
    setWas(link.price_override);
    if (isPrice(price, was)) setPrice(link.price_override ?? "");
  }
  const own = useFocusTargets("price");
  const form = useFormHandle();
  return (
    <form
      ref={form.ref}
      aria-label={fill(text.doctors.priceTitle, { name: link.name })}
      onSubmit={async (event) => {
        event.preventDefault();
        if ((await onSave(price.trim(), form)) === "moved" && form.hasFocus()) own.focusAfterRender("price");
      }}
      className="space-y-3 rounded border border-slate-300 bg-white p-3"
    >
      <Field label={text.doctors.fieldOwnPrice} value={price} onChange={setPrice} inputRef={own.register("price")} inputMode="decimal" />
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

// Offering another service. This form stays open, so the answer can come after the admin has gone on:
// only the service and price it is about are emptied, not another choice made meanwhile, and focus moves
// only if it is still where the offer was sent from, with nothing typed there since, or nowhere. With the
// last service left the form goes away: `formRef` lets the page move focus from anywhere in it.
function OfferService({ doctor, choices, onOffer, formRef }) {
  const [offer, setOffer] = useState({ serviceId: "", price: "" });
  const { pending } = useAdmin();
  if (choices.length === 0) return <p>{text.doctors.noMoreServices}</p>;
  return (
    <form
      ref={formRef}
      aria-label={text.doctors.addTitle}
      onSubmit={async (event) => {
        event.preventDefault();
        const from = document.activeElement;
        const held = from.value;
        const hasFocus = () => [from, document.body].includes(document.activeElement) && from.value === held;
        if (await onOffer(offer.serviceId, offer.price.trim(), hasFocus))
          setOffer((now) => ({ serviceId: now.serviceId === offer.serviceId ? "" : now.serviceId, price: now.price === offer.price ? "" : now.price }));
      }}
      className="space-y-3 rounded border border-slate-300 bg-slate-50 p-3"
    >
      <h4 className="font-semibold">{text.doctors.addTitle}</h4>
      <div>
        <label htmlFor={`offer-${doctor.id}`} className="block">
          {text.doctors.fieldService}
        </label>
        <select id={`offer-${doctor.id}`} value={offer.serviceId} onChange={(e) => setOffer((now) => ({ ...now, serviceId: e.target.value }))} className="mt-1 block min-h-11 w-full rounded border border-slate-400 bg-white px-2">
          <option value="">{text.doctors.chooseService}</option>
          {choices.map((service) => (
            <option key={service.id} value={service.id}>
              {service.name}
            </option>
          ))}
        </select>
      </div>
      <Field label={text.doctors.fieldNewPrice} value={offer.price} onChange={(price) => setOffer((now) => ({ ...now, price }))} inputMode="decimal" />
      <button type="submit" aria-disabled={pending} className={primary}>
        {text.doctors.addButton}
      </button>
    </form>
  );
}

// Another shift for a doctor. The shift they work now is chosen to begin with. Appointments outside
// the new hours refuse it at the API, so nothing is lost by saving and there is no confirm step. The
// answer can come late: `onSave` gets this form's handle (useFormHandle). A choice that
// is still the old shift follows the doctor when another admin moved them; "moved" says so.
function ShiftForm({ doctor, shifts, onSave, onCancel }) {
  const [shiftId, setShiftId] = useState(String(doctor.shift_id));
  const [was, setWas] = useState(doctor.shift_id); // the shift the choice was last in step with
  const [invalid, setInvalid] = useState(null);
  const { notify, pending } = useAdmin();
  if (doctor.shift_id !== was) {
    setWas(doctor.shift_id);
    if (shiftId === String(was)) setShiftId(String(doctor.shift_id));
  }
  const own = useFocusTargets("shift_id");
  const form = useFormHandle();
  const title = fill(text.doctors.shiftTitle, { name: doctor.display_name });
  const submit = async (event) => {
    event.preventDefault();
    if (pending) return;
    setInvalid(shiftId === "" ? "shift_id" : null);
    if (shiftId === "") {
      own.focusAfterRender("shift_id");
      return notify("error", text.doctors.shiftFirst);
    }
    if ((await onSave(Number(shiftId), form)) === "moved" && form.hasFocus()) own.focusAfterRender("shift_id");
  };
  return (
    <form ref={form.ref} aria-label={title} onSubmit={submit} className="space-y-3 rounded border border-slate-300 bg-slate-50 p-3">
      <p className="font-semibold">{title}</p>
      <p>{text.doctors.shiftHelp}</p>
      <Select
        id={`shift-${doctor.id}`}
        label={text.doctors.fieldShift}
        empty={text.doctors.chooseShift}
        options={shifts.map((s) => ({ id: s.id, label: fill(text.doctors.shiftOption, { name: s.name, start: s.start_time, end: s.end_time }) }))}
        value={shiftId}
        onChange={setShiftId}
        inputRef={own.register("shift_id")}
        {...marks(invalid, "shift_id")}
      />
      <div className="flex flex-wrap gap-2">
        <button onClickCapture={ignoreSecondPress} aria-disabled={pending} className={primary}>
          {text.common.save}
        </button>
        <button type="button" onClick={() => pending || onCancel()} aria-disabled={pending} className={secondary}>
          {text.common.cancel}
        </button>
      </div>
    </form>
  );
}

// Another specialty for a doctor, behind a confirm step. The specialty they have now is chosen to begin
// with. The question stands in place of the buttons, so a double click on Save cannot answer it, and
// another choice takes it back. `onCheck` reads the doctor again before the question, so it is about the
// specialty they have now, and answers "ask" when there is a move to ask about. A choice that is still the
// old specialty follows the doctor when another admin moved them; "moved" says so. `onSave` answers false
// when the API refused: the choice stays. Both answers can come late: focus moves only while it is
// still in this form, or nowhere, never out of another form the admin opened meanwhile.
function SpecialtyForm({ doctor, specialties, onCheck, onSave, onCancel }) {
  const [specialtyId, setSpecialtyId] = useState(String(doctor.specialty_id));
  const [was, setWas] = useState(doctor.specialty_id); // the specialty the choice was last in step with
  const [invalid, setInvalid] = useState(null);
  const [asking, setAsking] = useState(false);
  const { notify, pending } = useAdmin();
  if (doctor.specialty_id !== was) {
    setWas(doctor.specialty_id);
    if (specialtyId === String(was)) setSpecialtyId(String(doctor.specialty_id));
  }
  const own = useFocusTargets("specialty_id");
  const form = useFormHandle();
  const title = fill(text.doctors.specialtyTitle, { name: doctor.display_name });
  const nameOf = (id) => specialties.find((s) => s.id === Number(id))?.name;
  const choose = (value) => {
    if (pending) return;
    setSpecialtyId(value);
    setAsking(false);
  };
  const submit = async (event) => {
    event.preventDefault();
    if (pending) return;
    setInvalid(specialtyId === "" ? "specialty_id" : null);
    if (specialtyId === "") {
      own.focusAfterRender("specialty_id");
      return notify("error", text.doctors.specialtyFirst);
    }
    const answer = await onCheck(Number(specialtyId), form);
    if (answer === "moved" && form.hasFocus()) own.focusAfterRender("specialty_id");
    if (answer !== "ask") return;
    setAsking(true);
    if (form.hasFocus()) own.focusAfterRender("keep"); // never the confirm action
  };
  const keep = () => {
    setAsking(false);
    own.focusAfterRender("save");
  };
  const confirm = async () => {
    if ((await onSave(Number(specialtyId), form)) !== false) return;
    setAsking(false);
    if (form.hasFocus()) own.focusAfterRender("specialty_id");
  };
  return (
    <div ref={form.ref} className="space-y-3 rounded border border-slate-300 bg-slate-50 p-3 break-words">
      <form aria-label={title} onSubmit={submit} className="space-y-3">
        <p className="font-semibold">{title}</p>
        <p>{text.doctors.specialtyHelp}</p>
        <Select
          id={`specialty-${doctor.id}`}
          label={text.doctors.fieldSpecialty}
          empty={text.doctors.chooseSpecialty}
          options={specialties.map((s) => ({ id: s.id, label: s.name }))}
          value={specialtyId}
          onChange={choose}
          inputRef={own.register("specialty_id")}
          aria-disabled={pending}
          {...marks(invalid, "specialty_id")}
        />
        {!asking && (
          <div className="flex flex-wrap gap-2">
            <button ref={own.register("save")} onClickCapture={ignoreSecondPress} aria-disabled={pending} className={primary}>
              {text.common.save}
            </button>
            <button type="button" onClick={() => pending || onCancel()} aria-disabled={pending} className={secondary}>
              {text.common.cancel}
            </button>
          </div>
        )}
      </form>
      {asking && (
        <Confirm
          title={fill(text.doctors.specialtyConfirmTitle, { name: doctor.display_name, specialty: nameOf(specialtyId) })}
          body={fill(text.doctors.specialtyConfirmBody, { from: nameOf(doctor.specialty_id) })}
          keep={text.doctors.specialtyKeep}
          yes={text.doctors.specialtyYes}
          onKeep={keep}
          onYes={confirm}
          keepRef={own.register("keep")}
          pending={pending}
        />
      )}
    </div>
  );
}

// The working days, the shift and specialty (which can be changed) and the services a doctor offers, from
// GET /admin/doctors/{id}, with the per-doctor price (set or cleared), unassigning behind a confirm step, and offering another service.
// Which row has its price form or its unassign confirm open is the page's state, so the page's focus
// targets move focus after every change to it.
function DoctorDetails({ doctor, details, shifts, specialties, services, focus, actions, pending, rowMode, setRowMode }) {
  const mine = (type) => (rowMode?.type === type && rowMode.doctorId === doctor.id ? rowMode.serviceId : null);
  const priceFor = mine("price"); // the service whose price form is open
  const confirming = mine("unassign"); // the service whose unassign is being confirmed
  const setPriceFor = (serviceId) => setRowMode(serviceId === null ? null : { type: "price", doctorId: doctor.id, serviceId });
  const setConfirming = (serviceId) => setRowMode(serviceId === null ? null : { type: "unassign", doctorId: doctor.id, serviceId });
  const key = (name, serviceId) => `${name}:${doctor.id}:${serviceId}`;
  if (details === "loading") return <p>{text.common.loading}</p>;
  if (details === "failed") return <p className="text-red-800">{text.common.loadFailed}</p>;
  const offered = new Set(details.services.map((s) => s.service_id));
  const choices = services.filter((s) => s.active && !offered.has(s.id));

  // Closes this service's price form or question, not one opened meanwhile.
  const closeOwn = (type, serviceId) => setRowMode((mode) => (mode?.type === type && mode.doctorId === doctor.id && mode.serviceId === serviceId ? null : mode));
  const savePrice = async (link, price, form) => {
    const answer = await actions.setPrice(link, price === "" ? null : price, key("row", link.service_id), form.hasFocus);
    if (answer === "gone" || (answer === true && form.isOpen())) closeOwn("price", link.service_id); // a row that is gone takes a form opened again with it
    return answer;
  };
  const closePrice = (link) => {
    setPriceFor(null);
    focus.focusAfterRender(key("set", link.service_id));
  };
  const askUnassign = (link) => {
    setConfirming(link.service_id);
    focus.focusAfterRender(key("keep", link.service_id)); // never the destructive button
  };
  const keep = (link) => {
    setConfirming(null);
    focus.focusAfterRender(key("unassign", link.service_id));
  };
  const unassign = async (link, hasFocus) => {
    const refused = () => {
      closeOwn("unassign", link.service_id);
      if (hasFocus()) focus.focusAfterRender(key("unassign", link.service_id));
    };
    // The whole row goes, with whatever is open in it: focus moves on from anywhere inside it.
    const removed = () => {
      closeOwn("unassign", link.service_id);
      closeOwn("price", link.service_id);
      if (focus.holds(key("item", link.service_id))) focus.focusAfterRender(`services:${doctor.id}`);
    };
    await actions.unassign(link, removed, refused);
  };
  const changingShift = rowMode?.type === "shift" && rowMode.doctorId === doctor.id;
  const closeShift = () => {
    setRowMode(null);
    focus.focusAfterRender(`shift:${doctor.id}`);
  };
  const changingSpecialty = rowMode?.type === "specialty" && rowMode.doctorId === doctor.id;
  const closeSpecialty = () => {
    setRowMode(null);
    focus.focusAfterRender(`specialty:${doctor.id}`);
  };

  return (
    <div ref={focus.register(`details:${doctor.id}`)} role="region" aria-label={fill(text.doctors.detailsLabel, { name: doctor.display_name })} className="space-y-3 border-t border-slate-200 pt-3">
      <h3 ref={focus.register(`days:${doctor.id}`)} tabIndex={-1} className="font-semibold focus:outline-none">
        {text.doctors.daysTitle}
      </h3>
      {details.working_hours.length === 0 ? (
        <p>{text.doctors.noDays}</p>
      ) : (
        <ul aria-label={text.doctors.daysTitle} className="space-y-1">
          {details.working_hours.map((h) => (
            <li key={h.weekday}>{fill(text.doctors.dayHours, { day: text.weekdays[DAYS[h.weekday]], start: h.start_time, end: h.end_time })}</li>
          ))}
        </ul>
      )}
      {changingShift ? (
        <ShiftForm doctor={doctor} shifts={shifts} onSave={actions.setShift} onCancel={closeShift} />
      ) : (
        <button ref={focus.register(`shift:${doctor.id}`)} onClick={() => setRowMode({ type: "shift", doctorId: doctor.id })} className={secondary}>
          {fill(text.doctors.changeShift, { name: doctor.display_name })}
        </button>
      )}
      {changingSpecialty ? (
        <SpecialtyForm doctor={doctor} specialties={specialties} onCheck={actions.checkSpecialty} onSave={actions.setSpecialty} onCancel={closeSpecialty} />
      ) : (
        <button ref={focus.register(`specialty:${doctor.id}`)} onClick={() => setRowMode({ type: "specialty", doctorId: doctor.id })} className={secondary}>
          {fill(text.doctors.changeSpecialty, { name: doctor.display_name })}
        </button>
      )}
      <h3 ref={focus.register(`services:${doctor.id}`)} tabIndex={-1} className="font-semibold focus:outline-none">
        {text.doctors.servicesTitle}
      </h3>
      {details.services.length === 0 ? (
        <p>{text.doctors.noServices}</p>
      ) : (
        <ul aria-label={text.doctors.servicesTitle} className="space-y-3">
          {details.services.map((link) => (
            <li key={link.service_id} ref={focus.register(key("item", link.service_id))} className="space-y-2 rounded border border-slate-200 p-3">
              <h4 ref={focus.register(key("row", link.service_id))} tabIndex={-1} className="font-semibold focus:outline-none">
                {link.name}
              </h4>
              <p>{fill(text.doctors.servicePrice, { price: link.price })}</p>
              <p>{link.price_override === null ? text.doctors.noOwnPrice : fill(text.doctors.ownPrice, { price: link.price_override })}</p>
              {priceFor === link.service_id ? (
                <PriceForm link={link} onSave={(price, form) => savePrice(link, price, form)} onCancel={() => closePrice(link)} />
              ) : (
                <div className="flex flex-wrap gap-2">
                  <button ref={focus.register(key("set", link.service_id))} onClick={() => setPriceFor(link.service_id)} className={secondary}>
                    {fill(text.doctors.setPrice, { name: link.name })}
                  </button>
                  {link.price_override !== null && (
                    <button onClick={({ currentTarget }) => actions.setPrice(link, null, key("row", link.service_id), () => holdsFocus(currentTarget))} aria-disabled={pending} className={secondary}>
                      {fill(text.doctors.clearPrice, { name: link.name })}
                    </button>
                  )}
                  {confirming !== link.service_id && (
                    <button ref={focus.register(key("unassign", link.service_id))} onClick={() => askUnassign(link)} className={danger}>
                      {fill(text.doctors.unassign, { name: link.name })}
                    </button>
                  )}
                </div>
              )}
              {confirming === link.service_id && priceFor !== link.service_id && (
                <Confirm
                  title={fill(text.doctors.unassignTitle, { name: link.name })}
                  body={text.doctors.unassignBody}
                  keep={text.doctors.unassignKeep}
                  yes={text.doctors.unassignYes}
                  onKeep={() => keep(link)}
                  onYes={(hasFocus) => unassign(link, hasFocus)}
                  keepRef={focus.register(key("keep", link.service_id))}
                  pending={pending}
                />
              )}
            </li>
          ))}
        </ul>
      )}
      <OfferService doctor={doctor} choices={choices} onOffer={actions.offer} formRef={choices.length === 1 ? focus.register(key("last", choices[0].id)) : null} />
    </div>
  );
}

export default function Doctors() {
  const { call, notify, run, pending, headingRef } = useAdmin();
  const [doctors, setDoctors] = useState(null);
  const [names, setNames] = useState({ branches: new Map(), shifts: new Map(), specialties: new Map() });
  const [services, setServices] = useState([]);
  const [loadFailed, setLoadFailed] = useState(false);
  const [adding, setAdding] = useState(false);
  const [editing, setEditing] = useState(null); // the id of the doctor whose form is open
  const [confirming, setConfirming] = useState(null); // the id of the doctor being deactivated
  const [details, setDetails] = useState({}); // doctor id -> "loading", "failed" or the API's details
  const [rowMode, setRowMode] = useState(null); // { type: "price", "unassign", "shift" or "specialty", doctorId, and the serviceId for the first two }
  const opened = useRef(new Map()); // doctor id -> the number of the details request still wanted; a late or older answer is dropped
  const asked = useRef(0);
  const focus = useFocusTargets();

  useEffect(() => {
    let gone = false; // the page was left before the lists came back: nothing is set
    Promise.all([call("/admin/doctors"), call("/admin/branches"), call("/admin/shifts"), call("/admin/services"), call("/admin/specialties")])
      .then(([d, b, s, svc, sp]) => {
        if (gone) return;
        setNames({ branches: new Map(b.branches.map((x) => [x.id, x])), shifts: new Map(s.shifts.map((x) => [x.id, x])), specialties: new Map(sp.specialties.map((x) => [x.id, x])) });
        setServices(svc.services);
        setDoctors(d.doctors);
      })
      .catch(() => gone || setLoadFailed(true));
    return () => {
      gone = true;
    };
  }, [call]);

  const put = (doctor) => setDoctors((list) => list.map((d) => (d.id === doctor.id ? doctor : d)));

  // Answers the field a refusal is about, "save" for one about no field, null once added. The
  // choices are checked in the form's order before anything is sent.
  const create = (values, form) =>
    run(async () => {
      const choices = [
        ["branch_id", text.doctors.branchFirst],
        ["specialty_id", text.doctors.specialtyFirst],
        ["shift_id", text.doctors.shiftFirst],
      ];
      for (const [field, words] of choices)
        if (values[field] === "") {
          notify("error", words);
          return field;
        }
      if (values.weekdays.length === 0) {
        notify("error", text.doctors.daysFirst);
        return "weekdays";
      }
      const body = {
        display_name: values.display_name,
        branch_id: Number(values.branch_id),
        specialty_id: Number(values.specialty_id),
        shift_id: Number(values.shift_id),
        bio: values.bio.trim() === "" ? null : values.bio,
        weekdays: [...values.weekdays].sort((a, b) => a - b),
        service_ids: values.service_ids,
      };
      try {
        const created = await call("/admin/doctors", { method: "POST", body });
        setDoctors((list) => [...list, created].sort(byDisplayName));
        focus.closeTo(form, `h:${created.id}`, () => setAdding(false));
        notify("saved", fill(text.doctors.created, { name: created.display_name }));
        return null;
      } catch (error) {
        const { field, message } = explainCreate(error, { not_found: text.create.missing });
        notify("error", message); // the form stays open with what was chosen
        return field ?? "save";
      }
    });
  const closeAdd = () => {
    setAdding(false);
    focus.focusAfterRender("add");
  };
  const setLinks = (doctorId, change) =>
    setDetails((all) => {
      const shown = all[doctorId];
      if (!opened.current.has(doctorId) || !Array.isArray(shown?.services)) return all;
      return { ...all, [doctorId]: { ...shown, services: change(shown.services) } };
    });

  const toggleDetails = (doctor) => {
    if (opened.current.has(doctor.id)) {
      opened.current.delete(doctor.id);
      setRowMode((mode) => (mode?.doctorId === doctor.id ? null : mode)); // a form in the hidden part closes
      return setDetails(({ [doctor.id]: _, ...rest }) => rest);
    }
    const request = (asked.current += 1);
    opened.current.set(doctor.id, request);
    const wanted = () => opened.current.get(doctor.id) === request; // still open, and opened by this request
    setDetails((all) => ({ ...all, [doctor.id]: "loading" }));
    call(`/admin/doctors/${doctor.id}`)
      .then((data) => wanted() && setDetails((all) => ({ ...all, [doctor.id]: data })))
      .catch(() => wanted() && setDetails((all) => ({ ...all, [doctor.id]: "failed" })));
  };

  // Shows an answer read outside `toggleDetails`, if the details are open; one still on its way is dropped.
  const showDetails = (doctorId, data) => {
    if (!opened.current.has(doctorId)) return;
    opened.current.set(doctorId, (asked.current += 1));
    setDetails((all) => ({ ...all, [doctorId]: data }));
  };

  // The working days as the API has them after a shift change; the ones shown stay until they come.
  // Dropped when the details were closed or asked for again meanwhile. Answers "failed" when that is shown.
  const readHours = async (doctorId) => {
    if (!opened.current.has(doctorId)) return null;
    const request = (asked.current += 1);
    opened.current.set(doctorId, request);
    const data = await call(`/admin/doctors/${doctorId}`).catch(() => "failed");
    if (opened.current.get(doctorId) !== request) return null;
    setDetails((all) => ({ ...all, [doctorId]: data }));
    return data;
  };

  const save = (doctor, values, form) =>
    run(async () => {
      const typed = { display_name: values.display_name, bio: values.bio.trim() === "" ? null : values.bio };
      const body = Object.fromEntries(Object.entries(typed).filter(([key, value]) => value !== doctor[key]));
      const done = () => focus.closeTo(form, `h:${doctor.id}`, () => setEditing(null));
      if (Object.keys(body).length === 0) {
        done();
        return notify("saved", text.common.nothingChanged);
      }
      try {
        const updated = await call(`/admin/doctors/${doctor.id}`, { method: "PATCH", body });
        put(updated);
        done();
        notify("saved", fill(text.doctors.updated, { name: updated.display_name }));
      } catch (error) {
        notify("error", explain(error));
      }
    });

  // `hasFocus` tells whether focus is still on the control or in the question that was used.
  const setActive = (doctor, active, hasFocus) =>
    run(async () => {
      const done = () => setConfirming((id) => (id === doctor.id ? null : id)); // not a question about another doctor
      try {
        const updated = await call(`/admin/doctors/${doctor.id}`, { method: "PATCH", body: { active } });
        if (hasFocus()) focus.focusAfterRender(`h:${doctor.id}`); // the button that was used is replaced
        put(updated);
        done();
        notify("saved", fill(active ? text.doctors.activated : text.doctors.deactivated, { name: updated.display_name }));
      } catch (error) {
        done();
        notify("error", explain(error, { has_upcoming_appointments: text.doctors.hasUpcoming }));
        if (hasFocus()) focus.focusAfterRender(active ? `h:${doctor.id}` : `off:${doctor.id}`);
      }
    });

  const findShift = async (id) => {
    if (names.shifts.has(id)) return names.shifts.get(id);
    const answer = await call("/admin/shifts").catch(() => null);
    if (answer === null) return undefined;
    const shifts = new Map(answer.shifts.map((x) => [x.id, x]));
    setNames((all) => ({ ...all, shifts }));
    return shifts.get(id);
  };

  // Closes a doctor's shift or specialty form if it is still the one open, not one opened again, and
  // moves focus to `focusKey` if it is still there.
  const closeRowForm = (type, doctorId, form, focusKey = `${type}:${doctorId}`) => focus.closeTo(form, focusKey, () => setRowMode(null));

  // The actions inside one doctor's details. A form that only sends back the old value it was showing,
  // after another admin changed it, saves nothing: the answer is "moved".
  const detailActions = (doctor) => ({
    // Another admin may have changed the shift since the page loaded, so it is read again first: "nothing
    // was changed" is said only when the choice is the shift the doctor has now.
    setShift: (shiftId, form) =>
      run(async () => {
        try {
          const now = await call(`/admin/doctors/${doctor.id}`);
          const shift = await findShift(now.shift_id);
          if (shift && now.shift_id !== doctor.shift_id) {
            put({ ...doctor, shift_id: now.shift_id });
            showDetails(doctor.id, now);
          }
          if (shiftId === now.shift_id) {
            closeRowForm("shift", doctor.id, form);
            return notify("saved", text.common.nothingChanged);
          }
          if (shiftId === doctor.shift_id) {
            const about = { doctor: doctor.display_name, shift: shift?.name };
            notify("error", fill(shift ? text.doctors.shiftMoved : text.doctors.shiftMovedUnread, about));
            return "moved";
          }
          const updated = await call(`/admin/doctors/${doctor.id}`, { method: "PATCH", body: { shift_id: shiftId } });
          put(updated);
          closeRowForm("shift", doctor.id, form, `days:${doctor.id}`); // the days stay while the new hours load
          notify("saved", fill(text.doctors.shiftChanged, { doctor: updated.display_name, shift: names.shifts.get(updated.shift_id)?.name }));
        } catch (error) {
          return notify("error", explain(error, { not_found: text.doctors.shiftGone })); // the form stays open as chosen
        }
        if ((await readHours(doctor.id)) === "failed" && focus.holds(`details:${doctor.id}`)) focus.focusAfterRender(`h:${doctor.id}`);
      }),
    // Another admin may have moved the doctor since the page loaded: "ask" when the choice is still a move.
    checkSpecialty: (specialtyId, form) =>
      run(async () => {
        try {
          const { specialty_id: current } = await call(`/admin/doctors/${doctor.id}`);
          put({ ...doctor, specialty_id: current });
          if (specialtyId === current) {
            closeRowForm("specialty", doctor.id, form);
            notify("saved", text.common.nothingChanged);
          } else if (specialtyId === doctor.specialty_id) {
            notify("error", fill(text.doctors.specialtyMoved, { doctor: doctor.display_name, specialty: names.specialties.get(current)?.name }));
            return "moved";
          } else return "ask";
        } catch (error) {
          notify("error", explain(error, { not_found: text.doctors.specialtyGone }));
        }
        return false;
      }),
    setSpecialty: (specialtyId, form) =>
      run(async () => {
        try {
          const updated = await call(`/admin/doctors/${doctor.id}`, { method: "PATCH", body: { specialty_id: specialtyId } });
          put(updated);
          closeRowForm("specialty", doctor.id, form);
          notify("saved", fill(text.doctors.specialtyChanged, { doctor: updated.display_name, specialty: names.specialties.get(updated.specialty_id)?.name }));
          return true;
        } catch (error) {
          notify(
            "error",
            explain(error, {
              not_found: text.doctors.specialtyGone,
              has_upcoming_appointments: text.doctors.specialtyUpcoming,
              specialty_services_assigned: text.doctors.specialtyServices,
            }),
          );
          return false;
        }
      }),
    // Only the price the form was showing is checked first, and never sent: a price that was typed is saved
    // as it is. Answers "gone" when the doctor no longer offers the service.
    setPrice: (link, price, focusKey, hasFocus) =>
      run(async () => {
        try {
          if (isPrice(price ?? "", link.price_override)) {
            const about = { doctor: doctor.display_name, service: link.name };
            const now = (await call(`/admin/doctors/${doctor.id}`)).services.find((l) => l.service_id === link.service_id);
            if (!now) {
              if (focus.holds(`item:${doctor.id}:${link.service_id}`)) focus.focusAfterRender(`services:${doctor.id}`); // the whole row goes
              setLinks(doctor.id, (links) => links.filter((l) => l.service_id !== link.service_id));
              notify("error", fill(text.doctors.priceGone, about));
              return "gone";
            }
            if (now.price_override !== link.price_override) {
              setLinks(doctor.id, (links) => links.map((l) => (l.service_id === link.service_id ? { ...l, price_override: now.price_override } : l)));
              notify("error", now.price_override === null ? fill(text.doctors.priceMovedCleared, about) : fill(text.doctors.priceMoved, { ...about, price: now.price_override }));
              return "moved";
            }
            if (hasFocus()) focus.focusAfterRender(focusKey);
            notify("saved", text.common.nothingChanged);
            return true;
          }
          const saved = await call(`/admin/doctors/${doctor.id}/services/${link.service_id}`, { method: "PUT", body: { price_override: price } });
          if (hasFocus()) focus.focusAfterRender(focusKey);
          // The price as the API saved and formatted it (STF-18).
          setLinks(doctor.id, (links) => links.map((l) => (l.service_id === link.service_id ? { ...l, price_override: saved.price_override } : l)));
          notify(
            "saved",
            saved.price_override === null
              ? fill(text.doctors.priceCleared, { doctor: doctor.display_name, service: link.name })
              : fill(text.doctors.priceSaved, { doctor: doctor.display_name, price: saved.price_override, service: link.name }),
          );
          return true;
        } catch (error) {
          notify("error", explain(error));
          return false;
        }
      }),
    unassign: (link, removed, refused) =>
      run(async () => {
        try {
          await call(`/admin/doctors/${doctor.id}/services/${link.service_id}`, { method: "DELETE" });
          removed();
          setLinks(doctor.id, (links) => links.filter((l) => l.service_id !== link.service_id));
          notify("saved", fill(text.doctors.unassigned, { doctor: doctor.display_name, service: link.name }));
        } catch (error) {
          refused();
          notify("error", explain(error, { has_upcoming_appointments: text.doctors.unassignUpcoming }));
        }
      }),
    offer: async (serviceId, price, hasFocus) => {
      if (serviceId === "") {
        notify("error", text.doctors.chooseFirst);
        return false;
      }
      const service = services.find((s) => s.id === Number(serviceId));
      const done = await run(async () => {
        try {
          const saved = await call(`/admin/doctors/${doctor.id}/services/${service.id}`, { method: "PUT", body: { price_override: price === "" ? null : price } });
          const link = { service_id: service.id, name: service.name, price: service.price, price_override: saved.price_override };
          if (hasFocus() || focus.holds(`last:${doctor.id}:${service.id}`)) focus.focusAfterRender(`row:${doctor.id}:${service.id}`);
          setLinks(doctor.id, (links) => [...links.filter((l) => l.service_id !== service.id), link].sort(byName));
          notify("saved", fill(text.doctors.serviceAdded, { doctor: doctor.display_name, service: service.name }));
          return true;
        } catch (error) {
          notify("error", explain(error));
          return false;
        }
      });
      return done === true;
    },
  });

  const open = (id) => {
    setConfirming(null);
    setEditing(id);
  };
  const close = (id) => {
    setEditing(null);
    focus.focusAfterRender(`edit:${id}`);
  };
  const askDeactivate = (id) => {
    setConfirming(id);
    focus.focusAfterRender(`keep:${id}`); // never the destructive button
  };
  const keep = (id) => {
    setConfirming(null);
    focus.focusAfterRender(`off:${id}`);
  };

  return (
    <section className="space-y-4" aria-labelledby="doctors-h">
      <h1 id="doctors-h" ref={headingRef} tabIndex={-1} className="text-lg font-semibold focus:outline-none">
        {text.doctors.title}
      </h1>
      <p className="text-sm text-slate-700">{text.doctors.intro}</p>
      {doctors !== null &&
        (adding ? (
          <AddDoctorForm branches={[...names.branches.values()]} specialties={[...names.specialties.values()]} shifts={[...names.shifts.values()]} services={services} onSave={create} onCancel={closeAdd} />
        ) : (
          <button ref={focus.register("add")} onClick={() => setAdding(true)} className={primary}>
            {text.doctors.add}
          </button>
        ))}
      {loadFailed && <p className="text-sm text-red-800">{text.common.loadFailed}</p>}
      {doctors === null && !loadFailed && <p className="text-sm">{text.common.loading}</p>}
      {doctors?.length === 0 && <p className="text-sm">{text.common.empty}</p>}
      <ul aria-label={text.doctors.listLabel} className="space-y-3">
        {(doctors ?? []).map((doctor) => {
          const branch = names.branches.get(doctor.branch_id);
          const shift = names.shifts.get(doctor.shift_id);
          const specialty = names.specialties.get(doctor.specialty_id);
          const shown = doctor.id in details;
          return (
            <li key={doctor.id} className="space-y-2 rounded border border-slate-300 bg-white p-3 text-sm">
              <h2 ref={focus.register(`h:${doctor.id}`)} tabIndex={-1} className="text-base font-semibold focus:outline-none">
                {doctor.display_name}
              </h2>
              <p className={doctor.active ? "font-medium text-green-900" : "font-medium text-amber-900"}>{doctor.active ? text.doctors.statusActive : text.doctors.statusInactive}</p>
              {branch && <p>{fill(text.doctors.branch, { name: branch.name })}</p>}
              {specialty && <p className="break-words">{fill(text.doctors.specialty, { name: specialty.name })}</p>}
              {shift && <p>{fill(text.doctors.shift, { name: shift.name, start: shift.start_time, end: shift.end_time })}</p>}
              {doctor.bio && <p className="break-words">{fill(text.doctors.bio, { bio: doctor.bio })}</p>}
              {editing === doctor.id ? (
                <DoctorForm doctor={doctor} title={fill(text.doctors.editTitle, { name: doctor.display_name })} onSave={(values, form) => save(doctor, values, form)} onCancel={() => close(doctor.id)} />
              ) : (
                <div className="flex flex-wrap gap-2">
                  <button ref={focus.register(`edit:${doctor.id}`)} onClick={() => open(doctor.id)} className={secondary}>
                    {fill(text.doctors.editButton, { name: doctor.display_name })}
                  </button>
                  <button onClick={() => toggleDetails(doctor)} aria-expanded={shown} className={secondary}>
                    {fill(shown ? text.doctors.hideDetails : text.doctors.showDetails, { name: doctor.display_name })}
                  </button>
                  {!doctor.active && (
                    <button onClick={({ currentTarget }) => setActive(doctor, true, () => holdsFocus(currentTarget))} aria-disabled={pending} className={primary}>
                      {fill(text.doctors.activate, { name: doctor.display_name })}
                    </button>
                  )}
                  {doctor.active && confirming !== doctor.id && (
                    <button ref={focus.register(`off:${doctor.id}`)} onClick={() => askDeactivate(doctor.id)} className={danger}>
                      {fill(text.doctors.deactivate, { name: doctor.display_name })}
                    </button>
                  )}
                </div>
              )}
              {doctor.active && confirming === doctor.id && editing !== doctor.id && (
                <Confirm
                  title={fill(text.doctors.confirmTitle, { name: doctor.display_name })}
                  body={text.doctors.confirmBody}
                  keep={text.doctors.confirmKeep}
                  yes={text.doctors.confirmYes}
                  onKeep={() => keep(doctor.id)}
                  onYes={(hasFocus) => setActive(doctor, false, hasFocus)}
                  keepRef={focus.register(`keep:${doctor.id}`)}
                  pending={pending}
                />
              )}
              {shown && <DoctorDetails doctor={doctor} details={details[doctor.id]} shifts={[...names.shifts.values()]} specialties={[...names.specialties.values()]} services={services} focus={focus} actions={detailActions(doctor)} pending={pending} rowMode={rowMode} setRowMode={setRowMode} />}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
