import { useCallback, useEffect, useState } from "react";
import { ApiError } from "./api.js";
import { useApi } from "./api-context.js";

// The server sends UTC; staff see branch time, in the branch's own timezone, with the full date.
const when = (iso, timeZone) =>
  new Intl.DateTimeFormat("en-IN", {
    timeZone,
    weekday: "long",
    day: "numeric",
    month: "long",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  }).format(new Date(iso));

function Ticket({ id, timeZone, onChanged }) {
  const api = useApi();
  const [ticket, setTicket] = useState(null);
  // A load error replaces the ticket; a failed reply or acknowledge is shown beside it.
  const [error, setError] = useState("");
  const [actionError, setActionError] = useState("");
  const [reply, setReply] = useState("");

  // Opening a ticket is the audited view; there is no other way to read a conversation.
  const load = useCallback(async () => {
    try {
      setTicket(await api(`/staff/handoffs/${id}`));
      setError("");
    } catch (e) {
      setTicket(null);
      setError(e instanceof ApiError && e.status === 404 ? "No such request." : e.message);
    }
  }, [api, id]);

  useEffect(() => { load(); }, [load]);

  async function send(event) {
    event.preventDefault();
    setActionError("");
    try {
      await api(`/staff/handoffs/${id}/reply`, { method: "POST", body: { body: reply } });
    } catch (e) {
      setActionError(e.message);
      return;
    }
    setReply("");
    await load();
    onChanged();
  }

  async function acknowledge() {
    setActionError("");
    try {
      await api(`/staff/handoffs/${id}/acknowledge`, { method: "POST" });
    } catch (e) {
      setActionError(e.message);
      return;
    }
    await load();
    onChanged();
  }

  if (error) return <p role="alert" className="text-sm text-red-700">{error}</p>;
  if (!ticket) return <p className="text-sm">Loading…</p>;
  const { handoff, messages } = ticket;
  return (
    <article aria-label={`Ticket ${handoff.id}`} className="space-y-3 rounded bg-white p-4 shadow">
      <h3 className="font-medium">
        Ticket {handoff.id} · {handoff.priority} · {handoff.reason_code}
      </h3>
      <section aria-label="Summary">
        <h4 className="text-sm font-medium">Summary</h4>
        <p className="text-sm">{handoff.placeholder ?? handoff.summary}</p>
      </section>
      <section aria-label="Latest messages">
        <h4 className="text-sm font-medium">Last {messages.length} messages</h4>
        <ul aria-label="Messages" className="space-y-1 text-sm">
          {messages.map((m) => (
            <li key={m.id}>
              <span className="font-medium">{m.sender === "staff" ? "Staff" : "Patient"}</span>
              {" · "}
              <span className="text-slate-500">{timeZone && when(m.created_at, timeZone)}</span>
              <p>{m.body}</p>
            </li>
          ))}
        </ul>
      </section>
      {actionError && <p role="alert" className="text-sm text-red-700">{actionError}</p>}
      {handoff.priority === "urgent" && !handoff.urgent_acknowledged && (
        <button onClick={acknowledge} className="rounded border px-2 py-1 text-sm">Acknowledge urgent</button>
      )}
      <form onSubmit={send} aria-label="Reply" className="flex gap-2 text-sm">
        <input
          aria-label="Reply text"
          value={reply}
          onChange={(e) => setReply(e.target.value)}
          className="flex-1 rounded border px-2 py-1"
        />
        <button disabled={!reply.trim()} className="rounded bg-slate-800 px-3 py-1 text-white disabled:opacity-50">Send</button>
      </form>
    </article>
  );
}

// `as` is the element around the screen: the unified shell has its own <main>.
export default function Inbox({ active, timeZone, branchError, as: Wrapper = "main" }) {
  const api = useApi();
  const [handoffs, setHandoffs] = useState([]);
  const [selected, setSelected] = useState(null);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      setHandoffs((await api("/staff/handoffs")).handoffs);
      setError("");
    } catch (e) {
      setError(e.message);
    }
  }, [api]);

  // The Inbox stays mounted while another tab is shown, so the selected ticket and the reply draft
  // survive a tab switch. The ticket list is refreshed each time the Inbox is shown again.
  useEffect(() => {
    if (active) load();
  }, [active, load]);

  return (
    <Wrapper hidden={!active} className="mx-auto max-w-5xl space-y-4 p-4">
      <h1 className="text-xl font-semibold">Inbox</h1>
      {branchError && <p role="alert" className="text-sm text-red-700">{branchError}</p>}
      {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
      <div className="grid gap-4 md:grid-cols-[18rem_1fr]">
        <ul aria-label="Open tickets" className="space-y-2">
          {handoffs.length === 0 && <li className="text-sm">No open tickets.</li>}
          {handoffs.map((h) => (
            <li key={h.id}>
              <button
                onClick={() => setSelected(h.id)}
                className="w-full rounded bg-white p-2 text-left text-sm shadow"
              >
                Ticket {h.id} · {h.priority} · {h.reason_code}
                <span className="block text-slate-500">Opened {timeZone && when(h.opened_at, timeZone)}</span>
              </button>
            </li>
          ))}
        </ul>
        {selected && <Ticket key={selected} id={selected} timeZone={timeZone} onChanged={load} />}
      </div>
    </Wrapper>
  );
}
