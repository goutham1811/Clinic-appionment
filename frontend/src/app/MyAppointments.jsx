import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AdminContext } from "../admin/context.js";
import { fill } from "../admin/text.js";
import { Confirm, Field, Select, holdsFocus, ignoreSecondPress, primary, secondary, useFocusTargets } from "../admin/ui.jsx";
import AppointmentCalendar from "./AppointmentCalendar.jsx";
import { AnswerState, card, day, inWords, useAnswer } from "./Dashboard.jsx";
import text from "./app-text.json";

const t = text.appointments;
const STATUSES = text.dashboard.chart.statuses;
const NO_FILTERS = { status: "", from: "", to: "" };

// Which time to move to. The times come from the backend for the appointment's own branch and service;
// choosing one only asks for the change, which waits for Confirm.
function TimePicker({ row, call, run, pending, onChosen, onClose, dateRef }) {
  const [date, setDate] = useState(row.date);
  const [found, setFound] = useState(null); // { date, slots, truncated, message }
  const [token, setToken] = useState("");
  const [state, setState] = useState({ loading: false, error: "" });

  const find = async () => {
    setFound(null);
    setToken("");
    setState({ loading: true, error: "" });
    const query = new URLSearchParams({ branch_id: row.branch_id, service_id: row.service_id, date_from: date, date_to: date, limit: 200 });
    try {
      const data = await call(`/availability?${query}`);
      setFound({ date, slots: data.slots, truncated: data.truncated, message: data.coverage?.message });
      setState({ loading: false, error: "" });
    } catch (e) {
      setState({ loading: false, error: inWords(e, t.timesFailed) });
    }
  };
  const submit = (action) => (event) => {
    event.preventDefault();
    run(action);
  };
  const p = t.picker;
  let status = "";
  if (state.loading) status = p.loading;
  else if (found?.slots.length === 0) status = found.message || fill(p.none, { date: day(found.date) });
  else if (found) status = `${fill(p.found, { date: day(found.date), count: found.slots.length })}${found.truncated ? ` ${p.more}` : ""}`;

  return (
    <div role="group" aria-label={p.title} onKeyDown={(e) => e.key === "Escape" && !pending && onClose()} className="space-y-3 rounded border border-line bg-page p-3 text-sm">
      <p className="font-semibold">{p.title}</p>
      <p>{fill(p.current, { label: row.label })}</p>
      <form onSubmit={submit(find)} className="flex flex-wrap items-end gap-3">
        <Field label={p.date} type="date" required value={date} onChange={setDate} inputRef={dateRef} />
        <button aria-disabled={pending} className={secondary}>
          {p.show}
        </button>
      </form>
      <p role="status">{status}</p>
      <p role="alert" className="text-red-800">
        {state.error}
      </p>
      {found?.slots.length > 0 && (
        <form
          onSubmit={submit(async () => {
            if (!(await onChosen(token))) await find(); // refused: the times on screen may be old
          })}
          className="flex flex-wrap items-end gap-3"
        >
          <Select
            id={`new-time-${row.id}`}
            label={p.time}
            empty={p.choose}
            required
            value={token}
            onChange={setToken}
            options={found.slots.map((slot) => ({ id: slot.slot_token, label: fill(p.slot, { label: slot.label, doctor: slot.doctor_name }) }))}
          />
          <button aria-disabled={pending} className={primary}>
            {p.next}
          </button>
        </form>
      )}
      <button type="button" onClick={() => pending || onClose()} aria-disabled={pending} className={secondary}>
        {p.close}
      </button>
    </div>
  );
}

function Appointment({ row, picker, pending, onReschedule, onCancel, buttonRef, itemRef }) {
  const about = (action) => fill(t.about, { action, service: row.service_name, label: row.label });
  return (
    <li ref={itemRef} tabIndex={itemRef && -1} className="space-y-2 rounded border border-line p-3 focus:outline-2 focus:outline-offset-2 focus:outline-accent">
      <p className="font-medium">{row.label}</p>
      <p className="text-sm">{fill(t.with, { service: row.service_name, doctor: row.doctor_name })}</p>
      <p className="text-sm">{row.branch_name}</p>
      <p className="text-sm font-medium">{fill(t.statusIs, { status: STATUSES[row.status] })}</p>
      {row.can_change && !picker && (
        <div className="flex flex-wrap gap-2 text-sm">
          <button ref={buttonRef} onClick={onReschedule} aria-disabled={pending} aria-label={about(t.reschedule)} className={secondary}>
            {t.reschedule}
          </button>
          <button onClick={onCancel} aria-disabled={pending} aria-label={about(t.cancel)} className={secondary}>
            {t.cancel}
          </button>
        </div>
      )}
      {row.can_change && picker}
    </li>
  );
}

