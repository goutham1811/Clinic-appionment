import { useEffect, useRef, useState } from "react";
import { useAdmin } from "./context.js";
import { count, percent, reasonLines } from "./figures.js";
import text, { fill } from "./text.js";
import { Field, Select, TryAgain, marks, primary, useFocusTargets } from "./ui.jsx";
import { CLINIC_TIMEZONE } from "./when.js";

const DAY = 24 * 60 * 60 * 1000;
const MAX_DAYS = 366; // the API's own limit, said before asking; the API still checks it
const LAST_DAYS = 30;

// A day is a "2026-03-02" string throughout; the sums are in UTC, so no local clock change moves one.
const addDays = (day, days) => new Date(Date.parse(day) + days * DAY).toISOString().slice(0, 10);
const daysIn = (from, to) => (Date.parse(to) - Date.parse(from)) / DAY + 1; // both days included
const dayWords = (day) => new Intl.DateTimeFormat("en-IN", { timeZone: "UTC", day: "numeric", month: "long", year: "numeric" }).format(new Date(day));
const today = () => new Intl.DateTimeFormat("en-CA", { timeZone: CLINIC_TIMEZONE, year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date());

const pathFor = ({ from, to, branch_id }) => {
  const query = new URLSearchParams({ start: from, end: addDays(to, 1) }); // the API's end is not included
  if (branch_id !== "") query.set("branch_id", branch_id);
  return `/admin/reports?${query}`;
};

// The first load, and each retry of it: the branches to choose from and the report asked for.
async function firstReport(call, asked) {
  const [{ branches }, data] = await Promise.all([call("/admin/branches"), call(pathFor(asked))]);
  return { branches, report: { asked, data } };
}

function problem({ from, to }) {
  if (from === "") return { field: "from", message: text.reports.datesFirst };
  if (to === "") return { field: "to", message: text.reports.datesFirst };
  if (daysIn(from, to) < 1) return { field: "to", message: text.reports.datesOrder };
  if (daysIn(from, to) > MAX_DAYS) return { field: "to", message: fill(text.reports.tooLong, { max: MAX_DAYS }) };
  return null;
}

function Group({ title, lines }) {
  return (
    <div>
      <h3 className="font-semibold">{title}</h3>
      {lines.map((line) => (
        <p key={line}>{line}</p>
      ))}
    </div>
  );
}

// One branch's figures, or all branches'. Each figure is picked by name, so anything else an answer
// may hold is never shown (STF-09). `noBranch` is for all branches only: the urgent messages in the
// total that belong to no branch, so the branches' counts and the total can be compared.
function Block({ name, block, noBranch }) {
  const t = text.reports;
  const counted = (words, part) => Object.entries(words).map(([key, words]) => fill(words, { count: count(part[key]) }));
  return (
    <li className="space-y-2 rounded border border-slate-300 bg-white p-3 text-sm">
      <h2 className="break-words text-base font-semibold">{name}</h2>
      <Group title={t.bookingsTitle} lines={[...counted(t.bookings, block.bookings), fill(t.cancellationRate, { rate: percent(block.cancellation_rate) }), fill(t.noShowRate, { rate: percent(block.no_show_rate) })]} />
      <Group
        title={t.utilizationTitle}
        lines={[
          fill(t.utilizationRate, { rate: percent(block.utilization.rate) }),
          fill(t.utilizationMinutes, { booked: count(block.utilization.booked_minutes), available: count(block.utilization.available_minutes) }),
        ]}
      />
      <Group title={t.handoffsTitle} lines={[fill(t.handoffsTotal, { count: count(block.handoffs.total) }), ...reasonLines(block.handoffs.by_reason)]} />
      <Group title={t.containmentTitle} lines={[...counted(t.containment, block.containment), fill(t.containmentRate, { rate: percent(block.containment.rate) })]} />
      <Group title={t.anonymousTitle} lines={[fill(t.anonymousAnswers, { count: count(block.anonymous_faq.answers) })]} />
      <Group
        title={t.urgentTitle}
        lines={[
          fill(t.urgentTotal, { count: count(block.anonymous_urgent.total) }),
          ...counted(t.urgentStages, block.anonymous_urgent.by_stage),
          ...(noBranch ? [fill(t.urgentNoBranch, { count: count(noBranch.total) })] : []),
        ]}
      />
    </li>
  );
}

// Reports (GET /admin/reports): counts and rates per branch and for all together. It opens on the
// last 30 days. The form appears with the first report and each later one goes through `run`, so two
// are never on their way at once and an older answer cannot replace a newer one.
export default function Reports() {
  const { call, notify, run, pending, headingRef } = useAdmin();
  const [branches, setBranches] = useState(null);
  const [values, setValues] = useState(() => {
    const to = today();
    return { from: addDays(to, 1 - LAST_DAYS), to, branch_id: "" };
  });
  const [report, setReport] = useState(null); // { asked, data }: the figures with the choice they answer
  const [loadFailed, setLoadFailed] = useState(false);
  const [invalid, setInvalid] = useState(null);
  const gone = useRef(false); // the page was left before an answer came: nothing is set or announced
  const first = useRef(values);
  const focus = useFocusTargets();

  useEffect(() => {
    gone.current = false;
    let left = false;
    firstReport(call, first.current)
      .then((loaded) => {
        if (left) return;
        setBranches(loaded.branches);
        setReport(loaded.report);
      })
      .catch(() => {
        if (left) return;
        setLoadFailed(true);
        notify("error", text.reports.failed);
      });
    return () => {
      left = true;
      gone.current = true;
    };
  }, [call, notify]);

  const retry = async () => {
    try {
      const loaded = await firstReport(call, first.current);
      if (gone.current) return false;
      setBranches(loaded.branches);
      setReport(loaded.report);
      notify("saved", text.reports.shown);
      return true;
    } catch {
      if (!gone.current) notify("error", text.reports.failed);
      return false;
    }
  };
  const show = (event) => {
    event.preventDefault();
    run(async () => {
      const bad = problem(values);
      setInvalid(bad?.field ?? null);
      if (bad) {
        focus.focusAfterRender(bad.field);
        return notify("error", bad.message);
      }
      try {
        const data = await call(pathFor(values));
        if (gone.current) return;
        setReport({ asked: values, data });
        notify("saved", text.reports.shown);
      } catch {
        if (gone.current) return;
        setReport(null); // never old figures under the days just chosen
        notify("error", text.reports.failed);
      }
    });
  };
  const set = (name) => (value) => setValues((v) => ({ ...v, [name]: value }));
  const mark = (field) => ({ ...marks(invalid, field), inputRef: focus.register(field) });

  return (
    <section className="space-y-4" aria-labelledby="reports-h">
      <h1 id="reports-h" ref={headingRef} tabIndex={-1} className="text-lg font-semibold focus:outline-none">
        {text.reports.title}
      </h1>
      <p className="text-sm text-slate-700">{text.reports.intro}</p>
      {branches === null && loadFailed && <TryAgain load={retry} />}
      {branches === null && (!loadFailed || pending) && <p className="text-sm">{text.common.loading}</p>}
      {branches !== null && (
        <form aria-label={text.reports.formLabel} onSubmit={show} noValidate className="space-y-3 rounded border border-slate-300 bg-white p-3 text-sm">
          <Field type="date" label={text.reports.fieldFrom} value={values.from} onChange={set("from")} {...mark("from")} />
          <Field type="date" label={text.reports.fieldTo} value={values.to} onChange={set("to")} {...mark("to")} />
          <Select id="report-branch" label={text.reports.fieldBranch} empty={text.reports.allBranches} options={branches.map((b) => ({ id: b.id, label: b.name }))} value={values.branch_id} onChange={set("branch_id")} />
          <button aria-disabled={pending} className={primary}>
            {text.reports.show}
          </button>
        </form>
      )}
      {report !== null && (
        <>
          <p className="text-sm font-medium">{fill(text.reports.period, { from: dayWords(report.asked.from), to: dayWords(report.asked.to) })}</p>
          {report.data.branches.length === 0 ? (
            <p className="text-sm">{text.reports.noBranches}</p>
          ) : (
            <>
              <p className="text-sm text-slate-700">{text.reports.urgentNote}</p>
              <ul aria-label={text.reports.listLabel} className="space-y-3">
                {report.data.branches.map((b) => (
                  <Block key={b.branch_id} name={b.name} block={b} />
                ))}
                {report.asked.branch_id === "" && <Block name={text.reports.overall} block={report.data.overall} noBranch={report.data.anonymous_urgent_no_branch} />}
              </ul>
            </>
          )}
        </>
      )}
    </section>
  );
}
