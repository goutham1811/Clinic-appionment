import { useEffect, useState } from "react";
import { api, setToken } from "./api.js";
import Inbox from "./Inbox.jsx";
import Schedule from "./Schedule.jsx";

function Login({ onLoggedIn, notice }) {
  const [form, setForm] = useState({ email: "", password: "", totp_code: "" });
  const [error, setError] = useState("");

  async function submit(event) {
    event.preventDefault();
    setError("");
    try {
      const session = await api("/staff/auth/login", { method: "POST", body: form });
      if (session.role !== "staff") {
        setError("This portal is for front-desk staff.");
        return;
      }
      setToken(session.session_token);
      onLoggedIn(session);
    } catch (e) {
      setError(e.message);
    }
  }

  const field = (name, label, type = "text") => (
    <label className="block text-sm">
      {label}
      <input
        className="mt-1 w-full rounded border border-slate-300 px-2 py-1"
        type={type}
        value={form[name]}
        onChange={(e) => setForm({ ...form, [name]: e.target.value })}
        autoComplete="off"
      />
    </label>
  );

  return (
    <form onSubmit={submit} className="mx-auto mt-16 w-80 space-y-3 rounded bg-white p-6 shadow">
      <h1 className="text-lg font-semibold">Staff sign in</h1>
      {notice && <p role="alert" className="text-sm text-red-700">{notice}</p>}
      {field("email", "Email", "email")}
      {field("password", "Password", "password")}
      {field("totp_code", "Authenticator code")}
      {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
      <button className="w-full rounded bg-slate-800 py-1.5 text-white">Sign in</button>
    </form>
  );
}

export default function App() {
  const [session, setSession] = useState(null);
  const [view, setView] = useState("schedule");
  // The Inbox mounts on first visit and then stays mounted, so a tab switch keeps its state.
  const [inboxOpened, setInboxOpened] = useState(false);
  const [signOutNotice, setSignOutNotice] = useState("");
  const [timeZone, setTimeZone] = useState(null);
  const [branchError, setBranchError] = useState("");
  const branchId = session?.branch_id;
  useEffect(() => {
    if (branchId == null) return;
    setTimeZone(null);
    setBranchError("");
    api(`/branches/${branchId}`)
      .then((branch) => setTimeZone(branch.timezone))
      .catch(() => setBranchError("We could not load the branch timezone. Reload the page before booking or blocking time."));
  }, [branchId]);
  if (!session) return <Login onLoggedIn={setSession} notice={signOutNotice} />;
  const signOut = () => {
    // The request takes the token before it is cleared. The browser signs out at once, whether or
    // not the server answers. A session the server did not end stays valid for as long as its token
    // is in use, so the sign-in form reports a failure. A 401 means the session had already ended.
    setSignOutNotice("");
    api("/staff/auth/logout", { method: "POST" }).catch((e) => {
      if (e.status !== 401) setSignOutNotice("We could not confirm the sign-out on the server.");
    });
    setToken(null);
    setSession(null);
    setView("schedule");
    setInboxOpened(false);
  };
  const showInbox = () => {
    setView("inbox");
    setInboxOpened(true);
  };
  return (
    <>
      <nav aria-label="Portal" className="mx-auto flex max-w-5xl gap-4 px-4 pt-4 text-sm">
        <button onClick={() => setView("schedule")} aria-current={view === "schedule"} className="underline">Schedule</button>
        <button onClick={showInbox} aria-current={view === "inbox"} className="underline">Inbox</button>
        <button onClick={signOut} className="ml-auto underline">Sign out</button>
      </nav>
      {inboxOpened && <Inbox active={view === "inbox"} timeZone={timeZone} branchError={branchError} />}
      {view === "schedule" && <Schedule timeZone={timeZone} branchError={branchError} />}
    </>
  );
}