// A time the chat holds for a new booking. Escape does nothing here: releasing the time gives it up.
function HeldBooking({ held, lapsed, pending, confirmRef, onConfirm, onDiscard, onHoldAgain }) {
  const words = t.waiting.booking;
  return (
    <div role="group" aria-label={words.title} onClickCapture={ignoreSecondPress} className={`${card} text-sm`}>
      <p className="font-semibold">{words.title}</p>
      <p>{fill(t.waiting.body, { service: held.service_name, doctor: held.doctor_name, label: held.label })}</p>
      <div className="flex flex-wrap gap-2">
        {lapsed ? (
          <button ref={confirmRef} onClick={onHoldAgain} aria-disabled={pending} className={primary}>
            {words.holdAgain}
          </button>
        ) : (
          <>
            <button ref={confirmRef} onClick={onConfirm} aria-disabled={pending} className={primary}>
              {words.yes}
            </button>
            <button onClick={onDiscard} aria-disabled={pending} className={secondary}>
              {words.keep}
            </button>
          </>
        )}
      </div>
    </div>
  );
}

// The account's appointments, and what waits for its Confirm. The Dashboard counts the same answers.
export function useMyAppointments(call, landing) {
  const load = useCallback(async () => {
    const [list, waiting] = await Promise.all([call("/appointments"), call("/pending-action")]);
    return { rows: list.appointments, waiting };
  }, [call]);
  return useAnswer(load, landing);
}

