import { count } from "../admin/figures.js";
import { fill } from "../admin/text.js";
import text from "./app-text.json";
import { card } from "./Dashboard.jsx";

const t = text.dashboard.chart;

// Always in this order. The colours were checked for colour-blind readers and for contrast on white; the
// pattern and the words beside each mark say the same without colour.
const STATUSES = ["confirmed", "completed", "cancelled", "no_show"];
const COLOURS = { confirmed: "#2a78d6", completed: "#0f8a5f", cancelled: "#c98500", no_show: "#b03060" };
const MARKS = {
  confirmed: null, // plain
  completed: <path d="M2 0V8" stroke="#fff" strokeWidth="1.5" />,
  cancelled: <path d="M-2 2L2 -2M0 8L8 0M6 10L10 6" stroke="#fff" strokeWidth="1.5" />,
  no_show: <circle cx="4" cy="4" r="1.5" fill="#fff" />,
};
const patternOf = (status) => `url(#status-${status})`;

// The backend counts the day's appointments and three of their statuses; the rest are still confirmed.
const byStatus = (counts) => ({
  confirmed: Math.max(0, counts.appointments - counts.completed - counts.cancelled - counts.no_show),
  completed: counts.completed,
  cancelled: counts.cancelled,
  no_show: counts.no_show,
});

// Used by every chart of the page, so on it once. Not `display: none`, which would switch the patterns off.
export const ChartPatterns = () => (
  <svg width="0" height="0" aria-hidden="true" className="absolute">
    <defs>
      {STATUSES.map((status) => (
        <pattern key={status} id={`status-${status}`} width="8" height="8" patternUnits="userSpaceOnUse">
          <rect width="8" height="8" fill={COLOURS[status]} />
          {MARKS[status]}
        </pattern>
      ))}
    </defs>
  </svg>
);

const ItemText = ({ status, number }) => (
  <span className="inline-flex items-center gap-2">
    <svg width="16" height="16" aria-hidden="true" className="shrink-0">
      <rect width="16" height="16" rx="2" fill={patternOf(status)} />
    </svg>
    <span>{fill(t.item, { status: t.statuses[status], count: count(number) })}</span>
  </span>
);

const cell = "border-b border-line p-2 text-left";
const Figure = ({ title, head, rows, children }) => (
  <figure aria-label={title} className={card}>
    <figcaption className="text-base font-semibold text-nav">{title}</figcaption>
    {children}
    {rows && (
      <details>
        <summary className="min-h-11 cursor-pointer py-2 text-accent underline focus:outline-2 focus:outline-offset-2 focus:outline-accent">{t.asTable}</summary>
        <div tabIndex={0} role="region" aria-label={title} className="overflow-x-auto focus:outline-2 focus:outline-accent">
          <table className="w-full text-sm">
            <thead>
              <tr>
                {head.map((name) => (
                  <th key={name} scope="col" className={cell}>
                    {name}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map(({ key, name, numbers }) => (
                <tr key={key}>
                  <th scope="row" className={`${cell} font-medium`}>
                    {name}
                  </th>
                  {numbers.map((number, i) => (
                    <td key={head[i + 1]} className={`${cell} tabular-nums`}>
                      {count(number)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    )}
  </figure>
);

const Nothing = ({ title, none }) => (
  <Figure title={title}>
    <p>{none}</p>
  </Figure>
);

// One bar for each status.
export function StatusChart({ title, counts, none = t.none }) {
  if (counts.appointments === 0) return <Nothing title={title} none={none} />;
  const numbers = byStatus(counts);
  const largest = Math.max(...Object.values(numbers), 1);
  const rows = [
    ...STATUSES.map((status) => ({ key: status, name: t.statuses[status], numbers: [numbers[status]] })),
    { key: "total", name: t.total, numbers: [counts.appointments] },
  ];
  return (
    <Figure title={title} head={[t.status, t.count]} rows={rows}>
      <ul className="space-y-2">
        {STATUSES.map((status) => (
          <li key={status}>
            <ItemText status={status} number={numbers[status]} />
            <svg data-bar="" width="100%" height="16" aria-hidden="true" className="block border-l border-slate-500">
              {numbers[status] > 0 && <rect width={`${(100 * numbers[status]) / largest}%`} height="16" fill={patternOf(status)} />}
            </svg>
          </li>
        ))}
      </ul>
    </Figure>
  );
}

// One bar for each line ({ key, name, counts }), in parts by status, all to the scale of the busiest one.
// `head` says what a line is, over the names in the table.
export function StackedStatusChart({ title, head, lines, none }) {
  const largest = Math.max(...lines.map((line) => line.counts.appointments));
  if (largest === 0) return <Nothing title={title} none={none} />;
  const bars = lines.map((line) => ({ ...line, numbers: byStatus(line.counts) }));
  const rows = bars.map(({ key, name, numbers, counts }) => ({
    key,
    name,
    numbers: [...STATUSES.map((status) => numbers[status]), counts.appointments],
  }));
  return (
    <Figure title={title} head={[head, ...STATUSES.map((status) => t.statuses[status]), t.total]} rows={rows}>
      {bars.map(({ key, name, numbers, counts }) => {
        let from = 0;
        return (
          <div key={key} className="space-y-1">
            <p className="flex flex-wrap justify-between gap-x-4">
              <span className="min-w-0 break-words font-medium">{name}</span>
              <span>{fill(t.item, { status: t.total, count: count(counts.appointments) })}</span>
            </p>
            <svg data-bar="" width="100%" height="24" aria-hidden="true" className="block border-l border-slate-500">
              {STATUSES.filter((status) => numbers[status] > 0).map((status) => {
                const x = from;
                const width = (100 * numbers[status]) / largest;
                from += width;
                return (
                  <rect key={status} x={`${x}%`} width={`${width}%`} height="24" fill={patternOf(status)} stroke="#fff" strokeWidth="2">
                    <title>{fill(t.item, { status: t.statuses[status], count: count(numbers[status]) })}</title>
                  </rect>
                );
              })}
            </svg>
            <ul className="flex flex-wrap gap-x-4 gap-y-1 text-sm">
              {STATUSES.map((status) => (
                <li key={status}>
                  <ItemText status={status} number={numbers[status]} />
                </li>
              ))}
            </ul>
          </div>
        );
      })}
    </Figure>
  );
}

export const BranchStatusChart = ({ branches, title = t.byBranch, none = t.none }) => (
  <StackedStatusChart title={title} head={text.dashboard.branches.branch} lines={branches.map(({ branch_id, name, counts }) => ({ key: branch_id, name, counts }))} none={none} />
);
