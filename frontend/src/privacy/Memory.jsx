import { useEffect, useRef, useState } from "react";
import legal from "../legal-text.json";

const text = legal.memory;

export default function Memory({ heading, call }) {
  const [facts, setFacts] = useState(null);
  const [error, setError] = useState(null);
  const [asking, setAsking] = useState(false);
  const askButton = useRef(null);

  useEffect(() => {
    let live = true;
    call("/account/memory")
      .then((data) => live && setFacts(data.facts))
      .catch(() => live && setError("Your memory could not be loaded. Please try again."));
    return () => {
      live = false;
    };
  }, []);

  const forgetOne = async (fact) => {
    setError(null);
    try {
      await call(`/account/memory/${fact.id}`, { method: "DELETE" });
      setFacts((list) => list.filter((f) => f.id !== fact.id));
    } catch (err) {
      setError(err.message);
    }
  };

  const forgetAll = async () => {
    setError(null);
    try {
      await call("/account/memory", { method: "DELETE" });
      setFacts([]);
      setAsking(false);
    } catch (err) {
      setError(err.message);
    }
  };

  return (
    <section className="space-y-3 text-sm" aria-labelledby="memory-h">
      <h1 id="memory-h" ref={heading} tabIndex={-1} className="text-lg font-semibold focus:outline-none">
        {text.title}
      </h1>
      <p>{text.intro}</p>
      {error && (
        <p role="alert" className="text-red-700">
          {error}
        </p>
      )}
      {facts === null ? (
        !error && <p>Loading…</p>
      ) : facts.length === 0 ? (
        <p role="status" className="rounded border border-slate-300 bg-white p-3">
          {text.empty}
        </p>
      ) : (
        <>
          <ul className="space-y-2">
            {facts.map((f) => (
              <li key={f.id} className="flex items-center justify-between gap-2 rounded border border-slate-300 bg-white p-2">
                <span className="min-w-0 break-words">
                  {f.key}: {f.value}
                </span>
                <button className="min-h-11 shrink-0 rounded border border-slate-400 px-3" aria-label={`Delete memory: ${f.key}`} onClick={() => forgetOne(f)}>
                  Delete
                </button>
              </li>
            ))}
          </ul>
          {asking ? (
            <div role="group" aria-label="Confirm deleting all memory" className="space-y-2 rounded border border-red-300 bg-red-50 p-3" onKeyDown={(e) => e.key === "Escape" && (setAsking(false), askButton.current?.focus())}>
              <p>{text.deleteAllWarning}</p>
              <button className="min-h-11 rounded bg-red-700 px-4 text-white" onClick={forgetAll} autoFocus>
                Yes, delete all memory
              </button>{" "}
              <button
                className="min-h-11 rounded border border-slate-400 px-4"
                onClick={() => {
                  setAsking(false);
                  askButton.current?.focus();
                }}
              >
                Cancel
              </button>
            </div>
          ) : (
            <button ref={askButton} className="min-h-11 rounded border border-red-700 px-4 text-red-800" onClick={() => setAsking(true)}>
              Delete all memory
            </button>
          )}
        </>
      )}
    </section>
  );
}
