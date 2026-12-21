import { useEffect, useRef, useState } from "react";
import { api, setToken } from "../api.js";

// The host's own verification step. The phone and the code go straight to the auth API, never to
// the model.
export default function OtpStep({ onVerified, prompt = "Please verify your phone number to book." }) {
  const [phone, setPhone] = useState("");
  const [code, setCode] = useState("");
  const [sent, setSent] = useState(false);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  // A ref, not the state, so a second submit before the re-render is still refused.
  const inFlight = useRef(false);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const run = (fn) => async (event) => {
    event.preventDefault();
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError(null);
    try {
      await fn();
    } catch (err) {
      if (mounted.current) setError(err.message);
    } finally {
      inFlight.current = false;
      if (mounted.current) setBusy(false);
    }
  };

  return (
    <form
      aria-label="Verify your phone"
      className="space-y-2 rounded-lg border border-slate-300 bg-white p-3"
      onSubmit={run(async () => {
        if (!sent) {
          await api("/auth/otp/request", { method: "POST", body: { phone } });
          if (mounted.current) setSent(true);
        } else {
          const session = await api("/auth/otp/verify", { method: "POST", body: { phone, code } });
          if (!mounted.current) return;
          setToken(session.session_token);
          onVerified();
        }
      })}
    >
      <p className="text-sm">{prompt}</p>
      <label className="block text-sm">
        Phone number
        <input className="mt-1 block w-full rounded border border-slate-300 p-2" type="tel" value={phone} onChange={(e) => setPhone(e.target.value)} required />
      </label>
      {sent && (
        <label className="block text-sm">
          Code
          <input className="mt-1 block w-full rounded border border-slate-300 p-2" inputMode="numeric" autoComplete="one-time-code" value={code} onChange={(e) => setCode(e.target.value)} required />
        </label>
      )}
      {error && (
        <p role="alert" className="text-sm text-red-700">
          {error}
        </p>
      )}
      <button className="min-h-11 rounded bg-teal-700 px-4 text-white" type="submit" disabled={busy}>
        {sent ? "Verify" : "Send code"}
      </button>
    </form>
  );
}