// The signed-in patient's own appointments (#229). The backend decides whose they are, which can change
// and whether a change is allowed. A change is asked for first and waits; only Confirm makes it, and the
// list is read again after every action. Mounted for one session, so a sign-out clears it. `wanted` is the
// id of the appointment the address names, if any.
export default function MyAppointments({ heading, call, wanted }) {
  const answer = useMyAppointments(call, heading);
  const [view, setView] = useState("list");
  const [filters, setFilters] = useState(NO_FILTERS);
  const [notice, setNotice] = useState({ done: "", error: "" });
  const [picking, setPicking] = useState(null); // the id of the appointment whose new time is being chosen
  const [lapsed, setLapsed] = useState(null); // a held time that ran out and may be held again
  const [pending, setPending] = useState(false);
  const busy = useRef(false);
  const root = useRef(null);
  const { register, focusAfterRender } = useFocusTargets();
  const admin = useMemo(() => ({ notify: () => setNotice((n) => ({ ...n, done: "" })) }), []);

  // One action at a time: a second press while one runs does nothing.
  const run = async (action) => {
    if (busy.current) return;
    busy.current = true;
    setPending(true);
    try {
      await action();
    } finally {
      busy.current = false;
      setPending(false);
    }
  };

  // Sends one request, then reads the list again whether it was accepted or refused. Focus follows only
  // if it is still on this screen's content.
  const send = async (path, { body, done, focus = "list", onRefused } = {}) => {
    setNotice({ done: "", error: "" });
    const next = { done: "", error: "" };
    let accepted = true;
    try {
      const result = await call(path, { method: "POST", body });
      next.done = done ? done(result) : "";
      setLapsed(null);
    } catch (e) {
      accepted = false;
      next.error = inWords(e, t.actionFailed);
      onRefused?.(e);
    }
    const loaded = (await answer.retry()) === true;
    if (accepted) setPicking(null);
    if (holdsFocus(root.current)) focusAfterRender(accepted && loaded ? focus : "list");
    setNotice(next);
    return accepted;
  };

  const cancel = (row) =>
    run(() => {
      setPicking(null);
      return send(`/appointments/${row.id}/cancel`, { focus: "waiting" });
    });

  const { rows, waiting } = answer.data ?? { rows: null, waiting: null };
  const wantedItem = useRef(null);
  const listed = rows !== null;
  // Once the list is in, the appointment the address names takes the focus, if it is still where the
  // screen put it. One the account does not have changes nothing.
  useEffect(() => {
    if (listed && holdsFocus(heading.current)) wantedItem.current?.focus();
  }, [listed, wanted, heading]);
  const held = waiting ?? lapsed;
  const base = held && `${held.type === "booking" ? "/holds" : "/pending-actions"}/${held.id}`;
  const confirm = () =>
    run(() =>
      send(`${base}/confirm`, {
        done: (result) => result.message,
        onRefused: (e) => setLapsed(e.detail?.hold_again_available === true ? held : null),
      }),
    );
  // A request already confirmed elsewhere is answered as it is, not discarded.
  const discard = () =>
    run(() => send(`${base}/discard`, { done: (result) => (result.status === "confirmed" ? t.waiting.alreadyConfirmed : t.waiting[held.type].discarded) }));
  const holdAgain = () => run(() => send(`${base}/hold-again`, { focus: "waiting", onRefused: () => setLapsed(null) }));

  const set = (name) => (value) => setFilters((f) => ({ ...f, [name]: value }));
  // Dates are the branch's own "YYYY-MM-DD", so they compare as text.
  const matching = useMemo(
    () =>
      (rows ?? []).filter(
        (row) => (!filters.status || row.status === filters.status) && (!filters.from || row.date >= filters.from) && (!filters.to || row.date <= filters.to),
      ),
    [rows, filters],
  );

  const renderRows = (list) => (
    <ul className="space-y-3">
      {list.map((row) => (
        <Appointment
          key={row.id}
          row={row}
          pending={pending}
          buttonRef={register(`reschedule-${row.id}`)}
          itemRef={String(row.id) === wanted ? wantedItem : undefined}
          onCancel={() => cancel(row)}
          onReschedule={() => {
            if (busy.current) return;
            setNotice({ done: "", error: "" });
            setPicking(row.id);
            focusAfterRender("date");
          }}
          picker={
            picking === row.id && (
              <TimePicker
                row={row}
                call={call}
                run={run}
                pending={pending}
                dateRef={register("date")}
                onChosen={(token) => send(`/appointments/${row.id}/reschedule`, { body: { slot_token: token }, focus: "waiting" })}
                onClose={() => {
                  setPicking(null);
                  focusAfterRender(`reschedule-${row.id}`);
                }}
              />
            )
          }
        />
      ))}
    </ul>
  );
  const group = (title, list) =>
    list.length > 0 && (
      <section aria-label={title} className="space-y-2">
        <h3 className="font-semibold text-nav">{title}</h3>
        {renderRows(list)}
      </section>
    );

  return (
    <AdminContext.Provider value={admin}>
      <div ref={root} className="mx-auto max-w-4xl space-y-4">
        <h1 ref={heading} tabIndex={-1} className="text-xl font-semibold text-nav focus:outline-none">
          {t.title}
        </h1>
        <p className="text-sm text-slate-700">{t.intro}</p>
        <p role="status" className={notice.done ? "rounded border border-green-700 bg-green-50 p-2 text-green-900" : ""}>
          {notice.done}
        </p>
        <p role="alert" className={notice.error ? "rounded border border-red-300 bg-red-50 p-2 text-red-800" : ""}>
          {notice.error}
        </p>
        {rows && held?.type === "booking" && (
          <HeldBooking
            key={held.id}
            held={held}
            lapsed={!waiting}
            pending={pending}
            confirmRef={register("waiting")}
            onConfirm={confirm}
            onDiscard={discard}
            onHoldAgain={holdAgain}
          />
        )}
        {rows && waiting && waiting.type !== "booking" && (
          <Confirm
            key={waiting.id}
            title={t.waiting[waiting.type].title}
            body={`${fill(t.waiting.body, { service: waiting.service_name, doctor: waiting.doctor_name, label: waiting.label })} ${t.waiting.ends}`}
            keep={t.waiting[waiting.type].keep}
            yes={t.waiting[waiting.type].yes}
            keepRef={register("waiting")}
            pending={pending}
            onKeep={discard}
            onYes={confirm}
          />
        )}
        <section aria-label={t.listTitle} className={card}>
          <h2 ref={register("list")} tabIndex={-1} className="text-base font-semibold text-nav focus:outline-none">
            {t.listTitle}
          </h2>
          <AnswerState answer={answer} failed={t.failed} />
          {rows?.length === 0 && (
            <p>
              {t.none}{" "}
              <a href="#/patient/chat" className="inline-flex min-h-11 items-center font-medium text-accent underline">
                {t.book}
              </a>
            </p>
          )}
          {rows?.length > 0 && (
            <>
              <div role="group" aria-label={t.views} className="flex flex-wrap gap-2 text-sm">
                {["list", "calendar"].map((name) => (
                  <button key={name} aria-pressed={view === name} onClick={() => setView(name)} className={view === name ? primary : secondary}>
                    {t[name]}
                  </button>
                ))}
              </div>
              <div role="group" aria-label={t.filters} className="flex flex-wrap items-end gap-3">
                <Select
                  id="appointment-status"
                  label={t.status}
                  empty={t.anyStatus}
                  options={Object.entries(STATUSES).map(([id, label]) => ({ id, label }))}
                  value={filters.status}
                  onChange={set("status")}
                />
                <Field label={t.from} type="date" value={filters.from} onChange={set("from")} />
                <Field label={t.to} type="date" value={filters.to} onChange={set("to")} />
                <button onClick={() => setFilters(NO_FILTERS)} className={`${secondary} text-sm`}>
                  {t.clear}
                </button>
              </div>
              <p role="status" className="text-sm text-slate-700">
                {matching.length > 0 ? fill(t.shown, { shown: matching.length, all: rows.length }) : t.noMatch}
              </p>
              {matching.length > 0 &&
                (view === "calendar" ? (
                  <AppointmentCalendar rows={matching} renderRows={renderRows} />
                ) : (
                  <>
                    {group(t.upcoming, matching.filter((row) => row.can_change))}
                    {group(t.earlier, matching.filter((row) => !row.can_change).reverse())}
                  </>
                ))}
            </>
          )}
        </section>
      </div>
    </AdminContext.Provider>
  );
}
