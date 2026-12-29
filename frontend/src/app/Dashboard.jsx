import { useCallback, useEffect, useRef, useState } from "react";
import { count } from "../admin/figures.js";
import { holdsFocus, secondary } from "../admin/ui.jsx";
import text from "./app-text.json";

const t = text.dashboard;

export const card = "space-y-3 rounded-lg border border-line bg-white p-4";
const sectionTitle = "text-base font-semibold text-nav focus:outline-none";

// A branch's own date, "YYYY-MM-DD" as the backend sent it: a day, not a moment, so no timezone moves it.
export const day = (date) =>
  new Intl.DateTimeFormat("en-IN", { timeZone: "UTC", weekday: "long", day: "numeric", month: "long", year: "numeric" }).format(new Date(`${date}T00:00:00Z`));

// The server's own words for a refusal. Anything else (no connection, a server fault, a rejected field)
// has no words for a reader, so it gets the screen's.
export const inWords = (error, otherwise) => (error.status >= 400 && error.status < 500 && error.detail?.message) || otherwise;

// One answer from the backend, with a second try. `ask` must be stable. An answer that arrives after the
// screen is gone sets nothing. After a second try that works, focus goes from the button, which is gone
// then, to `landing`. `retry` answers true once new data is in;
// `reload` does too, and asks again even while an answer is on its way.
export function useAnswer(ask, landing) {
  const [state, setState] = useState({ data: null, failed: false, loading: true });
  const button = useRef(null);
  const latest = useRef(0);

  const load = useCallback(async () => {
    latest.current += 1;
    const mine = latest.current;
    setState((s) => ({ ...s, loading: true }));
    try {
      const data = await ask();
      if (latest.current !== mine) return;
      if (button.current && holdsFocus(button.current)) landing.current?.focus();
      setState({ data, failed: false, loading: false });
      return true;
    } catch {
      if (latest.current === mine) setState({ data: null, failed: true, loading: false });
    }
  }, [ask, landing]);

  useEffect(() => {
    load();
    return () => {
      latest.current += 1;
    };
  }, [load]);

  return { ...state, button, reload: load, retry: () => state.loading || load() };
}

// Loading and failure of one answer. Both lines are mounted before any change, so a screen reader
// announces what is put into them.
export const AnswerState = ({ answer, failed }) => (
  <>
    <p role="status" className="text-slate-700">
      {answer.loading ? text.shell.loading : ""}
    </p>
    <p role="alert" className={answer.failed && !answer.loading ? "rounded border border-red-300 bg-red-50 p-2 text-red-800" : ""}>
      {answer.failed && !answer.loading ? failed : ""}
    </p>
    {answer.failed && (
      <button ref={answer.button} aria-disabled={answer.loading} onClick={answer.retry} className={secondary}>
        {t.retry}
      </button>
    )}
  </>
);

// The page itself. The areas are loaded on first use, after the shell has put focus on the content, so
// the heading takes it from there, but never from somewhere the user has moved to since.
export function DashboardPage({ heading, title = t.title, children }) {
  useEffect(() => {
    const at = document.activeElement;
    if (at === document.body || at === heading.current.closest("main")) heading.current.focus();
  }, [heading]);
  return (
    <div className="mx-auto max-w-4xl space-y-4">
      <h1 ref={heading} tabIndex={-1} className="text-xl font-semibold text-nav focus:outline-none">
        {title}
      </h1>
      {children}
    </div>
  );
}

export const Section = ({ title, titleRef, children }) => (
  <section aria-label={title} className={card}>
    <h2 ref={titleRef} tabIndex={titleRef && -1} className={sectionTitle}>
      {title}
    </h2>
    {children}
  </section>
);

const GROUPS = {
  today: ["appointments", "completed", "cancelled", "no_show"],
  open: ["upcoming", "awaiting_patient_confirmation"],
  clinic: ["patients", "doctors", "staff_accounts"],
};
export const COUNTS = Object.values(GROUPS).flat();

export const Tile = ({ label, value, note }) => (
  <div className="min-w-0 rounded border border-line bg-page p-3">
    <dt className="break-words text-sm text-slate-700">{label}</dt>
    <dd className="text-2xl font-semibold text-nav">{count(value)}</dd>
    {note && <dd className="text-xs text-slate-700">{note}</dd>}
  </div>
);

// `wholeClinic` counts patient profiles, not the patients of one branch: another figure, so another label.
export const Tiles = ({ counts, wholeClinic = false }) =>
  Object.entries(GROUPS).map(([group, names]) => (
    <Section key={group} title={t.groups[group]}>
      <dl className="grid grid-cols-2 gap-3 md:grid-cols-4">
        {names.map((name) => {
          const all = wholeClinic && name === "patients";
          return <Tile key={name} label={all ? t.allPatients : t.tiles[name]} value={counts[name]} note={t.notes[all ? "allPatients" : name]} />;
        })}
      </dl>
    </Section>
  ));
