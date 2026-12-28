import { useCallback, useRef } from "react";
import { count } from "../admin/figures.js";
import adminText, { fill } from "../admin/text.js";
import { fullWhen } from "../admin/when.js";
import text from "./app-text.json";
import { AnswerState, COUNTS, DashboardPage, Section, Tiles, day, useAnswer } from "./Dashboard.jsx";
import { BranchStatusChart, ChartPatterns, StatusChart } from "./StatusCharts.jsx";

const t = text.dashboard;

// The audit view's kinds of clinic settings changes, by the start of their action. Only these are asked
// for and shown: never sign-ins or accounts, and never appointment, handoff, consent or privacy events.
const SETTINGS = [
  "admin.branch",
  "admin.shift",
  "admin.service",
  "admin.doctor",
  "admin.policy",
  "admin.retention",
  "doctor.shift_changed",
  "working_hours",
  "time_off",
  "rollout",
];
const SHOWN = 5;

const isSettingsChange = ({ action }) => SETTINGS.some((kind) => action.startsWith(kind)) && Object.hasOwn(adminText.audit.actions, action);

const cell = "border-b border-line p-2 text-left align-top";

const BranchTable = ({ branches }) => (
  <Section title={t.branches.title}>
    <div tabIndex={0} role="region" aria-label={t.branches.tableLabel} className="overflow-x-auto focus:outline-2 focus:outline-accent">
      <table aria-label={t.branches.tableLabel} className="w-full text-sm">
        <thead>
          <tr>
            {[t.branches.branch, t.branches.date, ...COUNTS.map((name) => t.tiles[name])].map((name) => (
              <th key={name} scope="col" className={`${cell} min-w-28`}>
                {name}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {branches.map((branch) => (
            <tr key={branch.branch_id}>
              <th scope="row" className={cell}>
                {branch.name}
              </th>
              <td className={cell}>{day(branch.date)}</td>
              {COUNTS.map((name) => (
                <td key={name} className={`${cell} tabular-nums`}>
                  {count(branch.counts[name])}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
    <p className="text-sm text-slate-700">{t.branches.note}</p>
  </Section>
);

function Figures({ overall, branches }) {
  const dates = new Set(branches.map((branch) => branch.date));
  return (
    <>
      {dates.size > 0 && <p>{dates.size === 1 ? fill(t.sameDay, { date: day(branches[0].date) }) : t.ownDay}</p>}
      <Tiles counts={overall} wholeClinic />
      {branches.length === 0 ? (
        <p>{t.branches.none}</p>
      ) : (
        <>
          <BranchTable branches={branches} />
          <ChartPatterns />
          <BranchStatusChart branches={branches} />
          <StatusChart title={t.chart.allBranches} counts={overall} />
        </>
      )}
    </>
  );
}

// What changed and when. Who did it and the values stay in the audit log.
function Activity({ call }) {
  const title = useRef(null);
  const ask = useCallback(async () => {
    const pages = await Promise.all(SETTINGS.map((kind) => call(`/admin/audit?${new URLSearchParams({ action: kind, limit: SHOWN })}`)));
    const changes = pages.flatMap((page) => page.entries).filter(isSettingsChange);
    return changes.sort((a, b) => b.id - a.id).slice(0, SHOWN);
  }, [call]);
  const answer = useAnswer(ask, title);
  return (
    <Section title={t.activity.title} titleRef={title}>
      <p className="text-sm text-slate-700">{t.activity.intro}</p>
      <AnswerState answer={answer} failed={t.activity.failed} />
      {answer.data?.length === 0 && <p>{t.activity.none}</p>}
      {answer.data?.length > 0 && (
        <ul className="divide-y divide-line">
          {answer.data.map((entry) => (
            <li key={entry.id} className="flex flex-wrap justify-between gap-x-4 py-2">
              <span className="font-medium">{adminText.audit.actions[entry.action]}</span>
              <time dateTime={entry.at} className="text-sm text-slate-700">
                {fullWhen(entry.at)}
              </time>
            </li>
          ))}
        </ul>
      )}
      <a href="#/admin/audit" className="inline-flex min-h-11 items-center text-accent underline focus:outline-2 focus:outline-offset-2 focus:outline-accent">
        {t.activity.all}
      </a>
    </Section>
  );
}

// The figures and the activity load, fail and are tried again apart from each other.
export default function AdminDashboard({ call, heading }) {
  const answer = useAnswer(useCallback(() => call("/admin/dashboard"), [call]), heading);
  return (
    <DashboardPage heading={heading}>
      <AnswerState answer={answer} failed={t.failed} />
      {answer.data && <Figures {...answer.data} />}
      <Activity call={call} />
    </DashboardPage>
  );
}
