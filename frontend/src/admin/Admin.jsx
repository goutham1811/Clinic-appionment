import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, api, setToken } from "../api.js";
import Alerts from "./Alerts.jsx";
import Branches from "./Branches.jsx";
import Doctors from "./Doctors.jsx";
import Login from "./Login.jsx";
import Policies from "./Policies.jsx";
import Services from "./Services.jsx";
import Shifts from "./Shifts.jsx";
import Users from "./Users.jsx";
import { AdminContext } from "./context.js";
import text from "./text.js";
import { Confirm, secondary } from "./ui.jsx";

// The admin portal. One page with hash routes, as the privacy pages have; the sign-in is the staff
// portal's own route and the same Bearer session, kept in memory only. Pages are added here as they
// are built: no route is listed before it exists.
const PAGES = [
  { id: "branches", label: text.nav.branches, View: Branches },
  { id: "shifts", label: text.nav.shifts, View: Shifts },
  { id: "services", label: text.nav.services, View: Services },
  { id: "doctors", label: text.nav.doctors, View: Doctors },
  { id: "policies", label: text.nav.policies, View: Policies },
  { id: "users", label: text.nav.users, View: Users },
  { id: "alerts", label: text.nav.alerts, View: Alerts },
];
const routeFromHash = () => PAGES.find((p) => `#/${p.id}` === window.location.hash) ?? PAGES[0];

