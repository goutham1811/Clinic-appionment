import { useEffect, useRef, useState } from "react";
import legal from "../legal-text.json";

const text = legal.memory;

export default function Memory({ heading, call }) {
  const [facts, setFacts] = useState(null);
  const [error, setError] = useState(null);
  const [asking, setAsking] = useState(false);
  const [announcement, setAnnouncement] = useState("");
  const askButton = useRef(null);
  const emptyNote = useRef(null);
  const deleteButtons = useRef(new Map());
  // Where keyboard focus goes after the next render: a fact id, or "empty". A deleted button
  // unmounts, and focus would otherwise fall back to the page body.
  const focusAfter = useRef(null);
  // A ref, not the state, so a second click before the re-render is still refused.
  const inFlight = useRef(false);

  useEffect(() => {
    let live = true;
    call("/account/memory")
      .then((data) => live && setFacts(data.facts))
      .catch(() => live && setError(text.loadError));
    return () => {
      live = false;
    };
  }, []);

  useEffect(() => {
    const target = focusAfter.current;
    if (target === null) return;
    focusAfter.current = null;
    (target === "empty" ? emptyNote.current : deleteButtons.current.get(target))?.focus();
  }, [facts]);

  const guarded = async (action) => {
    if (inFlight.current) return;
    inFlight.current = true;
    setError(null);
    try {
      await action();
    } catch (err) {
      setError(err.message);
    } finally {
      inFlight.current = false;
    }
  };

  const forgetOne = (fact) =>
    guarded(async () => {
      await call(`/account/memory/${fact.id}`, { method: "DELETE" });
      const index = facts.findIndex((f) => f.id === fact.id);
      const neighbour = facts[index + 1] ?? facts[index - 1];
      focusAfter.current = neighbour ? neighbour.id : "empty";
      setAnnouncement(`${text.deletedOne}${fact.key}`);
      setFacts((list) => list.filter((f) => f.id !== fact.id));
    });

  const forgetAll = () =>
    guarded(async () => {
      await call("/account/memory", { method: "DELETE" });
      focusAfter.current = "empty";
      setAnnouncement(text.deletedAll);
      setFacts([]);
      setAsking(false);
    });

  const cancel = () => {
    setAsking(false);
    setTimeout(() => askButton.current?.focus(), 0);
  };

  return (
    <section className="space-y-3 text-sm" aria-labelledby="memory-h">
      <h1 id="memory-h" ref={heading} tabIndex={-1} className="text-lg font-semibold focus:outline-none">
        {text.title}
      </h1>
      <p>{text.intro}</p>
      {/* Always mounted, so a screen reader announces what changes inside it. */}
      <p role="status" className="sr-only">
        {announcement}
      </p>
      {error && (
        <p role="alert" className="text-red-700">
          {error}
        </p>
      )}
      {facts === null ? (
        !error && <p>{text.loading}</p>
      ) : facts.length === 0 ? (
        <p ref={emptyNote} tabIndex={-1} className="rounded border border-slate-300 bg-white p-3 focus:outline-2 focus:outline-teal-700">
          {text.empty}
        </p>
      ) : (
        <>
          <ul className="space-y-2">
            {facts.map((f) => (
              <li key={f.id} data-patient-data className="flex items-center justify-between gap-2 rounded border border-slate-300 bg-white p-2">
                <span className="min-w-0 break-words">
                  {f.key}: {f.value}
                </span>
                <button
                  ref={(el) => (el ? deleteButtons.current.set(f.id, el) : deleteButtons.current.delete(f.id))}
                  className="min-h-11 shrink-0 rounded border border-slate-400 px-3"
                  aria-label={`${text.deleteOne}${f.key}`}
                  onClick={() => forgetOne(f)}
                >
                  {text.deleteOneButton}
                </button>
              </li>
            ))}
          </ul>
          {asking ? (
            <div role="group" aria-label={text.confirmAllLabel} className="space-y-2 rounded border border-red-300 bg-red-50 p-3" onKeyDown={(e) => e.key === "Escape" && cancel()}>
              <p>{text.deleteAllWarning}</p>
              {/* Focus starts on Cancel, so a stray Enter or key repeat cannot delete everything. */}
              <button className="min-h-11 rounded border border-slate-400 bg-white px-4" onClick={cancel} autoFocus>
                {text.cancelButton}
              </button>{" "}
              <button className="min-h-11 rounded bg-red-700 px-4 text-white" onClick={forgetAll}>
                {text.confirmAllButton}
              </button>
            </div>
          ) : (
            <button ref={askButton} className="min-h-11 rounded border border-red-700 px-4 text-red-800" onClick={() => setAsking(true)}>
              {text.deleteAllButton}
            </button>
          )}
        </>
      )}
    </section>
  );
}
