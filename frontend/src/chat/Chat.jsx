import { useEffect, useRef, useState } from "react";
import { api, setToken } from "../api.js";
import AppointmentCard from "./AppointmentCard.jsx";
import HandoffOffer from "./HandoffOffer.jsx";
import HandoffStatus from "./HandoffStatus.jsx";
import DependentForm from "./DependentForm.jsx";
import OtpStep from "./OtpStep.jsx";
import { sendTurn } from "./turn.js";

const EMERGENCY = "If this is a medical emergency, call 112 or 108 now.";

function PrivacyNotice({ onAccept, embedded }) {
  const Title = embedded ? "h2" : "h1";
  return (
    <section role="region" aria-label="Privacy notice" className={`${embedded ? "" : "m-4 "}space-y-3 rounded-lg border border-slate-300 bg-white p-4 text-sm`}>
      <Title className="text-lg font-semibold">Before you start</Title>
      <p>This assistant can help you book, move or cancel an appointment and answer questions about the clinic. It cannot give medical advice.</p>
      <p>What you type in this chat is sent to an AI provider so it can reply. Your name and phone number are never sent to it. We do not keep your chat in your browser.</p>
      <p>Your phone number and appointment details are kept by the clinic to run your care, as our privacy policy describes.</p>
      <button className="min-h-11 rounded bg-teal-700 px-4 text-white" onClick={onAccept}>
        I understand, start chat
      </button>
    </section>
  );
}

// On its own page (chat.html) the chat is the whole window. `embedded` puts it inside the unified app,
// which draws the one `main`, the `h1` and the emergency line, and stays signed in and out together with
// the chat: `onVerified` after the phone check here, `onSessionEnded` when the chat drops the session.
// `onAnswered` runs after each reply and each request to the clinic, which may change the patient's ticket.
// `active` is false while the app shows another screen.
export default function Chat({ embedded = false, active = true, onVerified, onSessionEnded, onAnswered }) {
  const [accepted, setAccepted] = useState(false);
  const [branches, setBranches] = useState([]);
  const [branchId, setBranchId] = useState(null);
  const [items, setItems] = useState([]);
  const [draft, setDraft] = useState("");
  const [progress, setProgress] = useState(null);
  const [busy, setBusy] = useState(false);
  const [needOtp, setNeedOtp] = useState(null); // the message to send again once verified
  const [notice, setNotice] = useState(null);
  const bottom = useRef(null);
  const nextId = useRef(0);
  const generation = useRef(0);

  useEffect(() => {
    api("/branches")
      .then((data) => {
        setBranches(data.branches);
        setBranchId(data.branches[0]?.id ?? null);
      })
      .catch(() => setNotice("The clinic list could not be loaded."));
  }, []);

  useEffect(() => {
    bottom.current?.scrollIntoView?.({ block: "end" });
  }, [items, needOtp, progress, active]); // a hidden chat loses its scroll position

  // A chat that is gone must not act on a late answer: the token may be the next user's by then.
  useEffect(() => () => {
    generation.current += 1;
  }, []);

  const add = (item) => setItems((list) => [...list, { ...item, key: nextId.current++ }]);

  // Ends the session and clears everything on screen, so the next person sees none of it.
  const endSession = (message) => {
    generation.current += 1;
    setBusy(false);
    setToken(null);
    setItems([]);
    setDraft("");
    setNeedOtp(null);
    setProgress(null);
    setNotice(message);
    onSessionEnded?.();
  };

  const run = async (text) => {
    const mine = generation.current;
    const live = () => generation.current === mine;
    setBusy(true);
    setNotice(null);
    let reply = null;
    const replyKey = nextId.current++;
    const patch = (fn) => setItems((list) => list.map((i) => (i.key === replyKey ? fn(i) : i)));
    const ensure = () => {
      if (!reply) {
        reply = true;
        setItems((list) => [...list, { key: replyKey, role: "assistant", text: "", chips: [] }]);
      }
    };
    try {
      await sendTurn(text, branchId, (event) => {
        if (!live()) return;
        if (event.type === "progress") setProgress(event.text);
        else if (event.type === "text") {
          setProgress(null);
          ensure();
          patch((i) => ({ ...i, text: i.text + event.delta }));
        } else if (event.type === "chips") {
          ensure();
          patch((i) => ({ ...i, chips: event.items }));
        } else if (event.type === "ui") add({ role: "ui", component: event.component });
        else if (event.type === "emergency") add({ role: "emergency", text: event.text });
        else if (event.type === "otp_required") setNeedOtp(text);
      });
    } catch (err) {
      if (!live()) return;
      if (err.status === 401 && err.detail?.code === "session_expired") endSession(err.message);
      else if (err.status === 503 && err.detail?.code === "assistant_unavailable")
        add({ role: "emergency", text: `${err.message} ${EMERGENCY}` }); // names the clinic phone
      else add({ role: "emergency", text: `Something went wrong, please try again. ${EMERGENCY}` });
    } finally {
      if (live()) {
        setProgress(null);
        setBusy(false);
        onAnswered?.();
      }
    }
  };

  const send = (text) => {
    const message = text.trim();
    if (!message || busy) return;
    add({ role: "user", text: message });
    setDraft("");
    run(message);
  };

  const reset = () => {
    endSession(null);
    setAccepted(false);
  };

  if (!accepted) return <PrivacyNotice embedded={embedded} onAccept={() => setAccepted(true)} />;

  const Conversation = embedded ? "div" : "main";
  const scroller = embedded ? { role: "region", "aria-label": "Conversation", tabIndex: 0 } : {};

  return (
    <div className={embedded ? "flex min-h-0 flex-1 flex-col border border-slate-200" : "mx-auto flex h-dvh max-w-xl flex-col"}>
      <header className="flex items-center gap-2 border-b border-slate-200 bg-white p-2">
        <label className="flex min-w-0 flex-1 items-center gap-2 text-sm">
          Branch
          <select className="min-w-0 flex-1 rounded border border-slate-300 p-2" value={branchId ?? ""} onChange={(e) => setBranchId(Number(e.target.value))}>
            {branches.map((b) => (
              <option key={b.id} value={b.id}>
                {b.name}
              </option>
            ))}
          </select>
        </label>
        <button className="min-h-11 rounded border border-slate-400 px-3 text-sm" onClick={reset}>
          New chat
        </button>
      </header>
      {!embedded && (
        <p role="note" aria-label="Emergency" className="bg-red-50 px-3 py-1 text-xs text-red-800">
          {EMERGENCY}
        </p>
      )}
      <Conversation {...scroller} className="flex-1 space-y-3 overflow-y-auto p-3">
        {notice && <p className="rounded bg-amber-50 p-2 text-sm">{notice}</p>}
        {items.map((item) => (
          <Item key={item.key} item={item} onChip={send} onAsked={onAnswered} onSessionEnded={endSession} onDependentAdded={(p) => add({ role: "assistant", text: `${p.label} was added.`, chips: [] })} />
        ))}
        {progress && <p className="text-sm italic text-slate-500">{progress}…</p>}
        {needOtp && (
          <OtpStep
            onVerified={() => {
              const message = needOtp;
              setNeedOtp(null);
              onVerified?.();
              run(message);
            }}
          />
        )}
        <div ref={bottom} />
      </Conversation>
      <form
        className="flex gap-2 border-t border-slate-200 bg-white p-2"
        onSubmit={(e) => {
          e.preventDefault();
          send(draft);
        }}
      >
        <input aria-label="Message" className="min-w-0 flex-1 rounded border border-slate-300 p-2" value={draft} onChange={(e) => setDraft(e.target.value)} />
        <button className="min-h-11 rounded bg-teal-700 px-4 text-white" type="submit" disabled={busy}>
          Send
        </button>
      </form>
    </div>
  );
}

