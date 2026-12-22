import { useEffect, useState } from "react";
import { useAdmin } from "./context.js";
import text, { fill } from "./text.js";
import { fullWhen } from "./when.js";

// Lockout alerts (GET /staff/alerts, AUTH-25). An alert carries a kind, a time and a staff user id; the
// account is named from the users list. Only those are shown, whatever else an answer may hold.
export default function Alerts() {
  const { call, headingRef } = useAdmin();
  const [data, setData] = useState(null);
  const [loadFailed, setLoadFailed] = useState(false);

  useEffect(() => {
    let gone = false; // the page was left before the lists came back: nothing is set
    Promise.all([call("/staff/alerts"), call("/admin/users"), call("/admin/branches")])
      .then(([a, u, b]) => gone || setData({ alerts: a.alerts, users: new Map(u.users.map((x) => [x.id, x])), branches: new Map(b.branches.map((x) => [x.id, x])) }))
      .catch(() => gone || setLoadFailed(true));
    return () => {
      gone = true;
    };
  }, [call]);

  return (
    <section className="space-y-4" aria-labelledby="alerts-h">
      <h1 id="alerts-h" ref={headingRef} tabIndex={-1} className="text-lg font-semibold focus:outline-none">
        {text.alerts.title}
      </h1>
      <p className="text-sm text-slate-700">{text.alerts.intro}</p>
      {loadFailed && <p className="text-sm text-red-800">{text.common.loadFailed}</p>}
      {data === null && !loadFailed && <p className="text-sm">{text.common.loading}</p>}
      {data?.alerts.length === 0 && <p className="text-sm">{text.alerts.none}</p>}
      {data?.alerts.length > 0 && (
        <ul aria-label={text.alerts.listLabel} className="space-y-3">
          {data.alerts.map((alert) => {
            const user = data.users.get(alert.user_id);
            const name = user && [user.name, user.email].filter(Boolean).join(", ");
            return (
              <li key={alert.id} className="space-y-2 rounded border border-slate-300 bg-white p-3 text-sm">
                <h2 className="text-base font-semibold">{text.alerts.kinds[alert.kind] ?? text.alerts.kinds.other}</h2>
                <p className="break-words">{user ? fill(text.alerts.account, { name }) : text.alerts.accountUnknown}</p>
                <p>{fill(text.alerts.when, { when: fullWhen(alert.created_at, data.branches.get(user?.branch_id)?.timezone) })}</p>
                {user?.locked && <p className="font-medium text-amber-900">{text.alerts.stillLocked}</p>}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
