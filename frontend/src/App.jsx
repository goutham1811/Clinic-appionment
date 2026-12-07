import { useState } from "react";
import { api, setToken } from "./api.js";
import Schedule from "./Schedule.jsx";

function Login({ onLoggedIn }) {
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
  return session ? <Schedule session={session} onSignOut={() => { setToken(null); setSession(null); }} /> : <Login onLoggedIn={setSession} />;
}
