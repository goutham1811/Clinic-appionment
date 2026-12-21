import { useEffect, useRef, useState } from "react";
import { explain } from "./errors.js";
import { useAdmin } from "./context.js";
import text, { fill } from "./text.js";
import { Confirm, Field, TextArea, danger, primary, secondary, useFocusTargets } from "./ui.jsx";

// A working_hours weekday is a number, 0 for the first of the backend's weekdays (mon).
const DAYS = Object.keys(text.weekdays);
const byName = (a, b) => a.name.localeCompare(b.name) || a.service_id - b.service_id;

function DoctorForm({ doctor, title, onSave, onCancel }) {
  const [values, setValues] = useState({ display_name: doctor.display_name, bio: doctor.bio ?? "" });
  const { pending } = useAdmin();
  const own = useFocusTargets("name");
  const set = (name) => (value) => setValues((v) => ({ ...v, [name]: value }));
  return (
    <form
      aria-label={title}
      onSubmit={(event) => {
        event.preventDefault();
        onSave(values);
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
  const { pending } = useAdmin();
  const own = useFocusTargets("price");
  return (
    <form
      aria-label={fill(text.doctors.priceTitle, { name: link.name })}
      onSubmit={(event) => {
        event.preventDefault();
        onSave(price.trim());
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

function OfferService({ doctor, choices, onOffer }) {
  const [serviceId, setServiceId] = useState("");
  const [price, setPrice] = useState("");
  const { pending } = useAdmin();
  if (choices.length === 0) return <p>{text.doctors.noMoreServices}</p>;
  return (
    <form
      aria-label={text.doctors.addTitle}
      onSubmit={async (event) => {
        event.preventDefault();
        if (await onOffer(serviceId, price.trim())) {
          setServiceId("");
          setPrice("");
        }
      }}
      className="space-y-3 rounded border border-slate-300 bg-slate-50 p-3"
    >
      <h4 className="font-semibold">{text.doctors.addTitle}</h4>
      <div>
        <label htmlFor={`offer-${doctor.id}`} className="block">
          {text.doctors.fieldService}
        </label>
        <select id={`offer-${doctor.id}`} value={serviceId} onChange={(e) => setServiceId(e.target.value)} className="mt-1 block min-h-11 w-full rounded border border-slate-400 bg-white px-2">
          <option value="">{text.doctors.chooseService}</option>
          {choices.map((service) => (
            <option key={service.id} value={service.id}>
              {service.name}
            </option>
          ))}
        </select>
      </div>
      <Field label={text.doctors.fieldNewPrice} value={price} onChange={setPrice} inputMode="decimal" />
      <button type="submit" aria-disabled={pending} className={primary}>
        {text.doctors.addButton}
      </button>
    </form>
  );
}

// The working days and the services a doctor offers, from GET /admin/doctors/{id}, with the
// per-doctor price (set or cleared), unassigning behind a confirm step, and offering another service.
// Which row has its price form or its unassign confirm open is the page's state, so the page's focus
// targets move focus after every change to it.
function DoctorDetails({ doctor, details, services, focus, actions, pending, rowMode, setRowMode }) {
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

  const savePrice = async (link, price) => {
    if (await actions.setPrice(link, price === "" ? null : price, key("row", link.service_id))) setPriceFor(null);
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
  const unassign = (link) => actions.unassign(link, key("unassign", link.service_id));

  return (
    <div role="region" aria-label={fill(text.doctors.detailsLabel, { name: doctor.display_name })} className="space-y-3 border-t border-slate-200 pt-3">
      <h3 className="font-semibold">{text.doctors.daysTitle}</h3>
      {details.working_hours.length === 0 ? (
        <p>{text.doctors.noDays}</p>
      ) : (
        <ul aria-label={text.doctors.daysTitle} className="space-y-1">
          {details.working_hours.map((h) => (
            <li key={h.weekday}>{fill(text.doctors.dayHours, { day: text.weekdays[DAYS[h.weekday]], start: h.start_time, end: h.end_time })}</li>
          ))}
        </ul>
      )}
      <h3 ref={focus.register(`services:${doctor.id}`)} tabIndex={-1} className="font-semibold focus:outline-none">
        {text.doctors.servicesTitle}
      </h3>
      {details.services.length === 0 ? (
        <p>{text.doctors.noServices}</p>
      ) : (
        <ul aria-label={text.doctors.servicesTitle} className="space-y-3">
          {details.services.map((link) => (
            <li key={link.service_id} className="space-y-2 rounded border border-slate-200 p-3">
              <h4 ref={focus.register(key("row", link.service_id))} tabIndex={-1} className="font-semibold focus:outline-none">
                {link.name}
              </h4>
              <p>{fill(text.doctors.servicePrice, { price: link.price })}</p>
              <p>{link.price_override === null ? text.doctors.noOwnPrice : fill(text.doctors.ownPrice, { price: link.price_override })}</p>
              {priceFor === link.service_id ? (
                <PriceForm link={link} onSave={(price) => savePrice(link, price)} onCancel={() => closePrice(link)} />
              ) : (
                <div className="flex flex-wrap gap-2">
                  <button ref={focus.register(key("set", link.service_id))} onClick={() => setPriceFor(link.service_id)} className={secondary}>
                    {fill(text.doctors.setPrice, { name: link.name })}
                  </button>
                  {link.price_override !== null && (
                    <button onClick={() => actions.setPrice(link, null, key("row", link.service_id))} aria-disabled={pending} className={secondary}>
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
                  onYes={() => unassign(link)}
                  keepRef={focus.register(key("keep", link.service_id))}
                  pending={pending}
                />
              )}
            </li>
          ))}
        </ul>
      )}
      <OfferService doctor={doctor} choices={choices} onOffer={(serviceId, price) => actions.offer(serviceId, price)} />
    </div>
  );
}

export default function Doctors() {
  const { call, notify, run, pending, headingRef } = useAdmin();
  const [doctors, setDoctors] = useState(null);
  const [names, setNames] = useState({ branches: new Map(), shifts: new Map() });
  const [services, setServices] = useState([]);
  const [loadFailed, setLoadFailed] = useState(false);
  const [editing, setEditing] = useState(null); // the id of the doctor whose form is open
  const [confirming, setConfirming] = useState(null); // the id of the doctor being deactivated
  const [details, setDetails] = useState({}); // doctor id -> "loading", "failed" or the API's details
  const [rowMode, setRowMode] = useState(null); // { type: "price" or "unassign", doctorId, serviceId }
  const opened = useRef(new Map()); // doctor id -> the number of the details request still wanted; a late or older answer is dropped
  const asked = useRef(0);
  const focus = useFocusTargets();

  useEffect(() => {
    Promise.all([call("/admin/doctors"), call("/admin/branches"), call("/admin/shifts"), call("/admin/services")])
      .then(([d, b, s, svc]) => {
        setNames({ branches: new Map(b.branches.map((x) => [x.id, x])), shifts: new Map(s.shifts.map((x) => [x.id, x])) });
        setServices(svc.services);
        setDoctors(d.doctors);
      })
      .catch(() => setLoadFailed(true));
  }, [call]);

  const put = (doctor) => setDoctors((list) => list.map((d) => (d.id === doctor.id ? doctor : d)));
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

  const save = (doctor, values) =>
    run(async () => {
      const typed = { display_name: values.display_name, bio: values.bio.trim() === "" ? null : values.bio };
      const body = Object.fromEntries(Object.entries(typed).filter(([key, value]) => value !== doctor[key]));
      if (Object.keys(body).length === 0) {
        setEditing(null);
        focus.focusAfterRender(`h:${doctor.id}`);
        return notify("saved", text.common.nothingChanged);
      }
      try {
        const updated = await call(`/admin/doctors/${doctor.id}`, { method: "PATCH", body });
        put(updated);
        setEditing(null);
        notify("saved", fill(text.doctors.updated, { name: updated.display_name }));
        focus.focusAfterRender(`h:${doctor.id}`);
      } catch (error) {
        notify("error", explain(error));
      }
    });

  const setActive = (doctor, active) =>
    run(async () => {
      try {
        const updated = await call(`/admin/doctors/${doctor.id}`, { method: "PATCH", body: { active } });
        put(updated);
        setConfirming(null);
        notify("saved", fill(active ? text.doctors.activated : text.doctors.deactivated, { name: updated.display_name }));
        focus.focusAfterRender(`h:${doctor.id}`); // the button that was used is replaced
      } catch (error) {
        setConfirming(null);
        notify("error", explain(error, { has_upcoming_appointments: text.doctors.hasUpcoming }));
        focus.focusAfterRender(active ? `h:${doctor.id}` : `off:${doctor.id}`);
      }
    });

  // The actions inside one doctor's details. Each answers true when the API accepted the change.
  const detailActions = (doctor) => ({
    setPrice: (link, price, focusKey) =>
      run(async () => {
        try {
          const saved = await call(`/admin/doctors/${doctor.id}/services/${link.service_id}`, { method: "PUT", body: { price_override: price } });
          // The price as the API saved and formatted it (STF-18).
          setLinks(doctor.id, (links) => links.map((l) => (l.service_id === link.service_id ? { ...l, price_override: saved.price_override } : l)));
          notify(
            "saved",
            saved.price_override === null
              ? fill(text.doctors.priceCleared, { doctor: doctor.display_name, service: link.name })
              : fill(text.doctors.priceSaved, { doctor: doctor.display_name, price: saved.price_override, service: link.name }),
          );
          focus.focusAfterRender(focusKey);
          return true;
        } catch (error) {
          notify("error", explain(error));
          return false;
        }
      }),
    unassign: (link, focusKey) =>
      run(async () => {
        try {
          await call(`/admin/doctors/${doctor.id}/services/${link.service_id}`, { method: "DELETE" });
          setRowMode(null);
          setLinks(doctor.id, (links) => links.filter((l) => l.service_id !== link.service_id));
          notify("saved", fill(text.doctors.unassigned, { doctor: doctor.display_name, service: link.name }));
          focus.focusAfterRender(`services:${doctor.id}`); // the row is gone: the list's heading
        } catch (error) {
          setRowMode(null);
          notify("error", explain(error, { has_upcoming_appointments: text.doctors.unassignUpcoming }));
          focus.focusAfterRender(focusKey);
        }
      }),
    offer: async (serviceId, price) => {
      if (serviceId === "") {
        notify("error", text.doctors.chooseFirst);
        return false;
      }
      const service = services.find((s) => s.id === Number(serviceId));
      const done = await run(async () => {
        try {
          const saved = await call(`/admin/doctors/${doctor.id}/services/${service.id}`, { method: "PUT", body: { price_override: price === "" ? null : price } });
          const link = { service_id: service.id, name: service.name, price: service.price, price_override: saved.price_override };
          setLinks(doctor.id, (links) => [...links.filter((l) => l.service_id !== service.id), link].sort(byName));
          notify("saved", fill(text.doctors.serviceAdded, { doctor: doctor.display_name, service: service.name }));
          focus.focusAfterRender(`row:${doctor.id}:${service.id}`);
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
      {loadFailed && <p className="text-sm text-red-800">{text.common.loadFailed}</p>}
      {doctors === null && !loadFailed && <p className="text-sm">{text.common.loading}</p>}
      {doctors?.length === 0 && <p className="text-sm">{text.common.empty}</p>}
      <ul aria-label={text.doctors.listLabel} className="space-y-3">
        {(doctors ?? []).map((doctor) => {
          const branch = names.branches.get(doctor.branch_id);
          const shift = names.shifts.get(doctor.shift_id);
          const shown = doctor.id in details;
          return (
            <li key={doctor.id} className="space-y-2 rounded border border-slate-300 bg-white p-3 text-sm">
              <h2 ref={focus.register(`h:${doctor.id}`)} tabIndex={-1} className="text-base font-semibold focus:outline-none">
                {doctor.display_name}
              </h2>
              <p className={doctor.active ? "font-medium text-green-900" : "font-medium text-amber-900"}>{doctor.active ? text.doctors.statusActive : text.doctors.statusInactive}</p>
              {branch && <p>{fill(text.doctors.branch, { name: branch.name })}</p>}
              {shift && <p>{fill(text.doctors.shift, { name: shift.name, start: shift.start_time, end: shift.end_time })}</p>}
              {doctor.bio && <p className="break-words">{fill(text.doctors.bio, { bio: doctor.bio })}</p>}
              {editing === doctor.id ? (
                <DoctorForm doctor={doctor} title={fill(text.doctors.editTitle, { name: doctor.display_name })} onSave={(values) => save(doctor, values)} onCancel={() => close(doctor.id)} />
              ) : (
                <div className="flex flex-wrap gap-2">
                  <button ref={focus.register(`edit:${doctor.id}`)} onClick={() => open(doctor.id)} className={secondary}>
                    {fill(text.doctors.editButton, { name: doctor.display_name })}
                  </button>
                  <button onClick={() => toggleDetails(doctor)} aria-expanded={shown} className={secondary}>
                    {fill(shown ? text.doctors.hideDetails : text.doctors.showDetails, { name: doctor.display_name })}
                  </button>
                  {!doctor.active && (
                    <button onClick={() => setActive(doctor, true)} aria-disabled={pending} className={primary}>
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
                  onYes={() => setActive(doctor, false)}
                  keepRef={focus.register(`keep:${doctor.id}`)}
                  pending={pending}
                />
              )}
              {shown && <DoctorDetails doctor={doctor} details={details[doctor.id]} services={services} focus={focus} actions={detailActions(doctor)} pending={pending} rowMode={rowMode} setRowMode={setRowMode} />}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
