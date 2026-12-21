import { useEffect, useRef, useState } from "react";
import { ApiError, api, setToken } from "../api.js";
import text from "./text.js";
import { Field, primary } from "./ui.jsx";

// The staff portal's own sign-in route and the same Bearer session; only an admin is let in here.
export default function Login({ onSignedIn, notice, focusHeading }) {
  const [form, setForm] = useState({ email: "", password: "", totp_code: "" });
  const [error, setError] = useState("");
  const busy = useRef(false);
  const [pending, setPending] = useState(false);
  const heading = useRef(null);
  useEffect(() => {
    if (focusHeading) heading.current?.focus();
  }, [focusHeading]);

  async function submit(event) {
    event.preventDefault();
    if (busy.current) return;
    busy.current = true;
    setPending(true);
    setError("");
    try {
      const session = await api("/staff/auth/login", { method: "POST", body: form });
      if (session.role !== "admin") {
        // Not stored. End the server session this sign-in opened, so it does not sit unused.
        setToken(session.session_token);
        await api("/staff/auth/logout", { method: "POST" }).catch(() => {});
        setToken(null);
        setError(text.login.notAdmin);
        setForm({ ...form, password: "", totp_code: "" });
        return;
      }
      setToken(session.session_token);
      onSignedIn({ idleSeconds: session.idle_timeout_seconds });
    } catch (e) {
      setError(e instanceof ApiError ? (e.status === 401 ? text.errors.invalid_credentials : text.login.failed) : text.login.network);
      setForm({ ...form, password: "", totp_code: "" });
    } finally {
      busy.current = false;
      setPending(false);
    }
  }

  const set = (name) => (value) => setForm((f) => ({ ...f, [name]: value }));
  return (
    <main className="mx-auto mt-10 w-full max-w-sm px-4">
      <form onSubmit={submit} className="space-y-3 rounded bg-white p-6 shadow">
        <h1 ref={heading} tabIndex={-1} className="text-lg font-semibold focus:outline-none">
          {text.login.title}
        </h1>
        <p role="alert" className="text-sm text-red-700">
          {notice || error}
        </p>
        <Field label={text.login.email} type="email" value={form.email} onChange={set("email")} autoComplete="username" required />
        <Field label={text.login.password} type="password" value={form.password} onChange={set("password")} autoComplete="current-password" required />
        <Field label={text.login.code} inputMode="numeric" value={form.totp_code} onChange={set("totp_code")} autoComplete="one-time-code" required />
        <button aria-disabled={pending} className={`w-full ${primary}`}>{text.login.submit}</button>
      </form>
    </main>
  );
}
