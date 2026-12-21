import { useRef, useState } from "react";
import legal from "../legal-text.json";

const text = legal.deletion;

function List({ items }) {
  return (
    <ul className="list-disc space-y-1 pl-5">
      {items.map((i) => (
        <li key={i}>{i}</li>
      ))}
    </ul>
  );
}

// What deletion does is the backend's (plan 12, D35). This page explains it, asks twice, and shows the
// server's own confirmation, which says whether appointments remain. It states no deadline: the plan
// sets none.
export default function DeleteData({ heading, call, onDeleted }) {
  const [asking, setAsking] = useState(false);
  const [understood, setUnderstood] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [result, setResult] = useState(null);
  const openButton = useRef(null);

  const cancel = () => {
    setAsking(false);
    setUnderstood(false);
    // The button is back on screen after this render.
    setTimeout(() => openButton.current?.focus(), 0);
  };

  const confirm = async () => {
    if (busy || !understood) return;
    setBusy(true);
    setError(null);
    try {
      const done = await call("/account/deletion-request", { method: "POST" });
      setResult(done.message);
      setAsking(false);
      onDeleted(); // the server has ended every session for this account
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="space-y-3 text-sm" aria-labelledby="delete-h">
      <h1 id="delete-h" ref={heading} tabIndex={-1} className="text-lg font-semibold focus:outline-none">
        {text.title}
      </h1>
      {result ? (
        <div role="status" className="space-y-2 rounded border border-slate-300 bg-white p-3">
          <p>{result}</p>
          <p>{text.signedOut}</p>
        </div>
      ) : (
        <>
          <h2 className="text-base font-semibold">{text.deletedNowHeading}</h2>
          <List items={text.deletedNow} />
          <h2 className="text-base font-semibold">{text.keptHeading}</h2>
          <List items={text.kept} />
          <h2 className="text-base font-semibold">{text.nextHeading}</h2>
          <List items={text.next} />
          {error && (
            <p role="alert" className="text-red-700">
              {error}
            </p>
          )}
          {asking ? (
            <div role="group" aria-label={text.confirmHeading} className="space-y-3 rounded border border-red-300 bg-red-50 p-3" onKeyDown={(e) => e.key === "Escape" && cancel()}>
              <p className="font-semibold">{text.confirmHeading}</p>
              <label className="flex items-start gap-2">
                <input type="checkbox" className="mt-1 h-5 w-5" checked={understood} onChange={(e) => setUnderstood(e.target.checked)} autoFocus />
                <span>{text.confirmCheckbox}</span>
              </label>
              <button className="min-h-11 rounded bg-red-700 px-4 text-white disabled:opacity-50" disabled={!understood || busy} onClick={confirm}>
                {text.confirmButton}
              </button>{" "}
              <button className="min-h-11 rounded border border-slate-400 bg-white px-4" onClick={cancel}>
                {text.cancelButton}
              </button>
            </div>
          ) : (
            <button ref={openButton} className="min-h-11 rounded border border-red-700 px-4 text-red-800" onClick={() => setAsking(true)}>
              {text.openButton}
            </button>
          )}
        </>
      )}
    </section>
  );
}
