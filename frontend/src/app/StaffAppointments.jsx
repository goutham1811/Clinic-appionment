import { useCallback, useMemo, useRef, useState } from "react";
import { branchTimeToUtc } from "../Schedule.jsx";
import { AdminContext } from "../admin/context.js";
import { fill } from "../admin/text.js";
import { Confirm, Field, Select, holdsFocus, primary, secondary, useFocusTargets } from "../admin/ui.jsx";
import AppointmentCalendar from "./AppointmentCalendar.jsx";
import { AnswerState, DashboardPage, card, day, inWords, useAnswer } from "./Dashboard.jsx";
import text from "./app-text.json";

const t = text.staffAppointments;
const STATUSES = text.dashboard.chart.statuses;
const NO_FILTERS = { from: "", to: "", doctor: "", status: "" };
const NO_NOTICE = { done: "", error: "" };
const NO_ROWS = []; // one identity: the calendar compares its rows

// What staff can do to a confirmed visit, by the last part of its route. The backend decides whether it is allowed.
const ACTIONS = {
  completed: { ...text.visit, name: text.visit.complete },
  "no-show": t.noShow,
  move: t.move,
  cancel: t.cancel,
};

const lastDay = (month) => {
  const [year, number] = month.split("-").map(Number);
  return new Date(Date.UTC(year, number, 0)).toISOString().slice(0, 10);
};
const localTime = (local) => {
  const [date, time] = local.split("T");
  return fill(t.move.time, { date: day(date), time });
};

// Where to move a visit: a doctor and a start in the branch's own time. The backend checks both.
function MoveForm({ row, draft, doctors, zone, pending, firstRef, onNext, onClose }) {
  const [to, setTo] = useState(draft);
  const set = (name) => (value) => setTo((was) => ({ ...was, [name]: value }));
  const submit = (event) => {
    event.preventDefault();
    if (!pending) onNext(to);
  };
  return (
    <form aria-label={t.move.form} onSubmit={submit} onKeyDown={(e) => e.key === "Escape" && !pending && onClose()} className="space-y-3 rounded border border-line bg-page p-3 text-sm">
      <p className="font-semibold">{t.move.form}</p>
      <p>{fill(t.move.current, { label: row.label })}</p>
      {zone.timeZone ? (
        <>
          <Select id="move-doctor" label={t.doctor} empty={t.move.choose} options={doctors} value={to.doctor} onChange={set("doctor")} inputRef={firstRef} required />
          <Field label={t.move.start} type="datetime-local" max="9999-12-31T23:59" value={to.start} onChange={set("start")} required />
        </>
      ) : (
        <p>{zone.branchError || text.shell.loading}</p>
      )}
      <div className="flex flex-wrap gap-2">
        {zone.timeZone && (
          <button aria-disabled={pending} className={primary}>
            {t.move.next}
          </button>
        )}
        <button type="button" ref={zone.timeZone ? undefined : firstRef} onClick={() => pending || onClose()} aria-disabled={pending} className={secondary}>
          {t.move.close}
        </button>
      </div>
    </form>
  );
}

function Appointment({ row, panel, pending, buttonRef, onAsk }) {
  return (
    <li className="space-y-2 rounded border border-line p-3">
      <p className="font-medium">{row.label}</p>
      <p className="text-sm">{fill(t.with, { service: row.service_name, doctor: row.doctor_name })}</p>
      <p className="text-sm font-medium">{fill(t.statusIs, { status: STATUSES[row.status] })}</p>
      {row.status === "confirmed" &&
        (panel || (
          <div className="flex flex-wrap gap-2 text-sm">
            {Object.entries(ACTIONS).map(([action, { name }]) => (
              <button
                key={action}
                ref={buttonRef(action)}
                onClick={() => onAsk(action)}
                aria-disabled={pending}
                aria-label={fill(t.about, { action: name, service: row.service_name, doctor: row.doctor_name, label: row.label })}
                className={secondary}
              >
                {name}
              </button>
            ))}
          </div>
        ))}
    </li>
  );
}

