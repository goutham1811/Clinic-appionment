import { useEffect, useRef, useState } from "react";
import { api } from "../api.js";

// Adding a dependent is a host form that calls the profiles API. The name never goes through chat.
export default function DependentForm({ onAdded, onSessionEnded }) {
  const [form, setForm] = useState({ name: "", relationship: "child", date_of_birth: "", guardian_consent: false });
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  // A ref, not the state, so a second submit before the re-render is still refused.
  const inFlight = useRef(false);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const set = (key) => (event) => setForm({ ...form, [key]: event.target.type === "checkbox" ? event.target.checked : event.target.value });

  const submit = async (event) => {
    event.preventDefault();
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError(null);
    try {
      const profile = await api("/profiles", { method: "POST", body: form });
      if (!mounted.current) return;
      onAdded(profile);
    } catch (err) {
      if (!mounted.current) return;
      if (err.status === 401) return onSessionEnded(err.message);
      setError(err);
    } finally {
      inFlight.current = false;
      if (mounted.current) setBusy(false);
    }
  };

  return (
    <form aria-label="Add a dependent" className="space-y-2 rounded-lg border border-slate-300 bg-white p-3" onSubmit={submit}>
      <label className="block text-sm">
        Name
        <input className="mt-1 block w-full rounded border border-slate-300 p-2" value={form.name} onChange={set("name")} required />
      </label>
      <label className="block text-sm">
        Relationship
        <select className="mt-1 block w-full rounded border border-slate-300 p-2" value={form.relationship} onChange={set("relationship")}>
          <option value="child">Child</option>
          <option value="spouse">Spouse</option>
          <option value="other">Other</option>
        </select>
      </label>
      <label className="block text-sm">
        Date of birth
        <input className="mt-1 block w-full rounded border border-slate-300 p-2" type="date" value={form.date_of_birth} onChange={set("date_of_birth")} required />
      </label>
      <label className="flex items-start gap-2 text-sm">
        <input className="mt-1" type="checkbox" checked={form.guardian_consent} onChange={set("guardian_consent")} />I am this person's guardian and I consent to their details being stored.
      </label>
      {error && (
        <p role="alert" className="text-sm text-red-700">
          {error.message}
        </p>
      )}
      <button className="min-h-11 rounded bg-teal-700 px-4 text-white" type="submit" disabled={busy}>
        Add dependent
      </button>
    </form>
  );
}