export default function Admin() {
  const [session, setSession] = useState(null);
  const [page, setPage] = useState(routeFromHash);
  const [notice, setNotice] = useState("");
  const [ended, setEnded] = useState(false); // the sign-in screen was reached by signing out or expiry
  const [saved, setSaved] = useState("");
  const [error, setError] = useState("");
  // The one-time enrolment of a new account, above the pages so that moving between them keeps it: null,
  // { waiting: true } while the create runs, or the account with its secret. In memory only.
  const [enrolment, setEnrolment] = useState(null);
  const [leaving, setLeaving] = useState(false); // Sign out was pressed with an enrolment open: asking first
  const heading = useRef(null);
  const signOutButton = useRef(null);
  const stayButton = useRef(null);
  const idleTimer = useRef(null);
  const idleSeconds = useRef(null);
  const generation = useRef(0); // changes at every sign-in and sign-out, so a late answer can be told apart
  const live = useRef(false); // a session is open: a page's notice after sign-out or expiry is dropped
  const shown = useRef(page.id); // the page on screen: a notice from a page the admin has left is dropped

  useEffect(() => () => clearTimeout(idleTimer.current), []);

  useEffect(() => {
    const onHash = () => setPage(routeFromHash());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  // On arrival and on a route change, focus the page heading so a keyboard or screen-reader user
  // starts at the top of the new content.
  useEffect(() => {
    shown.current = page.id;
    if (session) heading.current?.focus();
  }, [page.id, session]);

  // Closing the question hands focus back to Sign out, unless the page already took it.
  useEffect(() => {
    if (leaving) stayButton.current?.focus();
    else if (document.activeElement === document.body) signOutButton.current?.focus();
  }, [leaving]);

  const endSession = useCallback((message) => {
    clearTimeout(idleTimer.current);
    idleSeconds.current = null;
    generation.current += 1;
    live.current = false;
    setToken(null);
    setSession(null);
    setEnrolment(null);
    setLeaving(false);
    setSaved("");
    setError("");
    setNotice(message);
    setEnded(true);
  }, []);

  // The server ends a session after the idle time it returned at sign-in; each request restarts it.
  const armIdle = useCallback(() => {
    clearTimeout(idleTimer.current);
    if (idleSeconds.current) idleTimer.current = setTimeout(() => endSession(text.session.idle), idleSeconds.current * 1000);
  }, [endSession]);

  const call = useCallback(
    async (path, options) => {
      const mine = generation.current;
      try {
        const result = await api(path, options);
        if (mine === generation.current) armIdle(); // an answer that comes after sign-out starts nothing
        return result;
      } catch (err) {
        if (mine === generation.current) {
          if (err instanceof ApiError && err.status === 401) endSession(text.session.expired);
          else armIdle();
        }
        throw err;
      }
    },
    [armIdle, endSession],
  );

  const signedIn = ({ idleSeconds: seconds }) => {
    idleSeconds.current = seconds;
    generation.current += 1;
    live.current = true;
    setSaved(""); // nothing from the session before is shown in this one
    setError("");
    setNotice("");
    setEnded(false);
    setSession({});
    armIdle();
  };

  const signOut = () => {
    api("/staff/auth/logout", { method: "POST" }).catch((e) => {
      if (e.status !== 401) setNotice(text.session.signOutFailed);
    });
    endSession("");
  };

  // Bound to its session: a create answered after sign-out never puts a secret in the next one.
  const keepEnrolment = useMemo(() => {
    const mine = generation.current;
    return (value) => {
      if (mine !== generation.current) return;
      setEnrolment(value);
      if (!value) setLeaving(false);
    };
  }, [session]);

  // One action at a time: a second click while one is running sends nothing.
  const [pending, setPending] = useState(false);
  const busy = useRef(false);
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
  // One notice at a time: a new one clears the other region. A page that answers after its session
  // ended (a 401 already signed the admin out) writes nothing.
  const notify = useCallback((kind, message) => {
    if (!live.current) return;
    setSaved(kind === "error" ? "" : message);
    setError(kind === "error" ? message : "");
  }, []);

  // Each page gets a notice of its own: an answer that comes after the admin moved to another page
  // (a slow save, say) announces nothing there. Coming back shows the list as the API has it.
  const pageNotify = useMemo(() => {
    const mine = page.id;
    return (kind, message) => {
      if (shown.current === mine) notify(kind, message);
    };
  }, [page.id, notify]);

  if (!session) return <Login onSignedIn={signedIn} notice={notice} focusHeading={ended} />;

  const { View } = page;
  return (
    <AdminContext.Provider value={{ call, notify: pageNotify, run, pending, headingRef: heading, enrolment, keepEnrolment }}>
      <header className="border-b border-slate-200 bg-white p-3">
        <div className="mx-auto flex max-w-3xl flex-wrap items-center gap-2">
          <p className="mr-2 text-sm font-semibold">{text.site.title}</p>
          <nav aria-label={text.site.navLabel} className="flex flex-wrap gap-2">
            {PAGES.map((p) => (
              <a
                key={p.id}
                href={`#/${p.id}`}
                aria-current={p.id === page.id ? "page" : undefined}
                className={`inline-flex min-h-11 items-center rounded border px-3 text-sm focus:outline-2 focus:outline-offset-2 focus:outline-teal-700 ${
                  p.id === page.id ? "border-teal-700 bg-teal-700 text-white" : "border-slate-400 text-teal-900"
                }`}
              >
                {p.label}
              </a>
            ))}
          </nav>
          {leaving ? (
            <div className="w-full">
              <Confirm
                title={text.users.signOutTitle}
                body={text.users.enrolCloseBody}
                keep={text.users.signOutKeep}
                yes={text.users.signOutYes}
                onKeep={() => setLeaving(false)}
                onYes={signOut}
                keepRef={stayButton}
              />
            </div>
          ) : (
            <button ref={signOutButton} onClick={() => (enrolment ? setLeaving(true) : signOut())} className={`ml-auto text-sm ${secondary}`}>
              {text.site.signOut}
            </button>
          )}
        </div>
      </header>
      <main className="mx-auto max-w-3xl space-y-4 p-4">
        {/* Mounted before any change, so a screen reader announces what is put into them. */}
        <div className="sticky top-0 z-10 space-y-1">
          <p role="status" className={saved ? "rounded bg-green-50 p-2 text-sm text-green-900" : ""}>
            {saved}
          </p>
          <p role="alert" className={error ? "rounded bg-red-50 p-2 text-sm text-red-800" : ""}>
            {error}
          </p>
        </div>
        <View key={page.id} />
      </main>
    </AdminContext.Provider>
  );
}
