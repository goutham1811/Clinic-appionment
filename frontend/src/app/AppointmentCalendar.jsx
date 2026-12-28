import { useState } from "react";
import { fill } from "../admin/text.js";
import { secondary } from "../admin/ui.jsx";
import { day } from "./Dashboard.jsx";
import text from "./app-text.json";

const t = text.appointments.month;
const pad = (n) => String(n).padStart(2, "0");
const inUtc = (options) => new Intl.DateTimeFormat("en-IN", { timeZone: "UTC", ...options });
const monthName = (month) => inUtc({ month: "long", year: "numeric" }).format(new Date(`${month}-01T00:00:00Z`));
const step = (month, by) => {
  const [year, number] = month.split("-").map(Number);
  return new Date(Date.UTC(year, number - 1 + by, 1)).toISOString().slice(0, 7);
};
// Monday to Sunday: 1 January 2024 was a Monday.
const WEEKDAYS = Array.from({ length: 7 }, (_, i) => {
  const date = new Date(Date.UTC(2024, 0, 1 + i));
  return { short: inUtc({ weekday: "short" }).format(date), long: inUtc({ weekday: "long" }).format(date) };
});

// The weeks of a month, Monday first, as "YYYY-MM-DD" dates; null is a day of another month.
function weeksOf(month) {
  const [year, number] = month.split("-").map(Number);
  const before = (new Date(Date.UTC(year, number - 1, 1)).getUTCDay() + 6) % 7;
  const length = new Date(Date.UTC(year, number, 0)).getUTCDate();
  return Array.from({ length: Math.ceil((before + length) / 7) }, (_, week) =>
    Array.from({ length: 7 }, (_, i) => {
      const date = week * 7 + i - before + 1;
      return date >= 1 && date <= length ? `${month}-${pad(date)}` : null;
    }),
  );
}

// The month of the next appointment that can still change, or else of the latest one.
const openingMonth = (rows) => (rows.find((row) => row.can_change) ?? rows.at(-1)).date.slice(0, 7);

// One month of appointments as a table. A date with appointments is a button that narrows the list under
// the table to that day; the list says in words all that the table shows. When `rows` changes and leaves the
// shown month empty, the calendar moves to a month that has some, so `rows` must keep its identity between.
// A screen that loads one month at a time gives `month` and `onMonth` instead, and `ready` once it has the rows.
export default function AppointmentCalendar({ rows, renderRows, month: given, onMonth, ready = true, hint = t.hint }) {
  const [own, setMonth] = useState(() => given ?? openingMonth(rows));
  const month = given ?? own;
  const [chosen, setChosen] = useState(null);
  const [seen, setSeen] = useState(rows);
  if (rows !== seen) {
    setSeen(rows);
    if (!given && !rows.some((row) => row.date.startsWith(month))) {
      setMonth(openingMonth(rows));
      setChosen(null);
    }
  }
  const go = (by) => {
    (onMonth ?? setMonth)(step(month, by));
    setChosen(null);
  };
  const inMonth = rows.filter((row) => row.date.startsWith(month));
  const onChosen = inMonth.filter((row) => row.date === chosen);
  const narrowed = onChosen.length > 0; // a chosen day that an action or a filter emptied shows the month again
  const title = narrowed ? fill(t.on, { date: day(chosen) }) : fill(t.title, { month: monthName(month) });

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-2 text-sm">
        <button onClick={() => go(-1)} className={secondary}>
          {t.previous}
        </button>
        <button onClick={() => go(1)} className={secondary}>
          {t.next}
        </button>
      </div>
      <p className="text-sm text-slate-700">{hint}</p>
      <table className="w-full table-fixed border-collapse text-sm">
        <caption aria-live="polite" className="pb-2 text-left font-semibold text-nav">
          {monthName(month)}
        </caption>
        <thead>
          <tr>
            {WEEKDAYS.map((name) => (
              <th key={name.long} scope="col" className="border border-line p-1 font-medium">
                <abbr title={name.long} className="no-underline">
                  {name.short}
                </abbr>
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {weeksOf(month).map((week, i) => (
            <tr key={i}>
              {week.map((date, j) => {
                const count = inMonth.filter((row) => row.date === date).length;
                const number = date && Number(date.slice(8));
                return (
                  <td key={j} className="h-14 border border-line p-0 text-center align-top">
                    {count > 0 ? (
                      <button
                        aria-pressed={narrowed && chosen === date}
                        aria-label={fill(count === 1 ? t.one : t.many, { date: day(date), count })}
                        onClick={() => setChosen(chosen === date ? null : date)}
                        className="flex h-14 w-full flex-col items-center justify-center bg-page font-semibold text-nav underline aria-pressed:bg-nav aria-pressed:text-white focus:outline-2 focus:-outline-offset-2 focus:outline-accent"
                      >
                        <span>{number}</span>
                        <span className="text-xs">({count})</span>
                      </button>
                    ) : (
                      <span className="block pt-2 text-slate-700">{number}</span>
                    )}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
      {ready && (
        <section aria-label={title} className="space-y-2">
          <h3 className="font-semibold text-nav">{title}</h3>
          {inMonth.length > 0 ? renderRows(narrowed ? onChosen : inMonth) : <p>{fill(t.none, { month: monthName(month) })}</p>}
        </section>
      )}
    </div>
  );
}