// The branch's appointments for its own staff (#231), without anything that identifies a patient. The
// backend picks the branch from the session, applies the filters and decides every action; the answer is
// read again after each one. Mounted for one session, so a sign-out clears it.
export default function StaffAppointments({ call, heading, timeZone, branchError }) {
  const [view, setView] = useState("list");
  const [month, setMonth] = useState(null);
  const [filters, setFilters] = useState(NO_FILTERS);
  const [dates, setDates] = useState({}); // typed and not asked for yet
  const [known, setKnown] = useState({ doctors: [] }); // the doctors and the list's days, kept when an answer fails
  const [notice, setNotice] = useState(NO_NOTICE);
  const [asking, setAsking] = useState(null); // { id, action, draft?, target? }: the one open question or move form
  const [pending, setPending] = useState(false);
  const busy = useRef(false);
  const root = useRef(null);
  const { register, focusAfterRender } = useFocusTargets();
  const admin = useMemo(() => ({ notify: () => setNotice(NO_NOTICE) }), []);

  // The calendar asks for its whole month, so that its counts are complete.
  const [from, to] = view === "calendar" ? [`${month}-01`, lastDay(month)] : [filters.from, filters.to];
  const asked = { date_from: from, date_to: to, doctor_id: filters.doctor, status: filters.status };
  const query = `${view}?${new URLSearchParams(Object.entries(asked).filter(([, value]) => value))}`;
  const ask = useCallback(async () => {
    const list = call(`/staff/appointments?${query.split("?")[1]}`).catch((e) => {
      if (e.status !== 422) throw e;
      return { refused: from > to ? t.reversed : inWords(e, t.badDates) }; // the dates are the thing to change, not to try again
    });
    const [found, { doctors }] = await Promise.all([list, call("/staff/doctors")]);
    return { ...found, query, doctors };
  }, [call, query, from, to]);
  const answer = useAnswer(ask, heading);
  const latest = useRef(answer);
  latest.current = answer;

  const { data } = answer;
  const current = data?.query === query && !data.refused ? data : null; // never rows of the question before
  const refused = data?.query === query ? data.refused : "";
  if (data && data !== known.data) {
    const range = data.refused || data.query.startsWith("calendar") ? known.range : { from: data.date_from, to: data.date_to };
    setKnown({ data, range, doctors: data.doctors });
  }
  const options = known.doctors.map((d) => ({ id: d.id, label: d.display_name, active: d.active }));
  const shown = { from: filters.from || known.range?.from || "", to: filters.to || known.range?.to || "", ...dates };

  // Another question to the backend closes what is open on a row of the last one.
  const change = (action) => (value) => {
    setAsking(null);
    setNotice(NO_NOTICE);
    action(value);
  };
  const set = (name) => change((value) => setFilters((f) => ({ ...f, [name]: value })));
  const show = change((next) => {
    if (next === "calendar" && view !== next) setMonth(known.range.from.slice(0, 7));
    setView(next);
  });
  const showDates = (event) => {
    event.preventDefault();
    if (Boolean(shown.from) !== Boolean(shown.to)) {
      setNotice({ ...NO_NOTICE, error: t.oneDate });
      return;
    }
    change(() => {
      setFilters((f) => ({ ...f, from: shown.from, to: shown.to }));
      setDates({});
    })();
  };
  const clear = change(() => {
    setFilters(NO_FILTERS);
    setDates({});
  });

  const begin = (row, action) => {
    if (busy.current) return;
    setNotice(NO_NOTICE);
    const active = known.doctors.some((d) => d.id === row.doctor_id && d.active);
    setAsking({ id: row.appointment_id, action, draft: { doctor: active ? String(row.doctor_id) : "", start: "" } });
    focusAfterRender("panel"); // never the button that records it
  };
  const close = () => {
    setAsking(null);
    focusAfterRender(`${asking.action}-${asking.id}`);
  };

  // One action at a time. The list is read again whether it was accepted or refused, since the visit may
  // have been changed on another screen. Focus follows only if it is still on this screen's content.
  const send = async (row, { action, draft, target }) => {
    if (busy.current) return;
    busy.current = true;
    setPending(true);
    setNotice(NO_NOTICE);
    const next = { ...NO_NOTICE };
    let open = null;
    try {
      const body = target && { doctor_id: Number(draft.doctor), start_at: branchTimeToUtc(draft.start, timeZone) };
      const result = await call(`/staff/appointments/${row.appointment_id}/${action}`, { method: "POST", body });
      next.done = fill(ACTIONS[action].done, { when: result.label });
      if (action === "move" || action === "cancel") next.done += ` ${result.patient_notified ? t.notified : t.notNotified}`;
    } catch (e) {
      next.error = inWords(e, t.actionFailed);
      if (target) open = { id: row.appointment_id, action, draft }; // the form again, to choose another time
    }
    await latest.current.reload();
    if (holdsFocus(root.current)) focusAfterRender("list");
    setAsking(open);
    setNotice(next);
    busy.current = false;
    setPending(false);
  };

  const panel = (row) => {
    if (asking?.id !== row.appointment_id) return null;
    const { action, draft, target } = asking;
    if (action === "move" && !target) {
      return (
        <MoveForm
          row={row}
          draft={draft}
          doctors={options.filter((d) => d.active)}
          zone={{ timeZone, branchError }}
          pending={pending}
          firstRef={register("panel")}
          onNext={(chosen) => {
            const doctor = options.find((d) => String(d.id) === chosen.doctor).label;
            setAsking({ ...asking, draft: chosen, target: { doctor, time: localTime(chosen.start) } });
            focusAfterRender("panel");
          }}
          onClose={close}
        />
      );
    }
    const words = ACTIONS[action];
    return (
      <Confirm
        key={action}
        title={words.title}
        body={fill(words.body, { service: row.service_name, doctor: row.doctor_name, when: row.label, newDoctor: target?.doctor, newTime: target?.time })}
        keep={words.keep}
        yes={words.yes}
        keepRef={register("panel")}
        pending={pending}
        onKeep={close}
        onYes={() => send(row, asking)}
      />
    );
  };
  const renderRows = (list) => (
    <ul className="space-y-3">
      {list.map((row) => (
        <Appointment
          key={row.appointment_id}
          row={row}
          panel={panel(row)}
          pending={pending}
          buttonRef={(action) => register(`${action}-${row.appointment_id}`)}
          onAsk={(action) => begin(row, action)}
        />
      ))}
    </ul>
  );
  const rows = current?.appointments ?? NO_ROWS;
  const count = current && { count: rows.length, from: day(current.date_from), to: day(current.date_to) };

  return (
    <DashboardPage heading={heading} title={t.title}>
      <AdminContext.Provider value={admin}>
        <div ref={root} className="space-y-4">
          <p className="text-sm text-slate-700">{t.intro}</p>
          <p role="status" className={notice.done ? "rounded border border-green-700 bg-green-50 p-2 text-green-900" : ""}>
            {notice.done}
          </p>
          <p role="alert" className={notice.error || refused ? "rounded border border-red-300 bg-red-50 p-2 text-red-800" : ""}>
            {notice.error || refused}
          </p>
          <section aria-label={t.listTitle} className={card}>
            <h2 ref={register("list")} tabIndex={-1} className="text-base font-semibold text-nav focus:outline-none">
              {t.listTitle}
            </h2>
            <AnswerState answer={answer} failed={t.failed} />
            {known.range && (
              <>
                <div role="group" aria-label={t.views} className="flex flex-wrap gap-2 text-sm">
                  {["list", "calendar"].map((name) => (
                    <button key={name} aria-pressed={view === name} onClick={() => show(name)} className={view === name ? primary : secondary}>
                      {t[name]}
                    </button>
                  ))}
                </div>
                <div role="group" aria-label={t.filters} className="flex flex-wrap items-end gap-3">
                  {view === "list" && (
                    <form onSubmit={showDates} className="flex flex-wrap items-end gap-3">
                      <Field label={t.from} type="date" value={shown.from} onChange={(value) => setDates((d) => ({ ...d, from: value }))} />
                      <Field label={t.to} type="date" value={shown.to} onChange={(value) => setDates((d) => ({ ...d, to: value }))} />
                      <button className={`${secondary} text-sm`}>{t.showDates}</button>
                    </form>
                  )}
                  <Select id="appointment-doctor" label={t.doctor} empty={t.anyDoctor} options={options} value={filters.doctor} onChange={set("doctor")} />
                  <Select
                    id="appointment-status"
                    label={t.status}
                    empty={t.anyStatus}
                    options={Object.entries(STATUSES).map(([id, label]) => ({ id, label }))}
                    value={filters.status}
                    onChange={set("status")}
                  />
                  <button onClick={clear} className={`${secondary} text-sm`}>
                    {t.clear}
                  </button>
                </div>
              </>
            )}
            <p role="status" className="text-sm text-slate-700">
              {count && fill(count.count === 0 ? t.none : count.count === 1 ? t.one : t.many, count)}
            </p>
            {view === "calendar" ? (
              <AppointmentCalendar rows={rows} ready={Boolean(current)} renderRows={renderRows} month={month} onMonth={change(setMonth)} hint={t.hint} />
            ) : (
              rows.length > 0 && renderRows(rows)
            )}
          </section>
        </div>
      </AdminContext.Provider>
    </DashboardPage>
  );
}
