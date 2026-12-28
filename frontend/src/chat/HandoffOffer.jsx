import { useState } from "react";
import { api } from "../api.js";

// Shown with the "unavailable" message when an agent is switched off or the rollout state cannot be
// read. The patient can ask the clinic to call back. The account comes from the session; an
// anonymous visitor is told to verify or call, in the words the server sends.
export default function HandoffOffer({ offer, onAsked }) {
  const [state, setState] = useState({ busy: false, note: null });

  const ask = async () => {
    setState({ busy: true, note: null });
    try {
      await api("/handoffs", {
        method: "POST",
        body: { branch_id: offer.branch_id ?? null, reason_code: offer.reason_code, source_agent: "orchestrator" },
      });
      setState({ busy: false, note: "The clinic has your request and will contact you." });
      onAsked?.();
    } catch (err) {
      setState({ busy: false, note: err.message });
    }
  };

  return (
    <section role="group" aria-label="Talk to the clinic" className="space-y-2 rounded-lg border border-slate-300 bg-white p-3 text-sm">
      <button className="min-h-11 rounded-full border border-teal-700 px-3 text-teal-800" disabled={state.busy || state.note?.startsWith("The clinic")} onClick={ask}>
        Ask the clinic to contact me
      </button>
      {state.note && <p role="status">{state.note}</p>}
    </section>
  );
}
