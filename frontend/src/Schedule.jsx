import { useCallback, useEffect, useState } from "react";
import { ApiError } from "./api.js";
import { useApi } from "./api-context.js";

// The server stores UTC and sends full-date labels. Times staff type are wall-clock times in the
// branch's own timezone, which comes from GET /branches/{id}.

// The UTC offset, in milliseconds, of an IANA timezone at an instant.
function offsetAt(timeZone, instant) {
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat("en-US", {
      timeZone,
      hourCycle: "h23",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    })
      .formatToParts(new Date(instant))
      .map((p) => [p.type, Number(p.value)]),
  );
  const wall = Date.UTC(parts.year, parts.month - 1, parts.day, parts.hour, parts.minute, parts.second);
  return wall - instant;
}

// A datetime-local value ("2026-03-04T09:00") read in the branch timezone, as a UTC ISO string.
function branchTimeToUtc(local, timeZone) {
  const [date, time] = local.split("T");
  const [y, m, d] = date.split("-").map(Number);
  const [hh, mm] = time.split(":").map(Number);
  const asUtc = Date.UTC(y, m - 1, d, hh, mm);
  let instant = asUtc - offsetAt(timeZone, asUtc);
  instant = asUtc - offsetAt(timeZone, instant); // settle across an offset change
  return new Date(instant).toISOString();
}

const isoDay = (date) => date.toISOString().slice(0, 10);

function ConflictList({ conflicts }) {
  return (
    <div role="alert" className="rounded border border-red-300 bg-red-50 p-3 text-sm">
      <p className="font-medium text-red-800">
        Not applied. These confirmed appointments are in the way. Move or cancel them first; the
        patients will be told.
      </p>
      <ul aria-label="Conflicting appointments" className="mt-2 list-disc pl-5">
        {conflicts.map((c) => (
          <li key={c.appointment_id}>
            #{c.appointment_id} · {c.label} · {c.service_name} with {c.doctor_name}
          </li>
        ))}
      </ul>
    </div>
  );
}

function TimeOffForm({ doctor, timeZone, onChanged }) {
  const api = useApi();
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [reason, setReason] = useState("");
  const [conflicts, setConflicts] = useState([]);
  const [message, setMessage] = useState("");

  async function submit(event) {
    event.preventDefault();
    setConflicts([]);
    setMessage("");
    try {
      await api(`/staff/doctors/${doctor.id}/time-off`, {
        method: "POST",
        body: {
          start_at: branchTimeToUtc(start, timeZone),
          end_at: branchTimeToUtc(end, timeZone),
          reason: reason || null,
        },
      });
      setMessage("Time off added.");
      onChanged();
    } catch (e) {
      if (e instanceof ApiError && e.status === 409 && e.detail.conflicts) {
        setConflicts(e.detail.conflicts);
      } else {
        setMessage(e.message);
      }
    }
  }

  return (
    <form onSubmit={submit} className="space-y-2" aria-label={`Time off for ${doctor.display_name}`}>
      <div className="flex flex-wrap gap-2 text-sm">
        <label>
          From
          <input type="datetime-local" required value={start} onChange={(e) => setStart(e.target.value)} className="ml-1 rounded border px-1" />
        </label>
        <label>
          To
          <input type="datetime-local" required value={end} onChange={(e) => setEnd(e.target.value)} className="ml-1 rounded border px-1" />
        </label>
        <label>
          Reason
          <input value={reason} onChange={(e) => setReason(e.target.value)} className="ml-1 rounded border px-1" />
        </label>
        <button disabled={!timeZone} className="rounded bg-slate-800 px-3 text-white disabled:opacity-50">Block time off</button>
      </div>
      {message && <p role="status" className="text-sm text-slate-700">{message}</p>}
      {conflicts.length > 0 && <ConflictList conflicts={conflicts} />}
    </form>
  );
}

