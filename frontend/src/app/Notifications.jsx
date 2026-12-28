import { useCallback, useEffect, useRef, useState } from "react";
import text from "./app-text.json";

const EVERY = 60_000;
// Asking also restarts the server's idle time, so a page nobody uses stops asking and its session can end.
const UNUSED_AFTER = 5 * 60_000;
const SIGNS_OF_USE = ["pointerdown", "pointermove", "keydown", "wheel", "visibilitychange"];
const NOTHING = { label: "", said: "" };

const wording = text.notifications;
const count = (words, n, more = "") => (n === 1 ? words.one : words.many.replace("{count}", `${n}${more}`));

// One source per role, each a route the role already has. `read` gives the words to show, "" for none:
// it takes a count or a status from the answer and nothing else, so no patient detail can reach the bar.
const SOURCES = {
  admin: {
    path: "/staff/alerts",
    href: "#/admin/alerts",
    // The server sends its newest 100 at most.
    read: ({ alerts }) => count(wording.admin, alerts.length, alerts.length >= 100 ? "+" : ""),
  },
  staff: {
    path: "/staff/handoffs",
    href: "#/staff/inbox",
    read: ({ handoffs }) => count(wording.staff, handoffs.length),
  },
  patient: {
    path: "/handoffs/current",
    href: "#/patient/chat",
    read: ({ handoff }) => (handoff ? (wording.patient[handoff.status] ?? wording.patient.open) : ""),
  },
};

// The signed-in user's notification, keyed by the session, so a sign-out or a role switch clears it.
// `peek` asks without counting as use of the session. `feed` is how the shell reaches this: `watch` hears
// the screens' own requests, so the bar agrees with the list on screen, and `refresh` asks again.
export default function Notifications({ role, peek, feed, onFollow }) {
  const source = SOURCES[role];
  const [{ label, said }, setShown] = useState(NOTHING);
  const known = useRef(null); // the last words from the server; kept over an error, which is not a change
  const started = useRef(0);
  const settled = useRef(0);

  // Opens one request. Its answer, or null for a failure, is dropped if a later request answered first.
  const open = useCallback(() => {
    const mine = ++started.current;
    return (answer) => {
      if (mine < settled.current) return;
      settled.current = mine;
      if (!answer) return setShown(NOTHING);
      const next = source.read(answer);
      const changed = known.current !== null && known.current !== next;
      known.current = next;
      setShown((was) => ({ label: next, said: changed ? next || wording.patient.none : was.said }));
    };
  }, [source]);

  useEffect(() => {
    let over = false;
    let usedAt = Date.now();
    const unused = () => Date.now() - usedAt >= UNUSED_AFTER;
    const refresh = () => {
      if (over) return;
      const settle = open();
      peek(source.path)
        .then(settle)
        .catch((e) => {
          if (e.status === 401) over = true; // the session is over; the next thing the user does says so
          settle(null);
        });
    };
    const onUse = () => {
      const back = unused();
      usedAt = Date.now();
      if (back) refresh();
    };
    const timer = setInterval(() => (unused() ? open()(null) : refresh()), EVERY);
    SIGNS_OF_USE.forEach((name) => document.addEventListener(name, onUse, { passive: true }));
    feed.current = { refresh, watch: (path, method = "GET") => (path === source.path && method === "GET" ? open() : undefined) };
    refresh();
    return () => {
      over = true;
      clearInterval(timer);
      SIGNS_OF_USE.forEach((name) => document.removeEventListener(name, onUse));
      feed.current = null;
    };
  }, [source, peek, open, feed]);

  return (
    <>
      {label && (
        <a
          href={source.href}
          aria-label={label + wording[role].goTo}
          onClick={() => onFollow(source.href)}
          className="inline-flex min-h-11 items-center rounded border border-slate-400 px-3 font-medium text-nav underline focus:outline-2 focus:outline-offset-2 focus:outline-accent"
        >
          {label}
        </a>
      )}
      {/* Always mounted and given words only on a change, so a refresh with the same answer says nothing. */}
      <p role="status" className="sr-only">
        {said}
      </p>
    </>
  );
}
