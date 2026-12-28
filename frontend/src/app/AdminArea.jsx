import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Alerts from "../admin/Alerts.jsx";
import Audit from "../admin/Audit.jsx";
import Branches from "../admin/Branches.jsx";
import Doctors from "../admin/Doctors.jsx";
import Monitoring from "../admin/Monitoring.jsx";
import Policies from "../admin/Policies.jsx";
import Reports from "../admin/Reports.jsx";
import Retention from "../admin/Retention.jsx";
import Services from "../admin/Services.jsx";
import Shifts from "../admin/Shifts.jsx";
import Users from "../admin/Users.jsx";
import { AdminContext } from "../admin/context.js";
import adminText from "../admin/admin-text.json";
import { Confirm } from "../admin/ui.jsx";
import AdminAppointments from "./AdminAppointments.jsx";
import AdminDashboard from "./AdminDashboard.jsx";

const VIEWS = {
  alerts: Alerts,
  audit: Audit,
  branches: Branches,
  doctors: Doctors,
  monitoring: Monitoring,
  policies: Policies,
  reports: Reports,
  retention: Retention,
  services: Services,
  shifts: Shifts,
  users: Users,
};

// The admin screens inside the shell, with what admin/Admin.jsx gives them. The shell mounts a new one
// for every session and keeps it for that whole session, with `view` null while another kind of screen
// is shown, so an open enrolment survives. `signOutGuard` is asked before a sign-out: true means that
// this area is asking the admin first, and calls `onSignOut` itself.
export default function AdminArea({ view, call, dashboardHeading, signOutGuard, onSignOut, onStay }) {
  const [saved, setSaved] = useState("");
  const [error, setError] = useState("");
  const [enrolment, setEnrolment] = useState(null); // a new account's one-time secret, in memory only
  const [pending, setPending] = useState(false);
  const busy = useRef(false);
  const [leaving, setLeaving] = useState(null); // where the sign-out goes on to, while asking
  const heading = useRef(null);
  const stayButton = useRef(null);
  const shown = useRef(view);

  useEffect(() => {
    shown.current = view;
    setSaved("");
    setError("");
  }, [view]);

  useEffect(() => {
    signOutGuard.current = (target) => {
      if (!enrolment) return false;
      setLeaving({ target }); // a new object each time, so asking again moves the focus again
      return true;
    };
    return () => {
      signOutGuard.current = null;
    };
  }, [enrolment, signOutGuard]);

  useEffect(() => {
    if (leaving) stayButton.current?.focus();
  }, [leaving]);

  const keepEnrolment = useCallback((value) => {
    setEnrolment(value);
    if (!value) setLeaving(null);
  }, []);

  // One action at a time: a second click while one is running sends nothing.
  const run = useCallback(async (action) => {
    if (busy.current) return undefined;
    busy.current = true;
    setPending(true);
    setSaved("");
    setError("");
    try {
      return await action();
    } finally {
      busy.current = false;
      setPending(false);
    }
  }, []);

  // One notice at a time, and only for the screen it was raised on.
  const notify = useMemo(
    () => (kind, message) => {
      if (shown.current !== view) return;
      setSaved(kind === "error" ? "" : message);
      setError(kind === "error" ? message : "");
    },
    [view],
  );

  const View = VIEWS[view];
  const words = adminText.users;
  return (
    <AdminContext.Provider value={{ call, notify, run, pending, headingRef: heading, enrolment, keepEnrolment }}>
      <div className="mx-auto max-w-4xl space-y-4">
        {leaving && (
          <Confirm
            title={words.signOutTitle}
            body={words.enrolCloseBody}
            keep={words.signOutKeep}
            yes={words.signOutYes}
            onKeep={() => {
              setLeaving(null);
              onStay();
            }}
            onYes={() => onSignOut(leaving.target)}
            keepRef={stayButton}
          />
        )}
        {/* Mounted before any change, so a screen reader announces what is put into them. */}
        <div className="sticky top-0 z-10 space-y-1 break-words">
          <p role="status" className={saved ? "rounded bg-green-50 p-2 text-sm text-green-900" : ""}>
            {saved}
          </p>
          <p role="alert" className={error ? "rounded bg-red-50 p-2 text-sm text-red-800" : ""}>
            {error}
          </p>
        </div>
        {view === "dashboard" && <AdminDashboard call={call} heading={dashboardHeading} />}
        {view === "appointments" && <AdminAppointments call={call} heading={dashboardHeading} />}
        {View && <View key={view} />}
      </div>
    </AdminContext.Provider>
  );
}