function WalkInBooking({ doctors, timeZone, onBooked }) {
  const api = useApi();
  const [services, setServices] = useState([]);
  const [form, setForm] = useState({ name: "", date_of_birth: "", doctor_id: "", service_id: "", start: "" });
  const [message, setMessage] = useState("");
  // The walk-in person created for this name and date of birth. A refused booking keeps it, so a
  // retry books that person instead of creating another profile.
  const [person, setPerson] = useState(null);

  useEffect(() => {
    api("/services").then((data) => setServices(data.services ?? data)).catch(() => {});
  }, [api]);

  async function submit(event) {
    event.preventDefault();
    setMessage("");
    try {
      // The name is sent once to create the walk-in profile and is never shown again here.
      let walkIn = person;
      if (!walkIn || walkIn.name !== form.name || walkIn.date_of_birth !== form.date_of_birth) {
        const created = await api("/staff/walk-ins", {
          method: "POST",
          body: { name: form.name, date_of_birth: form.date_of_birth },
        });
        walkIn = { ...created, name: form.name, date_of_birth: form.date_of_birth };
        setPerson(walkIn);
      }
      await api("/staff/bookings", {
        method: "POST",
        body: {
          account_id: walkIn.account_id,
          profile_id: walkIn.profile_id,
          doctor_id: Number(form.doctor_id),
          service_id: Number(form.service_id),
          start_at: branchTimeToUtc(form.start, timeZone),
        },
      });
      setPerson(null);
      setForm({ name: "", date_of_birth: "", doctor_id: "", service_id: "", start: "" });
      setMessage("Walk-in booked.");
      onBooked();
    } catch (e) {
      setMessage(e.message);
    }
  }

  const set = (name) => (e) => setForm({ ...form, [name]: e.target.value });
  return (
    <form onSubmit={submit} className="space-y-2 text-sm" aria-label="Walk-in booking">
      <div className="flex flex-wrap gap-2">
        <input required placeholder="Patient name" value={form.name} onChange={set("name")} className="rounded border px-1" />
        <input required type="date" aria-label="Date of birth" value={form.date_of_birth} onChange={set("date_of_birth")} className="rounded border px-1" />
        <select required aria-label="Doctor" value={form.doctor_id} onChange={set("doctor_id")} className="rounded border px-1">
          <option value="">Doctor</option>
          {doctors.map((d) => <option key={d.id} value={d.id}>{d.display_name}</option>)}
        </select>
        <select required aria-label="Service" value={form.service_id} onChange={set("service_id")} className="rounded border px-1">
          <option value="">Service</option>
          {services.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
        </select>
        <input required type="datetime-local" aria-label="Start" value={form.start} onChange={set("start")} className="rounded border px-1" />
        <button disabled={!timeZone} className="rounded bg-slate-800 px-3 text-white disabled:opacity-50">Book walk-in</button>
      </div>
      {message && <p role="status">{message}</p>}
    </form>
  );
}

// `as` is the element around the screen: the unified shell has its own <main>.
export default function Schedule({ timeZone, branchError, as: Wrapper = "main" }) {
  const api = useApi();
  const [doctors, setDoctors] = useState([]);
  const [appointments, setAppointments] = useState([]);
  const [error, setError] = useState("");
  const today = new Date();
  const [from, setFrom] = useState(isoDay(today));
  const [to, setTo] = useState(isoDay(new Date(today.getTime() + 6 * 86400000)));

  const load = useCallback(async () => {
    try {
      const [d, c] = await Promise.all([
        api("/staff/doctors"),
        api(`/staff/calendar?date_from=${from}&date_to=${to}`),
      ]);
      setDoctors(d.doctors);
      setAppointments(c.appointments);
      setError("");
    } catch (e) {
      setError(e.message);
    }
  }, [api, from, to]);

  useEffect(() => { load(); }, [load]);

  async function act(id, action) {
    try {
      await api(`/staff/appointments/${id}/${action}`, { method: "POST" });
      await load();
    } catch (e) {
      setError(e.message);
    }
  }

  return (
    <Wrapper className="mx-auto max-w-5xl space-y-6 p-4">
      <header>
        <h1 className="text-xl font-semibold">Branch schedule</h1>
      </header>
      {branchError && <p role="alert" className="text-sm text-red-700">{branchError}</p>}
      {error && <p role="alert" className="text-sm text-red-700">{error}</p>}

      <section aria-label="Calendar" className="space-y-2">
        <div className="flex gap-2 text-sm">
          <label>From <input type="date" value={from} onChange={(e) => setFrom(e.target.value)} className="rounded border px-1" /></label>
          <label>To <input type="date" value={to} onChange={(e) => setTo(e.target.value)} className="rounded border px-1" /></label>
        </div>
        {/* On a phone the table scrolls inside its own box, which the keyboard can reach. */}
        <div role="region" aria-label="Appointments" tabIndex={0} className="overflow-x-auto">
          <table className="w-full bg-white text-left text-sm shadow">
            <thead>
              <tr><th className="p-2">When</th><th>Doctor</th><th>Service</th><th>Status</th><th>Booked</th><th /></tr>
            </thead>
            <tbody>
              {appointments.length === 0 && <tr><td className="p-2" colSpan={6}>No appointments in this range.</td></tr>}
              {appointments.map((a) => (
                <tr key={a.appointment_id} className="border-t">
                  <td className="p-2">{a.label}</td>
                  <td>{a.doctor_name}</td>
                  <td>{a.service_name}</td>
                  <td>{a.status}</td>
                  <td>{a.created_via === "portal" ? "Portal" : "Assistant"}</td>
                  <td className="space-x-2">
                    {a.status === "confirmed" && (
                      <>
                        <button onClick={() => act(a.appointment_id, "no-show")} className="underline">No-show</button>
                        <button onClick={() => act(a.appointment_id, "cancel")} className="underline">Cancel</button>
                      </>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section aria-label="Walk-in" className="space-y-2">
        <h2 className="font-medium">Walk-in booking</h2>
        <WalkInBooking doctors={doctors} timeZone={timeZone} onBooked={load} />
      </section>

      <section aria-label="Doctors" className="space-y-4">
        <h2 className="font-medium">Time off</h2>
        {doctors.map((d) => (
          <div key={d.id} className="rounded bg-white p-3 shadow">
            <h3 className="text-sm font-medium">{d.display_name} · {d.shift_name}</h3>
            <TimeOffForm doctor={d} timeZone={timeZone} onChanged={load} />
          </div>
        ))}
      </section>
    </Wrapper>
  );
}
