import { useEffect, useRef, useState } from "react";
import { ApiError, api, setToken } from "../api.js";
import OtpStep from "../chat/OtpStep.jsx";
import legal from "../legal-text.json";
import DeleteData from "./DeleteData.jsx";
import Memory from "./Memory.jsx";
import Notice from "./Notice.jsx";
import SmsReminders from "./SmsReminders.jsx";

// The patient privacy pages. One page, four hash routes (no server rewrite needed). Signing in is the
// chat's own phone-code step and the same server session; the token lives in memory only.
const PAGES = [
  { id: "memory", label: "What the assistant remembers", needsSignIn: true, View: Memory },
  { id: "delete", label: "Delete my data", needsSignIn: true, View: DeleteData },
  { id: "sms", label: "SMS reminders", needsSignIn: true, View: SmsReminders },
  { id: "notice", label: "Privacy notice", needsSignIn: false, View: Notice },
];

const routeFromHash = () => PAGES.find((p) => `#/${p.id}` === window.location.hash) ?? PAGES[0];

export default function Privacy() {
  const [page, setPage] = useState(routeFromHash);
  const [signedIn, setSignedIn] = useState(false);
  const [notice, setNotice] = useState(null);
  const [deleted, setDeleted] = useState(false); // keeps the confirmation on screen after sign-out
  const heading = useRef(null);
  const first = useRef(true);

  useEffect(() => {
    const onHash = () => {
      setPage(routeFromHash());
      setDeleted(false);
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  // After a route change, move focus to the new page's heading so a keyboard or screen-reader user
  // starts at the top of the new content. Not on first load.
  useEffect(() => {
    if (first.current) first.current = false;
    else heading.current?.focus();
  }, [page.id, signedIn]);

  const signOut = (message = null) => {
    setToken(null);
    setSignedIn(false);
    setNotice(message);
  };

  // Every call to the account routes goes through here. A refused session ends the sign-in and
  // clears the screen; the error text is the server's own message, never the patient's data.
  const call = async (path, options) => {
    try {
      return await api(path, options);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) signOut(err.message);
      throw err;
    }
  };

  const { View } = page;
  const needSignIn = page.needsSignIn && !signedIn && !(page.id === "delete" && deleted);

  return (
    <div className="mx-auto max-w-xl">
      <header className="border-b border-slate-200 bg-white p-3">
        <p className="text-sm font-semibold">Your privacy</p>
        <nav aria-label="Privacy pages" className="mt-2 flex flex-wrap gap-2">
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
      </header>
      <main className="space-y-4 p-4">
        <p role="note" className="rounded bg-red-50 px-3 py-1 text-xs text-red-800">
          If this is a medical emergency, call 112 or 108 now.
        </p>
        {notice && <p role="alert" className="rounded bg-amber-50 p-2 text-sm">{notice}</p>}
        <p className="text-xs text-slate-700">{legal.draftLabel}</p>
        {needSignIn ? (
          <div className="space-y-3">
            <h1 ref={heading} tabIndex={-1} className="text-lg font-semibold focus:outline-none">
              {page.label}
            </h1>
            <OtpStep
              prompt="Please verify your phone number to see this page."
              onVerified={() => {
                setNotice(null);
                setDeleted(false);
                setSignedIn(true);
              }}
            />
          </div>
        ) : (
          <View
            heading={heading}
            call={call}
            onDeleted={() => {
              setDeleted(true);
              signOut();
            }}
          />
        )}
      </main>
    </div>
  );
}
