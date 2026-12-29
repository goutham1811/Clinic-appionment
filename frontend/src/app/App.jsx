import { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, api, getToken, setToken } from "../api.js";
import adminText from "../admin/admin-text.json";
import Chat from "../chat/Chat.jsx";
import legal from "../legal-text.json";
import text from "./app-text.json";
import { APPOINTMENT, MENUS, afterSignIn, homeOf, resolve } from "./menu.js";
import MyAppointments from "./MyAppointments.jsx";
import PatientDashboard from "./PatientDashboard.jsx";
import Notifications from "./Notifications.jsx";
import PrivacyScreen from "./PrivacyScreen.jsx";
import { AreaBoundary, Heading, Message, PatientSignIn, SignInLinks, SignInPage, SwitchUser } from "./Screens.jsx";
import StaffSignIn from "./StaffSignIn.jsx";

const StaffArea = lazy(() => import("./StaffArea.jsx"));
const AdminArea = lazy(() => import("./AdminArea.jsx"));

const HOME = "#/";
const CHAT = "#/patient/chat";
const STAFF_SIGN_IN = "#/sign-in/staff";
const PATIENT_SIGN_IN = "#/sign-in/patient";
const DESKTOP = "(min-width: 64rem)"; // Tailwind's `lg`, where the sidebar is always shown
const headerButton =
  "inline-flex min-h-11 items-center rounded border border-slate-400 px-3 text-sm font-medium text-nav focus:outline-2 focus:outline-offset-2 focus:outline-accent";

// Ends one session on the server. The request takes its token at once, so whoever is signed in keeps theirs.
function logout(token) {
  const before = getToken();
  setToken(token);
  const answer = api("/staff/auth/logout", { method: "POST" });
  setToken(before);
  return answer;
}

// The one signed-in user of this page, in memory only: a reload signs out. `session` is what is on
// screen; `current` is the same, known at once to an answer that arrives late.
function useSession({ go, setNotice, shownHash, feed }) {
  const [session, setSession] = useState(null);
  const current = useRef(null);
  const lastId = useRef(0);
  // Counts up whenever the chat must start empty: at each sign-in form and each sign-out. The chat's own
  // phone check and its own end of session (`inChat`) leave it, because the chat is still in use.
  const [chatId, setChatId] = useState(0);

  const end = useCallback(
    (message, target, { inChat = false } = {}) => {
      clearTimeout(current.current?.timer);
      current.current = null;
      setToken(null);
      setSession(null);
      if (!inChat) setChatId((n) => n + 1);
      go(target);
      setNotice(message);
    },
    [go, setNotice],
  );

  // The server ends a staff session after the idle time it gave at sign-in; each request restarts it.
  const armIdle = useCallback(() => {
    const mine = current.current;
    clearTimeout(mine.timer);
    if (mine.idleSeconds) mine.timer = setTimeout(() => end(adminText.session.idle, STAFF_SIGN_IN), mine.idleSeconds * 1000);
  }, [end]);

  const start = useCallback(
    ({ role, token, branchId, idleSeconds, inChat = false, target = homeOf(role) }) => {
      lastId.current += 1;
      current.current = { id: lastId.current, role, token, idleSeconds };
      setToken(token);
      setSession({ id: lastId.current, role, branchId });
      if (!inChat) setChatId((n) => n + 1);
      go(inChat ? CHAT : target);
      setNotice("");
      armIdle();
    },
    [armIdle, go, setNotice],
  );

  const signOut = useCallback(
    (target) => {
      const { token } = current.current;
      // Patients have no sign-out route on the server: their session ends here and expires there.
      if (session.role !== "patient") {
        logout(token).catch((e) => {
          if (e.status !== 401 && !current.current) setNotice(adminText.session.signOutFailed);
        });
      }
      end("", target);
    },
    [end, session, setNotice],
  );

  // The chat dropped the token itself, by New chat or because the server ended the session.
  const chatEnded = useCallback(() => {
    if (current.current) end("", CHAT, { inChat: true });
  }, [end]);

  // A patient whose session is over stays on the screen if a visitor has it too, where it asks for the
  // phone code again; from any other screen they go to the sign-in form.
  const endPatient = useCallback(
    (message) => end(message, resolve("visitor", shownHash.current).kind === "screen" ? shownHash.current : PATIENT_SIGN_IN),
    [end, shownHash],
  );

  // Bound to its session. After that session ends it sends nothing, and what was still on its way is
  // dropped, so no screen ever asks with, or shows, another user's session.
  const id = session?.id;
  const [call, peek] = useMemo(() => {
    const checkCurrent = () => {
      if (current.current?.id !== id) throw new ApiError(0, { code: "session_over" });
    };
    const ask = async (path, options) => {
      checkCurrent();
      const settle = feed.current?.watch(path, options?.method);
      let result;
      try {
        result = await api(path, options);
      } catch (e) {
        checkCurrent();
        settle?.(null);
        if (!(e instanceof ApiError && e.status === 401)) armIdle();
        else if (current.current?.role === "patient") endPatient(e.message);
        else end(adminText.session.expired, STAFF_SIGN_IN);
        throw e;
      }
      checkCurrent();
      armIdle();
      settle?.(result);
      return result;
    };
    // For what the page asks by itself: it neither restarts the idle time nor ends the session.
    const askQuietly = async (path) => {
      checkCurrent();
      return api(path);
    };
    return [ask, askQuietly];
  }, [id, armIdle, end, endPatient, feed]);

  return { session, start, signOut, endPatient, call, peek, chatId, chatEnded };
}

