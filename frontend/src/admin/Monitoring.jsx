import { useEffect, useState } from "react";
import { useAdmin } from "./context.js";
import { count, reasonLines, wordsFor } from "./figures.js";
import text, { fill } from "./text.js";
import { fullWhen } from "./when.js";

const REASON = "handoffs_by_reason_";
const TOOL_ERRORS = "tool_errors_";
const starting = (counts, prefix) => Object.entries(counts).filter(([name]) => name.startsWith(prefix));

// Monitoring (GET /admin/monitoring): the counts since the server started and the recent alert codes.
// Only the counts with words are shown; a count the server has not raised yet is absent, which is 0.
// Of an alert only its code and time are read: one may also name a session.
export default function Monitoring() {
  const { call, headingRef } = useAdmin();
  const [data, setData] = useState(null);
  const [loadFailed, setLoadFailed] = useState(false);

  useEffect(() => {
    let gone = false; // the page was left before the answer came: nothing is set
    call("/admin/monitoring")
      .then((answer) => gone || setData(answer))
      .catch(() => gone || setLoadFailed(true));
    return () => {
      gone = true;
    };
  }, [call]);

  const t = text.monitoring;
  const reasons = data && reasonLines(Object.fromEntries(starting(data.counts, REASON).map(([name, number]) => [name.slice(REASON.length), number])));
  const toolErrors = data && starting(data.counts, TOOL_ERRORS).reduce((sum, [, number]) => sum + number, 0);
  const alerts = data && [...data.recent_alerts].reverse(); // the API has the oldest first

  return (
    <section className="space-y-4" aria-labelledby="monitoring-h">
      <h1 id="monitoring-h" ref={headingRef} tabIndex={-1} className="text-lg font-semibold focus:outline-none">
        {t.title}
      </h1>
      <p className="text-sm text-slate-700">{t.intro}</p>
      {loadFailed && <p className="text-sm text-red-800">{t.failed}</p>}
      {data === null && !loadFailed && <p className="text-sm">{text.common.loading}</p>}
      {data !== null && (
        <>
          <div className="space-y-2 rounded border border-slate-300 bg-white p-3 text-sm">
            <h2 className="text-base font-semibold">{t.countsTitle}</h2>
            <ul aria-label={t.countsLabel} className="space-y-1">
              {Object.entries(t.counts).map(([name, words]) => (
                <li key={name}>{fill(words, { count: count(data.counts[name] ?? 0) })}</li>
              ))}
              <li>{fill(t.toolErrors, { count: count(toolErrors) })}</li>
            </ul>
            <h2 className="text-base font-semibold">{t.handoffsTitle}</h2>
            {reasons.length === 0 ? (
              <p>{t.noHandoffs}</p>
            ) : (
              <ul aria-label={t.handoffsTitle} className="space-y-1">
                {reasons.map((line) => (
                  <li key={line}>{line}</li>
                ))}
              </ul>
            )}
          </div>
          <h2 className="text-base font-semibold">{t.alertsTitle}</h2>
          {alerts.length === 0 ? (
            <p className="text-sm">{t.noAlerts}</p>
          ) : (
            <ul aria-label={t.alertsLabel} className="space-y-3">
              {alerts.map((alert, index) => (
                <li key={index} className="space-y-2 rounded border border-slate-300 bg-white p-3 text-sm">
                  <h3 className="font-semibold">{wordsFor(t.alerts, alert.code)}</h3>
                  {Object.hasOwn(t.alerts, alert.code) && <p className="break-words">{fill(t.code, { code: alert.code })}</p>}
                  <p>{fill(t.when, { when: fullWhen(alert.at) })}</p>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </section>
  );
}
