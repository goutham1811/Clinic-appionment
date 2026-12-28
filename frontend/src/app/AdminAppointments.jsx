import { useCallback, useRef, useState } from "react";
import { addDays, daysIn, lastDays, pathFor, problem } from "../admin/period.js";
import { fill } from "../admin/text.js";
import { Field, marks, primary, useFocusTargets } from "../admin/ui.jsx";
import text from "./app-text.json";
import { AnswerState, DashboardPage, card, day, useAnswer } from "./Dashboard.jsx";
import { BranchStatusChart, ChartPatterns, StackedStatusChart, StatusChart } from "./StatusCharts.jsx";

const t = text.adminAppointments;
const LAST_DAYS = 7;
const MAX_DATES = 14; // the chart by date asks for each day on its own, so only for a short period

const Part = ({ title, titleRef, children }) => (
  <section aria-label={title} className="space-y-4">
    <h2 ref={titleRef} tabIndex={-1} className="text-lg font-semibold text-nav focus:outline-none">
      {title}
    </h2>
    {children}
  </section>
);

function Today({ call }) {
  const title = useRef(null);
  const answer = useAnswer(useCallback(() => call("/admin/dashboard"), [call]), title);
  const branches = answer.data?.branches ?? [];
  const oneDay = new Set(branches.map((branch) => branch.date)).size === 1;
  return (
    <Part title={t.today.title} titleRef={title}>
      <AnswerState answer={answer} failed={t.today.failed} />
      {answer.data && branches.length === 0 && <p>{text.dashboard.branches.none}</p>}
      {branches.length > 0 && (
        <>
          {oneDay ? (
            <p>{fill(text.dashboard.sameDay, { date: day(branches[0].date) })}</p>
          ) : (
            branches.map((branch) => <p key={branch.branch_id}>{fill(text.dashboard.branchToday, { name: branch.name, date: day(branch.date) })}</p>)
          )}
          <BranchStatusChart branches={branches} />
          <StatusChart title={text.dashboard.chart.allBranches} counts={answer.data.overall} />
        </>
      )}
    </Part>
  );
}

// Only the counts by status are taken from a report; the rest of it is on the Reports screen.
const countsOf = ({ bookings }) => ({ appointments: bookings.total, completed: bookings.completed, cancelled: bookings.cancelled, no_show: bookings.no_show });

// The report of the whole period, and for a short one of each of its days too: a report is one total.
async function askPeriod(call, asked) {
  const length = daysIn(asked.from, asked.to);
  const dates = length > 1 && length <= MAX_DATES ? Array.from({ length }, (_, i) => addDays(asked.from, i)) : [];
  const [whole, ...each] = await Promise.all([asked, ...dates.map((date) => ({ from: date, to: date }))].map((period) => call(pathFor(period))));
  return {
    asked,
    tooLongForDates: length > MAX_DATES,
    overall: countsOf(whole.overall),
    branches: whole.branches.map((branch) => ({ branch_id: branch.branch_id, name: branch.name, counts: countsOf(branch) })),
    dates: each.map((report, i) => ({ key: dates[i], name: day(dates[i]), counts: countsOf(report.overall) })),
  };
}

function Period({ call }) {
  const title = useRef(null);
  const [values, setValues] = useState(() => lastDays(LAST_DAYS));
  const [asked, setAsked] = useState(values); // a new object for each press of the button, so it asks again
  const [invalid, setInvalid] = useState(null);
  const focus = useFocusTargets();
  const answer = useAnswer(useCallback(() => askPeriod(call, asked), [call, asked]), title);
  const { data } = answer;

  const show = (event) => {
    event.preventDefault();
    const bad = problem(values);
    setInvalid(bad);
    if (bad) focus.focusAfterRender(bad.field);
    else setAsked({ ...values });
  };
  const field = (name) => ({
    type: "date",
    label: t.period[name],
    value: values[name],
    onChange: (value) => setValues((v) => ({ ...v, [name]: value })),
    inputRef: focus.register(name),
    ...marks(invalid?.field, name),
  });

  return (
    <Part title={t.period.title} titleRef={title}>
      <form aria-label={t.period.formLabel} onSubmit={show} noValidate className={card}>
        <p role="alert" className={invalid ? "rounded border border-red-300 bg-red-50 p-2 text-red-800" : ""}>
          {invalid?.message}
        </p>
        <Field {...field("from")} />
        <Field {...field("to")} />
        <button className={primary}>{t.period.show}</button>
      </form>
      <AnswerState answer={answer} failed={t.period.failed} />
      {/* Mounted before any answer, so a screen reader hears which days the figures are for. */}
      <p role="status">{data ? fill(t.period.shown, { from: day(data.asked.from), to: day(data.asked.to) }) : ""}</p>
      {data?.branches.length === 0 && <p>{text.dashboard.branches.none}</p>}
      {data?.branches.length > 0 && (
        <>
          <BranchStatusChart branches={data.branches} title={t.period.byBranch} none={t.period.none} />
          <StatusChart title={t.period.allBranches} counts={data.overall} none={t.period.none} />
          {data.dates.length > 0 && <StackedStatusChart title={t.period.byDate} head={t.period.date} lines={data.dates} none={t.period.none} />}
          {data.tooLongForDates && <p>{fill(t.period.byDateLimit, { max: MAX_DATES })}</p>}
        </>
      )}
    </Part>
  );
}

// Counts by branch, status and date, and nothing else: an admin sees no appointment and no patient
// (decision 34, STF-08). Today and the chosen period load, fail and are tried again apart.
export default function AdminAppointments({ call, heading }) {
  return (
    <DashboardPage heading={heading} title={t.title}>
      <p>{t.intro}</p>
      <ChartPatterns />
      <Today call={call} />
      <Period call={call} />
    </DashboardPage>
  );
}
