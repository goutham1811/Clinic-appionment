import { useCallback, useEffect, useRef, useState } from "react";
import text from "./app-text.json";

const EVERY = 60_000;
// Asking also restarts the server's idle time, so a page nobody uses stops asking and its session can end.
const UNUSED_AFTER = 5 * 60_000;
const SIGNS_OF_USE = ["pointerdown", "pointermove", "keydown", "wheel", "visibilitychange"];
const NOTHING = { label: "", said: "" };

const wording = text.notifications;
const count = (words, n, more = "") => (n === 1 ? words.one : words.many.replace("{count}", `${n}${more}`));

// One source per role, from routes the role already has. `read` gives the words to show, "" for none:
// it takes a count or a status from the answers and nothing else, so no patient detail can reach the bar.
const SOURCES = {
  admin: {
    paths: ["/staff/alerts", "/admin/users"],
    href: "#/admin/alerts",
    polled: true,
    // The alerts that the Alerts screen marks as still locked. The server sends its newest 100 at most.
    read: ({ alerts, users }) => {
      const locked = new Set(users.filter((u) => u.locked).map((u) => u.id));
      const open = alerts.filter((a) => locked.has(a.user_id)).length;
      return count(wording.admin, open, open >= 100 ? "+" : "");
    },
  },
  staff: {
    paths: ["/staff/handoffs"],
    href: "#/staff/inbox",
    polled: true,
    read: ({ handoffs }) => count(wording.staff, handoffs.length),
  },
  patient: {
    paths: ["/handoffs/current"],
    href: "#/patient/chat",
    // A request counts as an open chat on the server, which then sends no SMS when staff reply.
    polled: false,
    read: ({ handoff }) => (handoff ? (wording.patient[handoff.status] ?? wording.patient.open) : ""),
  },
};

// The signed-in user's notification, keyed by the session, so a sign-out or a role switch clears it.
// `peek` asks without counting as use of the session. `feed` is how the shell reaches this: `watch` hears
// the screens' own requests, so the bar agrees with the list on screen, and `refresh` asks again.
// A source that is not polled is asked only at sign-in, by `refresh` and when its link is followed.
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
      Promise.all(source.paths.map((path) => peek(path)))
        .then((answers) => settle(Object.assign({}, ...answers)))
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
    // One list of a pair is not enough to count from: the users list, which each screen that shows or ends
    // a lock asks for, has both asked again.
    const watch = (path, method = "GET") => {
      if (method !== "GET" || path !== source.paths.at(-1)) return undefined;
      return source.paths.length === 1 ? open() : (answer) => answer && refresh();
    };
    feed.current = { refresh, watch };
    refresh();
    let timer;
    if (source.polled) {
      timer = setInterval(() => (unused() ? open()(null) : refresh()), EVERY);
      SIGNS_OF_USE.forEach((name) => document.addEventListener(name, onUse, { passive: true }));
    }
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
          onClick={() => {
            if (!source.polled) feed.current?.refresh();
            onFollow(source.href);
          }}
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