function Item({ item, onChip, onAsked, onSessionEnded, onDependentAdded }) {
  if (item.role === "user") return <p className="ml-auto w-fit max-w-[85%] rounded-lg bg-teal-700 p-2 text-sm text-white">{item.text}</p>;
  if (item.role === "emergency")
    return (
      <p role="alert" className="whitespace-pre-line rounded-lg border border-red-300 bg-red-50 p-3 text-sm font-medium text-red-900">
        {item.text}
      </p>
    );
  if (item.role === "ui") {
    if (item.component.type === "appointment") return <AppointmentCard card={item.component} onSessionEnded={onSessionEnded} />;
    if (item.component.type === "handoff_offer") return <HandoffOffer offer={item.component} onAsked={onAsked} />;
    if (item.component.type === "handoff_status") return <HandoffStatus status={item.component} />;
    if (item.component.type === "dependent_form") return <DependentForm onAdded={onDependentAdded} onSessionEnded={onSessionEnded} />;
    const text = cardText(item.component);
    return text ? <Reply text={text} /> : null;
  }
  return (
    <div className="space-y-2">
      {item.text && <Reply text={item.text} />}
      <div className="flex flex-wrap gap-2">
        {item.chips.map((chip) => (
          <button key={chip} className="min-h-11 rounded-full border border-teal-700 px-3 text-sm text-teal-800" onClick={() => onChip(chip)}>
            {chip}
          </button>
        ))}
      </div>
    </div>
  );
}

function Reply({ text }) {
  return <p className="w-fit max-w-[85%] whitespace-pre-line rounded-lg bg-white p-2 text-sm shadow-sm">{text}</p>;
}

// The FAQ Agent's service and policy cards, shown as plain text in the server's own words: the
// price, duration and policy text come from the backend, never from the model.
function cardText(card) {
  if (card.type === "service") {
    const price = `${card.currency} ${card.price}`;
    const lines = [
      card.name,
      `${card.duration_min} minutes`,
      card.price_kind === "doctor" ? `Price with ${card.doctor_name}: ${price}` : `Price: from ${price}`,
    ];
    if (card.prep_instructions) lines.push(`Preparation: ${card.prep_instructions}`);
    return lines.join("\n");
  }
  if (card.type === "policy") return [card.title, card.body].filter(Boolean).join("\n");
  return null;
}
