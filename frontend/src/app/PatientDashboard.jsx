import { fill } from "../admin/text.js";
import text from "./app-text.json";
import { AnswerState, DashboardPage, Section, Tile } from "./Dashboard.jsx";
import { useMyAppointments } from "./MyAppointments.jsx";
import { APPOINTMENT } from "./menu.js";

const t = text.patientDashboard;
const NEXT_FEW = 5;
const MINE = "#/patient/appointments";
const link = "inline-flex min-h-11 items-center font-medium text-accent underline";

const what = (row) => fill(text.appointments.with, { service: row.service_name, doctor: row.doctor_name });

// The signed-in patient's own figures (#241), counted from the two answers My Appointments shows. They are
// asked for once per visit and never on a timer: the server takes any request as an open chat, and would
// then send no text for a staff reply. Mounted for one session, so a sign-out clears it.
export default function PatientDashboard({ heading, call }) {
  const answer = useMyAppointments(call, heading);
  return (
    <DashboardPage heading={heading}>
      <AnswerState answer={answer} failed={text.appointments.failed} />
      {answer.data && <Figures {...answer.data} />}
    </DashboardPage>
  );
}

function Figures({ rows, waiting }) {
  // The backend says which can still change: the confirmed ones to come, soonest first.
  const upcoming = rows.filter((row) => row.can_change);
  const having = (status) => rows.filter((row) => row.status === status).length;
  const few = upcoming.slice(0, NEXT_FEW);
  const [next] = upcoming;
  // An account has at most one request waiting for Confirm.
  const counts = { upcoming: upcoming.length, awaiting: waiting ? 1 : 0, completed: having("completed"), cancelled: having("cancelled") };
  return (
    <>
      <Section title={t.figures}>
        <dl className="grid grid-cols-2 gap-3 md:grid-cols-4">
          {Object.entries(counts).map(([name, value]) => (
            <Tile key={name} label={t.tiles[name]} value={value} note={t.notes[name]} />
          ))}
        </dl>
        {waiting && (
          <a href={MINE} className={link}>
            {t.confirm}
          </a>
        )}
      </Section>
      <Section title={t.next.title}>
        {next ? (
          <div>
            <p className="text-lg font-semibold">{next.label}</p>
            <p>{what(next)}</p>
            <p>{next.branch_name}</p>
            <a href={MINE} className={link}>
              {t.next.link}
            </a>
          </div>
        ) : (
          <p>
            {t.next.none}{" "}
            <a href="#/patient/chat" className={link}>
              {t.next.book}
            </a>
          </p>
        )}
      </Section>
      {next && (
        <Section title={t.list.title}>
          <ul className="space-y-2">
            {few.map((row) => (
              <li key={row.id}>
                <a href={`${MINE}${APPOINTMENT}${row.id}`} className={link}>
                  {fill(t.list.item, { label: row.label, what: what(row) })}
                </a>
                <p className="text-sm">{row.branch_name}</p>
              </li>
            ))}
          </ul>
          {upcoming.length > few.length && <p className="text-sm text-slate-700">{fill(t.list.shown, { shown: few.length, all: upcoming.length })}</p>}
        </Section>
      )}
    </>
  );
}
