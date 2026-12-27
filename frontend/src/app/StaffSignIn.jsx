import { useEffect, useRef, useState } from "react";
import { ApiError, api } from "../api.js";
import adminText from "../admin/admin-text.json";
import { Field, primary } from "../admin/ui.jsx";
import text from "./app-text.json";

// One form for front-desk staff and administrators; the role the server returns chooses the menu.
// `onRefused` ends a server session that this page will not use.
export default function StaffSignIn({ onSignedIn, onRefused }) {
  const [form, setForm] = useState({ email: "", password: "", totp_code: "" });
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const busy = useRef(false);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const refuse = (message) => {
    setError(message);
    setForm((f) => ({ ...f, password: "", totp_code: "" }));
  };

  async function submit(event) {
    event.preventDefault();
    if (busy.current) return;
    busy.current = true;
    setPending(true);
    setError("");
    try {
      const session = await api("/staff/auth/login", { method: "POST", body: form });
      if (!mounted.current) onRefused(session); // the form was left meanwhile: nobody is signed in
      else if (!["staff", "admin"].includes(session.role)) {
        onRefused(session);
        refuse(text.signIn.unsupported);
      } else onSignedIn(session);
    } catch (e) {
      if (!(e instanceof ApiError)) refuse(adminText.login.network);
      else refuse(e.status === 401 ? adminText.errors.invalid_credentials : adminText.login.failed);
    } finally {
      busy.current = false;
      setPending(false);
    }
  }

  const set = (name) => (value) => setForm((f) => ({ ...f, [name]: value }));
  const words = adminText.login;
  return (
    <form onSubmit={submit} aria-label={text.signIn.staff} className="space-y-3 rounded-lg border border-line bg-white p-4">
      <p className="text-sm">{text.signIn.staffPrompt}</p>
      <p role="alert" className="text-sm text-red-700">
        {error}
      </p>
      <Field label={words.email} type="email" value={form.email} onChange={set("email")} autoComplete="username" required />
      <Field label={words.password} type="password" value={form.password} onChange={set("password")} autoComplete="current-password" required />
      <Field label={words.code} inputMode="numeric" value={form.totp_code} onChange={set("totp_code")} autoComplete="one-time-code" required />
      <button aria-disabled={pending} className={`w-full ${primary}`}>{words.submit}</button>
    </form>
  );
}
