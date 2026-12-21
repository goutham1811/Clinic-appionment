import { useEffect, useState } from "react";
import legal from "../legal-text.json";

const text = legal.consent;

// One switch, one request each way: withdrawing takes the same effort as giving (PRV-11).
export default function SmsReminders({ heading, call }) {
  const [on, setOn] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  useEffect(() => {
    let live = true;
    call("/account/consent")
      .then((data) => live && setOn(data.sms))
      .catch(() => live && setError("Your reminder setting could not be loaded. Please try again."));
    return () => {
      live = false;
    };
  }, []);

  const toggle = async () => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      const result = await call("/account/consent/sms", { method: on ? "DELETE" : "PUT" });
      setOn(result.sms);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="space-y-3 text-sm" aria-labelledby="sms-h">
      <h1 id="sms-h" ref={heading} tabIndex={-1} className="text-lg font-semibold focus:outline-none">
        {text.title}
      </h1>
      <p>{text.intro}</p>
      {error && (
        <p role="alert" className="text-red-700">
          {error}
        </p>
      )}
      {on !== null && (
        <div className="flex items-center gap-3 rounded border border-slate-300 bg-white p-3">
          <button
            type="button"
            role="switch"
            aria-checked={on}
            aria-label={text.onLabel}
            aria-disabled={busy}
            onClick={toggle}
            className={`relative inline-flex h-11 w-20 shrink-0 items-center rounded-full border-2 border-teal-900 px-1 ${on ? "bg-teal-700" : "bg-white"}`}
          >
            <span className={`block h-7 w-7 rounded-full ${on ? "ml-auto bg-white" : "bg-teal-900"}`} aria-hidden="true" />
          </button>
          <span role="status">{on ? text.onState : text.offState}</span>
        </div>
      )}
      <p>{text.note}</p>
    </section>
  );
}
