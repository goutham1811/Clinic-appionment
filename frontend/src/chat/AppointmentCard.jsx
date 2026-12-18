import { useEffect, useRef, useState } from "react";
import { api } from "../api.js";

// A held or staged appointment. Confirm and Discard are buttons that call the backend directly;
// the confirmation text is written by the server and shown as it is. The name is joined by the
// server for this card only and never appears in the chat text.
export default function AppointmentCard({ card, onSessionEnded }) {
  const [state, setState] = useState({ ...card, result: null, error: null, busy: false });
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const base = card.kind === "change" ? "/pending-actions" : "/holds";

  const call = async (action, apply) => {
    setState((s) => ({ ...s, busy: true, error: null }));
    try {
      const data = await api(`${base}/${state.id}/${action}`, { method: "POST" });
      if (!mounted.current) return;
      setState((s) => ({ ...s, busy: false, ...apply(data) }));
    } catch (err) {
      if (!mounted.current) return;
      if (err.status === 401) return onSessionEnded(err.message);
      const detail = err.detail ?? {};
      const gone = err.status === 409;
      setState((s) => ({ ...s, busy: false, error: err.message, canHoldAgain: detail.hold_again_available === true, dead: gone && detail.hold_again_available !== true }));
    }
  };

  const holdAgain = async () => {
    setState((s) => ({ ...s, busy: true, error: null }));
    try {
      const data = await api(`/holds/${state.id}/hold-again`, { method: "POST" });
      if (!mounted.current) return;
      setState((s) => ({ ...s, busy: false, id: data.id, label: data.label, doctor_name: data.doctor_name, error: null, canHoldAgain: false }));
    } catch (err) {
      if (!mounted.current) return;
      if (err.status === 401) return onSessionEnded(err.message);
      setState((s) => ({ ...s, busy: false, error: err.message, canHoldAgain: false, dead: true }));
    }
  };

  const open = !state.result;
  return (
    <section role="group" aria-label="Appointment" className="space-y-1 rounded-lg border border-slate-300 bg-white p-3 text-sm">
      <p className="font-medium">{state.doctor_name}</p>
      <p>{state.label}</p>
      <p className="text-slate-600">
        {state.profile_label}
        {state.patient_name ? ` · ${state.patient_name}` : ""}
      </p>
      {state.result && <p className="pt-1">{state.result}</p>}
      {state.error && (
        <p role="status" className="pt-1 text-red-700">
          {state.error}
        </p>
      )}
      {open && !state.dead && (
        <div className="flex flex-wrap gap-2 pt-2">
          {state.canHoldAgain ? (
            <button className="min-h-11 rounded bg-teal-700 px-4 text-white" disabled={state.busy} onClick={holdAgain}>
              Hold again
            </button>
          ) : (
            <>
              <button className="min-h-11 rounded bg-teal-700 px-4 text-white" disabled={state.busy} onClick={() => call("confirm", (d) => ({ result: d.message }))}>
                Confirm
              </button>
              <button className="min-h-11 rounded border border-slate-400 px-4" disabled={state.busy} onClick={() => call("discard", () => ({ result: "This time has been released." }))}>
                Discard
              </button>
            </>
          )}
        </div>
      )}
    </section>
  );
}