function Sections({ item, screen }) {
  if (item.screens.length < 2) return null;
  return (
    <nav aria-label={text.shell.sectionsLabel.replace("{name}", item.label)} className="mx-auto mb-4 flex max-w-5xl flex-wrap gap-2">
      {item.screens.map((s) => (
        <a
          key={s.path}
          href={`#/${s.path}`}
          aria-current={s === screen ? "page" : undefined}
          className={`inline-flex min-h-11 items-center rounded border px-3 text-sm focus:outline-2 focus:outline-offset-2 focus:outline-accent ${
            s === screen ? "border-nav bg-nav font-semibold text-white underline" : "border-slate-400 bg-white text-nav"
          }`}
        >
          {s.title}
        </a>
      ))}
    </nav>
  );
}

export default function App() {
  const [hash, setHash] = useState(window.location.hash);
  const shownHash = useRef(hash);
  const [notice, setNotice] = useState("");
  const [open, setOpen] = useState(false); // the phone drawer
  const main = useRef(null);
  const heading = useRef(null); // set by a screen that wants focus at its heading
  const nav = useRef(null);
  const menuButton = useRef(null);
  const signOutButton = useRef(null);
  const signOutGuard = useRef(null); // set by the admin area while it has something to lose
  const feed = useRef(null); // set by the notifications while someone is signed in
  const arrived = useRef(false);

  // A notice belongs to the screen it was raised on.
  const show = useCallback((next) => {
    if (next === shownHash.current) return;
    shownHash.current = next;
    setHash(next);
    setNotice("");
    setOpen(false);
  }, []);
  const go = useCallback(
    (next) => {
      window.location.hash = next;
      show(next);
    },
    [show],
  );
  useEffect(() => {
    const onHash = () => show(window.location.hash);
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, [show]);

  const { session, start, signOut, endPatient, call, peek, chatId, chatEnded } = useSession({ go, setNotice, shownHash, feed });
  const role = session?.role ?? "visitor";
  const route = resolve(role, hash);
  const { item, screen } = route;
  const title =
    {
      screen: screen?.title,
      "sign-in": session ? text.switchUser.title : text.signIn[route.who],
      denied: text.denied.title,
    }[route.kind] ?? text.notFound.title;

  const askSignOut = (target) => {
    setOpen(false);
    if (!signOutGuard.current?.(target)) signOut(target);
  };

  // A link above the content was followed. If its screen is already open no move follows, so focus goes now.
  const follow = (same) => {
    setOpen(false);
    main.current.removeAttribute("inert"); // still set until the next render, and it refuses focus
    ((same && heading.current) || main.current).focus();
  };

  useEffect(() => {
    document.title = `${title} · ${text.shell.name}`;
  }, [title]);

  // After a move the keyboard and screen-reader user starts at the new content; not on page load.
  useEffect(() => {
    if (arrived.current) (heading.current ?? main.current).focus();
    arrived.current = true;
  }, [hash, session?.id]);

  useEffect(() => {
    if (!open) return undefined;
    nav.current.querySelector("a").focus();
    const desktop = window.matchMedia(DESKTOP);
    const close = () => setOpen(false);
    const onKey = (event) => {
      if (event.key !== "Escape") return;
      close();
      menuButton.current.focus();
    };
    desktop.addEventListener("change", close);
    document.addEventListener("keydown", onKey);
    return () => {
      desktop.removeEventListener("change", close);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const view = screen?.view ?? null;
  const areaTitle = view && title;
  const chatShown = screen?.path === "patient/chat";
  return (
    <div className="flex h-dvh flex-col lg:pl-64">
      <a
        href="#main"
        onClick={(event) => {
          event.preventDefault(); // the address holds the screen, so the link must not change it
          setOpen(false);
          main.current.focus();
        }}
        className="sr-only focus:not-sr-only focus:absolute focus:left-2 focus:top-2 focus:z-40 focus:rounded focus:bg-white focus:p-3 focus:text-nav focus:outline-2 focus:outline-accent"
      >
        {text.shell.skip}
      </a>

      <div className="relative z-20 shrink-0">
        <header className="flex flex-wrap items-center gap-x-4 gap-y-1 border-b border-line bg-white px-4 py-2">
          <button
            ref={menuButton}
            aria-expanded={open}
            aria-controls="main-menu"
            onClick={() => setOpen(!open)}
            className={`${headerButton} lg:hidden`}
          >
            {text.shell.menu}
          </button>
          <p className="font-semibold text-nav">{text.shell.name}</p>
          {/* Mounted before any change, so a screen reader announces what is put into it. */}
          <section aria-label={text.shell.notifications} className="flex flex-wrap items-center gap-2 text-sm max-lg:order-last lg:ml-auto">
            <p role="alert" className={notice ? "rounded border border-red-300 bg-red-50 p-2 text-red-800" : ""}>
              {notice}
            </p>
            {session && <Notifications key={session.id} role={role} peek={peek} feed={feed} onFollow={(to) => follow(to === hash)} />}
          </section>
          <p className="text-sm max-lg:ml-auto">{text.profile[role]}</p>
          {session && (
            <button ref={signOutButton} onClick={() => askSignOut(HOME)} className={headerButton}>
              {text.shell.signOut}
            </button>
          )}
        </header>
        <p className="border-b border-red-200 bg-red-50 px-4 py-2 text-sm font-medium text-red-900">{legal.site.emergency}</p>
        <nav
          ref={nav}
          id="main-menu"
          aria-label={text.shell.navLabel}
          className={`absolute left-0 top-full h-[calc(100dvh-100%)] w-72 max-w-full flex-col gap-1 overflow-y-auto bg-nav p-3 lg:fixed lg:top-0 lg:flex lg:h-dvh lg:w-64 ${open ? "flex" : "hidden"}`}
        >
          {MENUS[role].map((entry) => (
            <a
              key={entry.label}
              href={`#/${entry.screens[0].path}`}
              aria-current={entry === item ? "page" : undefined}
              onClick={() => follow(entry === item)}
              className={`flex min-h-11 items-center rounded border-l-4 px-3 text-white focus:outline-2 focus:-outline-offset-2 focus:outline-white ${
                entry === item ? "border-white bg-nav-active font-bold" : "border-transparent hover:bg-nav-active"
              }`}
            >
              {entry.label}
            </a>
          ))}
        </nav>
      </div>
      {open && <div className="fixed inset-0 z-10 bg-slate-900/50 lg:hidden" onClick={() => setOpen(false)} />}

      <main
        ref={main}
        id="main"
        tabIndex={-1}
        aria-label={title}
        inert={open ? "" : undefined}
        className="relative min-h-72 flex-1 overflow-y-auto p-4 focus:outline-none"
      >
        {screen && <Sections item={item} screen={screen} />}
        {route.kind === "denied" && <Message title={title}>{session ? text.denied.body : text.denied.visitor}</Message>}
        {route.kind === "not-found" && <Message title={title}>{text.notFound.body}</Message>}
        {route.kind === "sign-in" && session && <SwitchUser role={role} onSwitch={() => askSignOut(hash)} />}
        {route.kind === "sign-in" && !session && (
          <SignInPage title={title}>
            {route.who === "staff" ? (
              <StaffSignIn
                onSignedIn={(s) => start({ role: s.role, token: s.session_token, branchId: s.branch_id, idleSeconds: s.idle_timeout_seconds, target: afterSignIn(s.role, hash) })}
                onRefused={(s) => logout(s.session_token).catch(() => {})}
              />
            ) : (
              <PatientSignIn onSignedIn={() => start({ role: "patient", token: getToken() })} />
            )}
          </SignInPage>
        )}
        {/* In the patient's menu only, and keyed by the session, so a sign-out clears all of it. */}
        {screen?.appointments && <MyAppointments key={session.id} heading={heading} call={call} wanted={hash.split(APPOINTMENT)[1]} />}
        {screen?.figures && <PatientDashboard key={session.id} heading={heading} call={call} />}
        {/* Not keyed by the session: a deletion ends it, and its confirmation must stay on screen. */}
        {screen?.privacy && (
          <PrivacyScreen
            key={screen.privacy}
            view={screen.privacy}
            title={title}
            heading={heading}
            signedIn={role === "patient"}
            call={call}
            onVerified={() => start({ role: "patient", token: getToken(), target: hash })}
            onDeleted={() => endPatient(legal.deletion.signedOut)}
          />
        )}
        {/* Mounted while another screen is shown, so the conversation is kept, and never for staff or admins. */}
        {(role === "visitor" || role === "patient") && (
          <div hidden={!chatShown} className="flex h-full min-h-96 flex-col gap-3">
            {chatShown && (
              <div className="flex flex-wrap items-center justify-between gap-x-6">
                <Heading>{title}</Heading>
                {!session && <SignInLinks />}
              </div>
            )}
            <Chat
              key={chatId}
              active={chatShown}
              onVerified={() => start({ role: "patient", token: getToken(), inChat: true })}
              onSessionEnded={chatEnded}
              onAnswered={() => feed.current?.refresh()}
            />
          </div>
        )}
        {/* The signed-in role's own screens, mounted for the whole session and never for another role. */}
        {(role === "staff" || role === "admin") && (
          <AreaBoundary key={session.id} title={areaTitle}>
            <Suspense
              fallback={
                areaTitle && (
                  <>
                    <Heading>{title}</Heading>
                    <p role="status">{text.shell.loading}</p>
                  </>
                )
              }
            >
              {role === "staff" ? (
                <StaffArea view={view} call={call} branchId={session.branchId} dashboardHeading={heading} />
              ) : (
                <AdminArea
                  view={view}
                  call={call}
                  dashboardHeading={heading}
                  signOutGuard={signOutGuard}
                  onSignOut={signOut}
                  onStay={() => signOutButton.current?.focus()}
                />
              )}
            </Suspense>
          </AreaBoundary>
        )}
      </main>
    </div>
  );
}
